"""Send sustained concurrent requests to exercise load-balancer scaling.

    python tests/scripts/generate_load.py --url http://<alb-dns>/livez --workers 8 --minutes 8
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import time
import urllib.error
import urllib.request


def worker(url, deadline):
    sent = ok = 0
    while time.monotonic() < deadline:
        sent += 1
        try:
            with urllib.request.urlopen(url, timeout=5) as response:
                ok += response.status == 200
        except (urllib.error.URLError, OSError):
            pass
    return sent, ok


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", required=True)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--minutes", type=float, default=8)
    args = parser.parse_args()
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    deadline = time.monotonic() + args.minutes * 60
    with ThreadPoolExecutor(args.workers) as pool:
        results = list(pool.map(lambda _: worker(args.url, deadline), range(args.workers)))
    sent, ok = sum(r[0] for r in results), sum(r[1] for r in results)
    print(f"Started {started}, {args.workers} workers for {args.minutes} min: "
          f"{sent} requests, {ok} returned 200, about {sent / (args.minutes * 60):.1f} requests/s")


if __name__ == "__main__":
    main()
