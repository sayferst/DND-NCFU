"""Stable read-only receipts of committed actions. Building one never consumes RNG."""

import hashlib
import json
from dataclasses import asdict

from rpg_vkr.domain.interactions import apply_plan


def legacy_spatial_fields(pairs):
    keys = {k for k, _ in pairs}
    return {
        k: v
        for k, v in pairs
        if (v is not None or k not in {"spatial", "split_route", "journey"})
        and (v or k not in {"positions", "route_id", "timed_travel", "unresisting"})
        and (v or k != "name" or not {"origin", "distance_m", "replaces"} <= keys)
    }


def receipt(session):
    if not session.turns:
        return None
    index = len(session.turns)
    turn = session.turns[-1]
    if turn.gameplay and turn.gameplay.get("receipt"):
        from copy import deepcopy

        return deepcopy(turn.gameplay["receipt"])
    raw = json.dumps(
        asdict(turn, dict_factory=legacy_spatial_fields), ensure_ascii=False, sort_keys=True
    )
    id = hashlib.sha256((session.campaign.world_id + str(index) + raw).encode()).hexdigest()
    steps = []
    if turn.interaction:
        record = turn.interaction
        stopped = False
        for i, step in enumerate(record.plan.steps):
            status = "not_executed" if stopped else "completed"
            if record.check and not record.check.succeeded:
                if record.before.version != "interactive-world-4":
                    status = "failed"
                elif not stopped:
                    _, risky, _, _ = apply_plan(
                        record.before,
                        record.plan.prefix(i + 1),
                        turn_index=index,
                    )
                    if risky:
                        status, stopped = "failed", True
            steps.append({"operation": step.op, "target": step.target, "status": status})
    else:
        record = (
            turn.catalog
            if hasattr(turn.catalog, "operation")
            else turn.combat or turn.challenge or turn.trade
        )
        succeeded = turn.check.succeeded if turn.check else True
        steps.append(
            {
                "operation": getattr(record, "operation", "check" if turn.challenge else "action"),
                "status": "completed" if succeeded else "failed",
            }
        )
    if turn.gameplay and turn.gameplay["command"] in {"unlock", "sneak", "follow"}:
        command = turn.gameplay["command"]
        attempt = next(
            (
                event
                for event in turn.gameplay["result"]["battle_events"]
                if event["kind"] == command
            ),
            None,
        )
        steps = [
            {
                "operation": command,
                "target": turn.gameplay["args"].get("target")
                or turn.gameplay["args"]["destination"],
                "status": "completed"
                if attempt and attempt["succeeded"]
                else "failed"
                if attempt
                else "not_executed",
            }
        ]
    if turn.gameplay and turn.gameplay["command"] == "end_hero_story":
        steps = [{"operation": "end_hero_story", "target": "hero", "status": "completed"}]
    if turn.gameplay and turn.gameplay["args"].get("aim") == "neck-v1":
        attack = next(a for a in turn.gameplay["result"]["attacks"] if a.get("aim_outcome"))
        steps = [
            {
                "operation": "attack",
                "target": attack["target_id"],
                "status": "completed" if attack["hit"] else "failed",
                "aim_outcome": attack["aim_outcome"],
            }
        ]
    if turn.gameplay and turn.gameplay["command"] == "grab":
        args = turn.gameplay["args"]
        attempt = next(
            (e for e in turn.gameplay["result"]["battle_events"] if e["kind"] == "grab"), None
        )
        status = (
            "completed"
            if attempt and attempt["succeeded"]
            else ("failed" if attempt else "not_executed")
        )
        steps = [{"operation": "take", "target": args["target"], "status": status}]
        if args.get("examine"):
            steps.append(
                {
                    "operation": "look",
                    "target": args["target"],
                    "status": "completed" if status == "completed" else "not_executed",
                }
            )
    value = {
        "id": id,
        "turn": index,
        "action": turn.action,
        "summary": turn.text,
        "place_id": session.current_place_id,
        "place": session.current_place_name,
        "steps": steps,
        "resource_changes": [
            asdict(change)
            for change in session.memory.events[-1].changes
            if change.field in {"world.gold", "world.hp", "progress.xp"}
            or change.field.startswith("hero.")
            and type(change.after) is int
        ]
        if session.memory.events
        else [],
        "committed": True,
        "replay_allowed": False,
    }

    if getattr(session, "is_unified", False) and turn.gameplay:
        record = turn.gameplay
        old = record["context"].get("unified_before", {})
        after = record["result"]["state"]
        for key in ("xp", "mp", "st", "copper"):
            if old.get(key) != after[key]:
                value["resource_changes"].append(
                    {
                        "field": "progress.xp" if key == "xp" else "gameplay." + key,
                        "before": old.get(key),
                        "after": after[key],
                    }
                )
        value["dice"] = record["result"]["rolls"]
        attempts = [
            event
            for event in record["result"].get("battle_events", [])
            if event.get("kind") == "free_attempt"
        ]
        if attempts:
            value["free_attempt"] = attempts[-1]
        if session.gameplay.get("owner_rules_policy") == 1:
            value["owner_rules"] = {
                "version": "owner-rules-1",
                "events": [
                    event
                    for event in record["result"].get("battle_events", [])
                    if event.get("kind", "").startswith("owner_")
                ],
            }
    return value
