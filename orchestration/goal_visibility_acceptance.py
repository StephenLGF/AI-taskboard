"""Acceptance checks for goal visibility, execution logs and step artifacts.

Run from the repository root:

    python3 orchestration/goal_visibility_acceptance.py

The script loads the targeted test modules one by one, checks the console
syntax when Node is available, and verifies the operator-facing document.  Any
test, syntax or document failure exits with status 1.
"""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
CLIENT = ROOT / "dsh-plugin" / "client.js"
DOC = ROOT / "docs" / "goal-guardrails.md"
MARKERS = ("目标核对", "执行日志", "中间产物", "不阻断")
TEST_MODULES = (
    "tests.test_drift",
    "tests.test_runlog",
    "tests.test_task_detail_api",
    "tests.test_plan_outputs_api",
    "tests.test_plan_timeline_ui",
    "tests.test_task_detail_ui",
    "tests.test_pipeline_check_cli",
    "tests.test_plugin_api",
    "tests.test_home_conversations",
)


def load_tests() -> int:
    """Load each module and run one suite; return the number of load errors."""
    sys.path.insert(0, str(ROOT))
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    failures = 0
    for name in TEST_MODULES:
        try:
            loaded = loader.loadTestsFromName(name)
        except Exception as exc:  # Import/setup failures must not hide later tests.
            failures += 1
            print(f"FAILED TO LOAD {name}: {exc}", file=sys.stderr, flush=True)
            continue
        print(f"loaded {name}: {loaded.countTestCases()} tests", flush=True)
        suite.addTests(loaded)

    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if not result.wasSuccessful():
        return failures + 1
    return failures


def check_client_syntax() -> bool:
    """Run Node's syntax check when Node exists, otherwise report a skip."""
    node = shutil.which("node")
    if node is None:
        print("node not found; skip node --check dsh-plugin/client.js")
        return True
    try:
        completed = subprocess.run(
            [node, "--check", str(CLIENT)],
            cwd=ROOT,
            text=True,
            capture_output=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"node check failed to start: {exc}", file=sys.stderr)
        return False
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip()
        print(f"node check failed: {detail}", file=sys.stderr)
        return False
    print("node --check dsh-plugin/client.js: OK")
    return True


def check_document() -> bool:
    """Assert the guardrail document exists and names every required section."""
    if not DOC.is_file():
        print(f"missing document: {DOC}", file=sys.stderr)
        return False
    text = DOC.read_text(encoding="utf-8")
    missing = [marker for marker in MARKERS if marker not in text]
    if missing:
        print(f"document missing markers: {', '.join(missing)}", file=sys.stderr)
        return False
    print(f"document markers: {', '.join(MARKERS)}")
    return True


def main() -> int:
    load_failures = load_tests()
    syntax_ok = check_client_syntax()
    document_ok = check_document()
    if load_failures or not syntax_ok or not document_ok:
        print("goal visibility acceptance: FAILED", file=sys.stderr)
        return 1
    print("goal visibility acceptance: PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
