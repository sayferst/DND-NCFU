"""Route topology through the regular campaign, save and SQLite entry points."""

import pytest
from test_adventure import hero, world_value

from rpg_vkr.domain.adventure import build_world
from rpg_vkr.domain.interactions import Place, Step, WorldPlan
from rpg_vkr.domain.spatial import Position, RouteSplit
from rpg_vkr.storage.campaigns import CampaignRepository
from rpg_vkr.storage.slots import SaveSlots
from rpg_vkr.ui.inventory_readout import readout


def seeded():
    session = hero()
    value = world_value()
    value["routes"] = [
        {"id": "river_road", "origin": "pier", "destination": "path", "distance_m": 24000}
    ]
    session.start_world(build_world(value, session, "test-model", spatial=True))
    return session


def move(session, place):
    return session.submit_interaction("иду по дороге", WorldPlan((Step("move", place),)))


def test_split_preserves_old_route_travel_and_save(tmp_path):
    session = seeded()
    move(session, "path")
    move(session, "pier")
    waypoint = Place("temple", "Храм", "pier", "gate")
    split = RouteSplit("river_road", waypoint.id, 9000, "pier_temple", "temple_path")
    session.submit_interaction(
        "иду к храму", WorldPlan((Step("move", waypoint.id),), (waypoint,), split)
    )
    move(session, "path")
    assert "pier" not in session.interaction_state().neighbors()
    graph = session.interaction_state().spatial
    assert {p.id: p.distance_m for p in graph.active} == {"pier_temple": 9000, "temple_path": 15000}
    repo = CampaignRepository(tmp_path / "campaigns.sqlite3")
    repo.sync(session)
    repo.sync(session)
    identity = repo.identity(session)
    data = repo.geography(identity)
    assert [m["route"] for m in data["travel"]] == [
        "river_road",
        "river_road",
        "pier_temple",
        "temple_path",
    ]
    assert data["visited"] == ["path", "pier", "temple"]
    slots = SaveSlots(tmp_path / "saves")
    slots.save(1, session)
    assert slots.load(1).to_dict() == repo.load(identity).to_dict() == session.to_dict()


def test_bad_split_is_atomic_and_outgoing_direction_is_honored():
    session = seeded()
    before = session.to_dict()
    with pytest.raises(ValueError, match="внутри"):
        session.submit_interaction(
            "иду к храму",
            WorldPlan(
                (Step("move", "temple"),),
                (Place("temple", "Храм", "pier", "gate"),),
                RouteSplit("river_road", "temple", 25000, "pier_temple", "temple_path"),
            ),
        )
    assert session.to_dict() == before
    value = world_value()
    value["routes"] = [
        {"id": "one_way", "origin": "pier", "destination": "path", "bidirectional": False}
    ]
    session = hero()
    session.start_world(build_world(value, session, "test-model", spatial=True))
    move(session, "path")
    with pytest.raises(ValueError, match="связный путь"):
        move(session, "pier")


def test_relative_coordinates_validate_routes_and_persist_with_moves(tmp_path):
    session = hero()
    value = world_value()
    value["routes"] = [
        {"id": "river_road", "origin": "pier", "destination": "path", "distance_m": 24000}
    ]
    value["positions"] = [
        dict(place="path", frame="pier", x_m=20000, y_m=0, z_m=0, tolerance_m=500)
    ]
    session.start_world(build_world(value, session, "test-model", spatial=True))
    before = session.to_dict()
    temple = Place("temple", "Храм", "pier", "gate")
    split = RouteSplit("river_road", "temple", 9000, "pier_temple", "temple_path")
    steps = (Step("move", "temple"),)
    impossible = Position("temple", "pier", 13000, 0, 0)
    with pytest.raises(ValueError, match="короче прямого расстояния"):
        session.submit_interaction("иду к храму", WorldPlan(steps, (temple,), split, (impossible,)))
    assert session.to_dict() == before
    estimated = Position("temple", "pier", 9100, 0, 0, 200, (10, 4, 3))
    plan = WorldPlan(steps, (temple,), split, (estimated,))
    assert WorldPlan.from_dict(plan.to_dict()) == plan
    session.submit_interaction("иду к храму", plan)
    repository = CampaignRepository(tmp_path / "campaigns.sqlite3")
    repository.sync(session)
    campaign = repository.identity(session)
    coordinates = repository.geography(campaign)["positions"]
    assert coordinates[1]["tolerance_m"] == 200
    assert coordinates[1]["size_m"] == [10, 4, 3]
    assert repository.load(campaign).to_dict() == session.to_dict()


def test_coordinate_frame_cycle_is_rejected():
    value = world_value()
    value["positions"] = [
        dict(place="path", frame="pier", x_m=300, y_m=0, z_m=0),
        dict(place="pier", frame="path", x_m=-300, y_m=0, z_m=0),
    ]
    with pytest.raises(ValueError, match="Цикл между системами координат"):
        build_world(value, hero(), "test-model", spatial=True)


def test_parallel_routes_require_a_choice_and_record_its_id(tmp_path):
    session = hero()
    value = world_value()
    value["routes"] = [
        dict(id="bridge", origin="pier", destination="path", name="Каменный мост"),
        dict(id="ford", origin="pier", destination="path", name="Брод", bidirectional=False),
    ]
    session.start_world(build_world(value, session, "test-model", spatial=True))
    before = session.to_dict()
    with pytest.raises(ValueError, match="Каменный мост, Брод"):
        move(session, "path")
    assert session.to_dict() == before
    plan = WorldPlan((Step("move", "path", route_id="ford"),))
    assert WorldPlan.from_dict(plan.to_dict()) == plan
    session.submit_interaction("иду через брод", plan)
    move(session, "pier")
    repository = CampaignRepository(tmp_path / "campaigns.sqlite3")
    repository.sync(session)
    campaign = repository.identity(session)
    assert [event["route"] for event in repository.geography(campaign)["travel"]] == [
        "ford",
        "bridge",
    ]
    assert repository.load(campaign).to_dict() == session.to_dict()


def test_confirmed_survey_disallows_retroactive_place(tmp_path):
    session = seeded()
    move(session, "path")
    session.submit_interaction("обследую местность", WorldPlan((Step("survey", "path"),)))
    before = session.to_dict()
    with pytest.raises(ValueError, match="заднего числа"):
        session.submit_interaction(
            "иду в храм",
            WorldPlan((Step("move", "temple"),), (Place("temple", "Храм", "path", "gate"),)),
        )
    assert session.to_dict() == before
    slots = SaveSlots(tmp_path / "saves")
    slots.save(1, session)
    assert slots.load(1).interaction_state().spatial.surveys[0].place == "path"


def test_inventory_readout_uses_confirmed_mass_and_does_not_change_state():
    session = seeded()
    before = session.to_dict()
    rows, summary = readout(session)
    assert ("Верёвка", "2", "На персонаже", "600 г") in rows
    assert all(row[1] != "3" or row[0] != "Бинт" for row in rows)
    assert "Подтверждённая масса" in summary
    assert session.to_dict() == before


def test_known_roads_and_intermediate_locations_survive_three_hundred_turns(tmp_path):
    session = hero()
    value = world_value()
    names = {
        "region": "Регион",
        "forest": "Лес",
        "river": "Река",
        "meadow": "Поляна",
        "steppe": "Степь",
        "town": "Город",
    }
    value.update(
        start="forest",
        places=[
            {"id": key, "name": label, "parent": "" if key == "region" else "region"}
            for key, label in names.items()
        ],
        definitions=[],
        entities=[],
        routes=[
            {
                "id": f"link_{index}",
                "origin": origin,
                "destination": destination,
                "distance_m": distance,
            }
            for index, (origin, destination, distance) in enumerate(
                (
                    ("forest", "river", 1500),
                    ("forest", "meadow", 2000),
                    ("meadow", "steppe", 11000),
                    ("steppe", "town", 24000),
                )
            )
        ],
    )
    session.start_world(build_world(value, session, "test-model", spatial=True))
    for target in ("river", "forest", "meadow", "steppe", "town"):
        move(session, target)
    for _ in range(300):
        session.submit_interaction("осматриваю место", WorldPlan((Step("look", ""),)))
    repo = CampaignRepository(tmp_path / "campaigns.sqlite3")
    repo.sync(session)
    identity = repo.identity(session)
    graph = repo.geography(identity)
    assert len(graph["travel"]) == 5
    assert len(graph["routes"]) == 4
    assert set(graph["visited"]) == {"forest", "river", "meadow", "steppe", "town"}
    restored = repo.load(identity)
    for target in ("steppe", "meadow", "forest", "river"):
        move(restored, target)
    assert restored.interactive_world.current == "river"
    assert restored.interactive_world.spatial.routes == session.interactive_world.spatial.routes
