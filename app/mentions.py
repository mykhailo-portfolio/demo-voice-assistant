"""What the agent names in its speech: sections, fields and buttons from the app map.

Pure text matching on the transcript, sentence by sentence. A false frame is
worse than a missed one, so a name counts only as the screen writes it (with its
capital) or inside a phrase that leaves no doubt ("contacts section", "email
field", "plus button"):

- sections: the exact name, anywhere;
- fields and buttons: the exact name; a single word must not owe its capital to
  starting the sentence ("Save your changes?" is not the button).

What is found comes sentence by sentence, with the place of the sentence in the
answer's text: its frames live as long as it is being said (app/show.py).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.maps import Maps

BUTTONS = {"Save": "save_button", "Cancel": "cancel_button", "Edit": "edit_button",
           "Create Contact": "create_contact_button"}
PHRASES = {"plus button": "quick_create", "quick create": "quick_create", "search box": "search_box"}
LABEL_CHARS = 40

_SENTENCE_END = re.compile(r"[.!?]+(?=\s)|\n")


@dataclass(frozen=True)
class Mention:
    target: str        # a landmark name
    label: str


@dataclass(frozen=True)
class Sentence:
    """A sentence that names something: where it lies in the text fed since `start`."""
    start: int
    end: int
    mentions: list[Mention]      # each once, in the order they are said


@dataclass(frozen=True)
class _Rule:
    pattern: re.Pattern
    mention: Mention
    capital_needs_context: bool = False      # a lone word at the start of a sentence does not count


class Mentions:
    """Feed the transcript of an answer as it arrives; get each finished sentence that
    names something."""

    def __init__(self, maps: Maps) -> None:
        self.rules = _rules(maps)
        self.start()

    def start(self) -> None:
        """A new answer: places are counted from its beginning."""
        self._buffer = ""
        self._done = 0               # characters of the answer already looked at

    def feed(self, chunk: str) -> list[Sentence]:
        self._buffer += chunk
        found: list[Sentence] = []
        while end := _SENTENCE_END.search(self._buffer):
            found += self._take(end.end())
        return found

    def flush(self) -> list[Sentence]:
        """The speech is over: what is left is a sentence too."""
        return self._take(len(self._buffer))

    def _take(self, length: int) -> list[Sentence]:
        sentence, self._buffer = self._buffer[:length], self._buffer[length:]
        start = self._done + len(sentence) - len(sentence.lstrip())
        self._done += len(sentence)
        mentions = self._match(sentence)
        return [Sentence(start, self._done, mentions)] if mentions else []

    def _match(self, sentence: str) -> list[Mention]:
        text = sentence.strip()
        found: list[tuple[int, int, Mention]] = []
        for rule in self.rules:
            for m in rule.pattern.finditer(text):
                if rule.capital_needs_context and m.start() == 0:
                    continue
                found.append((m.start(), m.end(), rule.mention))
        # the longest match wins where two overlap
        found.sort(key=lambda f: (f[0], f[0] - f[1]))
        mentions: dict[str, Mention] = {}
        last_end = 0
        for start, end, mention in found:
            if start >= last_end:
                last_end = end
                mentions.setdefault(mention.target, mention)
        return list(mentions.values())


def _short(name: str, what: str = "") -> str:
    """"Opportunities: deals": the name with the first few words of what it is."""
    detail = re.split(r"[:;,(]", what)[0].strip()
    label = f"{name}: {detail}" if detail else name
    return label if len(label) <= LABEL_CHARS else name


def _rules(maps: Maps) -> list[_Rule]:
    rules: list[_Rule] = []

    def exact(words: str) -> re.Pattern:
        return re.compile(rf"\b{re.escape(words)}\b")

    def phrase(words: str) -> re.Pattern:
        return re.compile(rf"\b{re.escape(words)}\b", re.I)

    for name, section in maps.app["sections"].items():
        mention = Mention(f"section:{name}", _short(name, section["what"]))
        rules += [_Rule(exact(name), mention), _Rule(phrase(f"{name} section"), mention),
                  _Rule(phrase(f"{name} menu"), mention)]
    for name, info in maps.app["fields"].items():
        if info["agent"] == "explain":           # "Created", "Modified": ordinary words
            continue
        label = info["label"]
        mention = Mention(f"field:{name}", _short(label, info["what"]))
        rules.append(_Rule(phrase(f"{label} field"), mention))
        if label not in maps.app["sections"]:    # "Accounts" alone is the section
            rules.append(_Rule(exact(label), mention, capital_needs_context=" " not in label))
    for words, target in BUTTONS.items():
        mention = Mention(target, words)
        rules.append(_Rule(phrase(f"{words} button"), mention))
        rules.append(_Rule(exact(words), mention, capital_needs_context=" " not in words))
    rules += [_Rule(phrase(words), Mention(target, words)) for words, target in PHRASES.items()]
    return rules
