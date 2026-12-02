"""How much of the agent's speech the user has heard.

The transcript of an answer has no timings. While it arrives we note how much
audio had been received when each piece of it came. A piece arrives as its audio
begins (typically the first thirty characters come with 60 ms of audio), so it
sounds between that moment of the audio and the one at which the next piece came. The same placement says when a sentence is spoken (frames) and
what the user has heard when the playback stops (barge-in). Pure.

Heard is counted on the safe side: a piece still being played is not heard. Said
too little, the model repeats itself; said too much, it takes for heard what was
not, a value being read back among it.
"""

from __future__ import annotations

from dataclasses import dataclass, field

END_SLACK_MS = 100          # this close to the end of the audio, all of it was heard


@dataclass
class Speech:
    """One answer of the model as it arrives."""
    turn: int = -1                       # the user message it answers
    audio_ms: float = 0.0
    text: str = ""
    points: list[tuple[float, int]] = field(default_factory=list)    # (audio received, characters received)

    def add_audio(self, ms: float) -> None:
        self.audio_ms += ms

    def add_text(self, chunk: str) -> None:
        self.text += chunk
        if self.points and self.points[-1][0] == self.audio_ms:
            self.points.pop()
        self.points.append((self.audio_ms, len(self.text)))


def _pieces(speech: Speech) -> list[tuple[float, float, int, int]]:
    """(from ms, to ms, first character, end character) of every piece of the transcript."""
    ends = [ms for ms, _ in speech.points[1:]] + [speech.audio_ms]
    out, first = [], 0
    for (begins, upto), ends_at in zip(speech.points, ends):
        out.append((begins, ends_at, first, upto))
        first = upto
    return out


def audio_ms_at(speech: Speech, chars: int) -> float:
    """When in the answer's audio the character at `chars` is spoken."""
    if chars <= 0:
        return 0.0
    for begins, ends_at, first, upto in _pieces(speech):
        if chars <= first:
            return begins
        if chars < upto:
            return begins + (ends_at - begins) * (chars - first) / (upto - first)
    return speech.audio_ms


def heard_text(speech: Speech, played_ms: float) -> str:
    """The pieces of the answer played to their end within `played_ms`, whole words only."""
    text = speech.text
    if played_ms <= 0:
        return ""
    if speech.audio_ms and played_ms >= speech.audio_ms - END_SLACK_MS:
        return text.strip()
    end = max((upto for _, ends_at, _, upto in _pieces(speech) if ends_at <= played_ms), default=0)
    if 0 < end < len(text) and not text[end].isspace() and not text[end - 1].isspace():
        end = text.rfind(" ", 0, end) + 1                      # a word split between pieces
    return text[:end].strip()
