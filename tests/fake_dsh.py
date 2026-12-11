"""Test double for `dsh --profile headless --json -`."""

import json
import os
from pathlib import Path
import sys
import time


def emit(event):
    sys.stdout.write(json.dumps(event, ensure_ascii=False) + "\n")
    sys.stdout.flush()


prompt = sys.stdin.read()
emit({"type": "session", "sessionId": "session-test-123", "cwd": os.getcwd()})
emit({"type": "status", "phase": "turn_start", "turn": 1})
emit({"type": "tool_call", "callId": "call-1", "tool": "bash", "input": {"command": "write agent-output.txt"}})
mode = os.environ.get("FAKE_DSH_MODE", "success")
if mode == "budget":
    # The CLI can pass an inner session through as step_update records while
    # also normalizing its own turns into tool_call events; a budget that only
    # sees one of the two shapes undercounts the run.
    emit({"event": "step_update", "step_update": {
        "conversation_id": "conv-upstream", "step_index": 1, "state": "DONE",
        "step_type": "read_file"}})
    emit({"type": "tool_call", "callId": "call-1", "tool": "bash",
          "input": {"command": "ls"}})
    emit({"event": "step_update", "step_update": {
        "conversation_id": "conv-upstream", "step_index": 2, "state": "DONE",
        "step_type": "read_file"}})
    emit({"type": "final", "text": "done"})
if mode == "sleep":
    time.sleep(60)
elif mode == "fail":
    sys.stderr.write("dsh: simulated failure\n")
    sys.stderr.flush()
    raise SystemExit(2)
Path("agent-output.txt").write_text("changed", encoding="utf-8")
Path("prompt.txt").write_text(prompt, encoding="utf-8")
emit({"type": "tool_result", "callId": "call-1", "status": "completed", "result": "ok"})
emit({"type": "status", "phase": "turn_end", "turn": 1, "reason": {"kind": "completed"}})
if mode == "review":
    emit({"type": "final", "text": json.dumps({
        "结论": "pass",
        "摘要": "产物确实包含 required phrase",
        "证据": ["agent-output.txt:1 changed", "prompt.txt 记录了复核要求"],
    }, ensure_ascii=False)})
elif mode != "no-final":
    emit({"type": "final", "text": "done"})
