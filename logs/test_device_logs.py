"""Isolated test for device logs (KomaHon "Send logs"). Empty temp data dir; never touches production.

usage: timeout 120 python3 test_device_logs.py /path/to/pocketbase-0.30-binary [HUB_HOOKS_DIR]
Prints each check as it passes and writes them to test-device-logs-results.json as it goes.

hub_logs.js reads the hub's sign-in cookie through the website's hub_lib.js.
Without HUB_HOOKS_DIR a stub with the same superuserFromGate() is used; with
it (e.g. ~/Projects/vps-observatory/backend-v3/vps-snapshot-2026-11-29/pb_hooks)
the real one is.
"""
import json, pathlib, shutil, sqlite3, subprocess, sys, tempfile, time, urllib.error, urllib.request

PB = sys.argv[1]
src = pathlib.Path(__file__).parent
root = pathlib.Path(tempfile.mkdtemp(prefix="komahon-logs-test-"))
hooks, migs, data = root / "hooks", root / "migrations", root / "data"
hooks.mkdir(); migs.mkdir()
for f in (src / "pb_hooks").glob("*.js"):
    shutil.copy2(f, hooks / f.name)
for f in (src / "pb_migrations").glob("*.js"):
    shutil.copy2(f, migs / f.name)
if len(sys.argv) > 2:
    shutil.copy2(pathlib.Path(sys.argv[2]) / "hub_lib.js", hooks / "hub_lib.js")
else:
    (hooks / "hub_lib.js").write_text("""// Test stub: the hub's sign-in cookie check (hub_lib.js on the server).
module.exports = {
  superuserFromGate(e) {
    let token = "";
    try { token = e.request.cookie("hub_gate").value; } catch (_) { return null; }
    if (!token) return null;
    try {
      const rec = $app.findAuthRecordByToken(token, "auth");
      return rec.collection().name === "_superusers" ? rec : null;
    } catch (_) { return null; }
  },
};
""")

base = "http://127.0.0.1:18094"
log = open(root / "server.log", "w")
checks = []
out = src / "test-device-logs-results.json"


def check(ok, name):
    assert ok, name
    checks.append(name)
    out.write_text(json.dumps(checks, indent=2))
    print("PASS", name, flush=True)


def req(path, body=None, token="", method=None, ip="", raw_body=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = token
    if ip:
        headers["X-Forwarded-For"] = ip
    data_ = raw_body if raw_body is not None else (json.dumps(body).encode() if body is not None else None)
    r = urllib.request.Request(base + path, data=data_, headers=headers, method=method)
    try:
        with urllib.request.urlopen(r, timeout=15) as resp:
            return resp.status, resp.read(), resp.headers
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers


def jreq(*a, **k):
    s, raw, _ = req(*a, **k)
    try:
        return s, json.loads(raw or b"null")
    except ValueError:
        return s, raw


def start():
    p = subprocess.Popen([PB, "serve", "--http=127.0.0.1:18094", "--dir=" + str(data), "--hooksDir=" + str(hooks),
                          "--migrationsDir=" + str(migs), "--publicDir=" + str(root / "public")], stdout=log, stderr=log)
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


def upload(ip, text="line\n", **extra):
    body = {"app": "komahon", "version": "abc1234", "device": "Kobo Glo", "info": {"free_mem_kb": 1234}, "log": text}
    body.update(extra)
    return jreq("/api/hub/public/logs", body, ip=ip)


proc = None
try:
    subprocess.run([PB, "superuser", "upsert", "t@example.test", "test-password-123", "--dir=" + str(data)],
                   check=True, stdout=log, stderr=log)
    # Phase 1, as deployed on 2026-11-29: only the first migration, plus an
    # earlier upload's request-log entry that holds an IP.
    NO_IP = "1790500000_device_logs_no_ip.js"
    (migs / NO_IP).rename(root / NO_IP)
    proc = start()
    s, auth = jreq("/api/collections/_superusers/auth-with-password", {"identity": "t@example.test", "password": "test-password-123"})
    token = auth["token"]
    # As on the server (the hub's migration 1790200000): the client IP comes from Caddy's header.
    s, _ = jreq("/api/settings", {"trustedProxy": {"headers": ["X-Forwarded-For"], "useLeftmostIP": False}},
                token=token, method="PATCH")
    assert s == 200, "could not set trustedProxy"
    s, old = upload("192.0.2.50", "uploaded before the no-IP migration")
    assert s == 200, old
    proc.terminate(); proc.wait(timeout=10)
    aux = sqlite3.connect(data / "auxiliary.db")
    aux.execute("INSERT INTO _logs (id, level, message, data, created) VALUES "
                "('oldlogentry0001', 0, 'POST /api/hub/public/logs', ?, '2026-11-29 19:00:00.000Z')",
                (json.dumps({"url": "/api/hub/public/logs", "method": "POST", "status": 200, "remoteIP": "192.0.2.50",
                             "userIP": "192.0.2.50"}),))
    aux.commit(); aux.close()
    (root / NO_IP).rename(migs / NO_IP)
    proc = start()
    dbc = sqlite3.connect(data / "data.db")
    cols = [r[1] for r in dbc.execute("PRAGMA table_info(device_logs)")]
    check("ip_hash" not in cols, "migration drops the ip_hash column")
    check(not any("idx_device_logs_ip" in (r[0] or "") for r in dbc.execute("SELECT sql FROM sqlite_master WHERE tbl_name='device_logs'")),
          "and its index")
    check(dbc.execute("SELECT count(*) FROM device_logs WHERE code=?", (old["code"],)).fetchone()[0] == 1, "earlier logs kept")
    aux = sqlite3.connect(data / "auxiliary.db")
    check(aux.execute("SELECT count(*) FROM _logs WHERE data LIKE '%192.0.2.50%'").fetchone()[0] == 0,
          "earlier uploads' request-log entries (with IPs) deleted")
    dbc.close(); aux.close()
    s, col = jreq("/api/collections/device_logs", token=token)
    check(s == 200 and all(col[r] is None for r in ["listRule", "viewRule", "createRule", "updateRule", "deleteRule"]),
          "device_logs exists, every rule superuser-only")
    s, settings = jreq("/api/settings", token=token)
    check(not any(r["label"] == "POST /api/hub/public/logs" for r in settings["rateLimits"]["rules"]),
          "PocketBase's rate-limit rule for uploads removed (its refusals log the IP)")
    check(len(settings["rateLimits"]["rules"]) > 1, "existing rate-limit rules kept")

    secret_log = ("start\nAuthorization: Bearer abcdefghijklmnop123\n"
                  "GET https://x.example/api?token=SECRET123&page=2\nhttps://user:pw123@host.example/x\nend of log\n")
    t0 = time.time()
    s, r = upload("203.0.113.1", secret_log)
    check(s == 200 and isinstance(r, dict) and len(r.get("code", "")) == 7 and r["code"].startswith("KH-"), "guest upload returns KH-XXXX code")
    code = r["code"]
    exp = time.mktime(time.strptime(r["expires"][:19], "%Y-%m-%d %H:%M:%S")) - time.timezone
    check(abs(exp - (t0 + 30 * 86400)) < 60, "expires ~30 days ahead")

    check(req("/api/hub/logs/" + code)[0] == 401, "guest cannot read a log by code")
    check(req("/api/hub/logs")[0] == 401, "guest cannot list logs")
    s, lst = jreq("/api/collections/device_logs/records")
    check(s == 403 or (s == 200 and lst["items"] == []), "collection API closed to guests")
    check(req("/api/collections/device_logs/records/" + "x" * 15)[0] in (403, 404), "record view closed to guests")

    s, raw, h = req("/api/hub/logs/" + code, token=token)
    body = raw.decode()
    check(s == 200 and h["Content-Type"].startswith("text/plain") and "end of log" in body and "Kobo Glo" in body,
          "admin reads log as text with header")
    check(h.get("Cache-Control") == "no-store", "log not cached")
    check("abcdefghijklmnop123" not in body and "SECRET123" not in body and "pw123" not in body and "page=2" in body,
          "server-side redaction (Authorization, ?token=, user:pw@)")
    check(req("/api/hub/logs/" + code.lower(), token=token)[0] == 200, "code is case-insensitive")
    r_ = urllib.request.Request(base + "/api/hub/logs/" + code, headers={"Cookie": "hub_gate=" + token})
    with urllib.request.urlopen(r_, timeout=15) as resp:
        check(resp.status == 200 and b"end of log" in resp.read(), "hub sign-in cookie reads the log (browser)")
    r_ = urllib.request.Request(base + "/api/hub/logs/" + code, headers={"Cookie": "hub_gate=not-a-token"})
    try:
        urllib.request.urlopen(r_, timeout=15); bad = 200
    except urllib.error.HTTPError as e_:
        bad = e_.code
    check(bad == 401, "bad cookie refused")
    s, js = jreq("/api/hub/logs/" + code + "?format=json", token=token)
    check(s == 200 and js["info"] == {"free_mem_kb": 1234} and js["app"] == "komahon" and "end of log" in js["log"], "json format")
    s, lst = jreq("/api/hub/logs", token=token)
    check(s == 200 and lst[0]["code"] == code and "log" not in lst[0], "admin list has codes, no log text")
    s, rec = jreq("/api/collections/device_logs/records?filter=" + urllib.request.quote(f"code='{code}'"), token=token)
    check("ip_hash" not in rec["items"][0] and "203.0.113" not in json.dumps(rec), "no IP in the stored record")
    check(req("/api/hub/logs/KH-ZZZZ", token=token)[0] == 404, "unknown code 404")

    check(upload("203.0.113.2", "   ")[0] == 400, "empty log rejected")
    try:
        s, _ = jreq("/api/hub/public/logs", raw_body=b'{"log":"' + b"a" * (1100 * 1024) + b'"}', ip="203.0.113.3")
    except urllib.error.URLError:
        s = 413  # the server may close the connection before reading the whole body
    check(s == 413, "body over 1 MB rejected")
    big = "HEAD" + "x" * (600 * 1024) + "THE END"
    s, r = jreq("/api/hub/public/logs", {"log": big}, ip="203.0.113.4")
    check(s == 200, "log just over 600 KB accepted")
    s, js = jreq("/api/hub/logs/" + r["code"] + "?format=json", token=token)
    check(js["log"].endswith("THE END") and not js["log"].startswith("HEAD") and len(js["log"]) == 600 * 1024,
          "long log trimmed to its last 600 KB")
    check(upload("203.0.113.5", "x", info={"k": "v" * 20000})[0] == 200, "oversized info dropped, upload kept")

    statuses = [upload("198.51.100.7", f"n{i}")[0] for i in range(7)]
    check(statuses[:6] == [200] * 6 and statuses[6] == 429, "7th upload in an hour from one IP refused")
    check(upload("198.51.100.8", "other ip")[0] == 200, "other IP still allowed")
    s, _ = jreq("/api/hub/public/logs", {"log": "admin"}, token=token, ip="198.51.100.7")
    check(s == 200, "superuser not limited")

    # Global cap: at most 60 uploads an hour from anywhere.
    n, s = 0, 200
    while s == 200 and n < 80:
        s, r = upload(f"198.18.{n // 200}.{n % 200 + 1}", f"cap {n}")
        n += 1
    db0 = sqlite3.connect(data / "data.db")
    recent = db0.execute("SELECT count(*) FROM device_logs WHERE created > strftime('%Y-%m-%d %H:%M:%fZ', 'now', '-1 hour')").fetchone()[0]
    db0.close()
    check(s == 429 and "right now" in r["message"] and recent <= 61, f"global hourly cap ({recent} in the last hour)")

    # Nothing about uploads, accepted or refused, in PocketBase's request log.
    for _ in range(100):  # the request log is written in batches
        aux = sqlite3.connect(data / "auxiliary.db")
        rows = aux.execute("SELECT data FROM _logs").fetchall()
        aux.close()
        if any("/api/hub/logs/" in r[0] for r in rows):
            break
        time.sleep(0.1)
    time.sleep(1)
    aux = sqlite3.connect(data / "auxiliary.db")
    rows = aux.execute("SELECT data FROM _logs").fetchall()
    aux.close()
    check(any("/api/hub/logs/" in r[0] for r in rows), "request log is on (other requests are in it)")
    check(not any("/api/hub/public/logs" in r[0] for r in rows), "uploads not in the request log")
    check(not any(ip in r[0] for r in rows for ip in ("203.0.113.", "198.51.100.", "198.18.")), "no uploader IP in the request log")

    # Age the first log past 30 days and run the cleanup job.
    db = sqlite3.connect(data / "data.db")
    db.execute("UPDATE device_logs SET created='2020-01-01 00:00:00.000Z' WHERE code=?", (code,)); db.commit()
    s = req("/api/crons/hub_logs_cleanup", token=token, method="POST", raw_body=b"")[0]
    check(s == 204, "cleanup cron runs")
    for _ in range(50):  # the job runs in the background after the 204
        if db.execute("SELECT count(*) FROM device_logs WHERE code=?", (code,)).fetchone()[0] == 0:
            break
        time.sleep(0.1)
    check(db.execute("SELECT count(*) FROM device_logs WHERE code=?", (code,)).fetchone()[0] == 0, "30-day-old log deleted")
    check(db.execute("SELECT count(*) FROM device_logs").fetchone()[0] > 5, "newer logs kept")

    proc.terminate(); proc.wait(timeout=10); proc = None
    r = subprocess.run([PB, "migrate", "down", "1", "--dir=" + str(data), "--migrationsDir=" + str(migs)],
                       input="y\n", text=True, capture_output=True)
    db = sqlite3.connect(data / "data.db")
    check("ip_hash" in [x[1] for x in db.execute("PRAGMA table_info(device_logs)")], "no-IP migration rolls back")
    db.close()
    r = subprocess.run([PB, "migrate", "down", "1", "--dir=" + str(data), "--migrationsDir=" + str(migs)],
                       input="y\n", text=True, capture_output=True)
    db = sqlite3.connect(data / "data.db")
    check(db.execute("SELECT count(*) FROM _collections WHERE name='device_logs'").fetchone()[0] == 0, "migration down drops the collection")
    print(f"ALL {len(checks)} CHECKS PASSED", flush=True)
finally:
    if proc:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()
    log.close()
    if checks and len(checks) < 40:
        print("server log:", root / "server.log", flush=True)
    else:
        shutil.rmtree(root, ignore_errors=True)
