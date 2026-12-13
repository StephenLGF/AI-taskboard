"""Test double for `dsh --profile headless --json -`."""

import json
import os
from pathlib import Path
import sys
import time


def emit(event):
    sys.stdout.write(json.dumps(event, ensure_ascii=False) + "\n")
    sys.stdout.flush()


is_claude = "--permission-mode" in sys.argv


def emit_tool(call_id, tool="bash", payload=None):
    if is_claude:
        emit({"type": "assistant", "message": {"content": [{
            "type": "tool_use", "id": call_id, "name": tool, "input": payload or {},
        }]}})
    else:
        emit({"type": "tool_call", "callId": call_id, "tool": tool, "input": payload or {}})


def emit_final(text):
    if is_claude:
        emit({"type": "result", "subtype": "success", "result": text,
              "session_id": "session-test-123"})
    else:
        emit({"type": "final", "text": text})


prompt = sys.stdin.read()
emit({"type": "session", "sessionId": "session-test-123", "cwd": os.getcwd()})
emit({"type": "status", "phase": "turn_start", "turn": 1})
emit_tool("call-1", payload={"command": "write agent-output.txt"})
mode = os.environ.get("FAKE_DSH_MODE", "success")
if mode == "budget":
    # The CLI can pass an inner session through as step_update records while
    # also normalizing its own turns into tool_call events; a budget that only
    # sees one of the two shapes undercounts the run.
    emit({"event": "step_update", "step_update": {
        "conversation_id": "conv-upstream", "step_index": 1, "state": "DONE",
        "step_type": "read_file"}})
    emit_tool("call-1", payload={"command": "ls"})
    emit({"event": "step_update", "step_update": {
        "conversation_id": "conv-upstream", "step_index": 2, "state": "DONE",
        "step_type": "read_file"}})
    target = int(os.environ.get("FAKE_DSH_TOOL_CALLS") or 0)
    counted = 4 if is_claude else 3
    for index in range(counted + 1, target + 1):
        emit_tool(f"call-budget-{index}", payload={"command": f"ls {index}"})
    delay = float(os.environ.get("FAKE_DSH_BUDGET_DELAY") or 0)
    if delay:
        time.sleep(delay)
    emit_final("done")
if mode == "sleep":
    time.sleep(60)
elif mode == "noise":
    while True:
        sys.stdout.write("not json\n")
        sys.stdout.flush()
        time.sleep(0.001)
elif mode == "fail":
    sys.stderr.write("dsh: simulated failure\n")
    sys.stderr.flush()
    raise SystemExit(2)
Path("agent-output.txt").write_text("changed", encoding="utf-8")
Path("prompt.txt").write_text(prompt, encoding="utf-8")
emit({"type": "tool_result", "callId": "call-1", "status": "completed", "result": "ok"})
emit({"type": "status", "phase": "turn_end", "turn": 1, "reason": {"kind": "completed"}})
if mode == "review":
    emit_final(json.dumps({
        "结论": "pass",
        "摘要": "产物确实包含 required phrase",
        "证据": ["agent-output.txt:1 changed", "prompt.txt 记录了复核要求"],
    }, ensure_ascii=False))
elif mode != "no-final":
    emit_final("done")
if mode == "final-hang":
    # The terminal response is complete even if the CLI itself fails to exit.
    time.sleep(60)
