"""Seal and evaluate broad game-master scenes; these cases are never training input."""

import argparse
import hashlib
import json
from copy import deepcopy
from pathlib import Path
from time import perf_counter
from urllib.request import Request, urlopen

from rpg_vkr.narrative.context import NarrativeFrame
from rpg_vkr.narrative.story import story_context, story_payload, story_proposal
from training.evaluate_master import evaluate_case
from training.master_corpus import POLICY, pack, verify

SOURCE = Path(__file__).with_name("master_acceptance_expanded.jsonl")


def expanded_cases(source=SOURCE):
    for item in map(json.loads, source.read_text(encoding="utf-8").splitlines()):
        if item["purpose"] != "evaluation_only":
            raise ValueError("Acceptance cases must remain outside training")
        roster = [dict(a, id=f"npc_{i}") for i, a in enumerate(item["actors"])]
        frame = NarrativeFrame(
            1,
            item["hero"],
            "Проверочная сцена «" + item["id"] + "»",
            item["scene"],
            "погиб" if item["topic"] == "hero_death" else "здоров",
            "",
            item["inventory"],
            tuple(a["name"] + ": " + a["status"] for a in roster if a["here"]),
            item["known_outcome"] if item["confirmed_narration"] else "",
            (),
        )
        campaign = {
            "actors": [dict(a, available=a["here"] and a["alive"]) for a in roster],
            "validation_roster": roster,
        }
        outcomes = {
            "parried-knife": "parried",
            "collar-defence": "armour",
            "confirmed-defeat": "fatal",
            "reflected-blow": "reflected",
        }
        if item["id"] in outcomes:
            campaign["resolution"] = [
                {
                    "command": "атака",
                    "target": roster[0]["name"],
                    "summary": item["known_outcome"],
                    "aim_outcome": outcomes[item["id"]],
                    "death": item["id"] == "confirmed-defeat",
                    "defeated": item["id"] == "confirmed-defeat",
                }
            ]
        if item["id"] in {"noticed-crossing", "seen-theft"}:
            campaign["interaction_witnesses"] = [roster[0]["name"]]
        context = story_context(
            frame,
            "gemma-4-12b-it-qat",
            item["player_message"],
            campaign=campaign,
            confirmed=item["confirmed_narration"],
        )
        payload = story_payload(
            frame, "gemma-4-12b-it-qat", item["player_message"], context=context
        )
        yield {
            "schema_version": POLICY,
            "sample_id": "acceptance-" + item["id"],
            "group_id": item["group_id"],
            "topic": item["topic"],
            "split": "test",
            "purpose": "evaluation_only",
            "approval_status": "authored_reference",
            "public_context": {"location": frame.location, "scene": item["scene"]},
            "engine_receipt": {"source": "authored_fixture", "summary": item["known_outcome"]},
            "player_message": item["player_message"],
            "assistant_reply": item["reference_reply"],
            "diagnostics": {"scenario": item["diagnostics"]},
            "runtime_frame": frame.to_dict(),
            "runtime_campaign": campaign,
            "runtime_context": context,
            "runtime_messages": payload["messages"],
            "confirmed_narration": item["confirmed_narration"],
            "generation_limit": payload["options"]["num_predict"],
            "cohort": "new_runtime_scenes32",
        }


def prepare(prior, output):
    origin, parts = verify(prior)
    previous = deepcopy(parts["test"][:20])
    if not all(r["sample_id"].startswith("deployment-reliable-") for r in previous):
        raise ValueError("Expected the pinned twenty narrative holdouts")
    for row in previous:
        frame = NarrativeFrame(**row["runtime_frame"])
        payload = story_payload(
            frame,
            "gemma-4-12b-it-qat",
            row["player_message"],
            campaign=row["runtime_campaign"],
            confirmed=True,
        )
        row.update(
            confirmed_narration=True,
            generation_limit=payload["options"]["num_predict"],
            cohort="previous_confirmed_snapshots20",
            purpose="evaluation_only",
        )
    rows = previous + list(expanded_cases())
    keys = [r["sample_id"] for r in rows]
    if len(set(keys)) != len(keys):
        raise ValueError("Repeated acceptance identifiers")
    old_inputs = {r["player_message"].casefold() for r in parts["train"]}
    if old_inputs & {r["player_message"].casefold() for r in rows}:
        raise ValueError("Acceptance input appears in training")
    for row in rows:
        measured = assess(
            row,
            {
                "choices": [
                    {"message": {"content": row["assistant_reply"]}, "finish_reason": "stop"}
                ]
            },
        )
        if not all(measured["checks"].values()):
            raise ValueError((row["sample_id"], measured))
    raw = "".join(pack(row) + "\n" for row in rows).encode()
    manifest = {
        "status": "EVALUATION_ONLY_CASES_SEALED",
        "training_forbidden": True,
        "cases": len(rows),
        "new_runtime_scenes": 32,
        "previous_confirmed_snapshots": 20,
        "prior_dataset_sha256": origin["sha256"],
        "source_sha256": hashlib.sha256(SOURCE.read_bytes()).hexdigest(),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "truth_source": "authored fixtures; actual engine integration is tested separately",
        "independent_human_reviews": 0,
    }
    output.mkdir(parents=True, exist_ok=False)
    (output / "cases.jsonl").write_bytes(raw)
    (output / "manifest.json").write_text(pack(manifest) + "\n", encoding="utf-8")
    return manifest


def assess(row, response):
    measured = evaluate_case(row, response)
    if not row["confirmed_narration"]:
        try:
            story_proposal(
                {"message": {"role": "assistant", "content": measured["text"]}},
                NarrativeFrame(**row["runtime_frame"]),
                row["player_message"],
                context=row["runtime_context"],
            )
            measured["checks"]["runtime_proposal"] = True
        except (ValueError, KeyError, TypeError) as error:
            measured["checks"]["runtime_proposal"] = False
            measured["runtime_rejection"] = str(error)
    return measured


def evaluate(directory, model, output, new_only=False):
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    raw = (directory / "cases.jsonl").read_bytes()
    if (
        manifest.get("status") != "EVALUATION_ONLY_CASES_SEALED"
        or manifest.get("training_forbidden") is not True
        or hashlib.sha256(raw).hexdigest() != manifest["sha256"]
    ):
        raise ValueError("Acceptance case checksum mismatch")
    rows = [json.loads(line) for line in raw.splitlines()]
    if len(rows) != manifest["cases"] or len({r["sample_id"] for r in rows}) != len(rows):
        raise ValueError("Missing or repeated acceptance cases")
    with output.open("x", encoding="utf-8") as stream:
        for row in rows:
            if new_only and row["cohort"] != "new_runtime_scenes32":
                continue
            payload = {
                "model": model,
                "messages": row["runtime_messages"],
                "temperature": 0.45,
                "seed": 42,
                "max_tokens": row["generation_limit"],
                "reasoning_effort": "none",
                "stream": False,
            }
            encoded = json.dumps(payload, ensure_ascii=False).encode()
            request = Request(
                "http://127.0.0.1:1234/v1/chat/completions",
                data=encoded,
                headers={"Content-Type": "application/json"},
            )
            start = perf_counter()
            with urlopen(request, timeout=180) as remote:
                response = json.load(remote)
            measured = assess(row, response)
            record = measured | {
                "id": row["sample_id"],
                "cohort": row["cohort"],
                "model": model,
                "seed": 42,
                "temperature": 0.45,
                "seconds": round(perf_counter() - start, 3),
                "usage": response.get("usage"),
                "cases_sha256": manifest["sha256"],
                "request_sha256": hashlib.sha256(encoded).hexdigest(),
            }
            stream.write(json.dumps(record, ensure_ascii=False) + "\n")
            stream.flush()
            print(row["sample_id"], measured["checks"], flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    build = modes.add_parser("prepare")
    build.add_argument("--prior", type=Path, required=True)
    build.add_argument("--output", type=Path, required=True)
    run = modes.add_parser("evaluate")
    run.add_argument("--cases", type=Path, required=True)
    run.add_argument("--model", required=True)
    run.add_argument("--output", type=Path, required=True)
    run.add_argument("--new-only", action="store_true")
    args = parser.parse_args()
    if args.mode == "prepare":
        print(json.dumps(prepare(args.prior, args.output), ensure_ascii=False))
    else:
        evaluate(args.cases, args.model, args.output, args.new_only)


if __name__ == "__main__":
    main()
