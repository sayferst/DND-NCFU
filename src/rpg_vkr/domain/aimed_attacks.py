"""Protection and accuracy for versioned called attacks in the RPG."""

import re

from rpg_vkr.world_library import source_runtime

OUTCOMES = {
    "miss": "Удар срывается и проходит мимо.",
    "evaded": "Противник уходит с линии удара.",
    "off_target": "Удар достигает цели, но приходится в другое место.",
    "armour": "Защита шлема принимает удар на себя.",
    "parried": "Противник отбивает удар.",
    "reflected": "Магическая защита отражает удар.",
    "warded": "Магическая преграда гасит удар.",
    "fatal": "Прицельный удар достигает цели. Противник погибает.",
    "resisted": "Удар достигает отмеченной цели, но смертельный исход предотвращён.",
}


def declared_aim(action, operation, lethal):
    if operation != "attack" or not lethal:
        return None
    from rpg_vkr.narrative.actions import explicit_attack

    if re.search(r"\b(?:отруб\w*|сруб\w*)\b[^.!?]{0,35}\bголов\w*", explicit_attack(action)):
        return "neck-v1"
    return None


def zone_outcome(engine, target, value, total, defence):
    actor, definition = engine.actor(target, False)
    state = actor.state or {}
    ward = max(engine.status_power(target, "shield"), engine.status_power(target, "reflect"))
    if ward and (value == 1 or value != 20 and total < defence + ward + 5):
        return "reflected" if engine.status_power(target, "reflect") else "warded"
    worn_ids = {state.get("neck_guard"), state.get("library_armour")}
    protected = any(
        item.owner_id == target
        and item.parent_id == target
        and (item.id in worn_ids or (item.state or {}).get("equipped") is True)
        and (item.state or {}).get("condition", 1) > 0
        and engine.definitions[item.definition_id].properties.get("protects_neck") is True
        for item in engine.actors.values()
    )
    if protected:
        return "armour"
    if value == 1:
        return "miss"
    if total < defence and any(
        event["kind"] == "source_parry" and event["actor"] == target for event in engine.events
    ):
        return "parried"
    traits = definition.properties
    ordinary = (
        traits.get("class", "resident") in {"resident", "guard", "merchant"}
        and traits.get("creature_type") in {None, "", "humanoid"}
        and not traits.get("library_rules_version")
    )
    battle = engine.state.get("battle") or {}
    watched = (
        battle.get("round", 0) > 2
        or state.get("disposition") == "hostile"
        or engine.status_power(target, "defence")
        or traits.get("class") == "guard"
    )
    can_evade = engine.hp(target) > 0 and not source_runtime.incapacitated(engine, target)
    if can_evade and (watched or not ordinary) and value != 20:
        if total < defence:
            return "evaded"
        if total < defence + 5:
            return "off_target"
    return "on_target" if ordinary else "off_target"
