"""Healthy when Suwayomi answers through the gate with the server's login."""
import base64, json, os, sys, urllib.request

req = urllib.request.Request(
    "http://127.0.0.1:%s/api/graphql" % os.environ.get("LISTEN_PORT", "4569"),
    json.dumps({"query": "{aboutServer{version}}"}).encode(),
    {"Content-Type": "application/json",
     "Authorization": "Basic " + base64.b64encode(os.environ.get("GATE_LOGIN", "").encode()).decode()})
try:
    with urllib.request.urlopen(req, timeout=8) as r:
        ok = bool((json.load(r).get("data") or {}).get("aboutServer"))
except Exception:
    ok = False
sys.exit(0 if ok else 1)
