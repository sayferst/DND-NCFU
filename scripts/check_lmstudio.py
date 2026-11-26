"""Live local smoke test. No world, account, save, image or database mutation."""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from rpg_vkr.model_runtime import LMStudioClient, ModelConfig, RuntimeFailure  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default="gemma-4-12b-it-qat")
    parser.add_argument("--endpoint", default="http://127.0.0.1:1234/v1")
    parser.add_argument("--max-tokens", type=int, default=4096)
    args = parser.parse_args()
    report = {"status": "FAIL", "model": args.model}
    try:
        client = LMStudioClient(ModelConfig(model=args.model, endpoint=args.endpoint))
        models = client.list_models()
        report["discovered_models"] = models
        if args.model not in models:
            raise RuntimeFailure("selected_model_not_listed")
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
        report["status"] = "PASS"
    except RuntimeFailure as exc:
        report["error"] = exc.code
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
