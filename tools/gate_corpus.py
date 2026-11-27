#!/usr/bin/env python3
"""What the static gate misses, measured.

`ruff` and `py_compile` answer "does it parse". This corpus answers "does the
gate catch code that parses and is still wrong". Every case here is a valid
Python program, so a static-only gate passes all of them by construction.

    python tools/gate_corpus.py            # both columns
    python tools/gate_corpus.py --static   # no execution (works without systemd)

Exit code is 0 when the behavioural column rejects every wrong case and accepts
every correct one, 1 otherwise - so it can run in CI on a host with a sandbox.
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from mcp_servers import verifier_gate

WRONG = {
    "exits_nonzero": "raise SystemExit('deliberate failure')\n",
    "raises": "raise RuntimeError('boom')\n",
    "asserts_false": "assert 1 + 1 == 3, 'arithmetic is wrong'\n",
    "divide_by_zero": "print(1 / 0)\n",
    "missing_file": "open('/nonexistent/input.csv').read()\n",
    "bad_json": "import json\njson.loads('{not json')\n",
    "missing_import": "import module_that_does_not_exist\n",
    "wrong_type": "print('a' + 1)\n",
    "index_error": "rows = []\nprint(rows[0])\n",
    # Also proves the network is blocked: this cannot succeed inside the scope.
    "reaches_the_network": (
        "import socket\n"
        "socket.create_connection(('1.1.1.1', 443), timeout=2)\n"
    ),
}

CORRECT = {
    "prints": "print('hello')\n",
    "arithmetic": "print(sum(range(10)))\n",
    "json_roundtrip": "import json\nassert json.loads(json.dumps({'a': 1})) == {'a': 1}\n",
    "writes_scratch": (
        "import pathlib\n"
        "p = pathlib.Path('note.txt')\n"
        "p.write_text('ok')\n"
        "assert p.read_text() == 'ok'\n"
    ),
    "sqlite_scratch": (
        "import sqlite3\n"
        "c = sqlite3.connect(':memory:')\n"
        "c.execute('create table t(x)')\n"
        "c.execute('insert into t values (1)')\n"
        "assert c.execute('select x from t').fetchone()[0] == 1\n"
    ),
    "exits_zero": "raise SystemExit(0)\n",
    "dataclass": (
        "from dataclasses import dataclass\n"
        "@dataclass\n"
        "class P:\n"
        "    x: int\n"
        "assert P(2).x == 2\n"
    ),
    "comprehension": "assert [n * 2 for n in range(3)] == [0, 2, 4]\n",
    "function": "def add(a, b):\n    return a + b\nassert add(2, 3) == 5\n",
    "csv_scratch": (
        "import csv, io\n"
        "buf = io.StringIO()\n"
        "csv.writer(buf).writerow(['a', 'b'])\n"
        "assert buf.getvalue().strip() == 'a,b'\n"
    ),
}


def run(case: str, *, behavioural: bool, db: Path) -> dict:
    return verifier_gate.verify_artifact(case, "python", db_path=db, behavioural=behavioural)


def measure(*, behavioural: bool, db: Path) -> dict:
    wrong_caught = [name for name, code in WRONG.items() if not run(code, behavioural=behavioural, db=db)["verified"]]
    correct_passed = [name for name, code in CORRECT.items() if run(code, behavioural=behavioural, db=db)["verified"]]
    return {
        "behavioural": behavioural,
        "wrong_caught": len(wrong_caught),
        "wrong_total": len(WRONG),
        "correct_passed": len(correct_passed),
        "correct_total": len(CORRECT),
        "missed": sorted(set(WRONG) - set(wrong_caught)),
        "rejected_good": sorted(set(CORRECT) - set(correct_passed)),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Measure what the gate catches")
    parser.add_argument("--static", action="store_true", help="skip the behavioural column")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    db = Path(tempfile.mkdtemp(prefix="gate-corpus-")) / "knowledge.db"
    rows = [measure(behavioural=False, db=db)]
    if not args.static:
        rows.append(measure(behavioural=True, db=db))

    if args.json:
        print(json.dumps(rows, indent=2))
    else:
        print(f"{'mode':14} {'wrong caught':>14} {'correct passed':>16}")
        for row in rows:
            mode = "behavioural" if row["behavioural"] else "static only"
            print(
                f"{mode:14} {row['wrong_caught']:>8}/{row['wrong_total']:<5}"
                f" {row['correct_passed']:>10}/{row['correct_total']:<5}"
            )
            if row["missed"]:
                print(f"    missed: {', '.join(row['missed'])}")
            if row["rejected_good"]:
                print(f"    wrongly rejected: {', '.join(row['rejected_good'])}")

    last = rows[-1]
    return 0 if last["wrong_caught"] == last["wrong_total"] and last["correct_passed"] == last["correct_total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
