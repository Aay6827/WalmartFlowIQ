"""Container healthcheck: exit 0 if http://127.0.0.1:<port>/healthz answers 200."""
import sys
import urllib.request

port = sys.argv[1]
path = sys.argv[2] if len(sys.argv) > 2 else "/healthz"
try:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=2) as r:
        sys.exit(0 if r.status == 200 else 1)
except Exception:
    sys.exit(1)
