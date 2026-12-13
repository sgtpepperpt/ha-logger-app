"""Tests for the Assist responses."""

from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from custom_components.logger_app import speech

from .conftest import CONTRACT

LONDON = ZoneInfo("Europe/London")
EAGER = CONTRACT["command_parse"]["eager"]
RAN = CONTRACT["command_run"]["201"]


@pytest.mark.parametrize(
    ("code", "lang"),
    [
        ("pt", "pt"),
        ("pt-PT", "pt"),
        ("pt_BR", "pt"),
        ("en", "en"),
        ("en-GB", "en"),
        (None, "en"),
        ("de", "en"),
    ],
)
def test_language(code: str | None, lang: str) -> None:
    assert speech.language(code) == lang


def test_done_english_is_loggers_words_portuguese_is_built() -> None:
    assert speech.done("en", EAGER, RAN) == "Logged Café 1 chávena"
    assert speech.done("pt", EAGER, RAN) == "Registado: Café 1 chávena."


@pytest.mark.parametrize(
    ("cents", "pt"),
    [
        (3000, "Dinheiro contado: 30 euros."),
        (100, "Dinheiro contado: 1 euro."),
        (3050, "Dinheiro contado: 30 euros e 50 cêntimos."),
        (1, "Dinheiro contado: 1 cêntimo."),
        (0, "Dinheiro contado: 0 euros."),
    ],
)
def test_done_the_cash_counted(cents: int, pt: str) -> None:
    said = deepcopy(CONTRACT["command_parse"]["count"])
    said["fields"]["amount_cents"] = cents
    ran = {"words": "Counted €30.00 · it matches"}
    assert speech.done("pt", said, ran) == pt
    assert speech.done("en", said, ran) == "Counted €30.00, it matches"


def reading(
    intent: str, head: str, title: str, parts: list[str] | None = None
) -> dict[str, Any]:
    return {"intent": intent, "head": head, "title": title, "parts": parts or []}


@pytest.mark.parametrize(
    ("said", "answer", "words"),
    [
        (reading("food", "Plan", "Café 1 chávena"), {}, "Planeado: Café 1 chávena."),
        (
            reading("food", "Log", "Almonds 40.5 g"),
            {},
            "Registado: Almonds 40,5 g.",
        ),
        (reading("meds", "Took", "Magnesium"), {}, "Tomado: Magnesium."),
        (reading("meds", "Done", "Floss"), {}, "Feito: Floss."),
        (reading("shopping", "Buy", "Leite"), {}, "Na lista de compras: Leite."),
        (
            reading("shopping", "Buy", "Leite"),
            {"queued": True},
            "Na lista de compras, quando sincronizar: Leite.",
        ),
        (
            reading("task", "Add task", "ligar à mãe"),
            {},
            "Tarefa adicionada: ligar à mãe.",
        ),
        (reading("diary", "Diary", "dormi mal"), {}, "Nota guardada."),
        (reading("body", "Weight", "72.4 kg"), {}, "Peso registado: 72,4 quilos."),
        (
            reading("temperature", "Temperature", "38.2 °C"),
            {},
            "Temperatura registada: 38,2 graus.",
        ),
        (
            reading("pressure", "Pressure", "120/80", ["pulse 65", "now"]),
            {},
            "Tensão registada: 120 por 80, pulso 65.",
        ),
        (
            reading("symptom", "Check in", f"Tosse {speech.TIMES}1"),
            {},
            "Registado: Tosse 1.",
        ),
        (reading("money", "Spend €1.20", "Café"), {}, "Registado: Café, 1,20 euros."),
        (reading("water", "Drink", "Água"), {"words": "Drank Água"}, "Drank Água"),
    ],
)
def test_done_portuguese_per_intent(
    said: dict[str, Any], answer: dict[str, Any], words: str
) -> None:
    assert speech.done("pt", said, answer) == words


@pytest.mark.parametrize("intent", ["note", "diary"])
def test_done_a_note_sounds_the_same_from_a_new_and_an_old_server(intent: str) -> None:
    said = reading(intent, "Note", "dormi mal")
    ran = {"words": "Noted"}
    assert speech.done("pt", said, ran) == "Nota guardada."
    assert speech.done("en", said, ran) == "Noted"


def test_nothing_written_words() -> None:
    needs = CONTRACT["command_parse"]["needs"]
    assert (
        speech.needs("pt", needs["needs"])
        == "Diz outra vez com a quantidade. Não registei nada."
    )
    assert (
        speech.needs("en", needs["needs"])
        == "Say it again with the amount. Nothing written."
    )
    warned = CONTRACT["command_parse"]["warning"]["warning"]
    assert speech.warning("en", warned) == f"{warned}. Nothing written."
    assert speech.unsure("pt", {"title": "banana com canela"}) == (
        "Não tenho a certeza: banana com canela? Não registei nada. Diz o nome completo."
    )
    assert (
        speech.unsure("en", {"title": ""})
        == "Not sure what to do with that. Nothing written."
    )
    assert speech.refused("pt", "Pick a list.") == "O Logger recusou: Pick a list."


@pytest.mark.parametrize(
    ("left_bank", "left", "pt", "en"),
    [
        (271, 383, "Restam-te 271 calorias hoje.", "271 calories left today."),
        (
            -45,
            67,
            "Já usaste 45 calorias do bónus hoje.",
            "45 calories into your bonus today.",
        ),
        (
            -112,
            0,
            "Já usaste 112 calorias do bónus hoje.",
            "112 calories into your bonus today.",
        ),
        (-195, -83, "Passaste 83 calorias hoje.", "83 calories over today."),
        (-40, -40, "Passaste 40 calorias hoje.", "40 calories over today."),
        (0, 112, "Estás no objetivo de hoje.", "Right on today's goal."),
        (None, None, "Hoje não há objetivo de calorias.", "No calorie goal today."),
    ],
)
def test_left(left_bank: int | None, left: int | None, pt: str, en: str) -> None:
    status = deepcopy(CONTRACT["status"])
    status["food"] |= {"left_bank": left_bank, "left": left, "free": left_bank}
    assert (speech.free("pt", status), speech.free("en", status)) == (pt, en)
    assert speech.free("en", {}) == "No calorie goal today."


@pytest.mark.parametrize(
    ("left", "pt", "en"),
    [
        (447, "Restam-te 447 calorias hoje.", "447 calories left today."),
        (-120, "Passaste 120 calorias hoje.", "120 calories over today."),
        (0, "Estás no objetivo de hoje.", "Right on today's goal."),
        (None, "Hoje não há objetivo de calorias.", "No calorie goal today."),
    ],
)
def test_left_from_an_older_logger(left: int | None, pt: str, en: str) -> None:
    status = deepcopy(CONTRACT["status"])
    del status["food"]["left_bank"]
    status["food"] |= {"left": left, "free": left}
    assert (speech.free("pt", status), speech.free("en", status)) == (pt, en)


def test_left_falls_back_to_free() -> None:
    status = deepcopy(CONTRACT["status"])
    del status["food"]["left_bank"]
    del status["food"]["left"]
    assert speech.free("en", status) == "75 calories left today."
    status["food"]["left"] = None
    assert speech.free("pt", status) == "Restam-te 75 calorias hoje."


def test_due_from_status() -> None:
    status = CONTRACT["status"]
    assert speech.due("en", status, LONDON) == (
        "Overdue: Omega-3. Due now: Vitamin D and Stretch. Tasks: 1 overdue and 1 today."
    )
    assert speech.due("pt", status, LONDON) == (
        "Em atraso: Omega-3. Para agora: Vitamin D e Stretch. Tarefas: 1 em atraso e 1 para hoje."
    )


def test_due_nothing_owed_says_the_next_dose() -> None:
    status = deepcopy(CONTRACT["status"])
    for half in ("medication", "care"):
        status[half]["overdue"] = []
        status[half]["due"] = []
    status["tasks"] = None
    assert speech.due("pt", status, LONDON) == "A seguir: Magnesium às 21:00."
    status["medication"]["next"] = None
    assert speech.due("en", status, LONDON) == "Nothing due right now."


def test_join_says_how_many_more() -> None:
    names = ["A", "B", "C", "D", "E", "F"]
    assert speech.join("en", names) == "A, B, C, D and 2 more"
    assert speech.join("pt", ["A", "B"]) == "A e B"


def test_next_task() -> None:
    status = CONTRACT["status"]
    same_day = datetime(2026, 10, 25, 13, 30, tzinfo=UTC)
    assert speech.next_task("en", status, LONDON, now=same_day) == (
        "Next task: Call the clinic, at 11:30, overdue."
    )
    next_day = datetime(2026, 10, 26, 9, 0, tzinfo=UTC)
    assert speech.next_task("pt", status, LONDON, now=next_day) == (
        "Próxima tarefa: Call the clinic, em atraso."
    )
    assert speech.next_task("en", status, LONDON, "Home", now=same_day).startswith(
        "Next task: Call the clinic"
    )
    assert speech.next_task("pt", status, LONDON, "deliveries", now=same_day) == (
        "Não há tarefas para hoje na lista deliveries."
    )
    rows = [r for r in status["tasks"]["rows"] if not r.get("overdue")]
    later = {**status, "tasks": {**status["tasks"], "rows": rows}}
    assert speech.next_task("en", later, LONDON, now=same_day) == (
        "Next task: Water the plants, today."
    )
    assert speech.next_task("en", {**status, "tasks": None}, LONDON) == (
        "Tasks aren't connected in Logger."
    )
