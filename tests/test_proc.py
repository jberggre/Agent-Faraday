"""Review E9: bounded OpenSCAD/xvfb subprocesses."""
from __future__ import annotations

import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from faraday_ops import proc

needs_openscad = pytest.mark.skipif(shutil.which("openscad") is None, reason="openscad not installed")


def _pgrep(pattern: str) -> list[str]:
    result = subprocess.run(["pgrep", "-f", pattern], capture_output=True, text=True)
    return result.stdout.split()


def test_timeout_kills_the_whole_process_group(tmp_path: Path):
    marker = f"faraday-proc-test-{time.time_ns()}"
    script = (
        "import subprocess,sys,time;"
        f"subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)  # {marker}']);"
        "time.sleep(60)"
    )
    with pytest.raises(subprocess.TimeoutExpired):
        proc.run_limited([sys.executable, "-c", script], timeout=1)
    time.sleep(0.3)
    assert _pgrep(marker) == []


def test_output_is_capped_and_stdin_is_closed():
    code = "import sys;sys.stdout.write('a'*5_000_000);print(repr(sys.stdin.read()),file=sys.stderr)"
    result = proc.run_limited([sys.executable, "-c", code], timeout=30, max_output=1000)
    assert len(result.stdout) <= 1000
    assert "''" in result.stderr


def test_memory_cap_stops_a_runaway_allocation():
    code = "x = bytearray(2 * 1024**3)"
    result = proc.run_limited([sys.executable, "-c", code], timeout=30, mem_bytes=512 * 1024**2)
    assert result.returncode != 0
    assert "MemoryError" in result.stderr


@needs_openscad
def test_huge_loop_scad_times_out_and_leaves_no_openscad(tmp_path: Path):
    scad = tmp_path / f"huge_{time.time_ns()}.scad"
    scad.write_text("for (i=[0:2000]) for (j=[0:2000]) translate([i*2,j*2,0]) sphere(1, $fn=24);\n")
    with pytest.raises(subprocess.TimeoutExpired):
        proc.run_limited(["openscad", "-o", str(tmp_path / "o.stl"), str(scad)], timeout=3)
    time.sleep(0.5)
    assert _pgrep(scad.name) == []
