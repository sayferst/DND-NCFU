"""Live local smoke test. No world, account, save, image or database mutation."""

import argparse
import hashlib
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from rpg_vkr.model_runtime import LMStudioClient, ModelConfig, RuntimeFailure  # noqa: E402
from rpg_vkr.model_runtime.tools import complete_with_tools  # noqa: E402
from rpg_vkr.world_library.model_tools import catalog_tools  # noqa: E402

ENGINE9_CATALOG_SHA256 = "863db4bdfcb71e6623cf4c68302d1d52243dab978b9dcefddcd42f743e437180"


def json_content(content):
    content = (content or "").strip()
    fence = "```"
    if content.startswith(fence + "json") and content.endswith(fence):
        content = content[len(fence) + 4 : -len(fence)].strip()
    return json.loads(content)


def check_context(client, words, loaded_context, max_tokens):
    if not 1 <= words <= min(120000, loaded_context - 1024):
        raise RuntimeFailure("context_probe_too_large")
    expected = {"start": "mint-raven-715", "finish": "elm-ox-247"}
    prompt = (
        "START marker mint-raven-715. Padding begins."
        + " the" * words
        + " Padding ends. FINISH marker elm-ox-247. Output only JSON."
    )
    result = client.complete(
        [
            {
                "role": "system",
                "content": (
                    "Copy the START and FINISH markers verbatim as a JSON object with keys "
                    "start and finish. Ignore padding."
                ),
            },
            {"role": "user", "content": prompt},
        ],
        max_tokens=min(max_tokens, 512),
        temperature=0.1,
    )
    try:
        answer = json_content(result.content)
    except ValueError as exc:
        raise RuntimeFailure("context_probe_invalid_json") from exc
    usage = result.usage or {}
    measured = usage.get("prompt_tokens")
    if (
        answer != expected
        or result.model != client.config.model
        or type(measured) is not int
        or not words <= measured < loaded_context
    ):
        raise RuntimeFailure("context_probe_failed")
    return {
        "markers_matched": True,
        "measured_prompt_tokens": measured,
        "usage": usage,
        "elapsed_seconds": round(result.elapsed_seconds, 3),
    }


def catalog_sha(path):
    try:
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()
    except OSError as exc:
        raise RuntimeFailure("catalog_unavailable") from exc


def check_catalog(client, path, max_tokens, expected_sha):
    try:
        digest = catalog_sha(path)
        if digest != expected_sha:
            raise RuntimeFailure("catalog_sha_mismatch")
        uri = path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            if (
                db.execute("PRAGMA quick_check").fetchall() != [("ok",)]
                or db.execute("PRAGMA foreign_key_check").fetchone()
            ):
                raise RuntimeFailure("catalog_integrity_failure")
            records = db.execute("SELECT COUNT(*) FROM wl_templates").fetchone()[0]
    except (OSError, sqlite3.Error) as exc:
        raise RuntimeFailure("catalog_unavailable") from exc
    card_id = "rpg_equipment_83bd20147189e759f2ff4994"
    messages = [
        {"role": "system", "content": "Данные каталога получай только через catalog_lookup."},
        {
            "role": "user",
            "content": (
                f"Вызови catalog_lookup с query={card_id} и category=reference.source_equipment. "
                "Затем верни только точное значение name из результата инструмента, "
                "одной строкой без оформления."
            ),
        },
    ]
    run = complete_with_tools(client, messages, catalog_tools(path), max_tokens=max_tokens)
    receipts = [
        json.loads(message["content"]) for message in run.transcript if message["role"] == "tool"
    ]
    answer = (run.final.content or "").strip()
    expected = "Кинжал · f2ff4994"
    if answer != expected or not any(
        match["id"] == card_id and match["name"] == expected and match["revision"] == 1
        for receipt in receipts
        for match in receipt.get("matches", [])
    ):
        raise RuntimeFailure("catalog_smoke_failed")
    if catalog_sha(path) != digest:
        raise RuntimeFailure("catalog_changed")
    return {
        "catalog_sha256": digest,
        "records": records,
        "receipts": len(receipts),
        "answer": answer,
        "requests": len(run.responses),
    }


def check_catalog_suite(client, path, max_tokens):
    """Compare live tool receipts with pinned ENGINE9 records and report verdicts only."""
    original_sha = catalog_sha(path)
    equipment = "reference.source_equipment"
    dagger = "rpg_equipment_83bd20147189e759f2ff4994"
    sword = "rpg_equipment_ecf4ebc5ee3a1fe93cc615ef"
    lanterns = ["rpg_equipment_e179a13e7f482ef8859e3560", "rpg_equipment_e442fa19ee4335dc1a74e255"]
    potion = "rpg_equipment_62ffe704555a7fa20f63dcd8"
    lookups = (
        ("exact_name", "КИНЖАЛ", equipment, 1, "matches", [dagger]),
        ("sword_by_category", "длинный меч", equipment, 1, "matches", [sword]),
        ("sword_alias", "полуторный меч", "", 1, "matches", [sword]),
        (
            "pack_alias",
            "походный рюкзак",
            "",
            1,
            "matches",
            ["rpg_equipment_4212969cb7c4fdf917ff33b2"],
        ),
        ("lantern_locations", "фонарь", equipment, 2, "ambiguous", lanterns),
        ("oil_lantern_alias", "масляный фонарь", equipment, 2, "ambiguous", lanterns),
        ("potion_by_category", "зелье лечения", equipment, 1, "matches", [potion]),
        (
            "name_in_several_categories",
            "зелье лечения",
            "",
            3,
            "ambiguous",
            [
                potion,
                "rpg_index_2ce09aa16343703fcb006954",
                "rpg_index_72e89e0dc32473fcdd5d0137",
            ],
        ),
        ("not_found", "missing_dnd_ncfu_814d", equipment, 5, "no_match", []),
        ("wrong_category", dagger, "reference.source_creature", 1, "no_match", []),
    )
    cases = []
    tools = catalog_tools(path)
    system = {
        "role": "system",
        "content": (
            "Это проверка настоящих функций ENGINE9. Перед итогом выполни точный вызов "
            "инструмента с заданными аргументами. Итогом должен быть JSON-массив ID из "
            "последней квитанции. Для catalog_lookup возьми id внутри каждого элемента matches. "
            "Для catalog_get возьми record.id и заверни его в массив из одного элемента. "
            'При status "no_match" верни []. Сохраняй порядок. Пиши без Markdown.'
        ),
    }

    def run(name, prompt, expected_steps, expected_ids, category="", *, versioned_id=None):
        stats = {"case": name, "passed": False}
        try:
            exchange = complete_with_tools(
                client,
                [system, {"role": "user", "content": prompt}],
                tools,
                max_tokens=min(max_tokens, 2048),
                temperature=0.0,
                timeout=120,
            )
            steps, records = [], []
            for item in exchange.transcript:
                if item["role"] != "tool":
                    continue
                receipt = json.loads(item["content"])
                batch = [receipt["record"]] if "record" in receipt else receipt.get("matches", [])
                steps.append((receipt["status"], [record["id"] for record in batch]))
                records.extend(batch)
            stats["requests"] = len(exchange.responses)
            receipt_matches = (
                steps == expected_steps
                and all(record["revision"] == 1 for record in records)
                and (not category or all(record["category"] == category for record in records))
            )
            if receipt_matches and versioned_id is not None:
                calls = exchange.responses[-2].tool_calls
                receipt_matches = (
                    len(exchange.responses) == 3
                    and len(calls) == 1
                    and calls[0]["function"]["name"] == "catalog_get"
                    and json.loads(calls[0]["function"]["arguments"])
                    == {
                        "id": versioned_id,
                        "revision": 1,
                    }
                )
            answer_matches = json_content(exchange.final.content) == expected_ids
            stats["passed"] = receipt_matches and answer_matches
            if not stats["passed"]:
                stats["error"] = "unexpected_answer" if receipt_matches else "unexpected_receipt"
        except RuntimeFailure as exc:
            stats["error"] = exc.code
        except (TypeError, ValueError):
            stats["error"] = "invalid_final_json"
        cases.append(stats)

    for name, query, category, limit, status, ids in lookups:
        args = {"query": query, "limit": limit}
        if category:
            args["category"] = category
        run(
            name,
            "Выполни catalog_lookup " + json.dumps(args, ensure_ascii=False),
            [(status, ids)],
            ids,
            category if status != "no_match" else "",
        )
    run(
        "read_returned_revision",
        'Сначала вызови catalog_lookup {"query":"Кинжал","category":"reference.source_equipment",'
        '"limit":1}. Затем вызови catalog_get с id и revision из matches[0]. Итог возьми '
        "из record.id второй квитанции в виде массива из одного элемента.",
        [("matches", [dagger]), ("match", [dagger])],
        [dagger],
        equipment,
        versioned_id=dagger,
    )
    run(
        "missing_revision",
        f"Выполни catalog_get с id={dagger} и revision=999999.",
        [("no_match", [])],
        [],
    )
    if catalog_sha(path) != original_sha:
        raise RuntimeFailure("catalog_changed")
    return {
        "mode": "native",
        "catalog_sha256": original_sha,
        "cases": cases,
        "passed": sum(case["passed"] for case in cases),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default="gemma-4-12b-it-qat")
    parser.add_argument("--endpoint", default="http://127.0.0.1:1234/v1")
    parser.add_argument("--max-tokens", type=int, default=4096)
    parser.add_argument("--catalog", type=Path, help="Also verify live tools against ENGINE9")
    parser.add_argument("--catalog-sha256", default=ENGINE9_CATALOG_SHA256)
    parser.add_argument(
        "--catalog-suite", action="store_true", help="Run the live ENGINE9 case suite"
    )
    parser.add_argument("--context-probe-words", type=int, help="Padding words for a live probe")
    args = parser.parse_args()
    if args.catalog_suite and args.catalog is None:
        parser.error("--catalog-suite requires --catalog")
    report = {"status": "FAIL", "model": args.model}
    try:
        client = LMStudioClient(ModelConfig(model=args.model, endpoint=args.endpoint))
        models = client.list_models()
        report["discovered_models"] = models
        loaded = client.loaded_models()
        report["loaded_context"] = loaded.get(args.model)
        if args.model not in models or args.model not in loaded:
            raise RuntimeFailure("selected_model_not_loaded")
        messages = [
            {"role": "system", "content": "Ответь только JSON без markdown."},
            {"role": "user", "content": 'Верни объект {"status":"ok"}.'},
        ]
        result = client.complete(messages, max_tokens=args.max_tokens, temperature=0.2)
        report.update(
            finish_reason=result.finish_reason,
            response_model=result.model,
            usage=result.usage,
            elapsed_seconds=round(result.elapsed_seconds, 3),
        )
        try:
            valid = json.loads(result.content or "") == {"status": "ok"}
        except ValueError:
            valid = False
        if not valid:
            raise RuntimeFailure("structured_smoke_failed")
        if args.context_probe_words is not None:
            report["context_probe"] = check_context(
                client, args.context_probe_words, loaded[args.model], args.max_tokens
            )
        if args.catalog is not None:
            report["catalog_tool"] = check_catalog(
                client, args.catalog, args.max_tokens, args.catalog_sha256
            )
        if args.catalog_suite:
            suite = check_catalog_suite(client, args.catalog, args.max_tokens)
            report["catalog_suite"] = suite
            if suite["passed"] != len(suite["cases"]):
                raise RuntimeFailure("catalog_suite_failed")
        report["status"] = "PASS"
    except RuntimeFailure as exc:
        report["error"] = exc.code
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
