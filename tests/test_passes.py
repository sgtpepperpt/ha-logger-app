"""Tests for the routine, the cook, what to bring, and the activities (a sensor + a switch each)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest
from pytest_homeassistant.common import MockConfigEntry, async_capture_events
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.logger_app.const import EVENT_FIRED
from custom_components.logger_app.habits import ACTIVITY_ICON, activity_icon
from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, SERVICE_PRESS
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.const import (
    ATTR_ENTITY_ID,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .conftest import API, bodies, mock_reads, setup_entry


async def press(hass: HomeAssistant, entity_id: str) -> None:
    await hass.services.async_call(
        BUTTON_DOMAIN, SERVICE_PRESS, {ATTR_ENTITY_ID: entity_id}, blocking=True
    )


async def switch(hass: HomeAssistant, entity_id: str, on: bool) -> None:
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SERVICE_TURN_ON if on else SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: entity_id},
        blocking=True,
    )


def with_status(contract: dict[str, Any], **blocks: Any) -> dict[str, Any]:
    return {**contract["status"], **blocks}


# ── the routine ──


async def test_routine_sensor(
    hass: HomeAssistant, logger_api: AiohttpClientMocker, config_entry: MockConfigEntry
) -> None:
    await setup_entry(hass, config_entry)
    state = hass.states.get("sensor.logger_routine")
    assert state.state == "Morning · 1 of 5 · next Make the bed"
    assert {
        k: state.attributes[k]
        for k in ("id", "name", "done", "of", "next", "next_kind", "running")
    } == {
        "id": 3,
        "name": "Morning",
        "done": 1,
        "of": 5,
        "next": "Make the bed",
        "next_kind": "line",
        "running": False,
    }


async def test_routine_running_one_first(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    contract: dict[str, Any],
    config_entry: MockConfigEntry,
) -> None:
    [line] = contract["status"]["routines"]
    other = {
        **line,
        "id": 4,
        "name": "Evening",
        "words": "Evening · 2 of 3",
        "running": True,
    }
    mock_reads(
        aioclient_mock, contract, status=with_status(contract, routines=[line, other])
    )
    await setup_entry(hass, config_entry)
    assert hass.states.get("sensor.logger_routine").state == "Evening · 2 of 3"


async def test_routine_next_press(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    contract: dict[str, Any],
    config_entry: MockConfigEntry,
) -> None:
    mock_reads(aioclient_mock, contract)
    aioclient_mock.post(f"{API}/routine/3/next", json=contract["routine_next"]["200"])
    await setup_entry(hass, config_entry)
    events = async_capture_events(hass, EVENT_FIRED)

    await press(hass, "button.logger_routine_next_step")
    await hass.async_block_till_done()

    [sent] = bodies(aioclient_mock, "post", "/routine/3/next")
    assert sent == {
        **contract["routine_next"]["request"],
        "uid": sent["uid"],
        "tz": hass.config.time_zone,
    }
    assert UUID(sent["uid"]).version == 4
    assert [e.data for e in events] == [
        {"kind": "routine", "name": "Morning", "words": "Make the bed: done"}
    ]


async def test_routine_next_asks_again(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    contract: dict[str, Any],
    config_entry: MockConfigEntry,
) -> None:
    mock_reads(aioclient_mock, contract)
    aioclient_mock.post(
        f"{API}/routine/3/next", json=contract["routine_next"]["200_again"]
    )
    await setup_entry(hass, config_entry)
    with pytest.raises(HomeAssistantError, match="Vitamin D: press again"):
        await press(hass, "button.logger_routine_next_step")


async def test_no_routine_now(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    contract: dict[str, Any],
    config_entry: MockConfigEntry,
) -> None:
    mock_reads(aioclient_mock, contract, status=with_status(contract, routines=[]))
    await setup_entry(hass, config_entry)
    assert hass.states.get("sensor.logger_routine").state == STATE_UNKNOWN
    assert hass.states.get("button.logger_routine_next_step").state == STATE_UNAVAILABLE


# ── the cook ──


async def test_cooking_sensor(
    hass: HomeAssistant, logger_api: AiohttpClientMocker, config_entry: MockConfigEntry
) -> None:
    await setup_entry(hass, config_entry)
    state = hass.states.get("sensor.logger_cooking")
    assert state.state == "Step 2 of 3"
    assert {
        k: state.attributes[k] for k in ("name", "step", "stage", "timer", "timer_ends")
    } == {
        "name": "Chili",
        "step": "Add the stock.",
        "stage": "step",
        "timer": "Simmer",
        "timer_ends": "2026-12-12T19:12:00+00:00",
    }


@pytest.mark.parametrize(("stage", "words"), [("weigh", "Weigh"), ("finish", "Finish")])
async def test_cooking_stages(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    contract: dict[str, Any],
    config_entry: MockConfigEntry,
    stage: str,
    words: str,
) -> None:
    cook = {**contract["status"]["cook"], "stage": stage}
    mock_reads(aioclient_mock, contract, status=with_status(contract, cook=cook))
    await setup_entry(hass, config_entry)
    assert hass.states.get("sensor.logger_cooking").state == words


async def test_cook_next_press(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    contract: dict[str, Any],
    config_entry: MockConfigEntry,
) -> None:
    mock_reads(aioclient_mock, contract)
    aioclient_mock.post(f"{API}/recipes/cook/go", json=contract["cook_go"]["200"])
    await setup_entry(hass, config_entry)
    events = async_capture_events(hass, EVENT_FIRED)

    await press(hass, "button.logger_next_step")
    await hass.async_block_till_done()

    assert bodies(aioclient_mock, "post", "/recipes/cook/go") == [
        {**contract["cook_go"]["request"], "tz": hass.config.time_zone}
    ]
    assert [e.data for e in events] == [
        {"kind": "cook", "name": "Chili", "words": "Step 3 of 3"}
    ]


async def test_nothing_cooking(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    contract: dict[str, Any],
    config_entry: MockConfigEntry,
) -> None:
    mock_reads(aioclient_mock, contract, status=with_status(contract, cook=None))
    await setup_entry(hass, config_entry)
    assert hass.states.get("sensor.logger_cooking").state == STATE_UNKNOWN
    assert hass.states.get("button.logger_next_step").state == STATE_UNAVAILABLE


async def test_cook_next_refused(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    contract: dict[str, Any],
    config_entry: MockConfigEntry,
) -> None:
    mock_reads(aioclient_mock, contract)
    aioclient_mock.post(
        f"{API}/recipes/cook/go", status=409, json=contract["cook_go"]["409"]
    )
    await setup_entry(hass, config_entry)
    with pytest.raises(HomeAssistantError, match=r"Nothing cooking\."):
        await press(hass, "button.logger_next_step")


# ── what to bring ──


async def test_bring_today(
    hass: HomeAssistant, logger_api: AiohttpClientMocker, config_entry: MockConfigEntry
) -> None:
    await setup_entry(hass, config_entry)
    state = hass.states.get("sensor.logger_bring_today")
    assert state.state == "2"
    assert (
        state.attributes["to"],
        state.attributes["in_days"],
        state.attributes["rows"],
    ) == (
        "Cabin",
        0,
        ["Tripod", "Charger"],
    )


@pytest.mark.parametrize(("in_days", "want"), [(2, "0"), (None, "2")])
async def test_bring_another_day(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    contract: dict[str, Any],
    config_entry: MockConfigEntry,
    in_days: int | None,
    want: str,
) -> None:
    bring = {**contract["status"]["bring"], "in_days": in_days}
    mock_reads(aioclient_mock, contract, status=with_status(contract, bring=bring))
    await setup_entry(hass, config_entry)
    assert hass.states.get("sensor.logger_bring_today").state == want


async def test_no_way_to_go(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    contract: dict[str, Any],
    config_entry: MockConfigEntry,
) -> None:
    mock_reads(aioclient_mock, contract, status=with_status(contract, bring=None))
    await setup_entry(hass, config_entry)
    assert hass.states.get("sensor.logger_bring_today").state == STATE_UNKNOWN


# ── the activities ──


async def test_one_sensor_and_one_switch_per_activity(
    hass: HomeAssistant, logger_api: AiohttpClientMocker, config_entry: MockConfigEntry
) -> None:
    await setup_entry(hass, config_entry)
    registry = er.async_get(hass)
    drawing = hass.states.get("sensor.logger_drawing")
    assert drawing.state == "110"
    assert drawing.attributes["unit_of_measurement"] == "min"
    assert drawing.attributes["icon"] == "mdi:pencil"
    assert {
        k: drawing.attributes[k]
        for k in ("id", "week", "words", "goal_min", "running", "clock")
    } == {
        "id": 1,
        "week": 150,
        "words": "2 h 30 of 5 h",
        "goal_min": 300,
        "running": True,
        "clock": "0:30",
    }
    guitar = hass.states.get("sensor.logger_guitar")
    assert (guitar.state, guitar.attributes["icon"], guitar.attributes["clock"]) == (
        STATE_UNKNOWN,
        ACTIVITY_ICON,
        None,
    )
    assert hass.states.get("switch.logger_drawing").state == STATE_ON
    assert hass.states.get("switch.logger_guitar").state == STATE_OFF
    for entity_id, key in (("sensor.logger_drawing", 1), ("switch.logger_guitar", 2)):
        assert (
            registry.async_get(entity_id).unique_id
            == f"{config_entry.unique_id}_activity_{key}"
        )


async def test_switch_starts_and_stops(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    contract: dict[str, Any],
    config_entry: MockConfigEntry,
) -> None:
    mock_reads(aioclient_mock, contract)
    aioclient_mock.post(
        f"{API}/sessions/start", status=201, json=contract["session_start"]["201"]
    )
    aioclient_mock.post(f"{API}/sessions/stop", json=contract["session_stop"]["200"])
    await setup_entry(hass, config_entry)
    events = async_capture_events(hass, EVENT_FIRED)

    await switch(hass, "switch.logger_guitar", True)
    await switch(hass, "switch.logger_drawing", False)
    await switch(hass, "switch.logger_drawing", True)  # it runs: nothing sent
    await switch(hass, "switch.logger_guitar", False)  # it doesn't: nothing sent
    await hass.async_block_till_done()

    [started] = bodies(aioclient_mock, "post", "/sessions/start")
    assert started == {
        "activity": 2,
        "uid": started["uid"],
        "source": "ha",
        "tz": hass.config.time_zone,
    }
    assert UUID(started["uid"]).version == 4
    assert bodies(aioclient_mock, "post", "/sessions/stop") == [
        {**contract["session_stop"]["request"], "tz": hass.config.time_zone}
    ]
    assert [e.data["words"] for e in events] == [
        "Drawing · from 19:30",
        "Drawing · 30 min",
    ]


async def test_activities_follow_logger(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    contract: dict[str, Any],
    config_entry: MockConfigEntry,
) -> None:
    mock_reads(aioclient_mock, contract)
    await setup_entry(hass, config_entry)
    coordinator = config_entry.runtime_data
    sessions = contract["status"]["sessions"]
    aioclient_mock.clear_requests()
    mock_reads(
        aioclient_mock,
        contract,
        status=with_status(
            contract, sessions={**sessions, "rows": sessions["rows"][:1]}
        ),
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("switch.logger_guitar") is None
    assert hass.states.get("sensor.logger_guitar") is None
    assert hass.states.get("switch.logger_drawing").state == STATE_ON


async def test_a_server_without_sessions(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    contract: dict[str, Any],
    config_entry: MockConfigEntry,
) -> None:
    status = {
        k: v
        for k, v in contract["status"].items()
        if k not in ("sessions", "routines", "cook", "bring")
    }
    mock_reads(aioclient_mock, contract, status=status)
    await setup_entry(hass, config_entry)
    assert hass.states.get("switch.logger_drawing") is None
    assert hass.states.get("sensor.logger_routine").state == STATE_UNKNOWN


def test_activity_icons() -> None:
    assert activity_icon("guitar") == "mdi:guitar-acoustic"
    assert activity_icon("nope") == ACTIVITY_ICON
    assert activity_icon(None) == ACTIVITY_ICON
