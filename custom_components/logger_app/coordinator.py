"""Data update coordinator."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
import logging
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_SCAN_INTERVAL
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import About, LoggerClient, LoggerError, LoggerRefused
from .const import (
    CONF_ALERTS,
    DEFAULT_ALERTS,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    EVENT_FIRED,
    EVENT_REFUSED,
    QUICK_EVERY,
)

if TYPE_CHECKING:
    from .rules import LoggerRules
    from .voice import VoiceSentences

_LOGGER = logging.getLogger(__name__)

type LoggerConfigEntry = ConfigEntry[LoggerCoordinator]


@dataclass(frozen=True, slots=True)
class LoggerData:
    status: dict[str, Any]
    quick: list[dict[str, Any]]
    alerts: list[dict[str, Any]] | None


def dig(value: Any, *keys: str) -> Any:
    for key in keys:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def number(value: Any) -> int | float | None:
    return (
        value
        if isinstance(value, int | float) and not isinstance(value, bool)
        else None
    )


def count(value: Any) -> int | None:
    return len(value) if isinstance(value, list) else None


def flag(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def habits(data: LoggerData) -> list[dict[str, Any]] | None:
    listed = data.status.get("habits")
    if not isinstance(listed, list):
        return None
    return [h for h in listed if isinstance(h, dict) and isinstance(h.get("id"), str)]


def habit(data: LoggerData, habit_id: str) -> dict[str, Any] | None:
    return next((h for h in habits(data) or [] if h["id"] == habit_id), None)


def activities(data: LoggerData) -> list[dict[str, Any]] | None:
    """`/status.sessions.rows`: each activity switched on (None = an older Logger)."""
    listed = dig(data.status, "sessions", "rows")
    if not isinstance(listed, list):
        return None
    return [a for a in listed if isinstance(a, dict) and type(a.get("id")) is int]


def activity(data: LoggerData, activity_id: int) -> dict[str, Any] | None:
    return next((a for a in activities(data) or [] if a["id"] == activity_id), None)


def routine(data: LoggerData) -> dict[str, Any] | None:
    """The routine showing now: the one running, else the first listed."""
    listed = data.status.get("routines")
    if not isinstance(listed, list):
        return None
    rows = [r for r in listed if isinstance(r, dict) and type(r.get("id")) is int]
    return next(
        (r for r in rows if r.get("running") is True), rows[0] if rows else None
    )


def instant(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    moment = dt_util.parse_datetime(value)
    return moment if moment is not None and moment.tzinfo is not None else None


def glucose_age(data: LoggerData) -> int | None:
    at = instant(dig(data.status, "glucose", "at"))
    if at is None:
        return None
    now = instant(data.status.get("as_of")) or dt_util.utcnow()
    return max(0, int((now - at).total_seconds() // 60))


class LoggerCoordinator(DataUpdateCoordinator[LoggerData]):
    config_entry: LoggerConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: LoggerConfigEntry,
        client: LoggerClient,
        about: About,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(
                seconds=entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
            ),
            always_update=False,
        )
        self.client = client
        self.about = about
        self.alerts_on: bool = entry.options.get(CONF_ALERTS, DEFAULT_ALERTS)
        self.rules: LoggerRules | None = None
        self.voice: VoiceSentences | None = None
        self._polls = 0
        self._quick_due = True
        self.last_press: dict[str, Any] | None = None
        self._press_listeners: list[Callable[[], None]] = []

    def read_quick_next(self) -> None:
        self._quick_due = True

    async def _async_update_data(self) -> LoggerData:
        reread = self._quick_due or self.data is None or self._polls % QUICK_EVERY == 0
        try:
            status = await self.client.status()
            quick = await self.client.quick() if reread else self.data.quick
            alerts = await self.client.alerts() if self.alerts_on else None
        except LoggerError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"words": err.words},
            ) from err
        if reread:
            self._quick_due = False
        self._polls += 1
        if self.rules is not None:
            self.rules.async_request_cycle()
        return LoggerData(status, quick, alerts)

    async def async_quick_now(self) -> list[dict[str, Any]]:
        quick = await self._ask(self.client.quick())
        if self.data is not None:
            self.async_set_updated_data(replace(self.data, quick=quick))
        return quick

    async def async_fire(
        self, quick_id: int, answered: bool = False, **overrides: Any
    ) -> dict[str, Any]:
        """Fire a quick entry. `answered` (a button press): nothing written
        (taken already, too soon) is an answer, not an error."""
        try:
            answer = await self._ask(self.client.fire(quick_id, **overrides))
        except HomeAssistantError as err:
            cause = err.__cause__
            if isinstance(cause, LoggerRefused) and cause.status == 404:
                self.read_quick_next()
            if answered and isinstance(cause, LoggerRefused) and cause.status == 409:
                name = self._quick_name(quick_id)
                self.note_press("quick", name, cause.words, refused=True)
                return {"ok": False, "refused": True, "words": cause.words}
            raise
        self._fired(answer.get("kind"), answer.get("name"), answer.get("words"))
        self.note_press("quick", answer.get("name"), answer.get("words"))
        await self.async_request_refresh()
        return answer

    def _quick_name(self, quick_id: int) -> str | None:
        quick = self.data.quick if self.data is not None else []
        return next((q.get("name") for q in quick if q.get("id") == quick_id), None)

    @callback
    def note_press(
        self,
        kind: str,
        name: Any,
        words: Any,
        refused: bool = False,
        ok: bool = True,
    ) -> None:
        """The last press (a button, a rule's trigger): its words and how it went.
        A refused one also fires `logger_app_refused`."""
        self.last_press = {
            "words": str(words or "")[:255],
            "ok": ok and not refused,
            "refused": refused,
            "kind": kind,
            "name": name if isinstance(name, str) else None,
            "at": dt_util.utcnow().isoformat(),
        }
        if refused:
            self.hass.bus.async_fire(
                EVENT_REFUSED, {"kind": kind, "name": name, "words": words}
            )
        for listener in list(self._press_listeners):
            listener()

    @callback
    def async_add_press_listener(self, listener: Callable[[], None]) -> CALLBACK_TYPE:
        self._press_listeners.append(listener)

        @callback
        def remove() -> None:
            self._press_listeners.remove(listener)

        return remove

    async def async_habit_tap(self, habit_id: str) -> dict[str, Any]:
        try:
            answer = await self._ask(self.client.habit_tap(habit_id, str(uuid4())))
        except HomeAssistantError as err:
            if isinstance(err.__cause__, LoggerRefused) and err.__cause__.status == 404:
                await self.async_request_refresh()
            raise
        self._fired("habit", answer.get("name"), answer.get("words"))
        await self.async_request_refresh()
        return answer

    async def async_routine_next(self) -> dict[str, Any]:
        """✓ the next step of the routine showing; a food or a dose asks twice (Logger's)."""
        if (r := routine(self.data)) is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="no_routine"
            )
        answer = await self._ask(self.client.routine_next(r["id"], str(uuid4())))
        if answer.get("ok") is not True:
            await self.async_request_refresh()
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="refused",
                translation_placeholders={"words": str(answer.get("summary") or "")},
            )
        self._fired("routine", r.get("name"), answer.get("summary"))
        await self.async_request_refresh()
        return answer

    async def async_session(self, activity_id: int, on: bool) -> None:
        """Start the activity (stopping what runs), or stop it while it runs."""
        running = dig(self.data.status, "sessions", "running")
        mine = isinstance(running, dict) and running.get("activity") == activity_id
        if on and not mine:
            answer = await self._ask(
                self.client.session_start(activity_id, str(uuid4()))
            )
        elif not on and mine and type(running.get("id")) is int:
            answer = await self._ask(self.client.session_stop(running["id"]))
        else:
            return
        self._fired("session", dig(answer, "session", "name"), answer.get("words"))
        await self.async_request_refresh()

    async def async_cook_next(self) -> dict[str, Any]:
        """The cook one step on, from the step shown (a stale press moves nothing)."""
        answer = await self._ask(
            self.client.cook_go("next", dig(self.data.status, "cook", "at"))
        )
        self._fired("cook", answer.get("name"), answer.get("words"))
        await self.async_request_refresh()
        return answer

    async def async_shopping_add(self, name: str, **fields: Any) -> dict[str, Any]:
        answer = await self._ask(self.client.shopping_add(name, **fields))
        item = answer.get("item") if isinstance(answer.get("item"), dict) else {}
        queued = answer.get("queued") is True
        said = item.get("name") or name
        words = f"On the list once synced: {said}" if queued else f"On the list: {said}"
        self._fired("shopping_add", said, words)
        await self.async_request_refresh()
        return {"item": item, "queued": queued}

    async def async_tablet_wake(self) -> dict[str, Any]:
        answer = await self._ask(self.client.tablet_wake())
        result = {"outcome": answer.get("outcome"), "words": answer.get("words")}
        self._fired("tablet_wake", None, result["words"])
        return result

    async def async_voice_fired(self, answer: dict[str, Any]) -> None:
        self._fired("command", answer.get("intent"), answer.get("words"))
        await self.async_request_refresh()

    async def _ask[T](self, call: Awaitable[T]) -> T:
        try:
            return await call
        except LoggerRefused as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="refused",
                translation_placeholders={"words": err.words},
            ) from err
        except LoggerError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"words": err.words},
            ) from err

    def _fired(self, kind: Any, name: Any, words: Any) -> None:
        self.hass.bus.async_fire(
            EVENT_FIRED, {"kind": kind, "name": name, "words": words}
        )
