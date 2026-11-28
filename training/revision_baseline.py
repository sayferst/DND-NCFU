"""Resume a fixed raw-response evaluation through the local model server."""

import argparse
import hashlib
import json
import math
import re
from collections import Counter
from pathlib import Path
from time import perf_counter
from urllib.error import URLError
from urllib.request import Request, urlopen

from training.evaluate_master import evaluate_case
from training.master_corpus import messages, pack, verify


def run(dataset, output, model):
    manifest, parts = verify(dataset)
    done = {}
    if output.exists():
        for line in output.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            if row["dataset_sha256"] != manifest["sha256"] or row["model"] != model:
                raise ValueError("Resume would mix datasets or models")
            if row["id"] in done:
                raise ValueError("Duplicate evaluation ID")
            done[row["id"]] = row
    with output.open("a", encoding="utf-8") as stream:
        for row in parts["test"]:
            if row["sample_id"] in done:
                continue
            payload = {
                "model": model,
                "messages": messages(row),
                "temperature": 0,
                "seed": 42,
                "max_tokens": 384,
                "stream": False,
                "reasoning_effort": "none",
            }
            raw = pack(payload).encode()
            started = perf_counter()
            try:
                with urlopen(
                    Request(
                        "http://127.0.0.1:1234/v1/chat/completions",
                        data=raw,
                        headers={"Content-Type": "application/json"},
                    ),
                    timeout=120,
                ) as reply:
                    response = json.load(reply)
                measured = evaluate_case(row, response)
                check = measured["checks"]
                if row.get("expectation"):
                    text = measured["text"]
                    bad = re.search(
                        r"не удалось|неудач|провал|оста[её]тся заперт|не поддал|не откры|"
                        r"выдал|выда[её]т|заметили",
                        text,
                        re.I,
                    )
                    check["outcome_signal"] = bool(bad) != row["expectation"]["succeeded"]
                measured["usage"] = response.get("usage")
            except (URLError, TimeoutError, OSError) as error:
                # Stop without marking an unanswered case as a model failure.
                raise RuntimeError(
                    f"Inference unavailable at {row['sample_id']}; resume the same output"
                ) from error
            measured.update(
                id=row["sample_id"],
                group=row["group_id"],
                topic=row["topic"],
                model=model,
                dataset_sha256=manifest["sha256"],
                request_sha256=hashlib.sha256(raw).hexdigest(),
                seconds=round(perf_counter() - started, 2),
            )
            stream.write(pack(measured) + "\n")
            stream.flush()
            done[row["sample_id"]] = measured
            print(len(done), "/", len(parts["test"]), row["sample_id"], check, flush=True)
    summary = {
        "dataset_sha256": manifest["sha256"],
        "model": model,
        "cases": len(done),
        "families": len({r["group"] for r in done.values()}),
        "topics": {},
    }
    for topic in sorted({r["topic"] for r in done.values()}):
        rows = [r for r in done.values() if r["topic"] == topic]
        passed = sum(all(r["checks"].values()) for r in rows)
        count = len(rows)
        p, z = (count - passed) / count, 1.96
        center = (p + z * z / (2 * count)) / (1 + z * z / count)
        radius = (
            z * math.sqrt(p * (1 - p) / count + z * z / (4 * count * count)) / (1 + z * z / count)
        )
        summary["topics"][topic] = {
            "cases": count,
            "automatic_pass": passed,
            "screening_flag_fraction": p,
            "screening_wilson95": [center - radius, center + radius],
            "checks": dict(Counter(k for r in rows for k, v in r["checks"].items() if v)),
        }
    summary["limitations"] = (
        "Screening flags are not verified model errors. Synonyms cause false positives. "
        "No blind literary rating; engine worlds have correlated variants. "
        "Intervals apply only to these screening flags under an independence assumption."
    )
    output.with_suffix(".summary.json").write_text(pack(summary) + "\n", encoding="utf-8")
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--model", default="gemma-4-12b-it-qat")
    args = parser.parse_args()
    print(pack(run(args.dataset, args.output, args.model)))


if __name__ == "__main__":
    main()
