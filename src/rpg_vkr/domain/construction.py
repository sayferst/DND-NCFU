"""Scheduled building projects with paid materials and a fixed in-world duration."""

import hashlib

from rpg_vkr.domain.interactions import Place

BLUEPRINTS = {
    "way_shrine": {
        "name": "Придорожное святилище",
        "minutes": 360,
        "materials": {"mat_1_0": 3, "mat_3_0": 2},
        "description": "Под скатной деревянной крышей стоят каменная чаша и скамья.",
    }
}


def occupied_ids(scene):
    return {
        *(p.id for p in scene.places),
        *(t.id for t in scene.things),
        *(a.id for a in scene.actor_refs),
    }


def schedule(engine, blueprint):
    if engine.state.get("catalog_revision") != 3 or engine.scene.spatial is None:
        raise ValueError("Строительство доступно в пространственном мире третьей редакции.")
    if not isinstance(blueprint, str) or blueprint not in BLUEPRINTS:
        raise ValueError("Неизвестный проект строительства.")
    spec = BLUEPRINTS[blueprint]
    site = engine.scene.current
    digest = hashlib.sha256(f"{site}/{blueprint}".encode()).hexdigest()[:20]
    id = "built_" + digest
    projects = engine.state["living_world"].setdefault("construction", {})
    if id in projects:
        raise ValueError("Этот проект на территории уже начат или завершён.")
    if len(projects) >= 20:
        raise ValueError("Достигнут предел проектов строительства кампании.")
    materials = engine.require_materials(spec["materials"])
    for item, quantity in materials:
        engine.consume_item(item, quantity)
    started = engine.state["minute"]
    projects[id] = {
        "blueprint": blueprint,
        "parent": site,
        "builder": "hero",
        "started": started,
        "finish": started + spec["minutes"],
        "status": "building",
    }
    engine.events.append(
        {"kind": "construction_started", "place": site, "building": id, "minute": started}
    )
    engine.action_minutes = 15
    engine.text.append(
        f"Заложено строение «{spec['name']}». Материалы вложены. "
        f"Срок работ · {spec['minutes']} игровых минут."
    )


def complete_due(engine, minute):
    projects = engine.state["living_world"].get("construction", {})
    for id, project in sorted(projects.items(), key=lambda item: (item[1]["finish"], item[0])):
        if project["status"] != "building" or project["finish"] > minute:
            continue
        spec = BLUEPRINTS[project["blueprint"]]
        parent = engine.scene.place(project["parent"])
        occupied = occupied_ids(engine.scene)
        suffix, building_id = 0, id
        while building_id in occupied:
            suffix += 1
            building_id = f"{id}_{suffix}"
        building = Place(building_id, spec["name"], parent.id, parent.anchor, spec["description"])
        engine.scene = engine.scene.with_discovered_places((building,), constructed=True)
        project.update(status="completed", building=building_id)
        engine.events.append(
            {
                "kind": "construction_completed",
                "place": parent.id,
                "project": id,
                "building": building_id,
                "minute": project["finish"],
            }
        )
        if parent.id == engine.scene.current:
            engine.text.append(f"Строение «{spec['name']}» готово.")
