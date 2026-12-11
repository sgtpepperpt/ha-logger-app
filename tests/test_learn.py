"""Tests for learning a button press, and the event rules made from one."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import timedelta
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
import voluptuous as vol

from custom_components.logger_app import catalog, triggers
from homeassistant.components.device_automation import DEVICE_TRIGGER_BASE_SCHEMA
from homeassistant.core import Event, HassJob, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr

from .conftest import API, bodies, calls, mock_ha, mock_reads, setup_entry

PRESSED = "2026-12-11T10:00:00.000+00:00"


def learn_path(contract: dict[str, Any]) -> str:
    return f"/ha/learn/{contract['ha_actions']['200']['learn']['id']}"


async def learning(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    contract: dict[str, Any],
    entry: MockConfigEntry,
    learn: dict[str, Any] | None,
) -> None:
    aioclient_mock.clear_requests()
    mock_reads(aioclient_mock, contract, ha=False)
    mock_ha(
        aioclient_mock,
        contract,
        actions={**contract["ha_actions"]["200"], "actions": [], "learn": learn},
    )
    await entry.runtime_data.rules.async_cycle()
    await hass.async_block_till_done(wait_background_tasks=True)


async def settle(hass: HomeAssistant, freezer: FrozenDateTimeFactory, s: float) -> None:
    freezer.tick(timedelta(seconds=s))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.fixture
async def loaded(
    hass: HomeAssistant,
    logger_api: AiohttpClientMocker,
    config_entry: MockConfigEntry,
) -> MockConfigEntry:
    await setup_entry(hass, config_entry)
    await hass.async_block_till_done(wait_background_tasks=True)
    return config_entry


def zha_device(hass: HomeAssistant, name: str) -> dr.DeviceEntry:
    zha = MockConfigEntry(domain="zha")
    zha.add_to_hass(hass)
    return dr.async_get(hass).async_get_or_create(
        config_entry_id=zha.entry_id, identifiers={("zha", name)}, name=name
    )


@contextmanager
def zha_triggers(found: dict[str, list[dict[str, Any]]]) -> Iterator[None]:
    """A zha-like device trigger platform: a press = a zha_event with the same keys."""

    class ZhaTriggers:
        TRIGGER_SCHEMA = DEVICE_TRIGGER_BASE_SCHEMA.extend(
            {vol.Required("type"): str, vol.Required("subtype"): str}
        )

        @staticmethod
        async def async_attach_trigger(
            hass: HomeAssistant,
            config: dict[str, Any],
            action: Callable[..., Any],
            trigger_info: dict[str, Any],
        ) -> Callable[[], None]:
            job = HassJob(action)
            wanted = {k: config[k] for k in ("device_id", "type", "subtype")}

            @callback
            def pressed(event: Event) -> None:
                if event.data == wanted:
                    hass.async_run_hass_job(job, {"trigger": dict(wanted)})

            return hass.bus.async_listen("zha_event", pressed)

    async def platform(hass: HomeAssistant, domain: str, kind: Any) -> Any:
        return ZhaTriggers

    with (
        patch.object(catalog, "async_get_device_automations", return_value=found),
        patch(
            "homeassistant.components.device_automation.trigger"
            ".async_get_device_automation_platform",
            platform,
        ),
        patch(
            "homeassistant.components.device_automation.helpers"
            ".async_get_device_automation_platform",
            platform,
        ),
    ):
        yield


async def test_a_device_trigger_wins_over_its_event(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    contract: dict[str, Any],
    loaded: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    device = zha_device(hass, "Pill box button")
    config = {
        **contract["ha_learn"]["request_device"]["heard"]["trigger"],
        "device_id": device.id,
    }
    found = {device.id: [{**config, "platform": "device"}]}
    with zha_triggers(found):
        await learning(
            hass,
            aioclient_mock,
            contract,
            loaded,
            contract["ha_actions"]["200"]["learn"],
        )
        assert loaded.runtime_data.rules.learner.learn_id is not None
        hass.bus.async_fire(
            "zha_event",
            {"device_id": device.id, "type": config["type"], "subtype": "button_1"},
        )
        await hass.async_block_till_done(wait_background_tasks=True)
        assert calls(aioclient_mock, "post", learn_path(contract)) == []
        await settle(hass, freezer, 1)
    [heard] = bodies(aioclient_mock, "post", learn_path(contract))
    promised = contract["ha_learn"]["request_device"]
    assert set(heard["heard"]) == set(promised["heard"])
    assert heard["heard"] == {
        "type": "device",
        "id": catalog.trigger_id(config),
        "device": "Pill box button",
        "area": None,
        "words": "Button 1 · remote button short press",
        "trigger": config,
    }
    rules = loaded.runtime_data.rules
    assert (rules.learner.learn_id, rules.learner.heard) == (None, 1)
    assert rules.diagnostics()["presses_heard"] == 1


async def test_a_bus_event(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    contract: dict[str, Any],
    loaded: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    device = zha_device(hass, "Hall remote")
    promised = contract["ha_learn"]["request_event"]["heard"]
    data = {**promised["event_data"], "device_id": device.id}
    await learning(
        hass, aioclient_mock, contract, loaded, contract["ha_actions"]["200"]["learn"]
    )
    hass.bus.async_fire("zha_event", {**data, "args": [], "params": {}})
    await settle(hass, freezer, 1)
    [heard] = bodies(aioclient_mock, "post", learn_path(contract))
    assert heard == {"heard": {**promised, "event_data": data}}


async def test_an_event_entity(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    contract: dict[str, Any],
    loaded: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    attributes = {"friendly_name": "Bedside button", "event_types": ["short_release"]}
    hass.states.async_set("event.bedside_button", "unknown", attributes)
    await learning(
        hass, aioclient_mock, contract, loaded, contract["ha_actions"]["200"]["learn"]
    )
    hass.states.async_set("event.bedside_button", "unavailable", attributes)
    hass.states.async_set(
        "event.bedside_button", PRESSED, {**attributes, "event_type": "short_release"}
    )
    await settle(hass, freezer, 1)
    assert calls(aioclient_mock, "post", learn_path(contract)) == []
    pressed = {**attributes, "event_type": "short_release"}
    hass.states.async_set("event.bedside_button", "2026-12-11T10:00:05+00:00", pressed)
    await settle(hass, freezer, 1)
    [heard] = bodies(aioclient_mock, "post", learn_path(contract))
    assert heard == contract["ha_learn"]["request_entity"]


async def test_nothing_heard_sends_nothing(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    contract: dict[str, Any],
    loaded: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    learner = loaded.runtime_data.rules.learner
    await learning(
        hass, aioclient_mock, contract, loaded, contract["ha_actions"]["200"]["learn"]
    )
    await settle(hass, freezer, 31)
    assert learner.learn_id is None
    hass.bus.async_fire("zha_event", {"command": "on"})
    await settle(hass, freezer, 1)
    assert calls(aioclient_mock, "post", learn_path(contract)) == []


async def test_a_learn_logger_dropped_stops(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    contract: dict[str, Any],
    loaded: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    learn = contract["ha_actions"]["200"]["learn"]
    learner = loaded.runtime_data.rules.learner
    await learning(hass, aioclient_mock, contract, loaded, learn)
    await learning(hass, aioclient_mock, contract, loaded, learn)
    assert learner.learn_id == learn["id"]
    await learning(hass, aioclient_mock, contract, loaded, None)
    assert learner.learn_id is None
    hass.bus.async_fire("zha_event", {"command": "on"})
    await settle(hass, freezer, 1)
    assert calls(aioclient_mock, "post", learn_path(contract)) == []

    for odd in ({"id": "../x", "seconds": 30}, {"id": learn["id"], "seconds": 0}):
        await learning(hass, aioclient_mock, contract, loaded, odd)
        assert learner.learn_id is None


async def test_logger_refusing_the_press_is_fine(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    contract: dict[str, Any],
    loaded: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    await learning(
        hass, aioclient_mock, contract, loaded, contract["ha_actions"]["200"]["learn"]
    )
    aioclient_mock.clear_requests()
    aioclient_mock.post(
        f"{API}{learn_path(contract)}", status=409, json=contract["ha_learn"]["409"]
    )
    hass.bus.async_fire("deconz_event", {"id": "remote", "event": 1002})
    await settle(hass, freezer, 1)
    [heard] = bodies(aioclient_mock, "post", learn_path(contract))
    assert heard["heard"]["event_data"] == {"id": "remote", "event": 1002}
    assert heard["heard"]["words"] == "1002"
    assert loaded.runtime_data.rules.learner.heard == 0


async def test_event_rules_fire(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    contract: dict[str, Any],
    config_entry: MockConfigEntry,
) -> None:
    attributes = {"friendly_name": "Bedside button", "event_type": "initial_press"}
    hass.states.async_set("event.bedside_button", PRESSED, attributes)
    listed = [
        r for r in contract["ha_rules"]["200"]["rules"] if r["when"]["type"] == "event"
    ]
    mock_reads(aioclient_mock, contract, ha=False)
    mock_ha(
        aioclient_mock, contract, rules={**contract["ha_rules"]["200"], "rules": listed}
    )
    await setup_entry(hass, config_entry)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert config_entry.runtime_data.rules.rules_registered == 2

    [bus, entity] = listed
    data = bus["when"]["event_data"]
    hass.bus.async_fire("zha_event", {**data, "command": "off"})
    hass.bus.async_fire("zha_event", {**data, "args": [], "params": {}})
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(calls(aioclient_mock, "post", f"/ha/rules/{bus['id']}/fire")) == 1

    path = f"/ha/rules/{entity['id']}/fire"
    for state, press in (
        ("2026-12-11T10:00:01+00:00", "long_press"),
        ("unavailable", None),
        ("2026-12-11T10:00:01+00:00", "short_release"),
    ):
        hass.states.async_set(
            "event.bedside_button", state, {**attributes, "event_type": press}
        )
        await hass.async_block_till_done(wait_background_tasks=True)
    assert calls(aioclient_mock, "post", path) == []
    hass.states.async_set(
        "event.bedside_button",
        "2026-12-11T10:00:02+00:00",
        {**attributes, "event_type": "short_release"},
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(calls(aioclient_mock, "post", path)) == 1


@pytest.mark.parametrize(
    "when",
    [
        {"type": "event", "event_type": "zha_event", "event_data": {"x": "{{ 1 }}"}},
        {"type": "event", "event_type": "zha_event", "event_data": {"x": [1]}},
        {"type": "event", "event_type": "state_changed"},
        {"type": "event", "event_type": "logger_app_fired"},
        {"type": "event", "event_type": "{{ 'zha_event' }}"},
        {"type": "event", "entity_id": "light.kitchen", "event_type": None},
    ],
)
def test_odd_event_rules_are_refused(when: dict[str, Any]) -> None:
    with pytest.raises(triggers.TriggerRefused, match="Not an event"):
        triggers.trigger_config(when)


def test_an_event_entity_rule_waits_for_its_press() -> None:
    when = {"type": "event", "entity_id": "event.b", "event_type": "short_release"}
    assert triggers.press_of(when) == "short_release"
    assert triggers.press_of({**when, "event_type": None}) is None
    assert triggers.press_of({**when, "entity_id": None}) is None
    config = triggers.trigger_config(when)
    assert triggers.config_key(config, "a") != triggers.config_key(config, "b")
