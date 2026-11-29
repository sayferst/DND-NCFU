"""Acceptance fixtures preserve the actual read-only dialogue boundary."""

import json

import pytest

from training.master_acceptance import assess, evaluate, expanded_cases


def test_authored_acceptance_is_varied_and_references_pass_the_runtime_boundary():
    rows = list(expanded_cases())
    assert len(rows) == len({r["group_id"] for r in rows}) == 32
    assert len({r["player_message"] for r in rows}) == len(rows)
    assert {r["confirmed_narration"] for r in rows} == {True, False}
    for row in rows:
        assert row["purpose"] == "evaluation_only"
        result = assess(
            row,
            {
                "choices": [
                    {"message": {"content": row["assistant_reply"]}, "finish_reason": "stop"}
                ]
            },
        )
        assert all(result["checks"].values()), (row["sample_id"], result)
    courier = next(r for r in rows if r["sample_id"] == "acceptance-courier-return")
    assert not courier["confirmed_narration"]
    assert "Олива" in courier["runtime_messages"][1]["content"]
    assert "посылки не было" in courier["runtime_messages"][1]["content"]


def test_modified_acceptance_cannot_reach_the_model(tmp_path):
    (tmp_path / "cases.jsonl").write_text("{}\n", encoding="utf-8")
    (tmp_path / "manifest.json").write_text(
        json.dumps(
            {
                "status": "EVALUATION_ONLY_CASES_SEALED",
                "training_forbidden": True,
                "sha256": "wrong",
            }
        ),
        encoding="utf-8",
    )
    output = tmp_path / "responses.jsonl"
    with pytest.raises(ValueError, match="checksum"):
        evaluate(tmp_path, "fixture", output)
    assert not output.exists()
