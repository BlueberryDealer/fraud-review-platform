from pathlib import Path
p = Path("src/analyst_workspace.py")
s = p.read_bytes().decode("utf-8")
nl = "\r\n" if "\r\n" in s else "\n"
s = s.replace("\r\n", "\n")

edits = [
    ("import asyncio\n", "import asyncio\nimport os\n"),
    ('    host = f"127.0.0.1:{port}"\n    origin = f"http://{host}"\n',
     '    local_host = f"127.0.0.1:{port}"\n'
     '    # Comma-separated. Behind a load balancer set ALLOWED_HOSTS to the ALB DNS\n'
     '    # name and ALLOWED_ORIGINS to its https:// origin; locally nothing changes.\n'
     '    hosts = {h.strip() for h in os.environ.get("ALLOWED_HOSTS", local_host).split(",") if h.strip()}\n'
     '    origins = {o.strip() for o in os.environ.get("ALLOWED_ORIGINS", f"http://{local_host}").split(",") if o.strip()}\n'),
    ('        if request.headers.getlist("host") != [host]:\n'
     '            response = JSONResponse({"error": "Use the configured loopback address."}, status_code=400)\n',
     '        # Load balancer health checks address the task IP directly, so /health is\n'
     '        # exempt from the host check. It reports readiness only.\n'
     '        if request.url.path != "/health" and (\n'
     '            len(request.headers.getlist("host")) != 1 or request.headers.get("host") not in hosts\n'
     '        ):\n'
     '            response = JSONResponse({"error": "Host not allowed."}, status_code=400)\n'),
    ('            or request.headers.get("origin") not in (None, origin)\n',
     '            or request.headers.get("origin") not in origins | {None}\n'),
]
for old, new in edits:
    if s.count(old) != 1:
        raise SystemExit(f"Expected exactly one match, found {s.count(old)}:\n{old}")
    s = s.replace(old, new)
p.write_bytes(s.replace("\n", nl).encode("utf-8"))
print("patched src/analyst_workspace.py")
