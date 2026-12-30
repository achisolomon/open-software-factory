#!/usr/bin/env python3
"""Run every tests/test_*.py file in its own process, several at a time. Same tests as `python3 -m unittest discover -s tests`.

  python3 tests/run_parallel.py [-j N]    N defaults to the number of CPUs

Fails when a file fails, runs no tests, or has a skip or an expected failure (its summary line must be plain "OK").
Stdlib only, Python 3.9+.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import os
from pathlib import Path
import re
import subprocess
import sys
import time

TESTS = Path(__file__).resolve().parent
RAN = re.compile(r"^Ran (\d+) tests? in ", re.M)


def run(path):
    folder = path.parent
    start = time.monotonic()
    proc = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", str(folder), "-p", path.name],
                          cwd=folder.parent, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, errors="replace")
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    ran = RAN.findall(proc.stdout)
    count = int(ran[-1]) if ran else 0
    ok = proc.returncode == 0 and count > 0 and lines[-1] == "OK"
    return path, ok, count, time.monotonic() - start, proc.stdout


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("-j", "--jobs", type=int, default=os.cpu_count() or 2)
    parser.add_argument("--dir", type=Path, default=TESTS, help="folder with the test files (default: this one)")
    args = parser.parse_args()
    jobs = max(1, args.jobs)
    # Biggest files first, so a long one does not start last and hold up the end of the run.
    files = sorted(args.dir.resolve().glob("test_*.py"), key=lambda p: p.stat().st_size, reverse=True)
    failed, total = [], 0
    with ThreadPoolExecutor(jobs) as pool:
        for done in as_completed([pool.submit(run, path) for path in files]):
            path, ok, count, seconds, output = done.result()
            total += count
            print(f"{'ok  ' if ok else 'FAIL'} {seconds:6.1f}s {count:5d} tests  {path.name}", flush=True)
            if not ok:
                failed.append((path.name, output))
    for name, output in failed:
        print(f"\n===== {name} =====\n{output}")
    print(f"\nRan {total} tests in {len(files)} files, {len(failed)} files failed")
    return 1 if failed or not total else 0


if __name__ == "__main__":
    sys.exit(main())
