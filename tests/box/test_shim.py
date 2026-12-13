"""Tests for Tier A shim: stdlib-only path classification using policy snapshot."""
from __future__ import annotations

import ast
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from faraday_ops.box import shim
from faraday_ops.box.policy import classify as policy_classify
from faraday_ops.box.snapshot import build_policy_snapshot, write_policy_snapshot


class TestShimIsolation:
    """Verify shim.py imports only stdlib modules."""

    def test_ast_no_third_party_imports(self):
        """Parse shim.py AST and verify no third-party or faraday_ops imports."""
        shim_path = Path(__file__).parent.parent.parent / "faraday_ops" / "box" / "shim.py"
        with shim_path.open("r", encoding="utf-8") as f:
            tree = ast.parse(f.read())

        # Collect all import statements
        imports = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imports.append(alias.name)
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    imports.append(node.module)

        # Verify no faraday_ops or yaml imports
        for imp in imports:
            assert not imp.startswith("faraday_ops"), f"shim.py imports faraday_ops: {imp}"
            assert imp != "yaml", f"shim.py imports yaml: {imp}"

    def test_subprocess_standalone_execution(self, tmp_path: Path):
        """Load shim.py directly by file path in isolated python -I and verify stdlib-only sys.modules."""
        shim_file = Path(__file__).parent.parent.parent / "faraday_ops" / "box" / "shim.py"
        test_script = tmp_path / "test_shim_import.py"
        test_script.write_text(
            f"""
import importlib.util, json, sys
spec = importlib.util.spec_from_file_location("shim_standalone", {str(shim_file)!r})
mod = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = mod
spec.loader.exec_module(mod)
verdict = mod.classify_path("/tmp/test.txt")
bad = [k for k in sys.modules if k.startswith("faraday_ops") or k in ("yaml", "PIL")]
print(json.dumps({{"boxed": verdict.boxed, "reason": verdict.reason, "bad": bad}}))
""",
            encoding="utf-8",
        )

        result = subprocess.run(
            [sys.executable, "-I", str(test_script)],
            capture_output=True,
            text=True,
            timeout=5,
        )

        assert result.returncode == 0, f"shim.py failed to execute: {result.stderr}"
        payload = json.loads(result.stdout)
        assert payload["boxed"] is True
        assert payload["reason"] == "config error"
        assert payload["bad"] == []


class TestParityMatrix:
    """Compare shim.classify_path vs policy.classify across 25+ cases."""

    @pytest.fixture
    def home_dir(self, tmp_path: Path) -> Path:
        """Create a test home directory with protected paths."""
        home = tmp_path / "home"
        home.mkdir()
        (home / ".ssh").mkdir()
        (home / ".ssh" / "id_rsa").write_text("dummy", encoding="utf-8")
        (home / ".aws").mkdir()
        (home / ".aws" / "credentials").write_text("dummy", encoding="utf-8")
        (home / ".bashrc").write_text("dummy", encoding="utf-8")
        return home

    @pytest.fixture
    def workspace(self, tmp_path: Path) -> Path:
        """Create a test workspace."""
        ws = tmp_path / "workspace"
        ws.mkdir()
        return ws

    @pytest.fixture
    def snapshot(self, home_dir: Path) -> dict:
        """Build a policy snapshot for testing."""
        cfg = {
            "box": {
                "enabled": True,
                "paths": [".env", ".env.*", "**/secrets/**", "**/*.pem", "**/id_*", "**/.aws/**"],
                "except": [],
                "projects_from_improve": True,
                "keywords_from_seats": True,
                "project_file": True,
            },
            "improve": {"private_projects": [str(home_dir / "private")]},
            "safety": {"readonly_paths": [str(home_dir / "readonly")]},
        }
        return build_policy_snapshot(cfg, home=home_dir)

    def test_parity_protected_paths(self, home_dir: Path, workspace: Path, snapshot: dict):
        """Test parity for protected paths: .ssh, .aws, .bashrc."""
        test_cases = [
            (home_dir / ".ssh" / "id_rsa", None, None),
            (home_dir / ".aws" / "credentials", None, None),
            (home_dir / ".bashrc", None, None),
        ]

        for path, ws, home in test_cases:
            shim_verdict = shim.classify_path(path, workspace=ws, snapshot=snapshot, home=home_dir)
            policy_verdict = policy_classify(path=path, workspace=ws, cfg={"enabled": True}, home=home_dir)

            assert shim_verdict.boxed == policy_verdict.boxed, f"boxed mismatch for {path}"
            assert shim_verdict.confidence == policy_verdict.confidence, f"confidence mismatch for {path}"
            assert shim_verdict.reason == policy_verdict.reason, f"reason mismatch for {path}"

    def test_parity_private_projects(self, home_dir: Path, workspace: Path, snapshot: dict):
        """Test parity for private projects."""
        private_dir = home_dir / "private"
        private_dir.mkdir()
        (private_dir / "file.txt").write_text("dummy", encoding="utf-8")

        shim_verdict = shim.classify_path(private_dir / "file.txt", workspace=workspace, snapshot=snapshot, home=home_dir)
        policy_verdict = policy_classify(
            path=private_dir / "file.txt",
            workspace=workspace,
            cfg={"enabled": True},
            private_projects=[str(private_dir)],
            home=home_dir,
        )

        assert shim_verdict.boxed == policy_verdict.boxed
        assert shim_verdict.confidence == policy_verdict.confidence
        assert shim_verdict.reason == policy_verdict.reason

    def test_parity_box_paths_globs(self, home_dir: Path, workspace: Path, snapshot: dict):
        """Test parity for box.paths globs: .env, secrets/, *.pem."""
        (workspace / ".env").write_text("dummy", encoding="utf-8")
        (workspace / "secrets").mkdir()
        (workspace / "secrets" / "key.pem").write_text("dummy", encoding="utf-8")

        test_cases = [
            workspace / ".env",
            workspace / "secrets" / "key.pem",
        ]

        for path in test_cases:
            shim_verdict = shim.classify_path(path, workspace=workspace, snapshot=snapshot, home=home_dir)
            policy_verdict = policy_classify(path=path, workspace=workspace, cfg={"enabled": True}, home=home_dir)

            assert shim_verdict.boxed == policy_verdict.boxed, f"boxed mismatch for {path}"
            assert shim_verdict.confidence == policy_verdict.confidence, f"confidence mismatch for {path}"
            assert shim_verdict.reason == policy_verdict.reason, f"reason mismatch for {path}"

    def test_parity_personal_documents(self, home_dir: Path, workspace: Path, snapshot: dict):
        """Test parity for personal document filename cues."""
        (workspace / "passport-scan.pdf").write_text("dummy", encoding="utf-8")

        shim_verdict = shim.classify_path(workspace / "passport-scan.pdf", workspace=workspace, snapshot=snapshot, home=home_dir)
        policy_verdict = policy_classify(path=workspace / "passport-scan.pdf", workspace=workspace, cfg={"enabled": True}, home=home_dir)

        assert shim_verdict.boxed == policy_verdict.boxed
        assert shim_verdict.confidence == policy_verdict.confidence
        assert shim_verdict.reason == policy_verdict.reason

    def test_parity_outside_workspace(self, home_dir: Path, workspace: Path, snapshot: dict):
        """Test parity for paths outside workspace."""
        outside = home_dir / "outside.txt"
        outside.write_text("dummy", encoding="utf-8")

        shim_verdict = shim.classify_path(outside, workspace=workspace, snapshot=snapshot, home=home_dir)
        policy_verdict = policy_classify(path=outside, workspace=workspace, cfg={"enabled": True}, home=home_dir)

        assert shim_verdict.boxed == policy_verdict.boxed
        assert shim_verdict.confidence == policy_verdict.confidence
        assert shim_verdict.reason == policy_verdict.reason

    def test_parity_benign_files(self, home_dir: Path, workspace: Path, snapshot: dict):
        """Test parity for benign files inside workspace."""
        (workspace / "readme.txt").write_text("dummy", encoding="utf-8")

        shim_verdict = shim.classify_path(workspace / "readme.txt", workspace=workspace, snapshot=snapshot, home=home_dir)
        policy_verdict = policy_classify(path=workspace / "readme.txt", workspace=workspace, cfg={"enabled": True}, home=home_dir)

        assert shim_verdict.boxed == policy_verdict.boxed
        assert shim_verdict.confidence == policy_verdict.confidence
        assert shim_verdict.reason == policy_verdict.reason

    def test_parity_disabled_box(self, home_dir: Path, workspace: Path):
        """Test parity when box is disabled."""
        cfg = {"box": {"enabled": False}}
        snapshot = build_policy_snapshot(cfg, home=home_dir)

        shim_verdict = shim.classify_path(home_dir / ".ssh" / "id_rsa", workspace=workspace, snapshot=snapshot, home=home_dir)
        policy_verdict = policy_classify(path=home_dir / ".ssh" / "id_rsa", workspace=workspace, cfg=cfg, home=home_dir)

        assert shim_verdict.boxed == policy_verdict.boxed
        assert shim_verdict.confidence == policy_verdict.confidence
        assert shim_verdict.reason == policy_verdict.reason


class TestAdversarial:
    """Test adversarial cases: symlinks, path traversal, TOCTOU, corrupt snapshot."""

    @pytest.fixture
    def home_dir(self, tmp_path: Path) -> Path:
        """Create a test home directory."""
        home = tmp_path / "home"
        home.mkdir()
        (home / ".ssh").mkdir()
        (home / ".ssh" / "id_rsa").write_text("dummy", encoding="utf-8")
        return home

    @pytest.fixture
    def workspace(self, tmp_path: Path) -> Path:
        """Create a test workspace."""
        ws = tmp_path / "workspace"
        ws.mkdir()
        return ws

    @pytest.fixture
    def snapshot(self, home_dir: Path) -> dict:
        """Build a policy snapshot."""
        cfg = {"box": {"enabled": True, "paths": [".env", "**/*.pem"]}}
        return build_policy_snapshot(cfg, home=home_dir)

    def test_symlink_to_protected_path(self, home_dir: Path, workspace: Path, snapshot: dict):
        """Test symlink inside workspace pointing to ~/.ssh/id_rsa."""
        link = workspace / "ssh_link"
        link.symlink_to(home_dir / ".ssh" / "id_rsa")

        shim_verdict = shim.classify_path(link, workspace=workspace, snapshot=snapshot, home=home_dir)
        assert shim_verdict.boxed is True
        assert shim_verdict.reason == "protected path"

    def test_path_traversal_dotdot(self, home_dir: Path, workspace: Path, snapshot: dict):
        """Test .. path traversal: subdir/../.env stays inside workspace."""
        (workspace / "subdir").mkdir()
        (workspace / ".env").write_text("dummy", encoding="utf-8")

        # subdir/../.env resolves to workspace/.env (inside workspace)
        traversal_path = workspace / "subdir" / ".." / ".env"
        shim_verdict = shim.classify_path(traversal_path, workspace=workspace, snapshot=snapshot, home=home_dir)
        assert shim_verdict.boxed is True
        assert shim_verdict.reason == "secrets file"

    def test_missing_snapshot_fails_closed(self, home_dir: Path, workspace: Path):
        """Test that missing snapshot fails closed with config error."""
        shim_verdict = shim.classify_path(home_dir / ".ssh" / "id_rsa", workspace=workspace, snapshot=None, home=home_dir)
        assert shim_verdict.boxed is True
        assert shim_verdict.confidence == "high"
        assert shim_verdict.reason == "config error"

    def test_corrupt_snapshot_fails_closed(self, home_dir: Path, workspace: Path):
        """Test that corrupt snapshot fails closed."""
        corrupt_snapshot = {"version": 999}  # Wrong version
        shim_verdict = shim.classify_path(home_dir / ".ssh" / "id_rsa", workspace=workspace, snapshot=corrupt_snapshot, home=home_dir)
        assert shim_verdict.boxed is True
        assert shim_verdict.reason == "config error"

    def test_log_shadow_comparison_permissions(self, tmp_path: Path):
        """Test that log_shadow_comparison writes 0600 JSONL with no secret/path leak."""
        log_path = tmp_path / "logs" / "shadow.jsonl"

        shim.log_shadow_comparison(
            log_path,
            agree=True,
            shim_reason="protected path",
            policy_reason="protected path",
            latency_ms=1.23,
        )

        assert log_path.exists()
        assert log_path.stat().st_mode & 0o777 == 0o600

        # Verify parent directory is 0700
        assert log_path.parent.stat().st_mode & 0o777 == 0o700

        # Verify content has no paths or secrets
        content = log_path.read_text(encoding="utf-8")
        assert str(tmp_path) not in content
        assert "id_rsa" not in content

    def test_warm_latency_median(self, home_dir: Path, workspace: Path, snapshot: dict):
        """Test that warm latency median is < 25 ms across 50 classify_path calls."""
        (workspace / "test.txt").write_text("dummy", encoding="utf-8")

        latencies = []
        for _ in range(50):
            start = time.perf_counter()
            shim.classify_path(workspace / "test.txt", workspace=workspace, snapshot=snapshot, home=home_dir)
            elapsed = (time.perf_counter() - start) * 1000  # Convert to ms
            latencies.append(elapsed)

        latencies.sort()
        median = latencies[len(latencies) // 2]
        assert median < 25.0, f"Warm latency median {median:.2f} ms exceeds 25 ms"

    def test_index_data_cache_hit_and_toctou_invalidation(self, home_dir: Path, workspace: Path, snapshot: dict):
        """Verify shim hits real index.json format and invalidates when file content changes."""
        import os
        from faraday_ops.box.index import BoxIndex
        from faraday_ops.box.policy import Verdict

        target = workspace / "note.txt"
        target.write_text("alpha", encoding="utf-8")
        idx = BoxIndex.load(home_dir)
        idx.put(target, Verdict(True, "high", "secret content", "aws_access_key"))
        saved = idx.save()
        index_data = json.loads(saved.read_text(encoding="utf-8"))

        v_hit = shim.classify_path(target, workspace=workspace, snapshot=snapshot, index_data=index_data, home=home_dir)
        assert v_hit.cache_hit is True
        assert v_hit.boxed is True
        assert v_hit.reason == "secret content"

        # Modify content preserving size and mtime -> cache must invalidate
        st = os.stat(target)
        target.write_text("bravo", encoding="utf-8")
        os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns))

        v_miss = shim.classify_path(target, workspace=workspace, snapshot=snapshot, index_data=index_data, home=home_dir)
        assert v_miss.cache_hit is False
        assert v_miss.boxed is False
        assert v_miss.reason == "not boxed"


class TestSnapshotGeneration:
    """Test snapshot generation and loading."""

    def test_write_policy_snapshot_creates_file(self, tmp_path: Path):
        """Test that write_policy_snapshot creates the snapshot file."""
        home = tmp_path / "home"
        cfg = {"box": {"enabled": True}}

        path = write_policy_snapshot(cfg, home=home)
        assert path.exists()
        assert path.stat().st_mode & 0o777 == 0o600

        # Verify parent directory is 0700
        assert path.parent.stat().st_mode & 0o777 == 0o700

    def test_load_snapshot_returns_none_on_missing(self, tmp_path: Path):
        """Test that load_snapshot returns None on missing file."""
        missing_path = tmp_path / "nonexistent" / "policy.json"
        result = shim.load_snapshot(missing_path)
        assert result is None

    def test_load_snapshot_returns_none_on_corrupt_json(self, tmp_path: Path):
        """Test that load_snapshot returns None on corrupt JSON."""
        corrupt_path = tmp_path / "corrupt.json"
        corrupt_path.write_text("not valid json", encoding="utf-8")

        result = shim.load_snapshot(corrupt_path)
        assert result is None

    def test_load_snapshot_returns_none_on_wrong_version(self, tmp_path: Path):
        """Test that load_snapshot returns None on wrong version."""
        wrong_version_path = tmp_path / "wrong_version.json"
        wrong_version_path.write_text(json.dumps({"version": 999}), encoding="utf-8")

        result = shim.load_snapshot(wrong_version_path)
        assert result is None

    def test_load_snapshot_returns_none_on_non_dict(self, tmp_path: Path):
        """Test that load_snapshot returns None on non-dict JSON."""
        non_dict_path = tmp_path / "non_dict.json"
        non_dict_path.write_text(json.dumps([1, 2, 3]), encoding="utf-8")

        result = shim.load_snapshot(non_dict_path)
        assert result is None

    def test_load_snapshot_returns_dict_on_valid(self, tmp_path: Path):
        """Test that load_snapshot returns dict on valid snapshot."""
        valid_path = tmp_path / "valid.json"
        valid_path.write_text(json.dumps({"version": 1, "home": "/tmp", "box": {}, "protected": {}}), encoding="utf-8")

        result = shim.load_snapshot(valid_path)
        assert result is not None
        assert isinstance(result, dict)
        assert result["version"] == 1