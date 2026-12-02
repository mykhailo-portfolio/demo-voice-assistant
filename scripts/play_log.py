"""Print a run log (hand-driven play server, the live chat or voice) as a readable dialog.

    python scripts/play_log.py                 # the newest logs/play-, chat- or voice-*.jsonl
    python scripts/play_log.py logs/chat-20261129-190000.jsonl
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

LOGS = Path(__file__).resolve().parents[1] / "logs"


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if len(sys.argv) > 1:
        path = Path(sys.argv[1])
    else:
        path = max([p for kind in ("play", "chat", "voice") for p in LOGS.glob(f"{kind}-*.jsonl")],
                   key=lambda p: p.stat().st_mtime)
    spent = 0.0
    running: list[str] = []                      # calls without a result yet, in the order made
    for line in path.read_text(encoding="utf-8").splitlines():
        e = json.loads(line)
        kind = e["event"]
        if kind == "call":
            running.append(e["name"])
            print(f"   > {e['name']} called")
            continue
        if kind == "tool" and e["name"] in running:
            running.remove(e["name"])
        if kind == "reset":
            print(f"\n======== {e.get('scenario') or 'new scenario'} ========")
        elif kind == "user":
            print(f"\nUSER:  {e['text']}")
        elif kind == "speech":
            continue                           # timing of the audio, for checking the frames
        elif kind == "cut":
            print(f"   (cut at {e['played_ms']} ms of answer {e['answer']}) heard: «{e['heard']}» "
                  f"of: «{e['said']}»")
        elif kind == "response":
            print(f"   (response to message {e['answers']})")
        elif kind == "heard":
            print(f"   (heard) {e['text']}")
        elif kind == "agent":
            words = len(e["text"].split())
            flag = " !" if words > 40 else ""
            print(f"AGENT ({words} words{flag}): {e['text']}")
        elif kind == "held":
            print(f"   (said before the result came, not played) {e['text']}")
        elif kind == "tool":
            status = "ok" if e["ok"] else f"{'REFUSED' if e.get('refused') else 'ERROR'} {e['error']}"
            args = json.dumps(e["args"], ensure_ascii=False) if e["args"] else ""
            answers = f" answers={e['answers']}" if "answers" in e else ""
            print(f"   - {e['name']} {args} -> {status} [{e['ms']} ms]{answers} "
                  f"screen={e['screen'].get('view')} next={e['task'].get('next', '')[:90]!r}")
        elif kind == "usage":
            spent += e["usd"]
            print(f"   (cost ${e['usd']:.4f}, conversation ${e['total']:.4f})")
        elif kind == "highlight":
            print(f"   [framed] {', '.join(e['targets'])}")
        elif kind == "interrupted":
            print("   (interrupted)")
        elif kind == "closed":
            print(f"   (closed: {e['reason']})")
        elif kind != "start":
            print(f"   ({kind}) {e.get('text', '')}")
    for name in running:
        print(f"   ! {name} never returned")
    if spent:
        print(f"\ncost in this log: ${spent:.4f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
