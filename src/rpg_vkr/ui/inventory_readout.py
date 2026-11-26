"""Player-visible possessions projected from confirmed engine data."""

from rpg_vkr.domain.catalog import item_properties


def readout(session):
    scene = session.interaction_state()
    properties = item_properties(session.catalog, scene, session.catalog_aliases)
    things = {t.id: t for t in scene.carried()}
    rows = []
    confirmed_mass, unknown = 0, 0
    for thing in things.values():
        carrier = thing.holder
        path = []
        while carrier in things:
            container = things[carrier]
            path.append(container.name)
            carrier = container.holder
        mass = properties(thing.id).get("mass_g")
        if type(mass) is int:
            mass *= thing.quantity
            confirmed_mass += mass
            mass_label = f"{mass} г"
        else:
            unknown += 1
            mass_label = "Неизвестна"
        rows.append(
            (
                thing.name,
                str(thing.quantity),
                " / ".join(reversed(path)) or "На персонаже",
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
