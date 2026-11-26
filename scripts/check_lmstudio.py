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
    content = (result.content or "").strip()
    fence = "```"
    if content.startswith(fence + "json") and content.endswith(fence):
        content = content[len(fence) + 4 : -len(fence)].strip()
    try:
        answer = json.loads(content)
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


def check_catalog(client, path, max_tokens, expected_sha):
    try:
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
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
        for match in receipt["matches"]
    ):
        raise RuntimeFailure("catalog_smoke_failed")
    return {
        "catalog_sha256": digest,
        "records": records,
        "receipts": len(receipts),
        "answer": answer,
        "requests": len(run.responses),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default="gemma-4-12b-it-qat")
    parser.add_argument("--endpoint", default="http://127.0.0.1:1234/v1")
    parser.add_argument("--max-tokens", type=int, default=4096)
    parser.add_argument("--catalog", type=Path, help="Also verify live tools against ENGINE9")
    parser.add_argument("--catalog-sha256", default=ENGINE9_CATALOG_SHA256)
    parser.add_argument("--context-probe-words", type=int, help="Padding words for a live probe")
    args = parser.parse_args()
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
        report["status"] = "PASS"
    except RuntimeFailure as exc:
        report["error"] = exc.code
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
