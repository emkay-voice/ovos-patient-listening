# Copyright 2026 emkay-voice
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Patient listening: hear an answer that takes its time, without the wake word.

On an ordinary OpenVoiceOS the microphone listens for the wake word, and a
question (``get_response``, ``expect_response``) opens it once for a few
seconds. A child working out a sum, or a player thinking about a move, is too
late – and has to say the wake word before the answer.

OpenVoiceOS has the answer itself: the listener's modes (ovos-dinkum-listener,
and Emkay's listener the same – ``wakeword``, ``hybrid``, ``continuous``,
``sleeping``). In ``hybrid`` it listens on without the wake word for about
10 seconds after a question, and a skill becoming active again
(``activate()``, which says ``intent.service.skills.activated``) starts the 10
seconds again. So while a skill waits for an answer it:

1. asks the listener's mode (``recognizer_loop:state.get`` →
   ``recognizer_loop:state`` {mode, state}),
2. on ``wakeword`` remembers that and asks for ``hybrid``
   (``recognizer_loop:state.set`` {"mode": "hybrid"}),
3. makes itself active now and then while it waits,
4. puts the mode back as it was when the answer comes, or the time is up.

A listener already on ``hybrid`` or ``continuous`` is left as it is; one
that doesn't answer ``recognizer_loop:state.get`` (no modes) gets
``mycroft.mic.listen`` now and then instead. ``sleeping`` is left alone.

And it is patient: after a while it says "take your time", later "are you
still there?", and after that it stops listening without the wake word and
waits quietly. How long is a setting (``answer_seconds``).

Two ways to use it, both from :class:`PatientListening` mixed into a skill:

* a skill that blocks while it waits (a lesson, a quiz question):
  :meth:`~PatientListening.wait_listening` with something to wait on,
  between :meth:`~PatientListening.listen_on` and
  :meth:`~PatientListening.listen_as_before`;
* a skill whose turns come by converse (a board game, an adventure): after
  speaking with ``expect_response=True`` it calls
  :meth:`~PatientListening.wait_patiently`, when an answer comes
  :meth:`~PatientListening.answered`, and when the game ends
  :meth:`~PatientListening.done_waiting`.

Not while music plays: in hybrid mode the listener hears everything, and a
band would be heard as words. Skills with music use it for their questions
only, and the wake word during the music.
"""
from __future__ import annotations

import math
import queue
import random
import threading
from pathlib import Path
from typing import Any, Callable, Optional

from ovos_bus_client.message import Message

try:
    from ovos_bus_client.message import dig_for_message
except ImportError:  # older ovos-bus-client
    def dig_for_message():
        return None

__all__ = ["PatientListening", "NOTHING", "line"]

#: What ``until`` in :meth:`PatientListening.wait_listening` returns when
#: nothing has come yet.
NOTHING = object()

LOCALE = Path(__file__).parent / "locale"

#: The listener's modes that already listen without the wake word.
LISTENS_ON = ("hybrid", "continuous")

#: Name of the scheduled event that keeps a converse skill listening.
TICK = "patient_listening.tick"

#: The reminders, one per silent round, before waiting quietly.
REMINDERS = ("take_your_time", "still_there")


def _lang_dir(lang: Optional[str]) -> Optional[Path]:
    """This library's locale folder for ``lang``: the same language and
    country, else the same language, else English."""
    if not LOCALE.is_dir():
        return None
    folders = {d.name.lower(): d for d in LOCALE.iterdir() if d.is_dir()}
    want = (lang or "en-us").lower().replace("_", "-")
    if want in folders:
        return folders[want]
    for name, folder in sorted(folders.items()):
        if name.split("-")[0] == want.split("-")[0]:
            return folder
    return folders.get("en-us")


def line(name: str, lang: Optional[str] = None) -> str:
    """One of the lines of this library's ``<name>.dialog`` in ``lang``
    ("" when there is none)."""
    folder = _lang_dir(lang)
    path = folder / f"{name}.dialog" if folder else None
    if not path or not path.is_file():
        return ""
    lines = [s.strip() for s in path.read_text(encoding="utf-8").splitlines()
             if s.strip() and not s.lstrip().startswith("#")]
    return random.choice(lines) if lines else ""


class PatientListening:
    """Mixed into an OpenVoiceOS skill (OVOSSkill or ConversationalSkill).

    The class attributes are the defaults; a skill may set its own, and the
    skill's settings (``settingsmeta.json`` / ``controlpanel.json``) with the
    same names win, so they can be changed in the control panel."""

    #: Seconds of quiet before each reminder ("take your time", "are you still
    #: there?") and before waiting quietly.
    answer_seconds: float = 60
    #: While waiting: active again this often – within hybrid's 10 seconds.
    listen_every: float = 6

    # ---- state ---------------------------------------------------------------

    def _pl(self) -> dict:
        st = self.__dict__.get("_patient_listening")
        if st is None:
            st = self.__dict__["_patient_listening"] = {
                "on": None,          # None: not asked; True: listens without the wake word
                "before": None,      # the mode to put back
                "fallback": False,   # no modes: mycroft.mic.listen instead
                "message": None,     # the message the wait belongs to (its session)
                "waiting": False,    # a converse skill waits for an answer
                "waited": 0.0,
                "round": 0,
                "remind": True,
                "reminders": len(REMINDERS),
                "asking": False,     # get_response waits: it ends the wait itself
            }
        return st

    def _pl_setting(self, key: str) -> float:
        default = getattr(self, key)
        try:
            return float((getattr(self, "settings", None) or {}).get(key, default))
        except (TypeError, ValueError):
            return float(default)

    def _pl_message(self, msg_type: str, data: Optional[dict] = None) -> Message:
        """A message for the session the wait belongs to (a satellite's own,
        through HiveMind), or a plain one."""
        source = self._pl().get("message") or dig_for_message()
        if source is not None:
            try:
                return source.forward(msg_type, data or {})
            except Exception:
                pass
        return Message(msg_type, data or {})

    # ---- the listener's mode ---------------------------------------------------

    def listen_on(self, message: Optional[Message] = None) -> bool:
        """Listening without the wake word while the skill waits, if the
        listener can. True when it does. Asks the listener only once until
        :meth:`listen_as_before`."""
        st = self._pl()
        if message is not None or st["message"] is None:
            st["message"] = message or dig_for_message()
        if st["on"] is not None:
            return st["on"]
        try:
            reply = self.bus.wait_for_response(self._pl_message("recognizer_loop:state.get"),
                                               "recognizer_loop:state", timeout=1)
        except Exception:
            reply = None
        mode = (reply.data or {}).get("mode") if reply is not None else None
        st["before"], st["fallback"] = None, mode is None
        if mode is None or mode == "sleeping":
            st["on"] = False                    # no modes, or asleep: left alone
        elif mode in LISTENS_ON:
            st["on"] = True                     # it already listens on
        else:
            self.bus.emit(self._pl_message("recognizer_loop:state.set", {"mode": "hybrid"}))
            st["before"], st["on"] = mode, True
        return st["on"]

    def keep_listening(self):
        """Active again, so hybrid's 10 seconds start again – and, on a
        listener without modes, the microphone opened once more."""
        try:
            self.activate()
        except Exception:
            pass
        if self._pl()["fallback"]:
            try:
                self.bus.emit(self._pl_message("mycroft.mic.listen"))
            except Exception:
                pass

    def listen_as_before(self):
        """Put the listener's mode back as it was before :meth:`listen_on`."""
        st = self._pl()
        before = st["before"]
        st.update(on=None, before=None, fallback=False)
        if before:
            try:
                self.bus.emit(self._pl_message("recognizer_loop:state.set", {"mode": before}))
            except Exception:
                pass

    # ---- the reminders -----------------------------------------------------------

    def patience_line(self, name: str) -> str:
        """The skill's own ``<name>.dialog`` if it has one, else this library's."""
        renderer = getattr(self, "dialog_renderer", None)
        try:
            if renderer is not None and name in (getattr(renderer, "templates", None) or {}):
                return renderer.render(name)
        except Exception:
            pass
        return line(name, getattr(self, "lang", None))

    def _pl_say(self, name: str):
        said = self.patience_line(name)
        if said:
            try:
                self.speak(said, wait=True)
            except TypeError:                 # an older speak() without wait
                self.speak(said)

    # ---- a skill that waits for its answer -----------------------------------------

    def wait_listening(self, until: Callable[[float], Any], seconds: Optional[float] = None,
                       still: Optional[Callable[[], bool]] = None) -> Any:
        """Wait up to ``seconds`` (``answer_seconds``) for an answer, keeping
        the listener listening every ``listen_every`` seconds.

        ``until(timeout)`` waits at most ``timeout`` seconds and returns the
        answer, or :data:`NOTHING` (or raises ``queue.Empty``) when none came.
        ``still()``, if given, is asked between the waits: False ends the wait
        (the skill was stopped). Returns the answer or :data:`NOTHING`."""
        total = self._pl_setting("answer_seconds") if seconds is None else float(seconds)
        every = max(3.0, self._pl_setting("listen_every"))
        waited = 0.0
        while waited < total:
            chunk = min(every, total - waited)
            try:
                got = until(chunk)
            except queue.Empty:
                got = NOTHING
            if got is not NOTHING:
                return got
            waited += chunk
            if still is not None and not still():
                return NOTHING
            if waited < total:
                self.keep_listening()
        return NOTHING

    def wait_with_reminders(self, until: Callable[[float], Any], reminders: int = 2,
                            still: Optional[Callable[[], bool]] = None) -> Any:
        """:meth:`wait_listening`, and after each quiet ``answer_seconds`` a
        reminder – "take your time", then "are you still there?" – up to
        ``reminders`` of them. Returns the answer or :data:`NOTHING`."""
        for n in range(max(0, reminders) + 1):
            got = self.wait_listening(until, still=still)
            if got is not NOTHING or (still is not None and not still()):
                return got
            if n < min(reminders, len(REMINDERS)):
                self._pl_say(REMINDERS[n])
                self.keep_listening()
        return NOTHING

    # ---- a skill whose answers come by converse --------------------------------------

    def wait_patiently(self, remind: bool = True, listen: bool = True, message: Optional[Message] = None):
        """Call after asking (``speak(..., expect_response=True)``): listen
        without the wake word until :meth:`answered`, with the reminders after
        each quiet ``answer_seconds`` (unless ``remind`` is False), and after
        them wait quietly – the wake word again. Uses the skill's scheduler.

        ``listen=False``: only the reminders, with the wake word – for a skill
        playing music on a device that would hear it (no echo cancellation)."""
        st = self._pl()
        if listen:
            self.listen_on(message)
        else:
            self.listen_as_before()
        st.update(waiting=True, waited=0.0, round=0, remind=remind, reminders=len(REMINDERS), asking=False)
        try:
            self.activate()                   # what is said comes to converse first
        except Exception:
            pass
        self._pl_next_tick()

    def ask_patiently(self, dialog: str = "", data: Optional[dict] = None, reminders: int = 2,
                      **kwargs) -> Optional[str]:
        """``get_response()``, patiently: listening without the wake word while
        it waits, "take your time" and "are you still there?" after each quiet
        ``answer_seconds`` (up to ``reminders``), and the listener's mode as
        before afterwards. get_response waits about ``answer_seconds`` times
        (reminders + 1) in all. Other keyword arguments go to get_response."""
        st = self._pl()
        try:
            per_try = float(self.config_core.get("skills", {}).get("get_response_timeout", 20))
        except Exception:
            per_try = 20.0
        total = self._pl_setting("answer_seconds") * (max(0, reminders) + 1)
        kwargs.setdefault("num_retries", max(1, math.ceil(total / max(per_try, 1.0))))
        self.listen_on()
        st.update(waiting=True, waited=0.0, round=0, remind=reminders > 0,
                  reminders=min(max(0, reminders), len(REMINDERS)), asking=True)
        self._pl_next_tick()
        try:
            if data is not None:
                kwargs["data"] = data
            return self.get_response(dialog, **kwargs)
        finally:
            self.answered()
            self.listen_as_before()

    def answered(self):
        """An answer came: stop the reminders (the listening mode stays, for
        the next question)."""
        self._pl()["waiting"] = False
        try:
            self.cancel_scheduled_event(TICK)
        except Exception:
            pass

    def done_waiting(self):
        """No more questions (the game ended, or was stopped): no reminders,
        and the listener's mode as it was."""
        self.answered()
        self.listen_as_before()

    def _pl_next_tick(self):
        try:
            self.cancel_scheduled_event(TICK)
        except Exception:
            pass
        try:
            self.schedule_event(self._pl_tick, max(3.0, self._pl_setting("listen_every")), name=TICK)
        except Exception as e:  # no scheduler: only the question's own listening
            log = getattr(self, "log", None)
            if log is not None:
                log.debug(f"patient listening: no scheduler: {e}")

    def _pl_tick(self, message=None):
        st = self._pl()
        if not st["waiting"]:
            return
        st["waited"] += max(3.0, self._pl_setting("listen_every"))
        if st["waited"] >= self._pl_setting("answer_seconds"):
            st["waited"] = 0.0
            st["round"] += 1
            if st["round"] > st["reminders"]:
                if st["asking"]:              # get_response gives up by itself
                    st["waiting"] = False
                    return
                if st["remind"]:
                    self._pl_say("waiting")
                self.done_waiting()
                return
            if st["remind"]:
                self._pl_say(REMINDERS[st["round"] - 1])
        self.keep_listening()
        self._pl_next_tick()
