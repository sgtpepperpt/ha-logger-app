"""Tests for the habit sensors and buttons."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import pytest
from pytest_homeassistant.common import MockConfigEntry, async_capture_events
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.logger_app.const import EVENT_FIRED
from custom_components.logger_app.habits import DEFAULT_ICON, icon
from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, SERVICE_PRESS
from homeassistant.const import ATTR_ENTITY_ID, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .conftest import API, calls, mock_reads, setup_entry

HABITS = {
    "water": ("sensor.logger_water", "button.logger_log_water", "mdi:cup-water"),
    "coffee": ("sensor.logger_coffee", "button.logger_log_coffee", "mdi:coffee"),
    "cigarettes": (
        "sensor.logger_cigarettes",
        "button.logger_log_cigarettes",
        "mdi:smoking",
    ),
    "h12": ("sensor.logger_tea", "button.logger_log_tea", "mdi:leaf"),
}


async def press(hass: HomeAssistant, entity_id: str) -> None:
    await hass.services.async_call(
        BUTTON_DOMAIN, SERVICE_PRESS, {ATTR_ENTITY_ID: entity_id}, blocking=True
    )


def with_habits(contract: dict[str, Any], habits: Any) -> dict[str, Any]:
    return {**contract["status"], "habits": habits}


async def test_one_sensor_and_one_button_per_habit(
    hass: HomeAssistant, logger_api: AiohttpClientMocker, config_entry: MockConfigEntry
) -> None:
    await setup_entry(hass, config_entry)
    registry = er.async_get(hass)
    for habit_id, (sensor, button, mdi) in HABITS.items():
        for entity_id in (sensor, button):
            state = hass.states.get(entity_id)
            assert state is not None, entity_id
            assert state.attributes["id"] == habit_id
            assert state.attributes["icon"] == mdi
            assert registry.async_get(entity_id).unique_id == (
                f"{config_entry.unique_id}_habit_{habit_id}"
            )
    assert hass.states.get("button.logger_log_coffee").attributes["friendly_name"] == (
        "Logger Log Coffee"
    )


async def test_counts_and_targets(
    hass: HomeAssistant, logger_api: AiohttpClientMocker, config_entry: MockConfigEntry
) -> None:
    await setup_entry(hass, config_entry)
    water = hass.states.get("sensor.logger_water")
    assert water.state == "750"
    assert water.attributes["unit_of_measurement"] == "ml"
    assert water.attributes["state_class"] == "measurement"
    assert {k: water.attributes[k] for k in ("taps", "goal", "limit", "over")} == {
        "taps": 3,
        "goal": 2000,
        "limit": None,
        "over": False,
    }
    assert water.attributes["words"] == "750 ml of 2 L"
    assert water.attributes["since_last"] is None

    smoke = hass.states.get("sensor.logger_cigarettes")
    assert smoke.state == "6"
    assert "unit_of_measurement" not in smoke.attributes
    assert (smoke.attributes["limit"], smoke.attributes["over"]) == (5, True)
    assert smoke.attributes["words"] == "6 of 5"
    assert smoke.attributes["last_at"] == "2026-10-25T13:05:00Z"
    assert smoke.attributes["since_last"] == "13:05 · 25 min"

    tea = hass.states.get("sensor.logger_tea")
    assert tea.state == "0"
    assert (tea.attributes["goal"], tea.attributes["last_at"]) == (3, None)


async def test_press_logs_one(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    contract: dict[str, Any],
    config_entry: MockConfigEntry,
) -> None:
    mock_reads(aioclient_mock, contract)
    aioclient_mock.post(
        f"{API}/habits/coffee/tap", status=201, json=contract["habit_tap"]["201"]
    )
    await setup_entry(hass, config_entry)
    events = async_capture_events(hass, EVENT_FIRED)
    polls = len(calls(aioclient_mock, "get", "/status"))

    await press(hass, "button.logger_log_coffee")
    await hass.async_block_till_done()

    [(_, _, body, headers)] = calls(aioclient_mock, "post", "/habits/coffee/tap")
    sent = json.loads(body)
    assert sent == {
        "uid": sent["uid"],
        "source": "ha",
        "tz": hass.config.time_zone,
    }
    assert UUID(sent["uid"]).version == 4
    assert headers["X-Logger-Client"] == "ha"
    assert "Origin" not in headers
    assert [e.data for e in events] == [
        {"kind": "habit", "name": "Coffee", "words": "3"}
    ]
    assert len(calls(aioclient_mock, "get", "/status")) == polls + 1


async def test_each_press_is_its_own_tap(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    contract: dict[str, Any],
    config_entry: MockConfigEntry,
) -> None:
    mock_reads(aioclient_mock, contract)
    aioclient_mock.post(
        f"{API}/habits/h12/tap", status=201, json=contract["habit_tap"]["201"]
    )
    await setup_entry(hass, config_entry)
    await press(hass, "button.logger_log_tea")
    await press(hass, "button.logger_log_tea")
    uids = {
        json.loads(c[2])["uid"]
        for c in calls(aioclient_mock, "post", "/habits/h12/tap")
    }
    assert len(uids) == 2


async def test_press_of_a_habit_switched_off(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    contract: dict[str, Any],
    config_entry: MockConfigEntry,
) -> None:
    mock_reads(aioclient_mock, contract)
    aioclient_mock.post(
        f"{API}/habits/h12/tap", status=404, json=contract["habit_tap"]["404"]
    )
    await setup_entry(hass, config_entry)
    events = async_capture_events(hass, EVENT_FIRED)
    tea_gone = [h for h in contract["status"]["habits"] if h["id"] != "h12"]
    aioclient_mock.clear_requests()
    mock_reads(aioclient_mock, contract, status=with_habits(contract, tea_gone))
    aioclient_mock.post(
        f"{API}/habits/h12/tap", status=404, json=contract["habit_tap"]["404"]
    )

    with pytest.raises(HomeAssistantError, match="Tea is switched off"):
        await press(hass, "button.logger_log_tea")
    await hass.async_block_till_done()
    assert events == []
    assert hass.states.get("button.logger_log_tea") is None
    assert hass.states.get("sensor.logger_tea") is None


async def test_habits_follow_logger(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    contract: dict[str, Any],
    config_entry: MockConfigEntry,
) -> None:
    mock_reads(aioclient_mock, contract)
    await setup_entry(hass, config_entry)
    registry = er.async_get(hass)
    listed = [h for h in contract["status"]["habits"] if h["id"] != "cigarettes"]
    vape = {
        **listed[1],
        "id": "h14",
        "name": "Vape",
        "icon": "wind",
        "key": "VAPE",
        "n": 1,
        "amount": 1,
    }
    aioclient_mock.clear_requests()
    mock_reads(aioclient_mock, contract, status=with_habits(contract, [*listed, vape]))

    await press(hass, "button.logger_refresh")
    await hass.async_block_till_done()
    for entity_id in ("sensor.logger_cigarettes", "button.logger_log_cigarettes"):
        assert hass.states.get(entity_id) is None
        assert registry.async_get(entity_id) is None
    assert hass.states.get("sensor.logger_vape").state == "1"
    assert hass.states.get("button.logger_log_vape").attributes["icon"] == (
        "mdi:weather-windy"
    )

    renamed = [{**h, "name": "Green tea"} if h["id"] == "h12" else h for h in listed]
    aioclient_mock.clear_requests()
    mock_reads(aioclient_mock, contract, status=with_habits(contract, renamed))
    await press(hass, "button.logger_refresh")
    await hass.async_block_till_done()
    assert hass.states.get("sensor.logger_tea").attributes["friendly_name"] == (
        "Logger Green tea"
    )
    assert hass.states.get("button.logger_log_tea").attributes["friendly_name"] == (
        "Logger Log Green tea"
    )
    assert hass.states.get("sensor.logger_vape") is None


async def test_no_habits_block_keeps_them_unavailable(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    contract: dict[str, Any],
    config_entry: MockConfigEntry,
) -> None:
    mock_reads(aioclient_mock, contract)
    await setup_entry(hass, config_entry)
    aioclient_mock.clear_requests()
    mock_reads(aioclient_mock, contract, status=with_habits(contract, None))

    await press(hass, "button.logger_refresh")
    await hass.async_block_till_done()
    for sensor, button, _ in HABITS.values():
        assert hass.states.get(sensor).state == STATE_UNAVAILABLE
        assert hass.states.get(button).state == STATE_UNAVAILABLE
        assert er.async_get(hass).async_get(sensor) is not None

    aioclient_mock.clear_requests()
    mock_reads(aioclient_mock, contract)
    await press(hass, "button.logger_refresh")
    await hass.async_block_till_done()
    assert hass.states.get("sensor.logger_water").state == "750"


async def test_a_server_without_habits(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    contract: dict[str, Any],
    config_entry: MockConfigEntry,
) -> None:
    status = {k: v for k, v in contract["status"].items() if k != "habits"}
    mock_reads(aioclient_mock, contract, status=status)
    await setup_entry(hass, config_entry)
    registry = er.async_get(hass)
    assert not [
        e
        for e in er.async_entries_for_config_entry(registry, config_entry.entry_id)
        if "_habit_" in e.unique_id
    ]
    assert hass.states.get("sensor.logger_free_kcal").state == "75"


def test_icons() -> None:
    assert icon("glass-water") == "mdi:cup-water"
    assert icon("something-new") == DEFAULT_ICON
    assert icon(None) == DEFAULT_ICON
