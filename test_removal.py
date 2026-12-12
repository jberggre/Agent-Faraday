from faraday_ops import launchd, units
import subprocess
from pathlib import Path
import tempfile

tmp = Path(tempfile.mkdtemp())
agents = tmp / "agents"
agents.mkdir()

spec_a = units.parse_daemon({
    'name': 'agent-a',
    'command': ['/usr/bin/python', '-m', 'faraday_ops', 'check'],
    'cwd': '/tmp',
    'cadence': {'tier': 'daily_light', 'at': '02:30'},
    'gpu_policy': 'cpu_only'
})
spec_b = units.parse_daemon({
    'name': 'agent-b',
    'command': ['/usr/bin/python', '-m', 'faraday_ops', 'check'],
    'cwd': '/tmp',
    'cadence': {'tier': 'daily_light', 'at': '02:30'},
    'gpu_policy': 'cpu_only'
})

calls = []
def runner(argv):
    calls.append(argv)
    return subprocess.CompletedProcess(argv, 0, '', '')

launchd.apply([spec_a, spec_b], agents_dir=agents, run=True, runner=runner)
print('After first apply, files:', list(agents.glob('*.plist')))

calls.clear()
report2 = launchd.apply([spec_a], agents_dir=agents, run=True, runner=runner, only=['agent-a'])
print('After second apply, removed:', report2.removed)
print('Bootout calls:', [c for c in calls if 'bootout' in c])
print('All calls:', calls)