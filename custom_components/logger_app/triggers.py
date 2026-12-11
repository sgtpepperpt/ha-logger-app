"""Home Assistant triggers for server rules."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
import json
import logging
import re
from typing import Any

from homeassistant.const import CONF_ENTITY_ID, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import CALLBACK_TYPE, Context, HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.trigger import (
    async_initialize_triggers,
    async_validate_trigger_config,
)

from .const import DOMAIN, EVENT_FIRED

_LOGGER = logging.getLogger(__name__)

REFUSED = "Home Assistant refused the trigger: {}"
NOT_A_DEVICE = "Not a device trigger — Logger sends only device triggers for buttons"
NOT_AN_EVENT = "Not an event Home Assistant can listen for"
TEMPLATED = ("variables", "enabled")
EVENT_TYPE = re.compile(r"^[a-z0-9_]+(\.[a-z0-9_]+)*$")
EVENT_NEVER = ("state_changed", "call_service", EVENT_FIRED)


class TriggerRefused(Exception):
    def __init__(self, words: str) -> None:
        super().__init__(words)
        self.words = words


def trigger_config(when: Any) -> dict[str, Any]:
    kind = when.get("type") if isinstance(when, dict) else None
    if kind == "device":
        if not isinstance(trigger := when.get("trigger"), dict):
            raise TriggerRefused("Home Assistant no longer lists this device trigger")
        platform = [trigger[k] for k in ("trigger", "platform") if k in trigger]
        if platform != ["device"] or not all(
            isinstance(trigger.get(k), str) and trigger[k]
            for k in ("domain", "device_id")
        ):
            raise TriggerRefused(NOT_A_DEVICE)
        return {k: v for k, v in trigger.items() if k not in TEMPLATED}
    if kind == "zone":
        return {
            "trigger": "zone",
            CONF_ENTITY_ID: when.get("person"),
            "zone": when.get("zone"),
            "event": when.get("event"),
        }
    if kind == "state":
        config = {
            "trigger": "state",
            CONF_ENTITY_ID: when.get(CONF_ENTITY_ID),
            "to": when.get("to"),
        }
        if when.get("from") is not None:
            config["from"] = when["from"]
        if (seconds := when.get("for_s")) is not None:
            if not isinstance(seconds, int | float) or isinstance(seconds, bool):
                raise TriggerRefused(f"Not a number of seconds: {seconds!r}")
            config["for"] = {"seconds": seconds}
        return config
    if kind == "event":
        return _event_config(when)
    raise TriggerRefused(f"Unknown trigger type {kind!r}")


def _event_config(when: dict[str, Any]) -> dict[str, Any]:
    entity_id = when.get(CONF_ENTITY_ID)
    if entity_id is not None:
        if not isinstance(entity_id, str) or not entity_id.startswith("event."):
            raise TriggerRefused(NOT_AN_EVENT)
        return {
            "trigger": "state",
            CONF_ENTITY_ID: entity_id,
            "not_from": [STATE_UNAVAILABLE],
            "not_to": [STATE_UNAVAILABLE, STATE_UNKNOWN],
        }
    event_type = when.get("event_type")
    data = when.get("event_data")
    if (
        not isinstance(event_type, str)
        or not EVENT_TYPE.match(event_type)
        or event_type in EVENT_NEVER
        or (data is not None and not _plain(data))
    ):
        raise TriggerRefused(NOT_AN_EVENT)
    config: dict[str, Any] = {"trigger": "event", "event_type": event_type}
    if data:
        config["event_data"] = data
    return config


def _plain(data: Any) -> bool:
    """Scalars only, never a template: HA renders event_data strings as templates."""
    return isinstance(data, dict) and all(
        isinstance(key, str)
        and (
            isinstance(value, bool | int | float)
            or (
                isinstance(value, str)
                and not any(t in value for t in ("{{", "{%", "{#"))
            )
        )
        for key, value in data.items()
    )


def press_of(when: Any) -> str | None:
    """An event entity's press type a rule waits for (None = any press, or not one)."""
    if not isinstance(when, dict) or when.get("type") != "event":
        return None
    press = when.get("event_type")
    return press if when.get(CONF_ENTITY_ID) and isinstance(press, str) else None


def only_press(action: Callable[..., Any], press: str) -> Callable[..., Any]:
    @callback
    def pressed(run_variables: dict[str, Any], context: Context | None = None) -> None:
        to_state = (run_variables.get("trigger") or {}).get("to_state")
        if getattr(to_state, "attributes", {}).get("event_type") == press:
            action(run_variables, context)

    return pressed


def config_key(config: dict[str, Any], press: str | None = None) -> str:
    return json.dumps([config, press], sort_keys=True, default=str)


async def async_attach(
    hass: HomeAssistant,
    rule: dict[str, Any],
    config: dict[str, Any],
    action: Callable[..., Any],
) -> CALLBACK_TYPE:
    name = f"Logger rule {rule.get('name') or rule.get('id')}"
    try:
        configs = await async_validate_trigger_config(hass, cv.TRIGGER_SCHEMA([config]))
    except Exception as err:
        raise TriggerRefused(REFUSED.format(_said(err))) from err

    errors: list[str] = []

    def log_cb(level: int, msg: str, **kwargs: Any) -> None:
        if level >= logging.ERROR:
            cause = kwargs.get("exc_info")
            errors.append(
                _said(cause)
                if isinstance(cause, BaseException)
                else msg.removeprefix("Got error '").removesuffix(
                    "' when setting up triggers for"
                )
            )
        _LOGGER.debug("%s: %s", name, msg)

    remove = await async_initialize_triggers(
        hass, configs, action, DOMAIN, name, log_cb
    )
    if remove is None:
        raise TriggerRefused(REFUSED.format("; ".join(errors) or "it did not attach"))
    return remove


def _said(err: BaseException) -> str:
    return str(err).strip() or type(err).__name__


async def shielded[T](
    hass: HomeAssistant,
    work: Coroutine[Any, Any, T],
    orphan: Callable[[T], None] | None = None,
) -> T:
    """Run `work` to the end even if the caller is cancelled: a lookup cancelled
    midway in HA's loader would leave later lookups hanging."""
    task = hass.async_create_task(work, eager_start=True)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:

        def done(task: asyncio.Task[T]) -> None:
            if not task.cancelled() and task.exception() is None and orphan:
                orphan(task.result())

        task.add_done_callback(done)
        raise
