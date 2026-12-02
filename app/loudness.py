"""Is someone speaking into the microphone right now?

The model sends the transcript of a message when the message is over, so a user
who goes on speaking is not seen in words until they stop. Before an action that
cannot be undone the sound itself is checked: pure arithmetic over the PCM that
is already on its way to the model. A steady noise raises the floor and stops
counting.
"""

from __future__ import annotations

import math
from array import array

from app import pace


class SpeechLevel:
    def __init__(self) -> None:
        self.floor: float | None = None     # the quietest the microphone has been lately
        self._loud = 0                      # chunks in a row above the threshold

    def feed(self, pcm: bytes) -> bool:
        """One chunk of 16-bit mono PCM; True while it sounds like speech."""
        samples = array("h", pcm[:len(pcm) // 2 * 2])
        if not samples:
            return False
        level = math.sqrt(sum(s * s for s in samples) / len(samples))
        self.floor = level if self.floor is None else min(level, self.floor * pace.FLOOR_RISE + 1)
        loud = level > max(pace.SPEECH_RMS, pace.SPEECH_OVER_FLOOR * self.floor)
        self._loud = self._loud + 1 if loud else 0
        return self._loud >= pace.SPEECH_CHUNKS     # a click is one chunk, a word is several
