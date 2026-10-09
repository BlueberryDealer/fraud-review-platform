"""Poll service endpoints once per second and record availability.

Run from an allowlisted machine while a resilience test is in progress:

    python tests/scripts/probe_availability.py --base http://<alb-dns> \
        --paths /livez /health --seconds 300 --out evidence/aws/resilience-task-stop.csv

Writes one CSV row per request and a summary alongside it.
"""

import argparse
import csv
from datetime import datetime, timezone
from pathlib import Path
import time
import urllib.error
import urllib.request


def request(url, timeout):
    started = time.monotonic()
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            status = response.status
    except urllib.error.HTTPError as error:
        status = error.code
    except Exception:
        status = 0  # connection refused, reset or timed out
    return status, round((time.monotonic() - started) * 1000)


def summarise(path, results):
    ok = [r for r in results if r[1] == 200]
    longest = current = 0.0
    previous = None
    for when, status in [(r[0], r[1]) for r in results]:
        if status != 200:
            current += (when - previous) if previous is not None and current else 1.0
            longest = max(longest, current)
        else:
            current = 0.0
        previous = when
    failures = [r for r in results if r[1] != 200]
    return (f"{path}: {len(results)} requests, {len(ok)} returned 200 "
            f"({100 * len(ok) / max(len(results), 1):.2f}% available), "
            f"longest continuous failure {longest:.0f}s"
            + (f", non-200 statuses seen: {sorted({r[1] for r in failures})}" if failures else ""))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base", required=True, help="e.g. http://my-alb-123.ap-southeast-1.elb.amazonaws.com")
    parser.add_argument("--paths", nargs="+", default=["/livez"])
    parser.add_argument("--seconds", type=int, default=300)
    parser.add_argument("--timeout", type=float, default=3.0)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    base = args.base.rstrip("/")
    results = {path: [] for path in args.paths}
    end = time.monotonic() + args.seconds
    with args.out.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["utc", "path", "status", "latency_ms"])
        while time.monotonic() < end:
            tick = time.monotonic()
            for path in args.paths:
                status, latency = request(base + path, args.timeout)
                writer.writerow([datetime.now(timezone.utc).isoformat(timespec="seconds"), path, status, latency])
                results[path].append((time.monotonic(), status))
            stream.flush()
            time.sleep(max(0.0, 1.0 - (time.monotonic() - tick)))
    lines = [f"Probe of {len(args.paths)} path(s) for {args.seconds}s, finished "
             f"{datetime.now(timezone.utc).isoformat(timespec='seconds')}"]
    lines += [summarise(path, rows) for path, rows in results.items()]
    summary = args.out.with_suffix(".summary.txt")
    summary.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    print(f"Rows: {args.out}\nSummary: {summary}")


if __name__ == "__main__":
    main()
