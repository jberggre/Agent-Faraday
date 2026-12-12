from faraday_ops import launchd, units
import plistlib
from pathlib import Path
import tempfile

tmp = Path(tempfile.mkdtemp())
agents = tmp / "agents"
agents.mkdir()

# Create a foreign plist without FARADAY_UNIT
foreign_plist = agents / "dev.faraday.node.plist"
foreign_plist.write_bytes(b"fake plist content")

# Create a plist with FARADAY_UNIT but no matching spec
orphan_plist = agents / "dev.faraday.orphan.plist"
orphan_dict = {
    "Label": "dev.faraday.orphan",
    "EnvironmentVariables": {"FARADAY_UNIT": "orphan"},
}
orphan_plist.write_bytes(plistlib.dumps(orphan_dict))

# Check drift
spec = units.parse_daemon({
    'name': 'worker',
    'command': ['/usr/bin/python', '-m', 'faraday_ops', 'check'],
    'cwd': '/tmp',
    'cadence': {'tier': 'daily_light', 'at': '02:30'},
    'gpu_policy': 'cpu_only'
})
launchd.apply([spec], agents_dir=agents, run=False)

report = launchd.drift([spec], agents_dir=agents)
print("Report:", report)
print("Orphaned:", report["orphaned"])
print("Files in agents:", list(agents.glob("*.plist")))