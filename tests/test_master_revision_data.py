"""Verify that new diagnostic scenes cannot silently leak into training."""

from training.master_corpus import validate
from training.master_revision import broad_holdouts, corrections, holdouts


def test_revision_has_more_new_tests_than_the_proposed_training_set():
    train = list(corrections())
    test = [*broad_holdouts(), *holdouts()]
    assert len(train) == 12
    assert len(test) == 128 > 71 + len(train)
    assert len({row["group_id"] for row in test}) == 56
    assert not {row["group_id"] for row in train} & {row["group_id"] for row in test}
    assert not {row["player_message"] for row in train} & {row["player_message"] for row in test}
    assert all(row["assistant_reply"] != row["rejected_reply"] for row in train)
    validate({"train": train, "test": test})


def test_engine_holdouts_include_real_success_and_failure_receipts():
    records = list(holdouts())
    assert len(records) == 96
    for operation in ("unlock", "sneak"):
        outcomes = [row["expectation"]["succeeded"] for row in records if row["topic"] == operation]
        assert outcomes.count(True) == outcomes.count(False) == 24
    assert all(row["engine_receipt"]["committed"] for row in records)
    assert all(len(row["engine_receipt"]["dice"]) == 1 for row in records)


def test_writer_sees_the_destination_after_sneaking_and_not_the_old_guard():
    records = list(holdouts())
    moved = [r for r in records if r["topic"] == "sneak" and r["expectation"]["succeeded"]]
    assert len(moved) == 24
    for row in moved:
        assert row["public_context"]["location"] == row["expectation"]["place"]
        assert row["engine_frame"]["location"] == row["expectation"]["place"]
        assert not row["engine_frame"]["visible_actors"]
        assert "Других людей не видно" in row["public_context"]["scene"]


def test_taken_accessory_is_in_the_writer_inventory_after_the_interaction():
    from training.master_corpus_engine import accessories

    records = list(accessories("gemma-master-v1"))
    assert len(records) == 4
    for row in records:
        assert row["engine_receipt"]["committed"]
        assert row["engine_frame"]["inventory"]
        assert "Смотритель погиб. У него" not in row["public_context"]["scene"]
