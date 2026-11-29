"""Isolated test for the tracker login relay. Empty temp data dir, mock AniList/MAL; never touches production.

usage: timeout 240 python3 test_login_relay.py /path/to/pocketbase-0.30-binary
Prints each check as it passes and writes them to test-login-relay-results.json as it goes.

The mock provider (a local HTTP server) plays AniList's and MyAnimeList's
authorize and token endpoints: the relay's redirect is followed by hand and
the callback is called with the code the mock hands out.
"""
import json, pathlib, shutil, sqlite3, subprocess, sys, tempfile, threading, time, urllib.error, urllib.parse, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PB = sys.argv[1]
src = pathlib.Path(__file__).parent
root = pathlib.Path(tempfile.mkdtemp(prefix="komahon-login-test-"))
hooks, data = root / "hooks", root / "data"
hooks.mkdir()
for f in (src / "pb_hooks").glob("*.js"):
    shutil.copy2(f, hooks / f.name)

PORT, MOCK_PORT = 18095, 18096
base = f"http://127.0.0.1:{PORT}"
mock = f"http://127.0.0.1:{MOCK_PORT}"
PUBLIC = "https://login.example.org"
log = open(root / "server.log", "w")
checks = []
out = src / "test-login-relay-results.json"
SECRETS = []  # every token/code/state seen; none may end up in logs or the database


def check(ok, name):
    assert ok, name
    checks.append(name)
    out.write_text(json.dumps(checks, indent=2))
    print("PASS", name, flush=True)


def write_config(**extra):
    cfg = {
        "public_url": PUBLIC,
        "anilist": {"client_id": "4242", "client_secret": "anilist-secret-xyz",
                    "authorize_url": mock + "/anilist/authorize", "token_url": mock + "/anilist/token"},
        "mal": {"client_id": "malclient1234", "client_secret": "",
                "authorize_url": mock + "/mal/authorize", "token_url": mock + "/mal/token"},
        "shikimori": {"client_id": "shikiclient", "client_secret": "shiki-secret-xyz", "app_name": "KomaHon-Test",
                      "authorize_url": mock + "/shikimori/authorize", "token_url": mock + "/shikimori/token"},
        "bangumi": {"client_id": "bgm-client", "client_secret": "bgm-secret-xyz",
                    "authorize_url": mock + "/bangumi/authorize", "token_url": mock + "/bangumi/token"},
        "kitsu": {"enabled": True, "token_url": mock + "/kitsu/token"},
        "mangaupdates": {"enabled": True, "token_url": mock + "/mu/login"},
    }
    cfg.update(extra)
    (root / "komahon-login.json").write_text(json.dumps(cfg))


# ------------------------------------------------------------ mock provider
mock_calls = []
mock_mode = {"refuse": False}


class Mock(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_PUT(self):
        self.do_POST()

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        ctype = self.headers.get("Content-Type", "")
        fields = json.loads(body) if ctype.startswith("application/json") else dict(urllib.parse.parse_qsl(body))
        mock_calls.append({"path": self.path, "ctype": ctype, "fields": fields, "method": self.command,
                           "ua": self.headers.get("User-Agent", "")})
        n = len(mock_calls)
        prov = self.path.strip("/").split("/")[0]
        if mock_mode["refuse"]:
            resp, status = {"error": "invalid_grant", "hint": "echo " + fields.get("code", "")}, 400
        elif prov in ("kitsu", "mu") and fields.get("password") != "right-pass":
            resp, status = {"error": "invalid_grant", "status": "exception", "reason": "bad login"}, 401
        elif prov == "mu":
            resp, status = {"status": "success", "context": {"session_token": f"mu-session-token-{n}-{'m' * 30}", "uid": 777}}, 200
        elif prov == "anilist":
            resp, status = {"token_type": "Bearer", "expires_in": 31536000,
                            "access_token": f"anilist-access-token-{n}-{'a' * 30}"}, 200
        else:
            resp, status = {"token_type": "Bearer", "expires_in": 86400, "created_at": 1790000000, "user_id": 42,
                            "access_token": f"{prov}-access-token-{n}-{'b' * 30}",
                            "refresh_token": f"{prov}-refresh-token-{n}-{'c' * 30}"}, 200
        SECRETS.extend(v for k, v in resp.items() if "token" in k and k != "token_type")
        if prov == "mu" and status == 200:
            SECRETS.append(resp["context"]["session_token"])
        raw = json.dumps(resp).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


mock_server = ThreadingHTTPServer(("127.0.0.1", MOCK_PORT), Mock)
threading.Thread(target=mock_server.serve_forever, daemon=True).start()


# ------------------------------------------------------------------ client
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


opener = urllib.request.build_opener(NoRedirect)


def req(path, body=None, method=None, ip="", token="", raw=None, ctype="application/json"):
    headers = {"Content-Type": ctype}
    if ip:
        headers["X-Forwarded-For"] = ip
    if token:
        headers["Authorization"] = token
    data_ = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    r = urllib.request.Request(path if path.startswith("http") else base + path, data=data_, headers=headers, method=method)
    try:
        with opener.open(r, timeout=30) as resp:
            return resp.status, resp.read(), resp.headers
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers


def jreq(*a, **k):
    s, raw, _ = req(*a, **k)
    try:
        return s, json.loads(raw or b"null")
    except ValueError:
        return s, raw


def start_pb():
    p = subprocess.Popen([PB, "serve", f"--http=127.0.0.1:{PORT}", "--dir=" + str(data), "--hooksDir=" + str(hooks),
                          "--migrationsDir=" + str(root / "migrations"), "--publicDir=" + str(root / "public")],
                         stdout=log, stderr=log)
    for _ in range(100):
        if p.poll() is not None:
            raise RuntimeError((root / "server.log").read_text())
        try:
            if req("/api/health")[0] == 200:
                return p
        except Exception:
            pass
        time.sleep(0.1)
    p.terminate()
    raise RuntimeError("startup timeout")


_ips = iter(range(1, 250))


def start(provider, ip=None):
    # A new documentation-range IP per session, so the per-IP limit only bites where tested.
    return jreq("/api/komahon/login/start", {"provider": provider}, ip=ip or f"203.0.113.{next(_ips)}")


def poll(sid):
    return jreq("/api/komahon/login/poll", {"id": sid}, ip="203.0.113.1")


def open_code(code):
    """The phone opens the QR URL: returns (status, Location query dict, body)."""
    s, raw, h = req("/api/komahon/login/" + code)
    loc = h.get("Location") or ""
    return s, loc, dict(urllib.parse.parse_qsl(urllib.parse.urlparse(loc).query)), raw.decode(errors="replace")


def callback(**params):
    s, raw, h = req("/api/komahon/oauth/callback?" + urllib.parse.urlencode(params))
    return s, raw.decode(errors="replace"), h


proc = None
try:
    write_config()
    subprocess.run([PB, "superuser", "upsert", "t@example.test", "test-password-123", "--dir=" + str(data)],
                   check=True, stdout=log, stderr=log)
    proc = start_pb()
    s, auth = jreq("/api/collections/_superusers/auth-with-password", {"identity": "t@example.test", "password": "test-password-123"})
    s, _ = jreq("/api/settings", {"trustedProxy": {"headers": ["X-Forwarded-For"], "useLeftmostIP": False}},
                token=auth["token"], method="PATCH")
    assert s == 200, "could not set trustedProxy"

    # ---- starting a session
    check(start("nosuchtracker")[0] == 400, "unknown provider refused")
    check(jreq("/api/komahon/login/start", None, method="POST")[0] in (200, 400), "empty body does not crash")
    s, a = start("anilist")
    check(s == 200 and len(a["id"]) == 40 and a["id"].isalnum(), "start returns a 40-char device secret")
    check(len(a["code"]) == 9 and a["code"][4] == "-" and all(c in "23456789ABCDEFGHJKMNPQRSTUVWXYZ" for c in a["code"].replace("-", "")),
          "user code looks like ABCD-EFGH without 0/O/1/I/L")
    plain = a["code"].replace("-", "")
    check(a["url"] == PUBLIC + "/api/komahon/login/" + plain and a["page"] == PUBLIC + "/api/komahon/login",
          "QR URL and typing page use the configured public address")
    check(a["expires_in"] == 600 and a["interval"] == 3, "10-minute session, 3 s poll interval")
    s, p = poll(a["id"])
    check(s == 200 and p == {"status": "pending", "opened": False}, "poll before the phone: pending")
    check(jreq("/api/komahon/login/poll", {"id": "short"})[0] == 400, "malformed session id refused")
    check(poll("A" * 40)[1] == {"status": "expired"}, "unknown session id: expired")

    # ---- the phone opens the code
    s, raw, h = req("/api/komahon/login?code=" + a["code"].lower())
    check(s == 302 and h["Location"] == "/api/komahon/login/" + plain, "typing page accepts lower case with dash")
    s, raw, h = req("/api/komahon/login")
    check(s == 200 and b"<form" in raw and h.get("Cache-Control") == "no-store", "typing page shows a form")
    s, loc, q, _ = open_code(plain)
    check(s == 302 and loc.startswith(mock + "/anilist/authorize?"), "QR URL redirects to AniList")
    check(q["client_id"] == "4242" and q["response_type"] == "code" and q["redirect_uri"] == PUBLIC + "/api/komahon/oauth/callback"
          and len(q["state"]) == 32 and "code_challenge" not in q, "AniList authorize: client id, code grant, redirect URI, state")
    SECRETS.append(q["state"])
    check("anilist-secret" not in loc, "client secret never in the redirect")
    check(poll(a["id"])[1] == {"status": "pending", "opened": True}, "poll after the phone opened it: opened")
    s, loc2, q2, _ = open_code(plain.lower())
    check(s == 302 and q2["state"] == q["state"], "reopening the QR URL works (same state)")
    s, _, _, body = open_code("ZZZZZZZZ")
    check(s == 404 and "expired" in body, "unknown code: friendly 404 page")

    # ---- callback
    s, body, h = callback(code="mock-auth-code-1", state="x" * 32)
    check(s == 404 and len(mock_calls) == 0, "callback with an unknown state: refused, no exchange")
    SECRETS.append("mock-auth-code-1")
    s, body, h = callback(code="mock-auth-code-1", state=q["state"])
    check(s == 200 and "Done!" in body, "callback exchanges the code: done page")
    check(h.get("Cache-Control") == "no-store" and h.get("Referrer-Policy") == "no-referrer"
          and "default-src 'none'" in h.get("Content-Security-Policy", ""), "pages: no-store, no-referrer, strict CSP")
    call = mock_calls[-1]
    check(call["path"] == "/anilist/token" and call["ctype"].startswith("application/json")
          and call["fields"] == {"grant_type": "authorization_code", "client_id": "4242", "client_secret": "anilist-secret-xyz",
                                 "redirect_uri": PUBLIC + "/api/komahon/oauth/callback", "code": "mock-auth-code-1"},
          "AniList token request: JSON with client secret, redirect URI and code")
    s, body, h = callback(code="mock-auth-code-1", state=q["state"])
    check(s == 200 and "already" in body and len(mock_calls) == 1, "reloaded callback does not exchange twice")
    s, _, _, body = open_code(plain)
    check(s == 200 and "already used" in body, "QR URL after the login: already used")
    s, p = poll(a["id"])
    check(s == 200 and p["status"] == "done" and p["provider"] == "anilist" and p["access_token"].startswith("anilist-access-token-")
          and p["expires_in"] == 31536000 and "client_id" not in p and "client_secret" not in json.dumps(p), "poll hands over the AniList token")
    check(poll(a["id"])[1] == {"status": "expired"}, "token handed over once, then the session is gone")

    # ---- MyAnimeList (PKCE plain, form body, refresh token, client id for renewals)
    s, m = start("mal")
    mplain = m["code"].replace("-", "")
    s, loc, q, _ = open_code(mplain)
    check(s == 302 and loc.startswith(mock + "/mal/authorize?") and q["code_challenge_method"] == "plain"
          and 43 <= len(q["code_challenge"]) <= 128 and q["client_id"] == "malclient1234", "MAL authorize: PKCE plain challenge")
    SECRETS.extend([q["state"], q["code_challenge"], "mock-mal-code"])
    s, body, _ = callback(code="mock-mal-code", state=q["state"])
    call = mock_calls[-1]
    check(s == 200 and call["path"] == "/mal/token" and call["ctype"].startswith("application/x-www-form-urlencoded")
          and call["fields"].get("code_verifier") == q["code_challenge"] and "client_secret" not in call["fields"]
          and call["fields"]["grant_type"] == "authorization_code", "MAL token request: form body, verifier = challenge, no empty secret")
    s, p = poll(m["id"])
    check(p["status"] == "done" and p["refresh_token"].startswith("mal-refresh-token-") and p["client_id"] == "malclient1234",
          "poll hands over MAL tokens and the client id for renewals")

    # ---- Shikimori and Bangumi: OAuth with secret, renewals through the relay
    for prov, secret in (("shikimori", "shiki-secret-xyz"), ("bangumi", "bgm-secret-xyz")):
        s, k = start(prov)
        s, loc, q, _ = open_code(k["code"])
        check(s == 302 and loc.startswith(mock + f"/{prov}/authorize?") and len(q["state"]) == 32
              and (q.get("scope") == "user_rates") == (prov == "shikimori"), f"{prov}: authorize redirect (Shikimori asks for user_rates)")
        SECRETS.extend([q["state"], f"{prov}-auth-code"])
        s, body, _ = callback(code=f"{prov}-auth-code", state=q["state"])
        call = mock_calls[-1]
        check(s == 200 and call["path"] == f"/{prov}/token" and call["fields"]["client_secret"] == secret
              and call["fields"]["code"] == f"{prov}-auth-code", f"{prov}: code exchanged with the secret")
        if prov == "shikimori":
            check(call["ua"] == "KomaHon-Test", "shikimori: token request names the app in User-Agent")
        s, p = poll(k["id"])
        check(p["status"] == "done" and p["relay_refresh"] is True and p["refresh_token"].startswith(prov)
              and p["created_at"] == 1790000000 and p["user_id"] == 42 and "client_secret" not in json.dumps(p)
              and (p.get("app_name") == "KomaHon-Test") == (prov == "shikimori"),
              f"{prov}: tokens handed over, renewals via the relay, no secret")
        rt = p["refresh_token"]
        s, r = jreq("/api/komahon/login/refresh", {"provider": prov, "refresh_token": rt}, ip="203.0.113.20")
        call = mock_calls[-1]
        check(s == 200 and r["access_token"].startswith(prov) and r["refresh_token"] != rt
              and call["fields"]["grant_type"] == "refresh_token" and call["fields"]["refresh_token"] == rt
              and call["fields"]["client_secret"] == secret
              and ("redirect_uri" in call["fields"]) == (prov == "bangumi"), f"{prov}: refresh endpoint renews with the secret")
    mock_mode["refuse"] = True
    s, r = jreq("/api/komahon/login/refresh", {"provider": "shikimori", "refresh_token": "old-refresh"}, ip="203.0.113.20")
    mock_mode["refuse"] = False
    check(s == 401 and "expired" in r["message"], "refresh refused by the provider: 401 log in again")
    check(jreq("/api/komahon/login/refresh", {"provider": "anilist", "refresh_token": "x"})[0] == 503, "no refresh for AniList")
    check(jreq("/api/komahon/login/refresh", {"provider": "mal", "refresh_token": "x"})[0] == 503,
          "no refresh for MAL without a secret (the device renews itself)")
    check(jreq("/api/komahon/login/refresh", {"provider": "nope", "refresh_token": "x"})[0] == 400, "refresh: unknown provider")
    statuses = [jreq("/api/komahon/login/refresh", {"provider": "bangumi", "refresh_token": "r"}, ip="198.51.100.30")[0] for _ in range(61)]
    check(statuses[59] == 200 and statuses[60] == 429, "refresh limited to 60 an hour per IP")

    # ---- Kitsu and MangaUpdates: a login form on the phone, the password goes to the provider once
    def form(code, **fields):
        s_, raw, h = req("/api/komahon/login/" + code.replace("-", ""), method="POST", raw=urllib.parse.urlencode(fields).encode(),
                         ctype="application/x-www-form-urlencoded")
        return s_, raw.decode(errors="replace"), h
    SECRETS.extend(["right-pass", "wrong-pass-1"])
    s, k = start("kitsu")
    s, raw, h = req("/api/komahon/login/" + k["code"])
    page_ = raw.decode()
    check(s == 200 and 'type="password"' in page_ and 'name="username"' in page_ and "does not keep" in page_
          and h.get("Cache-Control") == "no-store", "kitsu: the QR URL shows a login form (no redirect)")
    check(poll(k["id"])[1]["opened"] is True, "kitsu: device sees the phone opened the form")
    s, body, _ = form(k["code"], username="reader@example.org", password="wrong-pass-1")
    check(s == 401 and "Wrong e-mail or password" in body and 'type="password"' in body, "kitsu: wrong password shows the form again")
    check(poll(k["id"])[1]["status"] == "pending", "kitsu: still pending after a wrong password")
    s, body, _ = form(k["code"], username="reader@example.org", password="right-pass")
    call = mock_calls[-1]
    check(s == 200 and "Done!" in body and call["fields"]["grant_type"] == "password"
          and call["fields"]["client_id"].startswith("dd031b32") and call["fields"]["username"] == "reader@example.org",
          "kitsu: password grant with Kitsu's public client")
    s, p = poll(k["id"])
    check(p["status"] == "done" and p["refresh_token"].startswith("kitsu") and "relay_refresh" not in p
          and "password" not in json.dumps(p) and "reader@example.org" not in json.dumps(p),
          "kitsu: device gets tokens only (no password, no e-mail)")
    s, body, _ = form(k["code"], username="x", password="right-pass")
    check(s == 404, "kitsu: the form is closed after the login")
    s, k = start("kitsu")
    results = [form(k["code"], username="a@example.org", password="wrong-pass-1")[0] for _ in range(5)]
    check(results[:4] == [401] * 4 and results[4] == 400, "kitsu: five wrong passwords end the session")
    check(poll(k["id"])[1]["status"] == "error", "kitsu: device learns the login failed")
    s, m = start("mangaupdates")
    s, body, _ = form(m["code"], username="mu-reader", password="right-pass")
    call = mock_calls[-1]
    check(s == 200 and call["method"] == "PUT" and call["ctype"].startswith("application/json")
          and call["fields"] == {"username": "mu-reader", "password": "right-pass"}, "mangaupdates: JSON login (PUT)")
    s, p = poll(m["id"])
    check(p["status"] == "done" and p["access_token"].startswith("mu-session-token") and p["user_id"] == 777,
          "mangaupdates: session token and user id handed over")
    s, a2 = start("anilist")
    check(form(a2["code"], username="x", password="y")[0] == 400, "OAuth trackers have no password form")
    check(open_code(a2["code"])[0] == 302, "the OAuth session still works after a stray form post")
    write_config(kitsu={"enabled": False})
    check(start("kitsu")[0] == 503, "kitsu off unless enabled in the config")
    write_config()

    # ---- the user declines, the provider refuses
    s, d = start("anilist")
    s, loc, q, _ = open_code(d["code"])
    s, body, _ = callback(error="access_denied", state=q["state"])
    check(s == 400 and "cancelled" in body, "declined on the provider: failure page")
    s, p = poll(d["id"])
    check(p["status"] == "error" and "cancelled" in p["message"], "device learns the login was cancelled")
    check(poll(d["id"])[1] == {"status": "expired"}, "failed session removed after the device saw it")
    mock_mode["refuse"] = True
    s, d = start("anilist")
    s, loc, q, _ = open_code(d["code"])
    SECRETS.append("refused-code-123")
    s, body, _ = callback(code="refused-code-123", state=q["state"])
    p = poll(d["id"])[1]
    check(s == 400 and p["status"] == "error" and "HTTP 400" in p["message"] and "refused-code" not in p["message"] + body,
          "provider refusal: HTTP status shown, provider text not echoed")
    mock_mode["refuse"] = False

    # ---- a provider that does not send `state` back: the cookie from the QR redirect is used
    s, d = start("anilist")
    s, raw, h = req("/api/komahon/login/" + d["code"])
    cookie = h.get("Set-Cookie", "")
    check(cookie.startswith("komahon_login=") and "HttpOnly" in cookie and "SameSite=Lax" in cookie and "Path=/api/komahon/oauth" in cookie
          and "Secure" in cookie, "QR redirect sets an HttpOnly, Secure, Lax state cookie for the callback only")
    st = cookie.split(";")[0].split("=", 1)[1]
    SECRETS.append("stateless-code")
    r_ = urllib.request.Request(base + "/api/komahon/oauth/callback?code=stateless-code", headers={"Cookie": "komahon_login=" + st})
    with opener.open(r_, timeout=30) as resp:
        body, cleared = resp.read().decode(), resp.headers.get("Set-Cookie", "")
    check("Done!" in body and poll(d["id"])[1]["status"] == "done", "callback without state finds the session by cookie")
    check("Max-Age=0" in cleared, "callback clears the cookie")

    # ---- not configured
    write_config(mal={})
    s, r = start("mal")
    check(s == 503 and "not set up" in r["message"], "provider without client id: not set up")
    write_config()

    # ---- limits: per IP
    statuses = [start("anilist", ip="198.51.100.7")[0] for _ in range(11)]
    check(statuses[:10] == [200] * 10 and statuses[10] == 429, "11th session in an hour from one IP refused")
    check(start("anilist", ip="198.51.100.8")[0] == 200, "other IP still allowed")

    # ---- expiry
    write_config(test_ttl_seconds=2)
    s, x = start("anilist", ip="198.51.100.9")
    s, loc, q, _ = open_code(x["code"])
    time.sleep(2.5)
    check(poll(x["id"])[1] == {"status": "expired"}, "session expires (test TTL 2 s)")
    s, body, _ = callback(code="late-code", state=q["state"])
    check(s == 404 and len([c for c in mock_calls if c["fields"].get("code") == "late-code"]) == 0, "expired session's callback refused")
    write_config()

    # ---- an unfetched token is dropped on restart (memory only)
    s, y = start("anilist", ip="198.51.100.10")
    s, loc, q, _ = open_code(y["code"])
    callback(code="restart-code", state=q["state"])
    SECRETS.append("restart-code")
    proc.terminate(); proc.wait(timeout=10)
    proc = start_pb()
    check(poll(y["id"])[1] == {"status": "expired"}, "restart forgets sessions and tokens")

    # ---- nothing secret in the request log, server output or database
    proc.terminate(); proc.wait(timeout=10); proc = None
    aux = sqlite3.connect(data / "auxiliary.db")
    rows = [r[0] + " " + (r[1] or "") for r in aux.execute("SELECT message, data FROM _logs")]
    aux.close()
    check(any("/api/settings" in r or "auth-with-password" in r for r in rows), "request log works (other requests are in it)")
    check(not any("/api/komahon" in r for r in rows), "no relay request in PocketBase's request log, refusals included")
    blob = "\n".join(rows) + (root / "server.log").read_text()
    for f in data.glob("*.db*"):
        blob += f.read_bytes().decode("latin-1")
    leaked = [s_ for s_ in SECRETS if s_ in blob]
    check(not leaked, f"no token, code or state in logs or databases ({len(SECRETS)} values checked)")
    check(not any("198.51.100" in r or "203.0.113" in r for r in rows), "no IP address logged")
    print(f"ALL {len(checks)} CHECKS PASSED", flush=True)
finally:
    if proc:
        proc.terminate()
    mock_server.shutdown()
    shutil.rmtree(root, ignore_errors=True)
