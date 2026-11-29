"""Receipt serialization order is irrelevant; changed facts or instructions are not."""

from training.evaluate_master import canonical_messages


def item(text):
    return [{"role": "user", "content": text}]


def test_key_order_does_not_change_the_evaluation_request():
    left = item('Receipt: {"steps": [{"target": "box", "status": "failed"}]}')
    right = item('Receipt: {"steps": [{"status": "failed", "target": "box"}]}')
    assert canonical_messages(left) == canonical_messages(right)
    changed = item('Receipt: {"steps": [{"status": "completed", "target": "box"}]}')
    assert canonical_messages(left) != canonical_messages(changed)


def test_prose_roles_and_array_order_remain_significant():
    original = item('Instruction A\nNames: ["Ada", "Bert"]')
    assert canonical_messages(original) != canonical_messages(
        item('Instruction B\nNames: ["Ada", "Bert"]')
    )
    assert canonical_messages(original) != canonical_messages(
        item('Instruction A\nNames: ["Bert", "Ada"]')
    )
    assert canonical_messages(original) != canonical_messages(
        [{"role": "system", "content": original[0]["content"]}]
    )
