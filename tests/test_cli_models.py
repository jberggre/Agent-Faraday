"""`faraday models suggest` and `faraday models catalog`."""
from __future__ import annotations

import io
import json
from contextlib import redirect_stdout

from faraday_ops import cli, hardware


def _machine(vram_mb=16376, ram_mb=31765):
    gpus = (hardware.Gpu("nvidia", "NVIDIA GeForce RTX 4070 Ti SUPER", vram_mb, "discrete"),) if vram_mb else ()
    return hardware.Hardware("Linux", "x86_64", "Test CPU", 8, ram_mb, 800, gpus, "running")


def _run(argv, monkeypatch, machine=None):
    monkeypatch.setattr(hardware, "detect", lambda env=None: machine or _machine())
    out = io.StringIO()
    with redirect_stdout(out):
        code = cli.main(argv)
    return code, out.getvalue()


def test_suggest_prints_the_report_and_downloads_nothing(monkeypatch) -> None:
    code, out = _run(["models", "suggest"], monkeypatch)
    assert code == 0
    assert "Faraday found:" in out and "qwen3.6:35b-a3b" in out and "Nothing was downloaded" in out


def test_suggest_json_has_hardware_picks_and_hosted_options(monkeypatch) -> None:
    code, out = _run(["models", "suggest", "--json"], monkeypatch)
    data = json.loads(out)
    assert code == 0 and data["hardware"]["gpus"][0]["vram_mb"] == 16376
    worker = data["picks"]["worker"]
    assert worker["id"] == "qwen3.6:35b-a3b" and worker["evidence"] == "measured" and worker["pull"] == "ollama pull qwen3.6:35b-a3b"
    assert data["hosted"]["worker"] and data["catalog_updated"]


def test_a_machine_with_no_gpu_and_little_ram_is_told_it_needs_a_hosted_worker(monkeypatch) -> None:
    code, out = _run(["models", "suggest", "--json"], monkeypatch, _machine(vram_mb=0, ram_mb=4096))
    data = json.loads(out)
    assert code == 0 and data["picks"]["worker"] is None and data["hosted"]["worker"]


def test_a_shorter_context_is_accepted_and_reported(monkeypatch) -> None:
    code, out = _run(["models", "suggest", "--json", "--context", "16384"], monkeypatch, _machine(vram_mb=8192, ram_mb=16384))
    assert code == 0 and json.loads(out)["context"] == 16384


def test_catalog_lists_every_model_with_its_evidence_label(monkeypatch) -> None:
    code, out = _run(["models", "catalog"], monkeypatch)
    assert code == 0 and "qwen3.6:35b-a3b" in out and "measured" in out and "claimed" in out


def test_quiet_after_the_nested_command_still_parses() -> None:
    assert cli.build_parser().parse_args(["models", "suggest", "-q"]).quiet is True
