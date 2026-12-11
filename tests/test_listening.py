import json
import queue
import threading
from pathlib import Path

import pytest
from ovos_bus_client.message import Message
from ovos_utils.fakebus import FakeBus

from ovos_patient_listening import NOTHING, PatientListening, line, phrases, said_any, LOCALE

LANGS = json.loads((Path(__file__).parent / "languages.json").read_text())["languages"]


class Skill(PatientListening):
    """Just enough of an OVOS skill."""
    answer_seconds = 9
    listen_every = 3

    def __init__(self, bus):
        self.bus, self.settings, self.lang = bus, {}, "da-DK"
        self.spoken, self.activated, self.scheduled = [], 0, {}

    def activate(self):
        self.activated += 1

    def speak(self, text, wait=False):
        self.spoken.append(text)

    def schedule_event(self, handler, when, name=None):
        self.scheduled[name] = (handler, when)

    def cancel_scheduled_event(self, name):
        self.scheduled.pop(name, None)

    def tick(self):
        handler, _ = self.scheduled.pop("patient_listening.tick")
        handler()


def listener(bus, mode):
    sent = []
    if mode is not None:
        bus.on("recognizer_loop:state.get",
               lambda m: bus.emit(m.reply("recognizer_loop:state", {"mode": mode, "state": "wait_ww"})))
    bus.on("recognizer_loop:state.set", lambda m: sent.append(m.data["mode"]))
    opened = []
    bus.on("mycroft.mic.listen", lambda m: opened.append(1))
    return sent, opened


@pytest.fixture
def bus():
    return FakeBus()


@pytest.fixture(autouse=True)
def no_learners(tmp_path, monkeypatch):
    """No ovos-teacher-core learners of the machine the tests run on."""
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    return tmp_path


def test_wakeword_becomes_hybrid_and_back(bus):
    sent, _ = listener(bus, "wakeword")
    s = Skill(bus)
    assert s.listen_on() is True and sent == ["hybrid"]
    assert s.listen_on() is True and sent == ["hybrid"]       # asked once only
    s.listen_as_before()
    assert sent == ["hybrid", "wakeword"]


@pytest.mark.parametrize("mode", ["hybrid", "continuous"])
def test_a_listener_that_listens_on_is_left_alone(bus, mode):
    sent, _ = listener(bus, mode)
    s = Skill(bus)
    assert s.listen_on() is True
    s.listen_as_before()
    assert sent == []


def test_sleeping_is_left_alone(bus):
    sent, opened = listener(bus, "sleeping")
    s = Skill(bus)
    assert s.listen_on() is False
    s.keep_listening()
    assert sent == [] and opened == []


def test_without_modes_the_microphone_is_opened_again(bus):
    sent, opened = listener(bus, None)
    s = Skill(bus)
    assert s.listen_on() is False
    s.keep_listening()
    assert opened == [1] and s.activated == 1 and sent == []


def test_a_late_answer_is_waited_for(bus):
    listener(bus, "wakeword")
    s = Skill(bus)
    s.listen_on()
    heard = queue.Queue()
    threading.Timer(4, lambda: heard.put("e4")).start()
    assert s.wait_listening(lambda t: heard.get(timeout=t)) == "e4"
    assert s.activated == 1                                  # after 3 seconds


def test_the_setting_wins(bus):
    s = Skill(bus)
    s.settings["answer_seconds"] = 3
    assert s.wait_listening(lambda t: NOTHING) is NOTHING and s.activated == 0


def test_reminders_then_nothing(bus, monkeypatch):
    s = Skill(bus)
    monkeypatch.setattr(s, "wait_listening", lambda until, still=None: NOTHING)
    assert s.wait_with_reminders(lambda t: NOTHING) is NOTHING
    assert s.spoken[0] in line_all("take_your_time", "da-DK")
    assert s.spoken[1] in line_all("still_there", "da-DK") and len(s.spoken) == 2


def test_no_reminders_for_a_yes_or_no(bus, monkeypatch):
    s = Skill(bus)
    monkeypatch.setattr(s, "wait_listening", lambda until, still=None: NOTHING)
    s.wait_with_reminders(lambda t: NOTHING, reminders=0)
    assert s.spoken == []


def test_a_converse_skill_is_reminded_then_waits_quietly(bus):
    sent, _ = listener(bus, "wakeword")
    s = Skill(bus)
    s.wait_patiently()
    assert sent == ["hybrid"] and s.activated == 1
    for _ in range(3):                                       # 9 quiet seconds
        s.tick()
    assert s.spoken == [s.spoken[0]] and s.spoken[0] in line_all("take_your_time", "da-DK")
    for _ in range(3):
        s.tick()
    assert s.spoken[1] in line_all("still_there", "da-DK")
    for _ in range(3):
        s.tick()
    assert s.spoken[2] in line_all("waiting", "da-DK")
    assert sent == ["hybrid", "wakeword"] and not s.scheduled  # the wake word again


def test_an_answer_stops_the_reminders_and_keeps_the_mode(bus):
    sent, _ = listener(bus, "wakeword")
    s = Skill(bus)
    s.wait_patiently()
    s.tick()
    s.answered()
    assert not s.scheduled and sent == ["hybrid"]
    s.wait_patiently()                                       # the next question
    assert sent == ["hybrid"]
    s.done_waiting()
    assert sent == ["hybrid", "wakeword"]


def test_quiet_waiting_without_reminders(bus):
    listener(bus, "wakeword")
    s = Skill(bus)
    s.wait_patiently(remind=False)
    for _ in range(9):
        s.tick()
    assert s.spoken == [] and not s.scheduled


def test_the_skills_own_line_wins(bus):
    class Renderer:
        templates = {"take_your_time": ["x"]}

        def render(self, name):
            return "Tænk over dit træk."
    s = Skill(bus)
    s.dialog_renderer = Renderer()
    assert s.patience_line("take_your_time") == "Tænk over dit træk."
    assert s.patience_line("still_there") in line_all("still_there", "da-DK")


def test_language_falls_back():
    assert line("waiting", "da-dk") in line_all("waiting", "da-DK")
    assert line("waiting", "pt") in line_all("waiting", "pt-BR") + line_all("waiting", "pt-PT")
    assert line("waiting", "xx-YY") in line_all("waiting", "en-US")


@pytest.mark.parametrize("lang", LANGS)
def test_every_emkay_language(lang):
    for name in ("take_your_time", "still_there", "waiting", "break_start", "break_back"):
        assert line_all(name, lang), f"{lang}/{name}.dialog"
    for name in ("pause", "ready"):
        assert phrases(name, lang), f"{lang}/{name}.voc"


def line_all(name, lang):
    path = LOCALE / lang / f"{name}.dialog"
    return [s.strip() for s in path.read_text(encoding="utf-8").splitlines() if s.strip()] if path.is_file() else []


def test_get_response_patiently(bus):
    sent, _ = listener(bus, "wakeword")
    s = Skill(bus)
    s.config_core = {"skills": {"get_response_timeout": 20}}
    asked = {}

    def get_response(dialog, data=None, **kw):
        asked.update(kw, dialog=dialog)
        assert sent == ["hybrid"]
        for _ in range(9):                                   # 27 quiet seconds
            if "patient_listening.tick" in s.scheduled:
                s.tick()
        return "a cat"
    s.get_response = get_response
    assert s.ask_patiently("which") == "a cat"
    assert asked["num_retries"] == 2 and asked["dialog"] == "which"   # 3 x 9 s / 20 s
    assert len(s.spoken) == 2                                # take your time, still there – no "waiting"
    assert sent == ["hybrid", "wakeword"] and not s.scheduled


def test_reminders_only_with_the_wake_word(bus):
    sent, opened = listener(bus, "wakeword")
    s = Skill(bus)
    s.wait_patiently(listen=False)
    for _ in range(3):
        s.tick()
    assert sent == [] and opened == [] and len(s.spoken) == 1


# ---- a break -------------------------------------------------------------------

def test_break_words():
    assert said_any("Jeg har brug for en pause", "pause", "da-DK")
    assert said_any("I need a break!", "pause", "en-US")
    assert not said_any("flyt den røde brik", "pause", "da-DK")
    assert said_any("Klar!", "ready", "da-DK")
    assert said_any("je suis pret", "ready", "fr-FR")        # without the accent too
    assert not said_any("klarer du den", "ready", "da-DK")   # whole words only


def test_a_break_in_a_game(bus):
    sent, _ = listener(bus, "wakeword")
    s = Skill(bus)
    s.wait_patiently()
    s.answered()                                             # converse took a turn
    assert s.break_turn("jeg har brug for en pause") == "break"
    assert s.on_break and sent == ["hybrid"] and "klar" in s.spoken[-1]
    for _ in range(10):                                      # 30 quiet seconds: no reminders
        s.tick()
    assert len(s.spoken) == 1
    s.answered()
    assert s.break_turn("hvem skal slå nu") == "waiting"     # table talk is let be
    assert s.on_break and "patient_listening.tick" in s.scheduled
    s.answered()
    assert s.break_turn("klar") == "back" and not s.on_break
    assert s.spoken[-1] == "Godt. Vi fortsætter."
    assert s.break_turn("seks") is None


def test_a_long_quiet_break_waits_for_the_wake_word(bus):
    sent, _ = listener(bus, "wakeword")
    s = Skill(bus)
    s.break_seconds = 12
    s.take_break()
    for _ in range(4):
        s.tick()
    assert sent == ["hybrid", "wakeword"] and s.on_break and not s.scheduled
    assert s.break_turn("hvad sagde du") == "waiting" and not s.scheduled
    assert s.break_turn("klar") == "back"


def test_a_break_with_music_keeps_the_wake_word(bus):
    sent, _ = listener(bus, "wakeword")
    s = Skill(bus)
    assert s.break_turn("pause", listen=False) == "break"
    assert sent == [] and s.on_break


def test_done_waiting_ends_a_break(bus):
    listener(bus, "wakeword")
    s = Skill(bus)
    s.take_break()
    s.done_waiting()
    assert not s.on_break


def test_a_break_while_a_question_waits(bus, monkeypatch):
    listener(bus, "wakeword")
    s = Skill(bus)
    heard = queue.Queue()
    for said in ("jeg har brug for en pause", "hvad er klokken", "klar", "12"):
        heard.put(said)
    monkeypatch.setattr(s, "keep_listening", lambda: None)
    got = s.wait_with_reminders(lambda t: heard.get(timeout=0.01))
    assert got == "12"
    assert "klar" in s.spoken[0] and s.spoken[1] == "Godt. Vi fortsætter."


# ---- calm mode -----------------------------------------------------------------

def test_calm_mode_gives_more_time(bus, no_learners):
    s = Skill(bus)
    assert s.thinking_seconds() == 9
    folder = no_learners / "ovos-teacher-core"
    folder.mkdir()
    (folder / "learners.json").write_text(json.dumps(
        {"current": "sofie", "learners": {"sofie": {"name": "Sofie", "calm": True}}}))
    assert s.calm_now() and s.thinking_seconds() == 13.5
    s.settings["calm"] = False                               # the skill's own setting wins
    assert s.thinking_seconds() == 9


def test_calm_mode_in_the_reminders(bus, no_learners):
    listener(bus, "wakeword")
    s = Skill(bus)
    s.settings["calm"] = True
    s.wait_patiently()
    for _ in range(4):                                       # 12 s: not yet 13.5
        s.tick()
    assert s.spoken == []
    s.tick()
    assert len(s.spoken) == 1
