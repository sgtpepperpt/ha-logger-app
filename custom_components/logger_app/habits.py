"""Habits: one sensor and one button per habit switched on; activities: one sensor and one switch each."""

from __future__ import annotations

from collections.abc import Callable

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import LoggerConfigEntry, LoggerData, activities, habits

KEY = "habit_"
ACTIVITY_KEY = "activity_"

ICONS = {
    "glass-water": "mdi:cup-water",
    "coffee": "mdi:coffee",
    "cigarette": "mdi:smoking",
    "cup-soda": "mdi:cup",
    "beer": "mdi:glass-mug-variant",
    "wine": "mdi:glass-wine",
    "martini": "mdi:glass-cocktail",
    "milk": "mdi:bottle-soda-classic-outline",
    "leaf": "mdi:leaf",
    "wind": "mdi:weather-windy",
    "flame": "mdi:fire",
    "zap": "mdi:flash",
    "droplet": "mdi:water",
    "cookie": "mdi:cookie",
    "candy": "mdi:candy",
    "cake-slice": "mdi:cake-variant",
    "ice-cream-cone": "mdi:ice-cream",
    "popcorn": "mdi:popcorn",
    "apple": "mdi:food-apple",
    "citrus": "mdi:fruit-citrus",
    "smartphone": "mdi:cellphone",
    "tv": "mdi:television",
    "gamepad-2": "mdi:gamepad-variant",
    "book-open": "mdi:book-open-variant",
    "footprints": "mdi:shoe-print",
    "dumbbell": "mdi:dumbbell",
    "bed": "mdi:bed",
    "moon": "mdi:weather-night",
    "smile": "mdi:emoticon-happy-outline",
    "heart": "mdi:heart",
    "repeat": "mdi:repeat",
}
DEFAULT_ICON = "mdi:counter"
ACTIVITY_ICONS = {
    "pencil": "mdi:pencil",
    "brush": "mdi:brush",
    "palette": "mdi:palette",
    "pen-tool": "mdi:fountain-pen-tip",
    "camera": "mdi:camera",
    "guitar": "mdi:guitar-acoustic",
    "piano": "mdi:piano",
    "music": "mdi:music",
    "mic": "mdi:microphone",
    "book-open": "mdi:book-open-variant",
    "graduation-cap": "mdi:school",
    "languages": "mdi:translate",
    "brain": "mdi:brain",
    "laptop": "mdi:laptop",
    "code": "mdi:code-tags",
    "hammer": "mdi:hammer",
    "scissors": "mdi:content-cut",
    "chef-hat": "mdi:chef-hat",
    "sprout": "mdi:sprout",
    "flower-2": "mdi:flower",
    "puzzle": "mdi:puzzle",
    "gamepad-2": "mdi:gamepad-variant",
    "bike": "mdi:bike",
    "footprints": "mdi:shoe-print",
    "dumbbell": "mdi:dumbbell",
    "list-checks": "mdi:format-list-checks",
}
ACTIVITY_ICON = "mdi:timer-outline"


def icon(name: object) -> str:
    return ICONS.get(name, DEFAULT_ICON) if isinstance(name, str) else DEFAULT_ICON


def activity_icon(name: object) -> str:
    return (
        ACTIVITY_ICONS.get(name, ACTIVITY_ICON)
        if isinstance(name, str)
        else ACTIVITY_ICON
    )


def _habit_ids(data: LoggerData) -> list[str] | None:
    listed = habits(data)
    return None if listed is None else [h["id"] for h in listed]


def activity_ids(data: LoggerData) -> list[str] | None:
    listed = activities(data)
    return None if listed is None else [str(a["id"]) for a in listed]


@callback
def async_follow(
    hass: HomeAssistant,
    entry: LoggerConfigEntry,
    domain: str,
    async_add_entities: AddConfigEntryEntitiesCallback,
    make: Callable[[str], Entity],
    key: str = KEY,
    ids_of: Callable[[LoggerData], list[str] | None] = _habit_ids,
) -> None:
    """Add an entity per habit (or activity) listed, remove those no longer listed; no list = keep all."""
    coordinator = entry.runtime_data
    registry = er.async_get(hass)
    prefix = f"{coordinator.about.instance_id}_{key}"
    known: set[str] = set()

    @callback
    def sync() -> None:
        ids = ids_of(coordinator.data)
        if ids is None:
            return
        if new := [i for i in dict.fromkeys(ids) if i not in known]:
            known.update(new)
            async_add_entities(make(i) for i in new)
        for reg in er.async_entries_for_config_entry(registry, entry.entry_id):
            if (
                reg.domain == domain
                and reg.unique_id.startswith(prefix)
                and reg.unique_id.removeprefix(prefix) not in ids
            ):
                registry.async_remove(reg.entity_id)
        known.intersection_update(ids)

    sync()
    entry.async_on_unload(coordinator.async_add_listener(sync))
