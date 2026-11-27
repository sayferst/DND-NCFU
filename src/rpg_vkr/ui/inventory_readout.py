"""Player-visible possessions projected from confirmed engine data."""

from rpg_vkr.domain.catalog import contents, item_properties, measured, storage_expired


def readout(session):
    scene = session.interaction_state()
    properties = item_properties(session.catalog, scene, session.catalog_aliases)
    things = {t.id: t for t in scene.carried()}
    rows = []
    confirmed_mass, unknown = measured(things.values(), properties, "mass_g")
    turn = len(session.turns)
    for thing in things.values():
        traits = properties(thing.id)
        magic = traits.get("magic_storage")
        expired = storage_expired(traits, turn)
        cargo_mass, cargo_unknown = (0, 0)
        if thing.container:
            cargo_mass, cargo_unknown = measured(
                contents(things.values(), thing.id, nested=True), properties, "mass_g"
            )
        if magic and not expired:
            transmitted = (cargo_mass * magic["weight_transfer_permille"] + 999) // 1000
            confirmed_mass -= cargo_mass - transmitted
        carrier = thing.holder
        path = []
        visible = True
        while carrier in things:
            container = things[carrier]
            access = properties(carrier).get("magic_storage", {}).get("access")
            if access == "owner" and container.owner != "hero":
                visible = False
            path.append(container.name)
            carrier = container.holder
        if not visible:
            continue
        mass = traits.get("mass_g")
        if type(mass) is int:
            mass_label = f"{mass * thing.quantity} г"
        else:
            mass_label = "Неизвестна"
        location = " / ".join(reversed(path)) or "На персонаже"
        if magic and expired:
            location += " · Запечатано"
        if "max_load_g" in traits and not cargo_unknown:
            remaining = max(0, traits["max_load_g"] - cargo_mass)
            location += f" · Свободно {remaining} г"
        if "capacity_ml" in traits:
            volume, unmeasured = measured(
                contents(things.values(), thing.id), properties, "volume_ml"
            )
            if not unmeasured:
                location += f" · {max(0, traits['capacity_ml'] - volume)} мл"
        rows.append(
            (
                thing.name,
                str(thing.quantity),
                location,
                mass_label,
            )
        )
    gameplay = session.gameplay
    if gameplay:
        from rpg_vkr.domain.gameplay_v2 import name

        for item in gameplay.get("items", ()):
            if item["owner"] == "hero" and item["id"] not in things:
                rows.append((name(item), str(item["quantity"]), "На персонаже", "Неизвестна"))
                unknown += 1
    summary = f"Подтверждённая масса · {confirmed_mass} г"
    if unknown:
        summary += f" · без данных о массе: {unknown}"
    return rows, summary
