"""Repeat a game operation from two separately restored campaign snapshots."""

import hashlib
import json

from rpg_vkr.build_info import VERSION

SCENARIOS = {"look": "Осмотр места", "perception": "Проверка восприятия d20"}


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def repeat(snapshot, schema, scenario):
    from rpg_vkr.application import Session
    from rpg_vkr.domain.interactions import Step, WorldPlan
    from rpg_vkr.domain.receipts import receipt

    if scenario not in SCENARIOS:
        raise ValueError("Неизвестный эксперимент.")
    raw = canonical(snapshot)
    basis = hashlib.sha256(raw.encode()).hexdigest()
    results = []
    for number in (1, 2):
        sandbox = Session.from_dict(json.loads(raw), version=schema)
        if not sandbox.generated_world or sandbox.in_combat:
            raise ValueError("Для прогона нужна созданная кампания вне боя.")
        seed = sandbox.dice.seed
        initial_rng = digest(sandbox.dice.checkpoint())
        if scenario == "perception":
            if not getattr(sandbox, "is_unified", False):
                raise ValueError("Проверка восприятия требует единой редакции правил.")
            sandbox.perform_gameplay(
                "check",
                {"task": "perception", "dc": 10},
                "experiment:" + basis,
                action="Проверяю восприятие.",
            )
        else:
            sandbox.submit_interaction("Осматриваю место.", WorldPlan((Step("look", ""),)))
        fact = receipt(sandbox)
        results.append(
            {
                "repeat": number,
                "turn": fact["turn"],
                "receipt": fact["id"],
                "summary": fact["summary"],
                "state_sha256": digest(sandbox.to_dict()),
                "rng_sha256": digest(sandbox.dice.checkpoint()),
            }
        )
    return {
        "format": "dnd-experiment-1",
        "engine_version": VERSION,
        "save_schema": schema,
        "scenario": scenario,
        "seed": seed,
        "initial_sha256": basis,
        "initial_rng_sha256": initial_rng,
        "runs": results,
        "reproducible": all(
            results[0][key] == results[1][key] for key in results[0] if key != "repeat"
        ),
    }
