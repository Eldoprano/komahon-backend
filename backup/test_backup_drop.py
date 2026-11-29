"""Isolated test for the backup drop. Empty temp data dir; never touches production.

usage: timeout 240 python3 test_backup_drop.py /path/to/pocketbase-0.30-binary
Prints each check as it passes and writes them to test-backup-drop-results.json as it goes.

The server only ever sees ciphertext, so uploads here are random bytes in the
upload format; the app repository's relay_e2e.py checks real encryption.
"""
import base64, json, os, pathlib, shutil, sqlite3, stat, subprocess, sys, tempfile, time, urllib.error, urllib.request

PB = sys.argv[1]
src = pathlib.Path(__file__).parent
root = pathlib.Path(tempfile.mkdtemp(prefix="komahon-backup-test-"))
hooks, data, drop = root / "hooks", root / "data", root / "drop"
hooks.mkdir()
for f in (src / "pb_hooks").glob("*.js"):
    shutil.copy2(f, hooks / f.name)
PORT = 18099
base = f"http://127.0.0.1:{PORT}"
PUBLIC = "https://backup.example.org"
log = open(root / "server.log", "w")
checks = []
out = src / "test-backup-drop-results.json"
MAX_PLAIN = 20 * 1024 * 1024


def check(ok, name):
    assert ok, name
    checks.append(name)
    out.write_text(json.dumps(checks, indent=2))
    print("PASS", name, flush=True)


def write_config(**extra):
    cfg = {"public_url": PUBLIC}
    cfg.update(extra)
    (root / "komahon-login.json").write_text(json.dumps(cfg))


def req(path, body=None, method=None, ip="", token="", raw=None, ctype="application/json", headers=None):
    h = {"Content-Type": ctype}
    if ip:
        h["X-Forwarded-For"] = ip
    if token:
        h["Authorization"] = token
    h.update(headers or {})
    data_ = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    r = urllib.request.Request(base + path, data=data_, headers=h, method=method)
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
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
    env = dict(os.environ, KOMAHON_BACKUP_DIR=str(drop))
    p = subprocess.Popen([PB, "serve", f"--http=127.0.0.1:{PORT}", "--dir=" + str(data), "--hooksDir=" + str(hooks),
                          "--migrationsDir=" + str(root / "migrations"), "--publicDir=" + str(root / "public")],
                         stdout=log, stderr=log, env=env)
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


def start(ip=None):
    return jreq("/api/komahon/backup/start", {}, ip=ip or f"203.0.113.{next(_ips)}")


def poll(sid):
    return jreq("/api/komahon/backup/poll", {"id": sid})


def fake_upload(n=1000):
    """Upload text in the KomaHon format: random bytes stand in for the ciphertext."""
    iv = base64.b64encode(os.urandom(12)).decode()
    return f"KHB1:{iv}:" + base64.b64encode(os.urandom(n)).decode()


def upload(code, text, ctype="text/plain"):
    return jreq("/api/komahon/backup/" + code.replace("-", ""), raw=text.encode(), ctype=ctype, method="POST")


def fetch(sid):
    return req("/api/komahon/backup/fetch", headers={"X-KomaHon-Session": sid} if sid else {})


def files():
    return sorted(p.name for p in drop.glob("*")) if drop.exists() else []


SECRETS = []
proc = None
try:
    write_config()
    subprocess.run([PB, "superuser", "upsert", "t@example.test", "test-password-123", "--dir=" + str(data)],
                   check=True, stdout=log, stderr=log)
    proc = start_pb()
    s, auth = jreq("/api/collections/_superusers/auth-with-password", {"identity": "t@example.test", "password": "test-password-123"})
    s, _ = jreq("/api/settings", {"trustedProxy": {"headers": ["X-Forwarded-For"], "useLeftmostIP": False}},
                token=auth["token"], method="PATCH")
    assert s == 200

    # ---- session
    s, a = start()
    check(s == 200 and len(a["id"]) == 40 and len(a["code"]) == 9 and a["code"][4] == "-", "start: device secret and short code")
    plain = a["code"].replace("-", "")
    check(a["url"] == PUBLIC + "/api/komahon/backup/" + plain and "#" not in a["url"], "URL on the public address, no key (the device adds it)")
    check(a["expires_in"] == 900 and a["interval"] == 3 and a["max_bytes"] == MAX_PLAIN, "15 minutes, 3 s polls, 20 MB cap")
    check(poll(a["id"])[1] == {"status": "pending", "opened": False}, "poll: pending")

    # ---- phone page
    s, raw, h = req("/api/komahon/backup/" + plain.lower())
    pg = raw.decode()
    check(s == 200 and 'type="file"' in pg and f'data-code="{plain}"' in pg and 'src="/api/komahon/backup/app.js"' in pg,
          "phone page: file picker, code, script")
    csp = h.get("Content-Security-Policy", "")
    check("script-src 'self'" in csp and "default-src 'none'" in csp and "connect-src 'self'" in csp
          and h.get("Cache-Control") == "no-store" and h.get("Referrer-Policy") == "no-referrer", "page headers: strict CSP, no-store, no-referrer")
    s, raw, h = req("/api/komahon/backup/app.js")
    js = raw.decode()
    check(s == 200 and h["Content-Type"].startswith("application/javascript") and "AES-GCM" in js and "location.hash" in js
          and "0x1f" in js and "komahon-backup:" in js, "app.js: key from the fragment, gzip check, AES-GCM with the code as AAD")
    check(poll(a["id"])[1]["opened"] is True, "poll: the phone opened the page")
    check(req("/api/komahon/backup/ZZZZZZZZ")[0] == 404, "unknown code: 404 page")

    # ---- upload
    check(upload(plain, "not a backup")[0] == 400, "upload in the wrong format refused")
    check(poll(a["id"])[1]["status"] == "pending" and files() == [], "after a refused upload: still pending, nothing stored")
    body = fake_upload(50000)
    SECRETS.append(body[40:120])
    s, r = upload(plain, body)
    check(s == 200 and r["status"] == "ok", "upload stored")
    check(upload(plain, fake_upload())[0] == 409, "one upload per session")
    st = files()
    check(len(st) == 1 and st[0].endswith(".khb") and a["id"] not in st[0], "one file, not named after the session secret")
    mode = stat.S_IMODE((drop / st[0]).stat().st_mode)
    check(mode == 0o600 and stat.S_IMODE(drop.stat().st_mode) == 0o700 and (drop / st[0]).read_text() == body,
          "stored as uploaded, file 0600 in a 0700 folder")
    s, p = poll(a["id"])
    check(p == {"status": "uploaded", "size": len(body)}, "poll: uploaded with its size")

    # ---- fetch and delete
    check(fetch("")[0] == 400 and fetch("A" * 40)[0] == 404, "fetch needs the session secret")
    s, raw, h = fetch(a["id"])
    check(s == 200 and raw.decode() == body and h.get("Cache-Control") == "no-store", "fetch returns the upload")
    for _ in range(4):
        fetch(a["id"])
    check(fetch(a["id"])[0] == 429, "at most 5 fetches")
    s, r = jreq("/api/komahon/backup/done", {"id": a["id"]})
    check(s == 200 and files() == [], "done deletes the file")
    check(poll(a["id"])[1] == {"status": "expired"} and fetch(a["id"])[0] == 404, "and the session")
    s, b = start()
    check(fetch(b["id"])[0] == 409, "fetch before any upload: 409")

    # ---- size cap
    s, c = start()
    big = "KHB1:" + "A" * 16 + ":" + "A" * (28 * 1024 * 1024)
    try:
        s = upload(c["code"], big)[0]
    except urllib.error.URLError:
        s = 413
    check(s == 413 and files() == [], "upload over the cap refused, nothing stored")
    check(poll(c["id"])[1]["status"] == "pending", "a refused upload leaves the session open")

    # ---- expiry deletes the file
    write_config(test_backup_ttl_seconds=2)
    s, d = start()
    upload(d["code"], fake_upload())
    check(len(files()) == 1, "upload waiting")
    time.sleep(2.5)
    check(poll(d["id"])[1] == {"status": "expired"} and files() == [], "expired session: file deleted")

    # ---- restart leftovers: the cron deletes files no session owns
    s, e_ = start()
    upload(e_["code"], fake_upload())
    proc.terminate(); proc.wait(timeout=10)
    check(len(files()) == 1, "file survives a restart on disk")
    proc = start_pb()
    check(poll(e_["id"])[1] == {"status": "expired"}, "sessions are forgotten on restart")
    t0 = time.time()
    while files() and time.time() - t0 < 75:
        time.sleep(1)
    check(files() == [], f"cron removed the orphaned upload ({time.time() - t0:.0f} s)")
    write_config()

    # ---- limits
    statuses = [start(ip="198.51.100.7")[0] for _ in range(11)]
    check(statuses[:10] == [200] * 10 and statuses[10] == 429, "11th session in an hour from one IP refused")
    check(start(ip="198.51.100.8")[0] == 200, "other IP still allowed")
    write_config(public_url="")
    check(start()[0] == 503, "no public_url: not set up")
    write_config()

    # ---- nothing in the request log, no IP, no upload content
    proc.terminate(); proc.wait(timeout=10); proc = None
    aux = sqlite3.connect(data / "auxiliary.db")
    rows = [r[0] + " " + (r[1] or "") for r in aux.execute("SELECT message, data FROM _logs")]
    aux.close()
    check(any("/api/settings" in r or "auth-with-password" in r for r in rows), "request log works (other requests are in it)")
    check(not any("/api/komahon/backup" in r for r in rows), "no backup request in PocketBase's request log")
    blob = "\n".join(rows) + (root / "server.log").read_text()
    for f in data.glob("*.db*"):
        blob += f.read_bytes().decode("latin-1")
    check(not any(x in blob for x in SECRETS) and "203.0.113" not in blob and "198.51.100" not in blob,
          "no upload content or IP in logs or databases")
    print(f"ALL {len(checks)} CHECKS PASSED", flush=True)
finally:
    if proc:
        proc.terminate()
    shutil.rmtree(root, ignore_errors=True)
