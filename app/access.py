"""Who may start a demo session, and how many.

The demo spends the owner's API budget, so it is gated three ways:
- an access code, each with its own session allowance (ACCESS_CODES="code:5,other:3");
- a cap on sessions running at the same time; the code that goes out in a link has
  one of those places to itself, so that other use never leaves it without one;
- three wrong codes from an address block it for good (kept in a file), so codes
  cannot be guessed.
A spend limit in Google AI Studio (the Gemini key) is the last line, outside this code.
"""

from __future__ import annotations

import hmac
import json
import threading
from collections import Counter
from pathlib import Path


BLOCKED = "Too many wrong codes: this address is blocked."


class Denied(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def parse_codes(raw: str, sessions: int = 5) -> dict[str, int]:
    codes: dict[str, int] = {}
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        code, _, n = item.partition(":")
        codes[code.strip()] = int(n) if n.strip() else sessions
    return codes


class AccessControl:
    def __init__(self, codes: dict[str, int], usage_file: Path, max_concurrent: int,
                 max_failures: int = 3, blocked_file: Path | None = None, reserved: str | None = None) -> None:
        self.codes = codes
        self.reserved = reserved                          # the code with a place of its own
        self.usage_file = usage_file
        self.blocked_file = blocked_file or usage_file.with_name("blocked.json")
        self.max_concurrent = max_concurrent
        self.max_failures = max_failures
        self.active: dict[str, str] = {}                  # session id -> its code
        self._failures: Counter[str] = Counter()          # ip -> wrong codes since the start
        self._lock = threading.Lock()
        self._usage: dict[str, int] = self._load(self.usage_file, {})
        self.blocked: set[str] = set(self._load(self.blocked_file, []))

    def admit(self, code: str, ip: str, session_id: str) -> str:
        """Check everything and reserve a slot. Returns the matched code."""
        with self._lock:
            if ip in self.blocked:
                raise Denied(429, BLOCKED)
            matched = self._match(code)
            if matched is None:
                self._failures[ip] += 1
                if self._failures[ip] >= self.max_failures:
                    self.blocked.add(ip)
                    self._write(self.blocked_file, sorted(self.blocked))
                    del self._failures[ip]
                    raise Denied(429, BLOCKED)
                raise Denied(401, "Wrong access code. Check the link you were given.")
            if self._usage.get(matched, 0) >= self.codes[matched]:
                raise Denied(403, "This demo link has been used up. Please get in touch for a new one.")
            if not self._has_place(matched):
                raise Denied(503, "All places in the demo are taken right now. Try again in a few minutes; your code was not used up.")
            self._usage[matched] = self._usage.get(matched, 0) + 1
            self._write(self.usage_file, self._usage)
            self.active[session_id] = matched
            return matched

    def refund(self, code: str) -> None:
        """Give the session back when it failed before the user got anything."""
        with self._lock:
            if self._usage.get(code, 0) > 0:
                self._usage[code] -= 1
                self._write(self.usage_file, self._usage)

    def release(self, session_id: str) -> None:
        with self._lock:
            self.active.pop(session_id, None)

    def remaining(self, code: str) -> int:
        return self.codes.get(code, 0) - self._usage.get(code, 0)

    def _has_place(self, code: str) -> bool:
        """The reserved code has one place; the others share the rest."""
        own = code == self.reserved
        places = 1 if own else self.max_concurrent - (self.reserved is not None)
        return sum((c == self.reserved) == own for c in self.active.values()) < places

    def _match(self, code: str) -> str | None:
        found = None
        for c in self.codes:  # compare against all, constant time each
            if hmac.compare_digest(c.encode(), (code or "").strip().encode()):
                found = c
        return found

    @staticmethod
    def _load(path: Path, empty):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return empty

    @staticmethod
    def _write(path: Path, data) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")
