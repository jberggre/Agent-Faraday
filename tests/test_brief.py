"""The core brief covers engineering health only, with or without the optional pack."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from faraday_ops.brief import SPARKY, NEBULA, build_brief

ROOT = Path(__file__).resolve().parent.parent


SCRIPT_BLOCKED_BRIEF = """
import argparse
import contextlib
import io
import json
import sys

blocked = {"faraday_ops.shop_brief"}


class BlockPack:
    def find_spec(self, fullname, path=None, target=None):
        if fullname in blocked:
            raise ModuleNotFoundError(f"blocked {fullname}", name=fullname)
        return None


sys.meta_path.insert(0, BlockPack())
from faraday_ops import cli

for persona in ["nebula", "sparky"]:
    with contextlib.redirect_stdout(io.StringIO()) as out:
        code = cli.main(["brief", "--json", "--persona", persona])
        text = out.getvalue()
        print(json.dumps({"persona": persona, "code": code, "text": text}))
"""


def test_core_brief_no_shop_words_in_source():
    """brief.py source must not mention order/shop/household/family/tax/print."""
    src = (ROOT / "faraday_ops" / "brief.py").read_text()
    for word in ("order", "shop", "household", "family", "tax", "print"):
        assert word not in src.lower(), f"brief.py contains '{word}'"


def test_core_brief_nebula_no_shop_args():
    """Core build_brief with persona=nebula and findings only."""
    result = build_brief(persona=NEBULA, findings=[])
    # Should have greeting + all checks passing + overall ok
    assert "Faraday — morning status" in result
    assert "All 0 check" in result or "All 0 checks" in result
    assert "Overall: ok." in result


def test_core_brief_sparky_no_shop_args():
    """Core build_brief with persona=sparky and findings only."""
    result = build_brief(persona=SPARKY, findings=[])
    assert "Sparky — good morning!" in result
    # Should NOT have shop-specific lines
    assert "order" not in result.lower()
    assert "shop" not in result.lower()


def test_brief_blocked_exits_0_no_shop_words(tmp_path: Path) -> None:
    """With shop_brief blocked, brief --json exits 0 and has no shop words."""
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT)
    env["FARADAY_HOME"] = str(tmp_path / "home")
    env["FARADAY_DATA_DIR"] = str(tmp_path / "data")
    env.pop("NO_COLOR", None)
    env.pop("FORCE_COLOR", None)
    result = subprocess.run(
        [sys.executable, "-c", SCRIPT_BLOCKED_BRIEF],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, f"stderr: {result.stderr}"
    for line in result.stdout.strip().splitlines():
        payload = json.loads(line)
        assert payload["code"] == 0, f"persona={payload['persona']} code={payload['code']}"
        text = payload["text"].lower()
        for word in ("order", "shop", "household", "family", "tax", "print"):
            assert word not in text, f"persona={payload['persona']} contains '{word}'"
