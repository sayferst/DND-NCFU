"""Resolve covert actions against registered targets and routes."""

from dataclasses import replace

from rpg_vkr.domain.interactions import Step, WorldPlan, apply_plan, identifier


def perform(engine, command, args):
    if engine.state.get("catalog_revision") != 3:
        raise ValueError("Эта попытка требует актуальных правил кампании.")
    if command == "grab":
        grab(engine, args)
        return
    if engine.state["battle"]:
        raise ValueError("Для этой попытки нужно выйти из открытой схватки.")
    target = args.get("target") or args.get("destination")
    identifier(target)

    if command == "unlock":
        entity = engine.actors.get(target)
        thing = engine.things.get(target)
        if not entity or not thing or not thing.container or not engine.scene.here(thing):
            raise ValueError("Нужен доступный в этой сцене контейнер с замком.")
        if engine.scene.root_holder(thing) not in {"hero", engine.scene.current}:
            raise ValueError("К замку нельзя подобраться отсюда.")
        from rpg_vkr.domain.catalog import (
            item_properties,
            require_container_access,
            storage_expired,
        )

        properties = item_properties(engine.catalog, engine.scene, {})
        holder = engine.things.get(thing.holder)
        while holder is not None:
            require_container_access(holder, properties, engine.turn)
            holder = engine.things.get(holder.holder)
        traits = properties(target)
        if storage_expired(traits, engine.turn) or (
            traits.get("magic_storage", {}).get("access") == "owner" and thing.owner != "hero"
        ):
            raise ValueError("Обычным замком здесь пользоваться нельзя.")
        if not traits.get("locked"):
            raise ValueError("Этот контейнер не заперт.")
        succeeded = engine.check("locks", 15)
        if succeeded:
            engine.actors[target] = replace(
                entity, state=(entity.state or {}) | {"locked": False, "open": True}
            )
            for item in engine.state["items"]:
                if item.get("source") == target:
                    item["open"] = True
            engine.text.append(f"Замок поддаётся. {thing.name} открыт.")
        else:
            engine.text.append("Замок не поддаётся. Контейнер остаётся заперт.")
    else:
        destination = target
        if command == "follow":
            _, definition = engine.actor(target)
            ref = engine.refs[target]
            destination = ref.journey.destination if ref.journey else ref.place
            if ref.journey and ref.place != engine.scene.current:
                raise ValueError("Герой не видел, откуда ушла цель.")
            if not ref.journey and not ref.present_at(engine.scene.current):
                raise ValueError("Отсюда цель не видна.")
        if destination != engine.scene.current and destination not in engine.neighbors():
            raise ValueError("Для попытки нужен известный соседний путь.")
        if command == "sneak" and destination == engine.scene.current:
            raise ValueError("Герой уже здесь. Выберите соседнее место.")
        succeeded = engine.check("stealth", 15)
        if not succeeded:
            engine.text.append("Скрытно продолжить не удаётся. Герой остаётся на месте.")
        elif command == "follow" and destination == engine.scene.current:
            engine.text.append(
                f"{definition.name} пока остаётся на месте и не замечает наблюдения."
            )
        else:
            engine.travel(destination, route_id=args.get("route_id", ""))
            engine.text.append(f"Герой незаметно добирается сюда: {engine.scene.place().name}.")
    engine.events.append({"kind": command, "target": target, "succeeded": succeeded})


def grab(engine, args):
    from rpg_vkr.domain.catalog import validate_plan_properties

    if not engine.state["battle"] or type(args.get("examine", False)) is not bool:
        raise ValueError("Эта попытка предназначена для боевого хода.")
    target = args["target"]
    take = Step("take", target)
    steps = (take, Step("look", target)) if args.get("examine") else (take,)
    plan = WorldPlan(steps)
    validate_plan_properties(engine.catalog, engine.scene, plan, turn_index=engine.turn)
    _, guarded, _, _ = apply_plan(engine.scene, plan, turn_index=engine.turn)
    succeeded = not guarded or engine.check("stealth", 15)
    after, _, _, messages = apply_plan(
        engine.scene, plan, turn_index=engine.turn, check_succeeded=succeeded
    )
    engine.scene = after
    engine.things = {thing.id: thing for thing in after.things}
    if succeeded and target in engine.actors:
        engine.actors[target] = replace(engine.actors[target], parent_id="hero")
    engine.text.extend(messages)
    engine.events.append(
        {"kind": "grab", "target": target, "succeeded": succeeded, "examine": len(steps) == 2}
    )
