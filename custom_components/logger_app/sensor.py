"""Sensors."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    DOMAIN as SENSOR_DOMAIN,
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import UnitOfBloodGlucoseConcentration, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.typing import StateType

from .const import DOMAIN, HIDE_MIN
from .coordinator import (
    LoggerConfigEntry,
    LoggerCoordinator,
    LoggerData,
    activity,
    count,
    dig,
    flag,
    glucose_age,
    habit,
    instant,
    number,
    routine,
)
from .entity import LoggerEntity
from .habits import (
    ACTIVITY_KEY,
    KEY as HABIT_KEY,
    activity_icon,
    activity_ids,
    async_follow,
    icon,
)

PARALLEL_UPDATES = 0

KCAL = "kcal"


@dataclass(frozen=True, kw_only=True)
class LoggerSensorDescription(SensorEntityDescription):
    value_fn: Callable[[LoggerData], StateType | datetime]
    attrs_fn: Callable[[LoggerData], dict[str, Any]] | None = None


def _food(key: str) -> LoggerSensorDescription:
    return LoggerSensorDescription(
        key=f"{key}_kcal",
        translation_key=f"{key}_kcal",
        native_unit_of_measurement=KCAL,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda d: number(dig(d.status, "food", key)),
    )


def _left_kcal(status: Any) -> int | float | None:
    """Left today as Logger shows it: goal + bank - eaten - planned, signed; the
    exercise bonus beside it. An older Logger without `left_bank`: `left`."""
    food = dig(status, "food")
    if isinstance(food, dict) and "left_bank" in food:
        return number(food["left_bank"])
    return number(dig(food, "left"))


def _left_attrs(data: LoggerData) -> dict[str, Any]:
    return {
        "bonus_left": number(dig(data.status, "food", "bonus_left")),
        "with_bonus": number(dig(data.status, "food", "left")),
    }


type Row = dict[str, Any]


def _keys(*keys: str) -> Callable[[Row], Row]:
    return lambda row: {k: row.get(k) for k in keys}


def _slot_row(row: Row) -> Row:
    return {
        "name": row.get("name"),
        "words": row.get("words"),
        "due": dig(row, "due", "from"),
        "period": row.get("period"),
    }


def _rows(
    rows: Any, pick: Callable[[Row], Row], keep: Callable[[Row], bool] = lambda _: True
) -> dict[str, Any]:
    if not isinstance(rows, list):
        return {}
    return {"rows": [pick(r) for r in rows if isinstance(r, dict) and keep(r)]}


def _slots(half: str, which: str) -> LoggerSensorDescription:
    return LoggerSensorDescription(
        key=f"{half}_{which}",
        translation_key=f"{half}_{which}",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: count(dig(d.status, half, which)),
        attrs_fn=lambda d: _rows(dig(d.status, half, which), _slot_row),
    )


def _task_rows(data: LoggerData, kind: str, overdue: bool) -> dict[str, Any]:
    return _rows(
        dig(data.status, "tasks", "rows"),
        _keys("summary", "due", "words", "list"),
        lambda r: r.get("kind") == kind and bool(r.get("overdue")) is overdue,
    )


def _tasks(
    key: str, path: tuple[str, ...], kind: str, overdue: bool
) -> LoggerSensorDescription:
    return LoggerSensorDescription(
        key=key,
        translation_key=key,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: number(dig(d.status, "tasks", *path)),
        attrs_fn=lambda d: _task_rows(d, kind, overdue),
    )


def _glucose(data: LoggerData) -> StateType:
    age = glucose_age(data)
    if age is None or age > HIDE_MIN:
        return None
    return number(dig(data.status, "glucose", "mgdl"))


def _glucose_attrs(data: LoggerData) -> dict[str, Any]:
    glucose = dig(data.status, "glucose")
    if not isinstance(glucose, dict):
        return {}
    return {
        "direction": glucose.get("direction"),
        "at": glucose.get("at"),
        "source": glucose.get("source"),
        "low": glucose.get("low"),
        "high": glucose.get("high"),
        "minutes_ago": glucose_age(data),
    }


def _cgm_attrs(data: LoggerData) -> dict[str, Any]:
    cgm = dig(data.status, "glucose", "sensor")
    if not isinstance(cgm, dict):
        return {}
    keys = ("of", "started", "ends", "serial", "via", "expired", "words")
    return {k: cgm.get(k) for k in keys}


def _next_attrs(data: LoggerData) -> dict[str, Any]:
    nxt = dig(data.status, "medication", "next")
    if not isinstance(nxt, dict):
        return {}
    return {"name": nxt.get("name"), "words": nxt.get("words")}


def _refill_attrs(data: LoggerData) -> dict[str, Any]:
    return _rows(
        dig(data.status, "refill", "soon"),
        _keys("name", "days_left", "refill_by", "approx"),
    )


def _steps_attrs(data: LoggerData) -> dict[str, Any]:
    steps = dig(data.status, "steps")
    if not isinstance(steps, dict):
        return {}
    return {"day": steps.get("day"), "as_of": steps.get("as_of")}


def _routine_words(data: LoggerData) -> str | None:
    words = dig(routine(data), "words")
    return words if isinstance(words, str) else None


def _routine_attrs(data: LoggerData) -> dict[str, Any]:
    if (r := routine(data)) is None:
        return {}
    nxt = r.get("next") if isinstance(r.get("next"), dict) else {}
    return {
        "id": r.get("id"),
        "name": r.get("name"),
        "done": number(r.get("n")),
        "of": number(r.get("of")),
        "skipped": number(r.get("skipped")),
        "next": nxt.get("name"),
        "next_kind": nxt.get("kind"),
        "running": flag(r.get("running")),
        "done_at": r.get("done_at"),
    }


def _cooking(data: LoggerData) -> str | None:
    cook = data.status.get("cook")
    if not isinstance(cook, dict):
        return None
    stage = cook.get("stage")
    if stage == "weigh":
        return "Weigh"
    if stage == "finish":
        return "Finish"
    n, of = number(cook.get("n")), number(cook.get("of"))
    return f"Step {n} of {of}" if n is not None and of else None


def _cooking_attrs(data: LoggerData) -> dict[str, Any]:
    cook = data.status.get("cook")
    if not isinstance(cook, dict):
        return {}
    return {
        "name": cook.get("name"),
        "step": cook.get("text"),
        "n": number(cook.get("n")),
        "of": number(cook.get("of")),
        "stage": cook.get("stage"),
        "timer": dig(cook, "timer", "name"),
        "timer_ends": dig(cook, "timer", "ends"),
    }


def _bring_today(data: LoggerData) -> int | None:
    """Things to bring today: the way's count the day you go (or packing for it, no day said); 0 on
    another day; none = no way to go."""
    bring = data.status.get("bring")
    if not isinstance(bring, dict):
        return None
    days = number(bring.get("in_days"))
    return number(bring.get("n")) if days is None or days <= 0 else 0


def _bring_attrs(data: LoggerData) -> dict[str, Any]:
    bring = data.status.get("bring")
    if not isinstance(bring, dict):
        return {}
    return {
        "to": dig(bring, "to", "name"),
        "in_days": number(bring.get("in_days")),
        "rows": [r.get("name") for r in bring.get("rows") or [] if isinstance(r, dict)],
    }


SENSORS: tuple[LoggerSensorDescription, ...] = (
    replace(
        _food("left"), value_fn=lambda d: _left_kcal(d.status), attrs_fn=_left_attrs
    ),
    _food("free"),
    _food("eaten"),
    _food("planned"),
    _food("goal"),
    _food("budget"),
    _food("banked"),
    LoggerSensorDescription(
        key="glucose",
        translation_key="glucose",
        device_class=SensorDeviceClass.BLOOD_GLUCOSE_CONCENTRATION,
        native_unit_of_measurement=UnitOfBloodGlucoseConcentration.MILLIGRAMS_PER_DECILITER,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_glucose,
        attrs_fn=_glucose_attrs,
    ),
    _slots("medication", "overdue"),
    _slots("medication", "due"),
    _slots("care", "overdue"),
    _slots("care", "due"),
    LoggerSensorDescription(
        key="medication_next",
        translation_key="medication_next",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda d: instant(dig(d.status, "medication", "next", "due", "from")),
        attrs_fn=_next_attrs,
    ),
    LoggerSensorDescription(
        key="steps_today",
        translation_key="steps_today",
        native_unit_of_measurement="steps",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: number(dig(d.status, "steps", "today")),
        attrs_fn=_steps_attrs,
    ),
    _tasks("tasks_overdue", ("overdue",), "task", True),
    _tasks("tasks_today", ("today",), "task", False),
    _tasks("deliveries_overdue", ("deliveries", "overdue"), "delivery", True),
    _tasks("deliveries_today", ("deliveries", "today"), "delivery", False),
    LoggerSensorDescription(
        key="tasks_waiting",
        translation_key="tasks_waiting",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: number(dig(d.status, "tasks", "waiting")),
    ),
    LoggerSensorDescription(
        key="refill_soon",
        translation_key="refill_soon",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: number(dig(d.status, "refill", "n")),
        attrs_fn=_refill_attrs,
    ),
    LoggerSensorDescription(
        key="sensor_day",
        translation_key="sensor_day",
        value_fn=lambda d: number(dig(d.status, "glucose", "sensor", "day")),
        attrs_fn=_cgm_attrs,
    ),
    LoggerSensorDescription(
        key="sensor_ends",
        translation_key="sensor_ends",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda d: instant(dig(d.status, "glucose", "sensor", "ends")),
    ),
    LoggerSensorDescription(
        key="routine",
        translation_key="routine",
        value_fn=_routine_words,
        attrs_fn=_routine_attrs,
    ),
    LoggerSensorDescription(
        key="cooking",
        translation_key="cooking",
        value_fn=_cooking,
        attrs_fn=_cooking_attrs,
    ),
    LoggerSensorDescription(
        key="bring_today",
        translation_key="bring_today",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_bring_today,
        attrs_fn=_bring_attrs,
    ),
)

PROBLEMS = LoggerSensorDescription(
    key="problems",
    translation_key="problems",
    state_class=SensorStateClass.MEASUREMENT,
    value_fn=lambda d: count(d.alerts),
    attrs_fn=lambda d: {
        "texts": [a.get("text") for a in d.alerts or [] if a.get("text")]
    },
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LoggerConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    descriptions = list(SENSORS)
    if coordinator.alerts_on:
        descriptions.append(PROBLEMS)
    else:
        registry = er.async_get(hass)
        unique_id = f"{coordinator.about.instance_id}_{PROBLEMS.key}"
        if entity_id := registry.async_get_entity_id(SENSOR_DOMAIN, DOMAIN, unique_id):
            registry.async_remove(entity_id)
    async_add_entities(LoggerSensor(coordinator, d) for d in descriptions)
    async_add_entities([LoggerLastPressSensor(coordinator)])
    async_follow(
        hass,
        entry,
        SENSOR_DOMAIN,
        async_add_entities,
        lambda habit_id: LoggerHabitSensor(coordinator, habit_id),
    )
    async_follow(
        hass,
        entry,
        SENSOR_DOMAIN,
        async_add_entities,
        lambda key: LoggerActivitySensor(coordinator, int(key)),
        ACTIVITY_KEY,
        activity_ids,
    )


class LoggerSensor(LoggerEntity, SensorEntity):
    entity_description: LoggerSensorDescription
    _unrecorded_attributes = frozenset({"minutes_ago"})

    def __init__(
        self, coordinator: LoggerCoordinator, description: LoggerSensorDescription
    ) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> StateType | datetime:
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.entity_description.attrs_fn is None:
            return None
        return self.entity_description.attrs_fn(self.coordinator.data)


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) else None


PRESS_ATTRS = ("ok", "refused", "kind", "name", "at")


class LoggerLastPressSensor(LoggerEntity, SensorEntity, RestoreEntity):
    """What the last button press or rule trigger answered, and how it went."""

    _attr_translation_key = "last_press"

    def __init__(self, coordinator: LoggerCoordinator) -> None:
        super().__init__(coordinator, "last_press")
        self._press: dict[str, Any] | None = None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if (
            last := await self.async_get_last_state()
        ) is not None and last.state not in (
            "unknown",
            "unavailable",
        ):
            self._press = {
                "words": last.state,
                **{k: last.attributes.get(k) for k in PRESS_ATTRS},
            }
        self.async_on_remove(self.coordinator.async_add_press_listener(self._pressed))

    @callback
    def _pressed(self) -> None:
        self._press = self.coordinator.last_press
        self.async_write_ha_state()

    @property
    def available(self) -> bool:
        return True

    @property
    def native_value(self) -> str | None:
        return self._press["words"] if self._press else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if not self._press:
            return None
        return {k: self._press.get(k) for k in PRESS_ATTRS}


class LoggerHabitSensor(LoggerEntity, SensorEntity):
    _attr_state_class = SensorStateClass.MEASUREMENT
    _unrecorded_attributes = frozenset({"since_last"})

    def __init__(self, coordinator: LoggerCoordinator, habit_id: str) -> None:
        super().__init__(coordinator, f"{HABIT_KEY}{habit_id}")
        self.habit_id = habit_id
        self._show()

    def _show(self) -> None:
        if (h := habit(self.coordinator.data, self.habit_id)) is None:
            return
        self._attr_name = _text(h.get("name")) or self.habit_id
        self._attr_icon = icon(h.get("icon"))
        self._attr_native_unit_of_measurement = _text(h.get("unit")) or None
        self._attr_native_value = number(h.get("amount"))
        self._attr_extra_state_attributes = {
            "id": self.habit_id,
            "taps": number(h.get("n")),
            "goal": number(h.get("goal")),
            "limit": number(h.get("limit")),
            "over": flag(h.get("over")),
            "words": _text(h.get("words")),
            "last_at": _text(h.get("last_at")),
            "since_last": _text(h.get("ago")),
        }

    @property
    def available(self) -> bool:
        return (
            super().available
            and habit(self.coordinator.data, self.habit_id) is not None
        )

    @callback
    def _handle_coordinator_update(self) -> None:
        self._show()
        super()._handle_coordinator_update()


class LoggerActivitySensor(LoggerEntity, SensorEntity):
    """An activity switched on: today's minutes (none yet = unknown), the week, what runs."""

    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _unrecorded_attributes = frozenset({"clock"})

    def __init__(self, coordinator: LoggerCoordinator, activity_id: int) -> None:
        super().__init__(coordinator, f"{ACTIVITY_KEY}{activity_id}")
        self.activity_id = activity_id
        self._show()

    def _show(self) -> None:
        if (a := activity(self.coordinator.data, self.activity_id)) is None:
            return
        running = dig(self.coordinator.data.status, "sessions", "running")
        mine = isinstance(running, dict) and running.get("activity") == self.activity_id
        self._attr_name = _text(a.get("name")) or str(self.activity_id)
        self._attr_icon = activity_icon(a.get("icon"))
        self._attr_native_value = number(a.get("today"))
        self._attr_extra_state_attributes = {
            "id": self.activity_id,
            "week": number(a.get("week")),
            "words": _text(a.get("words")),
            "goal_min": number(a.get("goal_min")),
            "running": flag(a.get("running")),
            "started_at": _text(running.get("start")) if mine else None,
            "clock": _text(running.get("clock")) if mine else None,
        }

    @property
    def available(self) -> bool:
        return (
            super().available
            and activity(self.coordinator.data, self.activity_id) is not None
        )

    @callback
    def _handle_coordinator_update(self) -> None:
        self._show()
        super()._handle_coordinator_update()
