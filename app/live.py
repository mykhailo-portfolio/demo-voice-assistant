"""Gemini Live over a plain WebSocket: the only module that knows this protocol.

It knows nothing about the CRM. It takes a prompt and tool declarations, sends the
user's input and tool results, and turns server messages into simple events
(see `Event`). Another provider would be another class with the same methods and
events; app/runtime.py would not change.
"""

from __future__ import annotations

import base64
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

import websockets

URL = ("wss://generativelanguage.googleapis.com/ws/"
       "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent")
VOICE = "Kore"
LANGUAGE = "en-US"            # the demo is in English: the transcription's language, and the prompt says so
VAD_SILENCE_MS = 800          # measured: shorter values cut in during a pause inside a sentence
IN_RATE, OUT_RATE = 16000, 24000

MODELS = {"3.8": "gemini-3.8-live", "3.1": "gemini-3.1-flash-live-preview"}

# USD per 1M tokens: a snapshot of the pricing page (2026-11-28), verify it there
PRICES = {"in_text": 0.75, "in_audio": 3.0, "out_text": 4.5, "out_audio": 12.0}


def cost(usage: list[dict], prices: dict = PRICES) -> dict:
    """Tokens and USD summed over usage reports (the context is reported again each turn)."""
    totals = {"in_text": 0, "in_audio": 0, "out_text": 0, "out_audio": 0}
    for u in usage:
        for side, total_key, details_keys in (
                ("in", "promptTokenCount", ("promptTokensDetails", "toolUsePromptTokensDetails")),
                ("out", "responseTokenCount", ("responseTokensDetails",))):
            seen = 0
            for key in details_keys:
                for d in u.get(key) or []:
                    n = d.get("tokenCount", d.get("token_count", 0))
                    kind = "audio" if d.get("modality") == "AUDIO" else "text"
                    totals[f"{side}_{kind}"] += n
                    if key != "toolUsePromptTokensDetails":
                        seen += n
            totals[f"{side}_text"] += max(0, u.get(total_key, 0) - seen)
        totals["out_text"] += u.get("thoughtsTokenCount", 0)
    return {"tokens": totals, "usd": sum(totals[k] * prices[k] for k in totals) / 1e6}


def declarations(schemas: list[dict]) -> list[dict]:
    """Tool schemas from app/tools.py as Gemini function declarations. A call blocks the
    model until the result arrives."""
    def clean(node):
        if isinstance(node, dict):
            return {k: clean(v) for k, v in node.items() if k != "additionalProperties"}
        return [clean(v) for v in node] if isinstance(node, list) else node

    out = []
    for schema in schemas:
        item = {"name": schema["name"], "description": schema["description"]}
        if schema["parameters"]["properties"]:
            item["parameters"] = clean(schema["parameters"])
        out.append(item)
    return out


def setup_message(model: str, system_prompt: str, tool_declarations: list[dict], voice: str = VOICE) -> dict:
    setup = {
        "model": "models/" + model,
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}},
                             "languageCode": LANGUAGE},
        },
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "inputAudioTranscription": {"languageCodes": [LANGUAGE]},
        "outputAudioTranscription": {},
        "realtimeInputConfig": {"automaticActivityDetection": {"silenceDurationMs": VAD_SILENCE_MS}},
        "contextWindowCompression": {"slidingWindow": {}},
    }
    if tool_declarations:
        setup["tools"] = [{"functionDeclarations": tool_declarations}]
    return {"setup": setup}


@dataclass(frozen=True)
class Event:
    """kind: response_started, text, audio, user_transcript, tool_call, tool_cancelled,
    generation_complete, interrupted, turn_complete, usage, go_away, closed."""
    kind: str
    text: str = ""                  # text, user_transcript; the reason of closed / go_away
    audio: bytes = b""
    id: str = ""                    # tool_call, tool_cancelled
    name: str = ""                  # tool_call
    args: dict = field(default_factory=dict)
    usage: dict = field(default_factory=dict)


class LiveError(RuntimeError):
    pass


class GeminiLive:
    def __init__(self, api_key: str) -> None:
        self._key = api_key
        self._ws = None
        self._responding = False

    async def connect(self, model: str, system_prompt: str, tool_declarations: list[dict],
                      voice: str = VOICE) -> None:
        try:
            self._ws = await websockets.connect(URL, additional_headers={"x-goog-api-key": self._key},
                                                max_size=None, open_timeout=20)
            await self._send(setup_message(model, system_prompt, tool_declarations, voice))
            first = json.loads(await self._ws.recv())
        except Exception as e:
            raise LiveError(self._safe(f"could not connect: {type(e).__name__}: {e}")) from None
        if "setupComplete" not in first:
            raise LiveError(self._safe(f"setup was rejected: {json.dumps(first)[:300]}"))

    async def close(self) -> None:
        if self._ws is not None:
            await self._ws.close()

    # -- sending ----------------------------------------------------------

    async def _send(self, message: dict) -> None:
        if self._ws is None:
            raise LiveError("not connected")
        await self._ws.send(json.dumps(message))

    async def send_text(self, text: str) -> None:
        await self._send({"realtimeInput": {"text": text}})

    async def send_audio(self, pcm: bytes) -> None:
        """16-bit mono PCM at IN_RATE, in small real-time chunks."""
        await self._send({"realtimeInput": {"audio": {
            "data": base64.b64encode(pcm).decode(), "mimeType": f"audio/pcm;rate={IN_RATE}"}}})

    async def audio_end(self) -> None:
        """The microphone was switched off: what has been sent is to be treated as finished."""
        await self._send({"realtimeInput": {"audioStreamEnd": True}})

    async def tell(self, text: str) -> None:
        """Hidden context: the model reads it and stays silent."""
        await self._send({"clientContent": {
            "turns": [{"role": "user", "parts": [{"text": text}]}], "turnComplete": False}})

    async def tool_response(self, call_id: str, name: str, result: dict) -> None:
        await self._send({"toolResponse": {"functionResponses": [
            {"id": call_id, "name": name, "response": result}]}})

    # -- receiving --------------------------------------------------------

    async def events(self) -> AsyncIterator[Event]:
        reason = "the server closed the connection"
        try:
            async for raw in self._ws:
                for event in self.parse(json.loads(raw)):
                    yield event
            if self._ws.close_code is not None:
                reason = f"closed {self._ws.close_code} {self._ws.close_reason or ''}".strip()
        except websockets.ConnectionClosed as e:
            reason = str(e)
        yield Event("closed", text=self._safe(reason))

    def parse(self, msg: dict) -> list[Event]:
        """One server message as events, in the order the runtime needs them. The first output
        after the previous response ended starts a new response."""
        out: list[Event] = []
        content = msg.get("serverContent") or {}
        if "inputTranscription" in content:          # before a tool call that may follow at once
            out.append(Event("user_transcript", text=content["inputTranscription"].get("text", "")))
        calls = (msg.get("toolCall") or {}).get("functionCalls") or []
        if not self._responding and (calls or "modelTurn" in content or "outputTranscription" in content):
            self._responding = True
            out.append(Event("response_started"))
        for part in (content.get("modelTurn") or {}).get("parts") or []:
            if "inlineData" in part:
                out.append(Event("audio", audio=base64.b64decode(part["inlineData"]["data"])))
        if "outputTranscription" in content:
            out.append(Event("text", text=content["outputTranscription"].get("text", "")))
        out += [Event("tool_call", id=c.get("id", ""), name=c.get("name", ""), args=c.get("args") or {})
                for c in calls]
        out += [Event("tool_cancelled", id=i) for i in (msg.get("toolCallCancellation") or {}).get("ids") or []]
        if "usageMetadata" in msg:
            out.append(Event("usage", usage=msg["usageMetadata"]))
        if content.get("generationComplete"):
            out.append(Event("generation_complete"))
        for flag, kind in (("interrupted", "interrupted"), ("turnComplete", "turn_complete")):
            if content.get(flag):
                self._responding = False
                out.append(Event(kind))
        if "goAway" in msg:
            out.append(Event("go_away", text=str(msg["goAway"].get("timeLeft", ""))))
        return out

    def _safe(self, text: str) -> str:
        return text.replace(self._key, "<key>") if self._key else text
