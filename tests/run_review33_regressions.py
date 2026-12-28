"""Run ONLY reviewed isolated regressions, at most twenty cases per subprocess."""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path('/app')
files = ['test_variation_detector.py', 'test_worker_gate_and_parser.py',
         'test_delivery28_isolated.py', 'test_delivery29_focused.py']
env = dict(os.environ, PYTHONPATH='/app/backend:/app/tests')
failed = False
for name in files:
    path = str(ROOT / 'backend/tests' / name)
    collected = subprocess.run([sys.executable, '-m', 'pytest', path, '--collect-only', '-q'],
                               cwd=ROOT, env=env, text=True, capture_output=True)
    if collected.returncode:
        print(collected.stdout, collected.stderr)
        raise SystemExit(collected.returncode)
    nodes = [line for line in collected.stdout.splitlines() if line.startswith('backend/tests/') and '::' in line]
    if not nodes:
        raise RuntimeError(f'No cases collected: {name}')
    for offset in range(0, len(nodes), 20):
        report = ROOT / 'test_reports/pytest' / f'review33_{name[:-3]}_{offset//20+1}.xml'
        result = subprocess.run([sys.executable, '-m', 'pytest', '-p', 'review33_network_guard',
                                 *nodes[offset:offset+20], '-q', '--tb=short', f'--junitxml={report}'],
                                cwd=ROOT, env=env)
        print(f'RESULT {name} batch {offset//20+1}: exit={result.returncode}', flush=True)
        failed = failed or result.returncode != 0
raise SystemExit(1 if failed else 0)