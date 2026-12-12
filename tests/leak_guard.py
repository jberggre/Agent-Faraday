"""Guard against test leaks into the real LaunchAgents folder."""
from pathlib import Path


def faraday_agents(folder: Path) -> set[str]:
    """Return the names of dev.faraday.*.plist files in folder, or empty set if missing."""
    if not folder.exists():
        return set()
    return {p.name for p in folder.glob("dev.faraday.*.plist")}


def new_agents(before: set[str], folder: Path) -> list[str]:
    """Return sorted names now in folder that are not in before."""
    current = faraday_agents(folder)
    return sorted(current - before)