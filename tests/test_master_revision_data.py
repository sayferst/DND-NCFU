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
