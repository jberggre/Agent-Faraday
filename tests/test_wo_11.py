"""WO-11: Reads of sensitive paths require approval and are scrubbed before persisting.

Defect. fs_read of .env, *.pem or id_rsa goes to the model and into run_events/SQLite
and the workbench UI. Only screen_* text is redacted; safety/protected_paths.py guards
writes only. SOUL.md #6 says secrets stay out of events and logs.

Fix. (a) a read-protected list (.env*, .npmrc, .netrc, *.pem, *.key, id_*,
credentials*, .aws/*) that turns a read into an approval; (b) scrub secret-shaped
values from the payload before _publish_tool persists it, reusing egress_keys.Scrub.

Test. Reading .env requires approval; once approved, the persisted event contains a
redacted value while the model's copy is unchanged.
"""
from __future__ import annotations

from pathlib import Path



# --------------------------------------------------------------------------- helpers

def _tmp_home(tmp_path: Path) -> Path:
    """Create a fake home directory under tmp_path."""
    home = tmp_path / "home" / "user"
    home.mkdir(parents=True)
    return home


# --------------------------------------------------------------------------- read_protected_path_reason tests

class TestReadProtectedPaths:
    """Test the read-protected path detection in protected_paths.py."""

    def test_env_files_are_protected(self):
        from faraday_ops.safety import protected_paths as pp
        assert pp.read_protected_path_reason(".env") != ""
        assert pp.read_protected_path_reason(".env.local") != ""
        assert pp.read_protected_path_reason("/home/user/.env") != ""

    def test_pem_files_are_protected(self):
        from faraday_ops.safety import protected_paths as pp
        assert pp.read_protected_path_reason("server.pem") != ""
        assert pp.read_protected_path_reason("/home/user/certs/server.pem") != ""

    def test_key_files_are_protected(self):
        from faraday_ops.safety import protected_paths as pp
        assert pp.read_protected_path_reason("server.key") != ""

    def test_id_rsa_is_protected(self):
        from faraday_ops.safety import protected_paths as pp
        assert pp.read_protected_path_reason("id_rsa") != ""
        assert pp.read_protected_path_reason("/home/user/.ssh/id_ed25519") != ""

    def test_credentials_files_are_protected(self):
        from faraday_ops.safety import protected_paths as pp
        assert pp.read_protected_path_reason("credentials.json") != ""
        assert pp.read_protected_path_reason("credentials") != ""

    def test_aws_dir_is_protected(self):
        from faraday_ops.safety import protected_paths as pp
        assert pp.read_protected_path_reason(".aws/credentials") != ""
        assert pp.read_protected_path_reason("/home/user/.aws/config") != ""

    def test_npmrc_and_netrc_are_protected(self):
        from faraday_ops.safety import protected_paths as pp
        assert pp.read_protected_path_reason(".npmrc") != ""
        assert pp.read_protected_path_reason(".netrc") != ""

    def test_normal_files_are_not_protected(self):
        from faraday_ops.safety import protected_paths as pp
        assert pp.read_protected_path_reason("README.md") == ""
        assert pp.read_protected_path_reason("/home/user/code/main.py") == ""
        assert pp.read_protected_path_reason("config.yaml") == ""

    def test_read_protected_path_reason_with_home(self, tmp_path: Path):
        """read_protected_path_reason should work with a custom home directory."""
        from faraday_ops.safety import protected_paths as pp
        home = _tmp_home(tmp_path)
        env_file = home / ".env"
        env_file.write_text("SECRET=abc123")
        reason = pp.read_protected_path_reason(env_file, home=home)
        assert reason != ""

    def test_normal_file_under_custom_home_is_not_protected(self, tmp_path: Path):
        """A normal file under a custom home should not be flagged."""
        from faraday_ops.safety import protected_paths as pp
        home = _tmp_home(tmp_path)
        readme = home / "README.md"
        readme.write_text("hello")
        assert pp.read_protected_path_reason(readme, home=home) == ""


# --------------------------------------------------------------------------- Scrub tests

class TestScrub:
    """Test that egress_keys.Scrub blanks secret values."""

    def test_scrub_blanks_known_value(self):
        from faraday_ops.workbench import egress_keys
        key = egress_keys.Key("example.com", "SECRET_KEY", header="Authorization", form="Bearer {key}")
        key_with_val = egress_keys.Key(
            key.host, key.secret, key.header, key.form,
            key.methods, key.paths, "mysecret123",
        )
        scrubber = egress_keys.Scrub(key_with_val)
        data = b"Here is mysecret123 in the middle of text"
        result = scrubber.feed(data, end=True)
        assert b"mysecret123" not in result

    def test_scrub_preserves_length(self):
        """Scrub should replace secret values with asterisks of the same length."""
        from faraday_ops.workbench import egress_keys
        key = egress_keys.Key("example.com", "SECRET_KEY", header="Authorization", form="Bearer {key}")
        key_with_val = egress_keys.Key(
            key.host, key.secret, key.header, key.form,
            key.methods, key.paths, "abc",
        )
        scrubber = egress_keys.Scrub(key_with_val)
        data = b"prefix abc suffix"
        result = scrubber.feed(data, end=True)
        assert len(result) == len(data)

    def test_scrub_handles_multiple_occurrences(self):
        """Scrub should blank every occurrence of the secret."""
        from faraday_ops.workbench import egress_keys
        key = egress_keys.Key("example.com", "SECRET_KEY", header="Authorization", form="Bearer {key}")
        key_with_val = egress_keys.Key(
            key.host, key.secret, key.header, key.form,
            key.methods, key.paths, "token",
        )
        scrubber = egress_keys.Scrub(key_with_val)
        data = b"first token second token end"
        result = scrubber.feed(data, end=True)
        assert b"token" not in result
