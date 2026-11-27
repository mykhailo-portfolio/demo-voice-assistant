"""Who may start a demo session, and how many.

The demo spends the owner's API budget, so it is gated three ways:
- an access code, each with its own session allowance (ACCESS_CODES="code:5,other:3");
- a cap on sessions running at the same time;
- a per-IP limit on wrong codes, so codes cannot be guessed.
A hard monthly spend limit on the OpenAI project is the last line, outside this code.
"""

from __future__ import annotations

import hmac
import json
import threading
import time
from collections import defaultdict, deque
from pathlib import Path


class Denied(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def parse_codes(raw: str) -> dict[str, int]:
    codes: dict[str, int] = {}
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        code, _, n = item.partition(":")
        codes[code.strip()] = int(n) if n.strip() else 5
    return codes


class AccessControl:
    def __init__(self, codes: dict[str, int], usage_file: Path, max_concurrent: int,
                 max_failures_per_hour: int = 10, clock=time.monotonic) -> None:
        self.codes = codes
        self.usage_file = usage_file
        self.max_concurrent = max_concurrent
        self.max_failures = max_failures_per_hour
        self.clock = clock
        self.active: set[str] = set()
        self._failures: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()
        self._usage = self._load()

    def admit(self, code: str, ip: str, session_id: str) -> str:
        """Check everything and reserve a slot. Returns the matched code."""
        with self._lock:
            self._check_ip(ip)
            matched = self._match(code)
            if matched is None:
                self._failures[ip].append(self.clock())
                raise Denied(401, "Wrong access code.")
            if self._usage.get(matched, 0) >= self.codes[matched]:
                raise Denied(403, "This access code has no sessions left.")
            if len(self.active) >= self.max_concurrent:
                raise Denied(503, "The demo is busy with another session. Try again in a few minutes.")
            self._usage[matched] = self._usage.get(matched, 0) + 1
            self._save()
            self.active.add(session_id)
            return matched

    def refund(self, code: str) -> None:
        """Give the session back when it failed before the user got anything."""
        with self._lock:
            if self._usage.get(code, 0) > 0:
                self._usage[code] -= 1
                self._save()

    def release(self, session_id: str) -> None:
        with self._lock:
            self.active.discard(session_id)

    def remaining(self, code: str) -> int:
        return self.codes.get(code, 0) - self._usage.get(code, 0)

    def _match(self, code: str) -> str | None:
        found = None
        for c in self.codes:  # compare against all, constant time each
            if hmac.compare_digest(c.encode(), (code or "").strip().encode()):
                found = c
        return found

    def _check_ip(self, ip: str) -> None:
        q = self._failures[ip]
        while q and self.clock() - q[0] > 3600:
            q.popleft()
        if len(q) >= self.max_failures:
            raise Denied(429, "Too many wrong codes. Try again later.")

    def _load(self) -> dict[str, int]:
        try:
            return json.loads(self.usage_file.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return {}

    def _save(self) -> None:
        self.usage_file.parent.mkdir(parents=True, exist_ok=True)
        self.usage_file.write_text(json.dumps(self._usage), encoding="utf-8")
