"""The words of the save gate: what is read back, and which answers hold the Save.

Pure functions. The values to read back are taken here from the form, with how to
say the ones that are hard to hear; the model words the sentence.
"""

from __future__ import annotations

import re
from datetime import date

NAME_FIELDS = ("firstName", "lastName")
_EMAIL_PARTS = {"@": " at ", ".": " dot ", "_": " underscore ", "-": " dash ", "+": " plus "}
_SPELLED = {" ": "space", "-": "hyphen", "'": "apostrophe", "’": "apostrophe", ".": "dot"}


def spoken_email(value: str) -> str:
    """"mark@example.com" -> "mark at example dot com"."""
    return " ".join("".join(_EMAIL_PARTS.get(ch, ch) for ch in value).split())


def spoken_date(value: str) -> str:
    """"1953-09-14" -> "14 September 1953"; as it is if it is not such a date."""
    try:
        day = date.fromisoformat(value)
    except ValueError:
        return value
    return f"{day.day} {day:%B} {day.year}"


def spelled(value: str) -> str:
    """"O'Connor" -> "O-apostrophe-C-O-N-N-O-R"."""
    return "-".join(_SPELLED.get(ch, ch.upper()) for ch in value.strip())


def has_spelled_letters(text: str) -> bool:
    """Three or more single letters in a row: "b r e n n e n", "B-R-E", "J, O, H"."""
    run = 0
    for word in re.findall(r"[^\W\d_]+", text):
        run = run + 1 if len(word) == 1 else 0
        if run >= 3:
            return True
    return False


def present(values: dict[str, str], spell: set[str]) -> tuple[dict[str, str], dict[str, str]]:
    """(values as the page shows them, how to say some of them). First and last name come
    as one "name". An empty value was cleared."""
    shown: dict[str, str] = {}
    say_as: dict[str, str] = {}
    name = " ".join(values[n] for n in NAME_FIELDS if values.get(n))
    for key, value in values.items():
        if key in NAME_FIELDS and value:
            shown.setdefault("name", name)
        else:
            shown[key] = value
        if not value:
            say_as[key] = "removed"
        elif key == "email":
            say_as[key] = spoken_email(value)
        elif key == "birthday":
            say_as[key] = spoken_date(value)
        elif key in spell:
            say_as[key] = spelled(value)
    return shown, say_as


def _words(text: str) -> str:
    """Lower case, punctuation gone, padded with spaces so that only whole words match."""
    text = text.lower().replace("’", "'")
    return " " + " ".join(re.findall(r"[\w']+", text)) + " "


def objection(texts: list[str], stop_words: list[str]) -> str | None:
    """The first stop phrase, or any negation ("don't", "isn't"…), found in the texts: the user
    asked to wait, to change something, or said no. None means nothing holds the action.

    Erring this way is safe: an answer held by mistake makes the agent ask again."""
    haystacks = [_words(t) for t in texts]
    for phrase in stop_words:
        needle = _words(phrase)
        if any(needle in h for h in haystacks):
            return phrase
    for h in haystacks:
        for word in h.split():
            if word.endswith("n't"):
                return word
    return None
