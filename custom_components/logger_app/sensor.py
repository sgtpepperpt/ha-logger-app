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
from homeassistant.const import UnitOfBloodGlucoseConcentration
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType

from .const import DOMAIN, HIDE_MIN
from .coordinator import (
    LoggerConfigEntry,
    LoggerCoordinator,
    LoggerData,
    count,
    dig,
    flag,
    glucose_age,
    habit,
    instant,
    number,
)
from .entity import LoggerEntity
from .habits import KEY as HABIT_KEY, async_follow, icon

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


SENSORS: tuple[LoggerSensorDescription, ...] = (
    replace(
        _food("left"), value_fn=lambda d: _left_kcal(d.status), attrs_fn=_left_attrs
    ),
    _food("free"),
    _food("eaten"),
    _food("planned"),
    _food("goal"),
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
    async_follow(
        hass,
        entry,
        SENSOR_DOMAIN,
        async_add_entities,
        lambda habit_id: LoggerHabitSensor(coordinator, habit_id),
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
