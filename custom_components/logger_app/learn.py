"""Listen once for a button press the server asked for."""

from __future__ import annotations

from datetime import datetime
import logging
import re
from typing import Any

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import (
    CALLBACK_TYPE,
    Context,
    Event,
    EventStateChangedData,
    HassJob,
    HomeAssistant,
    callback,
)
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.event import async_call_later, async_track_state_change_event

from . import catalog, triggers
from .api import LoggerClient, LoggerError
from .const import DOMAIN, LEARN_MAX_S, LEARN_SETTLE
from .coordinator import LoggerConfigEntry

_LOGGER = logging.getLogger(__name__)

BUTTON_EVENTS = (
    "zha_event",
    "deconz_event",
    "hue_event",
    "zwave_js_value_notification",
    "shelly.click",
    "lutron_caseta_button_event",
    "homematic.keypress",
    "nanoleaf_event",
)
WHAT = ("command", "type", "click_type", "action", "gesture", "event", "value", "param")
WHICH = ("subtype", "button_number", "button", "channel", "property_key_name")
DATA_KEYS = 20
LEARN_ID = re.compile(r"^[0-9a-f-]{8,64}$")
DATA_KEY = re.compile(r"^[A-Za-z0-9_]{1,40}$")
# A press often fires more than one: the device trigger wins, then the event entity.
DEVICE, ENTITY, EVENT = 0, 1, 2


class Learner:
    def __init__(
        self, hass: HomeAssistant, entry: LoggerConfigEntry, client: LoggerClient
    ) -> None:
        self.hass = hass
        self.entry = entry
        self.client = client
        self.learn_id: str | None = None
        self.heard = 0
        self._session = 0
        self._removers: list[CALLBACK_TYPE] = []
        self._timers: list[CALLBACK_TYPE] = []
        self._hits: list[tuple[int, int, dict[str, Any]]] = []

    @callback
    def async_follow(self, learn: Any) -> None:
        """The server's `learn`: start it, keep it, or end the one it dropped."""
        learn_id = learn.get("id") if isinstance(learn, dict) else None
        seconds = learn.get("seconds") if isinstance(learn, dict) else None
        if not (
            isinstance(learn_id, str)
            and LEARN_ID.match(learn_id)
            and isinstance(seconds, int)
            and not isinstance(seconds, bool)
            and seconds > 0
        ):
            self._finish()
            return
        if learn_id == self.learn_id:
            return
        self._finish()
        self._start(learn_id, min(seconds, LEARN_MAX_S))

    @callback
    def async_stop(self) -> None:
        self._hits = []
        self._reset()

    @callback
    def _start(self, learn_id: str, seconds: int) -> None:
        self._session += 1
        self.learn_id = learn_id
        bus = self.hass.bus
        self._removers = [bus.async_listen(t, self._on_event) for t in BUTTON_EVENTS]
        if entity_ids := self.hass.states.async_entity_ids("event"):
            self._removers.append(
                async_track_state_change_event(self.hass, entity_ids, self._on_entity)
            )
        self._later(seconds, self._ended)
        self.entry.async_create_background_task(
            self.hass, self._async_attach(self._session), f"{DOMAIN} learn"
        )

    async def _async_attach(self, session: int) -> None:
        removers = await triggers.shielded(
            self.hass, self._async_device_triggers(), orphan=_remove_all
        )
        if session != self._session:
            _remove_all(removers)
        else:
            self._removers.extend(removers)

    async def _async_device_triggers(self) -> list[CALLBACK_TYPE]:
        removers: list[CALLBACK_TYPE] = []
        for row in await catalog.device_triggers(self.hass):
            heard = {"type": "device", **row}

            @callback
            def pressed(
                run_variables: dict[str, Any],
                context: Context | None = None,
                heard: dict[str, Any] = heard,
            ) -> None:
                self._hit(DEVICE, heard)

            try:
                removers.append(
                    await triggers.async_attach(
                        self.hass, {"name": "learn"}, row["trigger"], pressed
                    )
                )
            except triggers.TriggerRefused:
                continue
        return removers

    @callback
    def _on_event(self, event: Event) -> None:
        data = {
            key: value
            for key, value in event.data.items()
            if DATA_KEY.match(str(key)) and _scalar(value)
        }
        self._hit(
            EVENT,
            {
                "type": "event",
                "event_type": event.event_type,
                "event_data": dict(list(data.items())[:DATA_KEYS]) or None,
                "entity_id": None,
                "device": self._device(event.data.get("device_id")),
                "words": _event_words(event.data),
            },
        )

    @callback
    def _on_entity(self, event: Event[EventStateChangedData]) -> None:
        old, new = event.data["old_state"], event.data["new_state"]
        if (
            old is None
            or new is None
            or old.state == STATE_UNAVAILABLE
            or new.state in (STATE_UNAVAILABLE, STATE_UNKNOWN)
            or old.state == new.state
        ):
            return
        press = new.attributes.get("event_type")
        press = press if isinstance(press, str) and press else None
        self._hit(
            ENTITY,
            {
                "type": "event",
                "event_type": press,
                "event_data": None,
                "entity_id": new.entity_id,
                "device": new.name,
                "words": catalog.human(press) if press else None,
            },
        )

    def _device(self, device_id: Any) -> str | None:
        device = (
            dr.async_get(self.hass).async_get(device_id)
            if isinstance(device_id, str)
            else None
        )
        return (device.name_by_user or device.name) if device else None

    @callback
    def _hit(self, rank: int, heard: dict[str, Any]) -> None:
        if self.learn_id is None:
            return
        self._hits.append((rank, len(self._hits), heard))
        if len(self._hits) == 1:
            self._later(LEARN_SETTLE, self._ended)

    @callback
    def _ended(self, _now: datetime) -> None:
        self._finish()

    @callback
    def _finish(self) -> None:
        learn_id, hits = self.learn_id, self._hits
        self._hits = []
        self._reset()
        if learn_id is None or not hits:
            return
        _rank, _n, heard = min(hits, key=lambda hit: (hit[0], -hit[1]))
        self.entry.async_create_background_task(
            self.hass, self._async_send(learn_id, heard), f"{DOMAIN} learn heard"
        )

    async def _async_send(self, learn_id: str, heard: dict[str, Any]) -> None:
        try:
            await self.client.ha_learn_heard(learn_id, heard)
        except LoggerError as err:
            _LOGGER.debug("Logger didn't take the press: %s", err.words)
        else:
            self.heard += 1

    def _later(self, seconds: float, action: Any) -> None:
        self._timers.append(
            async_call_later(
                self.hass, seconds, HassJob(action, cancel_on_shutdown=True)
            )
        )

    @callback
    def _reset(self) -> None:
        self._session += 1
        self.learn_id = None
        _remove_all(self._removers)
        _remove_all(self._timers)
        self._removers, self._timers = [], []


def _remove_all(removers: list[CALLBACK_TYPE]) -> None:
    for remove in removers:
        remove()


def _scalar(value: Any) -> bool:
    if isinstance(value, str):
        return 0 < len(value) <= 200
    return isinstance(value, bool | int) or (
        isinstance(value, float) and value == value and abs(value) != float("inf")
    )


def _event_words(data: dict[str, Any]) -> str | None:
    what = next((data[k] for k in WHAT if _scalar(data.get(k))), None)
    which = next((k for k in WHICH if _scalar(data.get(k))), None)
    parts = []
    if which in ("button_number", "button"):
        parts.append(f"Button {data[which]}")
    elif which == "channel":
        parts.append(f"Channel {data[which]}")
    elif which:
        parts.append(catalog.human(str(data[which])))
    if what is not None:
        parts.append(catalog.human(str(what)))
    return " · ".join(parts) or None
