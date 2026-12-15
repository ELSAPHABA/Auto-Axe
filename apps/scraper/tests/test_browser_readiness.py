"""Keep driver initialization diagnostics visible in a separate process."""

import os
import subprocess
import sys
from pathlib import Path

import pytest


def test_pinned_chromium_readiness_completes_driver_lifecycle():
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            """import gc
import pytest
from browser_readiness import require_chromium
try:
    require_chromium()
except pytest.skip.Exception:
    gc.collect()
    raise SystemExit(77)
gc.collect()
print('readiness complete', flush=True)
""",
        ],
        cwd=Path(__file__).resolve().parent,
        env={**os.environ, "PYTHONASYNCIODEBUG": "1"},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    diagnostics = result.stdout + result.stderr
    assert "Task was destroyed but it is pending" not in diagnostics, diagnostics
    assert "Future exception was never retrieved" not in diagnostics, diagnostics
    assert "TargetClosedError" not in diagnostics, diagnostics
    if result.returncode == 77:
        pytest.skip("pinned Chromium or Playwright not installed")
    assert result.returncode == 0, diagnostics
    assert "readiness complete" in result.stdout
