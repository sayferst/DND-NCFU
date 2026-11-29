"""Evidence must be complete and match the evaluated adapter before reporting."""

import hashlib
import json

import pytest

from training import reliability_report


@pytest.fixture
def evidence(tmp_path, monkeypatch):
    weights = b"fixture adapter, not trained weights"
    (tmp_path / "adapter_model.safetensors").write_bytes(weights)
    manifest = {
        "config": {"dataset_sha256": "dataset"},
        "adapter_sha256": hashlib.sha256(weights).hexdigest(),
        "held_out_loss": {},
    }
    (tmp_path / "training-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    row = {"sample_id": "one", "engine_receipt": {"source": "authored_fixture"}}
    monkeypatch.setattr(
        reliability_report,
        "verify",
        lambda _: ({"sha256": "dataset"}, {"test": [row], "ood": []}),
    )
    pair = {"split": "test", "id": "one", "dataset_sha256": "dataset"}
    pair.update({name: {"checks": {"complete": True}} for name in ("base", "adapter")})
    path = tmp_path / "master-paired-generations.jsonl"
    path.write_text(json.dumps(pair) + "\n", encoding="utf-8")
    return tmp_path, path


def test_summary_preserves_actual_denominators_and_does_not_approve_replacement(evidence):
    root, _ = evidence
    report = reliability_report.summarize(root, root)
    assert report["answers"] == 2
    assert report["scores"]["test/authored"]["base"]["checks"]["complete"] == {
        "checked": 1,
        "passed": 1,
    }
    assert report["runtime_replacement_approved"] is False


@pytest.mark.parametrize("damage", ["duplicate", "missing", "weights", "dataset"])
def test_incomplete_or_mismatched_evidence_is_rejected(evidence, damage):
    root, path = evidence
    text = path.read_text(encoding="utf-8")
    if damage == "duplicate":
        path.write_text(text + text, encoding="utf-8")
    elif damage == "missing":
        path.write_text("", encoding="utf-8")
    elif damage == "weights":
        (root / "adapter_model.safetensors").write_bytes(b"modified")
    else:
        path.write_text(text.replace('"dataset"', '"other"'), encoding="utf-8")
    with pytest.raises(ValueError):
        reliability_report.summarize(root, root)
