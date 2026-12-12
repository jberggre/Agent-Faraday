"""Tests for the leak guard."""
from tests.leak_guard import faraday_agents, new_agents


def test_new_agents_names_only_new_faraday_plists(tmp_path):
    """new_agents returns only the new dev.faraday.*.plist files."""
    # Create a folder with one plist before
    (tmp_path / "dev.faraday.node.plist").write_text("<plist/>")
    before = faraday_agents(tmp_path)
    assert before == {"dev.faraday.node.plist"}

    # Now add another faraday plist and a non-faraday plist
    (tmp_path / "dev.faraday.worker.plist").write_text("<plist/>")
    (tmp_path / "com.other.plist").write_text("<plist/>")

    result = new_agents(before, tmp_path)
    assert result == ["dev.faraday.worker.plist"]


def test_a_missing_folder_has_no_agents(tmp_path):
    """faraday_agents returns empty set for a missing folder."""
    assert faraday_agents(tmp_path / "nope") == set()