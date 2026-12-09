# <img src='https://raw.githubusercontent.com/emkay-voice/ovos-patient-listening/main/icon.png' card_color='#546E7A' width='50' height='50' style='vertical-align:bottom'/> Patient listening

A small library for OpenVoiceOS skills that wait for an answer: a child working
out a sum, a player thinking about the next move. The answer is heard when it
comes – without the wake word – and the skill is kind about the wait. Made for
[Emkay](https://emkay.ai), works on any OpenVoiceOS.

## Why

On an ordinary OpenVoiceOS the microphone listens for the wake word, and a
question (`get_response`, `expect_response`) opens it once, for a few seconds.
Whoever needs longer has to say "hey Mycroft" before the answer. In a game of
chess or a maths lesson that is every answer.

## How – the OVOS way

It uses the listener's own modes (ovos-dinkum-listener; Emkay's listener does
the same): `wakeword`, `hybrid`, `continuous` and `sleeping`.

1. When the skill starts waiting it asks the mode: `recognizer_loop:state.get`
   → `recognizer_loop:state` `{mode, state}`.
2. On `wakeword` it remembers that and asks for hybrid:
   `recognizer_loop:state.set` `{"mode": "hybrid"}`.
3. While it waits it makes itself active now and then (`self.activate()`, which
   says `intent.service.skills.activated`). That starts hybrid's window – about
   10 seconds – again.
4. When the answer comes, or the time is up, the mode is put back as it was.
5. A listener already on `continuous` or `hybrid` is left as it is, and so is
   one that is `sleeping`. One that doesn't answer `state.get` (no modes) gets
   `mycroft.mic.listen` now and then instead.

And patience: after a quiet while the skill says "take your time", later "are
you still there?", and after that it waits quietly – the wake word again. The
lines are in all of Emkay's languages; a skill with its own
`take_your_time.dialog`, `still_there.dialog` or `waiting.dialog` uses its own.

**Not while music plays.** In hybrid mode the listener hears everything, and a
band would be heard as words. A skill with music (the jam band, karaoke, the
exercise coach) uses it for its questions, and the wake word during the music.

## Using it

```python
from ovos_workshop.skills.converse import ConversationalSkill
from ovos_patient_listening import NOTHING, PatientListening


class ChessSkill(PatientListening, ConversationalSkill):
    answer_seconds = 60          # quiet seconds before each reminder

    def your_move(self, text):   # turns come by converse
        self.speak(text, expect_response=True)
        self.wait_patiently()    # hybrid until answered(), with the reminders

    def converse(self, message=None):
        self.answered()
        ...

    def end(self):
        self.done_waiting()      # the listener's mode as it was
```

A skill that blocks while it waits:

```python
self.listen_on()
try:
    answer = self.wait_with_reminders(lambda t: self._heard.get(timeout=t))
finally:
    self.listen_as_before()
if answer is NOTHING:
    ...
```

| | |
|---|---|
| `listen_on()` / `listen_as_before()` | hybrid while waiting, and back |
| `keep_listening()` | active again (and `mycroft.mic.listen` on a listener without modes) |
| `wait_listening(until)` | wait `answer_seconds`, listening on |
| `wait_with_reminders(until, reminders=2)` | the same, with "take your time" and "are you still there?" |
| `wait_patiently()` / `answered()` / `done_waiting()` | for skills whose answers come by converse; uses the skill's scheduler. `listen=False`: only the reminders (music playing on a device without echo cancellation) |
| `ask_patiently(dialog, reminders=2)` | `get_response()`, patiently: hybrid while it waits, the reminders, the mode as before afterwards |

## Settings

Two settings, by the same names in every skill that uses it, so the control
panel shows them alike:

| Setting | Default | |
|---|---|---|
| `answer_seconds` | 60 | Quiet seconds before each reminder, and before waiting quietly |
| `listen_every` | 6 | How often the skill makes itself active again (keep it under hybrid's 10) |

A skill can set its own defaults as class attributes.

## Languages

ca-ES, da-DK, de-DE, en-US, es-ES, eu-ES, fr-FR, gl-ES, it-IT, nb-NO, nl-NL, pt-BR, pt-PT, sv-SE.

## Used by

ovos-teacher-core (and the teachers on it), the board games (Ludo, Kalaha,
chess, Yatzy …), the adventures, Pixman, Star Patrol, draw and guess, the
practice and quiz skills, and the questions of the jam band, karaoke, the music
teacher, the exercise coach and the dance teacher.

## Category
**Developer**

## Tags
#library #listening #games #education

## License

Apache-2.0. Made by [emkay-voice](https://github.com/emkay-voice), maintained by Andreas Lorensen.
