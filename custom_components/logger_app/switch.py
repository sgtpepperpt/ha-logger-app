"""Switches: one per activity switched on — on = it runs (start · stop)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import LoggerConfigEntry, LoggerCoordinator, activity
from .entity import LoggerEntity
from .habits import ACTIVITY_KEY, activity_icon, activity_ids, async_follow

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LoggerConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_follow(
        hass,
        entry,
        SWITCH_DOMAIN,
        async_add_entities,
        lambda key: LoggerActivitySwitch(coordinator, int(key)),
        ACTIVITY_KEY,
        activity_ids,
    )


class LoggerActivitySwitch(LoggerEntity, SwitchEntity):
    def __init__(self, coordinator: LoggerCoordinator, activity_id: int) -> None:
        super().__init__(coordinator, f"{ACTIVITY_KEY}{activity_id}")
        self.activity_id = activity_id
        self._attr_extra_state_attributes = {"id": activity_id}
        self._show()

    def _show(self) -> None:
        if (a := activity(self.coordinator.data, self.activity_id)) is None:
            return
        name = a.get("name")
        self._attr_name = (
            name if isinstance(name, str) and name else str(self.activity_id)
        )
        self._attr_icon = activity_icon(a.get("icon"))
        self._attr_is_on = a.get("running") is True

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

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_session(self.activity_id, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_session(self.activity_id, False)
