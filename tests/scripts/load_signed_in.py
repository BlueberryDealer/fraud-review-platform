"""Steady load through the load balancer while signed in, to exercise auto scaling.

    COOKIE='<Cookie header of a signed-in browser>' python tests/scripts/load_signed_in.py https://<alb>/livez 10 12

Sends RATE requests a second for MINUTES and prints one summary line a minute. The first
request must return 200, or nothing is sent: without a valid session the load balancer
answers with a redirect and no request reaches the tasks. The certificate is self-signed,
so it is not verified; the cookie is read from the environment and never written out.
"""
import os, ssl, sys, threading, time, urllib.request, urllib.error
from collections import Counter
from datetime import datetime, timezone
URL, RATE, MINUTES = sys.argv[1], float(sys.argv[2]), float(sys.argv[3])
COOKIE = os.environ["COOKIE"]
ctx = ssl.create_default_context(); ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k): return None
opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx), NoRedirect)
def get():
    req = urllib.request.Request(URL, headers={"Cookie": COOKIE})
    try:
        with opener.open(req, timeout=10) as r: return r.status
    except urllib.error.HTTPError as e: return e.code
    except Exception: return "error"
now = lambda: datetime.now(timezone.utc).strftime("%H:%M:%S")
first = get()
if first != 200:
    sys.exit(f"First request returned {first}, not 200: the cookie is missing or expired. Nothing sent.")
counts, lock = Counter(), threading.Lock()
def one():
    s = get()
    with lock: counts[s] += 1
print(f"{now()} UTC start: {RATE:g} requests/s to {URL.split('/',3)[-1] or '/'} for {MINUTES:g} min", flush=True)
end, minute_end, total = time.time() + MINUTES * 60, time.time() + 60, Counter()
while time.time() < end:
    t = time.time(); threading.Thread(target=one, daemon=True).start()
    if time.time() >= minute_end:
        with lock: snap = dict(counts); total.update(counts); counts.clear()
        print(f"{now()} UTC last minute: {snap}", flush=True); minute_end += 60
    time.sleep(max(0, 1 / RATE - (time.time() - t)))
time.sleep(3); total.update(counts)
print(f"{now()} UTC stop. Total: {dict(total)}", flush=True)
