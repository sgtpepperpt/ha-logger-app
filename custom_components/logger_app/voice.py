"""Assist intents and the custom sentences files."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import timedelta
import logging
from pathlib import Path
import re
import time
from typing import TYPE_CHECKING, Any

import voluptuous as vol

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv, intent
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.start import async_at_started
from homeassistant.loader import async_get_integration
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from . import numbers, sentences, speech
from .api import LoggerError, LoggerRefused
from .const import (
    CONF_VOICE,
    DEFAULT_VOICE,
    DOMAIN,
    FEATURE_VOICE,
    SENTENCES_DIR,
    SENTENCES_FILE,
    SHARE_DIR,
    SPEECH_TO_PHRASE_DIR,
    VOICE_EVERY_H,
)

if TYPE_CHECKING:
    from .coordinator import LoggerConfigEntry, LoggerCoordinator

_LOGGER = logging.getLogger(__name__)

SLOT_TEXT = "text"
SLOT_FAMILY = "family"

# A question waiting for its spoken yes, one per voice device.
_ASKED: HassKey[dict[str, _Asked]] = HassKey(f"{DOMAIN}_asked")

_MEASURE_WORDS = {
    speech.PT: {
        "kg": "peso",
        "celsius": "temperatura",
        "bp": "tensão",
        "pulse": "pulso",
    },
    speech.EN: {
        "kg": "weight",
        "celsius": "temperature",
        "bp": "blood pressure",
        "pulse": "pulse",
    },
}
_MARKERS = {
    "remind": {"tarefa": "tarefa", "task": "task", "todo": "todo"},
    "note": {
        "nota": "nota",
        "anota": "nota",
        "diário": "diário",
        "diario": "diário",
        "note": "note",
        "diary": "diary",
        "journal": "journal",
    },
}
_OVER = re.compile(
    r"\b(\d{2,3})\s+(?:por|sobre|over|by|barra|slash)\s+(\d{2,3})\b", re.IGNORECASE
)
_COUNTED = {
    speech.PT: re.compile(
        r"(?:contei o dinheiro|contei dinheiro|dinheiro contado|contei)\b",
        re.IGNORECASE,
    ),
    speech.EN: re.compile(
        r"(?:i counted cash|i counted|counted cash|count cash|cash counted|cash count)\b",
        re.IGNORECASE,
    ),
}
COUNT_LEAD = {speech.PT: "contei", speech.EN: "counted cash"}
_AMOUNT_ONLY = re.compile(r"(?:(?:€\s*)?\d[\d.,]*\s*(?:€|eur|euros?)?)?", re.IGNORECASE)


def _euros(euros: Any, cents: Any) -> str:
    return f"{int(euros)},{int(cents or 0):02d} €"


def _counted(text: str, slots: dict[str, Any], lang: str) -> str | None:
    verb = _COUNTED[lang].match(text)
    if verb is None:
        return None
    euros = slots.get("logger_euros")
    rest = (
        _euros(euros, slots.get("logger_cents"))
        if euros is not None
        else text[verb.end() :].strip()
    )
    if not _AMOUNT_ONLY.fullmatch(rest):
        return None
    return f"{COUNT_LEAD[lang]} {rest}".strip()


def voice_logger(hass: HomeAssistant) -> tuple[LoggerCoordinator | None, str | None]:
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    if not entries:
        return None, "no_logger"
    voiced = [e for e in entries if FEATURE_VOICE in e.runtime_data.about.features]
    if not voiced:
        return None, "no_voice"
    chosen = [e for e in voiced if e.options.get(CONF_VOICE, DEFAULT_VOICE)] or voiced
    return chosen[0].runtime_data, None


def _slot(intent_obj: intent.Intent, name: str) -> Any:
    slot = intent_obj.slots.get(name)
    return slot.get("value") if isinstance(slot, dict) else None


def with_digits(said: str, slots: dict[str, Any]) -> str:
    # Speech-to-Phrase's copy says numbers in words; Logger reads digits. Right to left: a
    # number's words can also be an amount said earlier ("duas chávenas … às duas").
    out, end = said, len(said)
    found = [
        slot
        for name, slot in slots.items()
        if name in sentences.RANGES and isinstance(slot, dict)
    ]
    for slot in reversed(found):
        words, value = slot.get("text"), numbers.digits(slot.get("value"))
        if not isinstance(words, str) or not words.strip() or value is None:
            continue
        if re.search(r"\d", words):
            continue
        hits = list(
            re.finditer(
                rf"(?<!\w){re.escape(words.strip())}(?!\w)", out[:end], re.IGNORECASE
            )
        )
        if hits:
            out = out[: hits[-1].start()] + value + out[hits[-1].end() :]
            end = hits[-1].start()
    return out


def command_text(
    family: str | None, said: str, slots: dict[str, Any], lang: str
) -> str:
    text = " ".join(str(said or "").split()).rstrip(".!?…").strip()
    words = _MEASURE_WORDS[lang]
    if family == "measure":
        sys_, dia = slots.get("logger_sys"), slots.get("logger_dia")
        if sys_ is not None and dia is not None:
            pulse = slots.get("logger_pulse")
            return f"{words['bp']} {int(sys_)}/{int(dia)}" + (
                f" {words['pulse']} {int(pulse)}" if pulse is not None else ""
            )
        for key in ("kg", "celsius"):
            if (value := slots.get(f"logger_{key}")) is not None:
                return f"{words[key]} {speech.number(speech.EN, value)}"
        measure, rest = slots.get("logger_measure"), slots.get("logger_text")
        if measure and rest:
            text = f"{measure} {rest}"
        return _OVER.sub(r"\1/\2", text)
    if family == "spend":
        if (counted := _counted(text, slots, lang)) is not None:
            return counted
        euros, item = slots.get("logger_euros"), slots.get("logger_money_item")
        if euros is not None and item:
            amount = _euros(euros, slots.get("logger_cents"))
            return (
                f"gastei {amount} em {item}"
                if lang == speech.PT
                else f"spent {amount} on {item}"
            )
        return text
    if family in _MARKERS:
        first, _, rest = text.partition(" ")
        marker = _MARKERS[family].get(first.casefold().rstrip(":,"))
        if marker and rest.strip():
            return f"{marker}: {rest.strip()}"
    return text


def choose(
    reading: dict[str, Any], family: str | None
) -> tuple[dict[str, Any] | None, str]:
    allowed = sentences.FAMILY_INTENTS.get(family) if family else None
    readings = [reading, *(reading.get("alternatives") or [])]
    kin = [
        r
        for r in readings
        if isinstance(r, dict)
        and isinstance(r.get("intent"), str)
        and (allowed is None or r["intent"] in allowed)
    ]
    if not kin:
        return None, "none"
    if sure := next((r for r in kin if r.get("eager") is True), None):
        return sure, ""
    first = kin[0]
    if first.get("needs"):
        return first, "needs"
    if first.get("warning"):
        return first, "warning"
    return first, "unsure"


def _not_written(lang: str, reading: dict[str, Any] | None, why: str) -> str:
    if reading is None or why == "none":
        return speech.say(lang, "not_understood")
    if why == "needs":
        return speech.needs(lang, reading.get("needs") or [])
    if why == "warning":
        return speech.warning(lang, str(reading.get("warning")))
    return speech.unsure(lang, reading)


def _failed(response: intent.IntentResponse, words: str) -> intent.IntentResponse:
    response.async_set_error(intent.IntentResponseErrorCode.FAILED_TO_HANDLE, words)
    return response


@dataclass(frozen=True, slots=True)
class _Asked:
    token: str
    reading: dict[str, Any]
    until: float


def _device(intent_obj: intent.Intent) -> str | None:
    return intent_obj.satellite_id or intent_obj.device_id


def _take_asked(intent_obj: intent.Intent) -> _Asked | None:
    """What this device was asked, once: any new sentence answers or drops it."""
    asked = intent_obj.hass.data.get(_ASKED, {}).pop(_device(intent_obj) or "", None)
    return asked if asked and time.monotonic() < asked.until else None


def _ask(
    intent_obj: intent.Intent, reading: dict[str, Any], body: dict[str, Any]
) -> None:
    intent_obj.hass.data.setdefault(_ASKED, {})[_device(intent_obj) or ""] = _Asked(
        token=str(body["token"]),
        reading=reading,
        until=time.monotonic() + float(body.get("expires_s") or 60),
    )


class LoggerCommandIntent(intent.IntentHandler):
    intent_type = sentences.INTENT_COMMAND
    description = (
        "Tells Logger, the health logger, something to do: log a food, a dose or a "
        "reading, buy something, remind about something, write a note"
    )

    @property
    def slot_schema(self) -> dict | None:
        return {
            vol.Optional(SLOT_TEXT): cv.string,
            vol.Optional(SLOT_FAMILY): vol.In(sentences.FAMILIES),
        }

    async def async_handle(self, intent_obj: intent.Intent) -> intent.IntentResponse:
        lang = speech.language(intent_obj.language)
        response = intent_obj.create_response()
        _take_asked(intent_obj)
        coordinator, why = voice_logger(intent_obj.hass)
        if coordinator is None:
            return _failed(response, speech.say(lang, why or "no_logger"))
        family = _slot(intent_obj, SLOT_FAMILY)
        slots = {
            name: _slot(intent_obj, name)
            for name in intent_obj.slots
            if name.startswith("logger_")
        }
        said = with_digits(
            _slot(intent_obj, SLOT_TEXT) or intent_obj.text_input or "",
            intent_obj.slots,
        )
        text = command_text(family, said, slots, lang)
        if not text:
            return _failed(response, speech.say(lang, "nothing_said"))
        client = coordinator.client
        try:
            reading = await client.command_parse(text)
        except LoggerRefused as err:
            return _failed(response, speech.refused(lang, err.words))
        except LoggerError:
            return _failed(response, speech.say(lang, "unreachable"))
        kept, why = choose(reading, family)
        if why:
            return _failed(response, _not_written(lang, kept, why))
        assert kept is not None
        try:
            answer = await client.command_run(text, kept["intent"], _device(intent_obj))
        except LoggerRefused as err:
            body = err.body if isinstance(err.body, dict) else {}
            if body.get("ask") and body.get("token"):
                _ask(intent_obj, kept, body)
                response.async_set_speech(speech.ask(lang, body))
                return response
            needs = err.body.get("needs") if isinstance(err.body, dict) else None
            words = (
                speech.needs(lang, needs) if needs else speech.refused(lang, err.words)
            )
            return _failed(response, words)
        except LoggerError:
            return _failed(response, speech.say(lang, "unreachable"))
        response.async_set_speech(speech.done(lang, kept, answer))
        await coordinator.async_voice_fired(answer)
        return response


class LoggerConfirmIntent(intent.IntentHandler):
    intent_type = sentences.INTENT_CONFIRM
    description = (
        "The user's own spoken yes or no to Logger's question before logging a medicine"
    )

    async def async_handle(self, intent_obj: intent.Intent) -> intent.IntentResponse:
        lang = speech.language(intent_obj.language)
        response = intent_obj.create_response()
        asked = _take_asked(intent_obj)
        # Only the words heard count: a tool call with no spoken yes logs nothing.
        said = " ".join(
            re.sub(r"[.,!?…]", " ", intent_obj.text_input or "").casefold().split()
        )
        if said not in sentences.YES[lang]:
            response.async_set_speech(speech.say(lang, "nothing_written"))
            return response
        coordinator, why = voice_logger(intent_obj.hass)
        if coordinator is None:
            return _failed(response, speech.say(lang, why or "no_logger"))
        if asked is None:
            return _failed(response, speech.say(lang, "nothing_asked"))
        try:
            answer = await coordinator.client.command_confirm(
                asked.token, _device(intent_obj)
            )
        except LoggerRefused as err:
            return _failed(response, speech.refused(lang, err.words))
        except LoggerError:
            return _failed(response, speech.say(lang, "unreachable"))
        response.async_set_speech(speech.done(lang, asked.reading, answer))
        await coordinator.async_voice_fired(answer)
        return response


class _AnswerIntent(intent.IntentHandler):
    async def async_handle(self, intent_obj: intent.Intent) -> intent.IntentResponse:
        lang = speech.language(intent_obj.language)
        response = intent_obj.create_response()
        _take_asked(intent_obj)
        coordinator, why = voice_logger(intent_obj.hass)
        if coordinator is None:
            return _failed(response, speech.say(lang, why or "no_logger"))
        try:
            status = await coordinator.client.status()
        except LoggerError:
            return _failed(response, speech.say(lang, "unreachable"))
        zone = (
            dt_util.get_time_zone(coordinator.client.tz)
            or dt_util.get_default_time_zone()
        )
        response.response_type = intent.IntentResponseType.QUERY_ANSWER
        response.async_set_speech(self.answer(lang, status, zone, intent_obj))
        return response

    def answer(
        self, lang: str, status: dict[str, Any], zone: Any, intent_obj: intent.Intent
    ) -> str:
        raise NotImplementedError


class LoggerFreeTodayIntent(_AnswerIntent):
    intent_type = sentences.INTENT_FREE
    description = "How many kcal are left today in Logger, the health logger"

    def answer(self, lang, status, zone, intent_obj):
        return speech.free(lang, status)


class LoggerWhatsDueIntent(_AnswerIntent):
    intent_type = sentences.INTENT_DUE
    description = "What is due now in Logger: doses, care, tasks"

    def answer(self, lang, status, zone, intent_obj):
        return speech.due(lang, status, zone)


class LoggerNextTaskIntent(_AnswerIntent):
    intent_type = sentences.INTENT_NEXT_TASK
    description = "The next task due today in Logger, optionally in one list"

    @property
    def slot_schema(self) -> dict | None:
        return {vol.Optional("logger_list"): cv.string}

    def answer(self, lang, status, zone, intent_obj):
        return speech.next_task(lang, status, zone, _slot(intent_obj, "logger_list"))


@callback
def async_setup_intents(hass: HomeAssistant) -> None:
    for handler in (
        LoggerCommandIntent(),
        LoggerConfirmIntent(),
        LoggerFreeTodayIntent(),
        LoggerWhatsDueIntent(),
        LoggerNextTaskIntent(),
    ):
        intent.async_register(hass, handler)


ASSIST, STP = "assist", "stp"
STP_FOLDERS = {"pt": ("pt", "pt_PT"), "en": ("en",)}
# Speech-to-Phrase reads its model's folder when there is one, else the language's, and Assist
# never reads the model's: there goes Speech-to-Phrase's copy, beside Assist's own folder.
STP_MODELS = {"pt": "pt_PT", "en": "en_US"}


def _ours(path: Path) -> bool:
    return sentences.is_ours(path.read_text(encoding="utf-8", errors="replace"))


def _others_read(folder: Path) -> bool:
    return folder.is_dir() and any(not _ours(p) for p in folder.glob("*.yaml"))


def _paths(config_dir: Path, lang: str, every: bool = False) -> list[tuple[Path, str]]:
    paths = [(config_dir / lang / SENTENCES_FILE, ASSIST)]
    if every or not _others_read(config_dir / lang):
        paths.append((config_dir / STP_MODELS[lang] / SENTENCES_FILE, STP))
    if every or Path(SHARE_DIR).is_dir():
        paths += [
            (Path(SPEECH_TO_PHRASE_DIR) / folder / SENTENCES_FILE, STP)
            for folder in STP_FOLDERS.get(lang, (lang,))
        ]
    return paths


def _remove(path: Path, done: dict[str, list[str]]) -> None:
    if not path.exists():
        return
    if not _ours(path):
        done["kept"].append(str(path))
        return
    path.unlink()
    done.setdefault("removed", []).append(str(path))
    if path.parent.name in STP_MODELS.values() and not any(path.parent.iterdir()):
        path.parent.rmdir()


def write_files(
    config_dir: Path, files: dict[str, dict[str, str]]
) -> dict[str, list[str]]:
    done: dict[str, list[str]] = {"written": [], "unchanged": [], "kept": []}
    for lang, texts in files.items():
        for path, kind in _paths(config_dir, lang):
            text = texts[kind]
            if path.exists():
                old = path.read_text(encoding="utf-8", errors="replace")
                if not sentences.is_ours(old):
                    done["kept"].append(str(path))
                    continue
                if old == text:
                    done["unchanged"].append(str(path))
                    continue
            path.parent.mkdir(parents=True, exist_ok=True)
            part = path.with_name(f".{SENTENCES_FILE}.part")
            part.write_text(text, encoding="utf-8")
            part.replace(path)
            done["written"].append(str(path))
        if _others_read(config_dir / lang):
            # Our copy in the model's folder would hide the other files from Speech-to-Phrase.
            _remove(config_dir / STP_MODELS[lang] / SENTENCES_FILE, done)
    return done


def remove_files(config_dir: Path) -> dict[str, list[str]]:
    done: dict[str, list[str]] = {"removed": [], "kept": []}
    for lang in sentences.LANGUAGES:
        for path, _kind in _paths(config_dir, lang, every=True):
            _remove(path, done)
    return done


async def _reload_conversation(hass: HomeAssistant) -> None:
    if not hass.services.has_service("conversation", "reload"):
        return
    try:
        await hass.services.async_call("conversation", "reload", {}, blocking=True)
    except (
        HomeAssistantError,
        OSError,
    ) as err:
        _LOGGER.warning("Logger voice: Assist didn't reload its sentences: %s", err)


def _others_on(hass: HomeAssistant, entry_id: str) -> bool:
    return any(
        e.entry_id != entry_id and e.options.get(CONF_VOICE, DEFAULT_VOICE)
        for e in hass.config_entries.async_entries(DOMAIN)
    )


async def async_remove_sentences(
    hass: HomeAssistant, entry_id: str
) -> dict[str, list[str]]:
    if _others_on(hass, entry_id):
        return {"removed": [], "kept": []}
    done = await hass.async_add_executor_job(
        remove_files, Path(hass.config.path(SENTENCES_DIR))
    )
    if done["removed"]:
        await _reload_conversation(hass)
    return done


class VoiceSentences:
    def __init__(
        self,
        hass: HomeAssistant,
        entry: LoggerConfigEntry,
        coordinator: LoggerCoordinator,
    ) -> None:
        self.hass = hass
        self.entry = entry
        self.coordinator = coordinator
        self.on: bool = bool(entry.options.get(CONF_VOICE, DEFAULT_VOICE))
        self.last: dict[str, Any] = {}
        self._lock = asyncio.Lock()

    @callback
    def async_start(self) -> None:
        self.entry.async_on_unload(async_at_started(self.hass, self._started))
        if self.on:
            self.entry.async_on_unload(
                async_track_time_interval(
                    self.hass, self._tick, timedelta(hours=VOICE_EVERY_H)
                )
            )

    @callback
    def _started(self, _hass: HomeAssistant) -> None:
        self.async_request_sync()

    async def _tick(self, _now: Any) -> None:
        await self.async_sync()

    @callback
    def async_request_sync(self) -> None:
        self.entry.async_create_background_task(
            self.hass, self.async_sync(), f"{DOMAIN} voice sentences"
        )

    async def async_sync(self) -> None:
        async with self._lock:
            try:
                if self.on:
                    await self._write()
                else:
                    self.last = {
                        **await async_remove_sentences(self.hass, self.entry.entry_id),
                        "at": dt_util.utcnow().isoformat(),
                        "error": None,
                    }
            except LoggerError as err:
                self.last = {**self.last, "error": err.words}
                _LOGGER.warning(
                    "Logger voice: couldn't read Logger's words: %s", err.words
                )
            except OSError as err:
                self.last = {**self.last, "error": str(err)}
                _LOGGER.warning("Logger voice: couldn't write the sentences: %s", err)
            except Exception:
                self.last = {**self.last, "error": "unexpected error (see the log)"}
                _LOGGER.exception("Logger voice: the sentences failed")

    async def _write(self) -> None:
        vocab = await self.coordinator.client.command_vocab()
        integration = await async_get_integration(self.hass, DOMAIN)
        version = str(integration.version or "")
        files = {
            lang: {
                ASSIST: sentences.build(vocab, lang, version),
                STP: sentences.build_stp(vocab, lang, version),
            }
            for lang in sentences.LANGUAGES
        }
        done = await self.hass.async_add_executor_job(
            write_files, Path(self.hass.config.path(SENTENCES_DIR)), files
        )
        self.last = {
            **done,
            "at": dt_util.utcnow().isoformat(),
            "counts": sentences.counts(vocab),
            "error": None,
        }
        if done["written"]:
            await _reload_conversation(self.hass)

    def diagnostics(self) -> dict[str, Any]:
        return {"on": self.on, **self.last}
