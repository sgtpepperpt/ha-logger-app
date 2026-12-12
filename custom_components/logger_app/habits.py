"""Habits: one sensor and one button per habit switched on."""

from __future__ import annotations

from collections.abc import Callable

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import LoggerConfigEntry, habits

KEY = "habit_"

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


def icon(name: object) -> str:
    return ICONS.get(name, DEFAULT_ICON) if isinstance(name, str) else DEFAULT_ICON


@callback
def async_follow(
    hass: HomeAssistant,
    entry: LoggerConfigEntry,
    domain: str,
    async_add_entities: AddConfigEntryEntitiesCallback,
    make: Callable[[str], Entity],
) -> None:
    """Add an entity per habit listed, remove those no longer listed; no list = keep all."""
    coordinator = entry.runtime_data
    registry = er.async_get(hass)
    prefix = f"{coordinator.about.instance_id}_{KEY}"
    known: set[str] = set()

    @callback
    def sync() -> None:
        listed = habits(coordinator.data)
        if listed is None:
            return
        ids = [h["id"] for h in listed]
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
