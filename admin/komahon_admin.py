#!/usr/bin/python3
"""KomaHon admin site: a login page, charts of the anonymous usage counts,
and controls for the shared Suwayomi server. Listens on a local port behind
the reverse proxy. Standard library plus python3-bcrypt.

Configuration (environment, see admin.env.example):
  ADMIN_BIND, ADMIN_PORT        where to listen (127.0.0.1:4580)
  ADMIN_USER, ADMIN_HASH_FILE   the one login; the file holds a bcrypt hash
  PUBLIC_URL                    this site's public address (login redirects)
  COOKIE_DOMAIN                 set to share the login with sibling hosts
  UI_URL                        address of the Suwayomi web UI, if served
  STATS_DIR, SUWAYOMI_URL, SUWAYOMI_CONF, TRIGGER_DIR, CACHE_DIR  (kh_data.py)
"""
import collections, hashlib, hmac, html, json, os, re, secrets, sys, threading, time, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bcrypt  # noqa: E402
import kh_charts as ch  # noqa: E402
import kh_data as data  # noqa: E402

BIND = os.environ.get("ADMIN_BIND", "127.0.0.1")
PORT = int(os.environ.get("ADMIN_PORT", "4580"))
USER = os.environ.get("ADMIN_USER", "admin")
HASH_FILE = os.environ.get("ADMIN_HASH_FILE", "/etc/komahon/admin-hash")
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")
COOKIE_DOMAIN = os.environ.get("COOKIE_DOMAIN", "")
UI_URL = os.environ.get("UI_URL", "").rstrip("/")
SECURE = os.environ.get("INSECURE_COOKIES") != "1"
STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
SESSION_SECONDS = 12 * 3600
COOKIE = "kh_admin"
MAX_BODY = 64 * 1024

e = lambda s: html.escape(str(s), quote=True)
_cur = threading.local()  # session of the request being rendered


def read_hash():
    with open(HASH_FILE, "rb") as f:
        return f.read().strip()


# ---------- sessions and login limits ----------
class Auth:
    def __init__(self):
        self.lock = threading.Lock()
        self.sessions = {}                       # token -> (expires, csrf)
        self.fails = collections.defaultdict(collections.deque)  # ip -> failure times
        self.global_fails = collections.deque()
        self.form_key = secrets.token_bytes(32)

    def new_session(self):
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
        with self.lock:
            now = time.time()
            self.sessions = {t: v for t, v in self.sessions.items() if v[0] > now}
            self.sessions[token] = (now + SESSION_SECONDS, csrf)
        return token, csrf

    def session(self, token):
        if not token:
            return None
        with self.lock:
            v = self.sessions.get(token)
            if v and v[0] > time.time():
                return {"token": token, "csrf": v[1]}
            self.sessions.pop(token, None)
        return None

    def end(self, token):
        with self.lock:
            self.sessions.pop(token, None)

    def locked(self, ip):
        with self.lock:
            q = self.fails[ip]
            while q and q[0] < time.time() - 600:
                q.popleft()
            if not q:
                self.fails.pop(ip, None)
            return len(q) >= 5

    def failed(self, ip):
        with self.lock:
            now = time.time()
            self.fails[ip].append(now)
            self.global_fails.append(now)

    def succeeded(self, ip):
        with self.lock:
            self.fails.pop(ip, None)

    def slowdown(self):
        """Seconds to wait before answering a login: grows with failures anywhere in the last minute."""
        with self.lock:
            while self.global_fails and self.global_fails[0] < time.time() - 60:
                self.global_fails.popleft()
            return min(len(self.global_fails) * 0.4, 4.0)

    def form_token(self):
        ts = str(int(time.time()))
        return ts + "." + hmac.new(self.form_key, ts.encode(), "sha256").hexdigest()

    def form_ok(self, tok):
        try:
            ts, mac = tok.split(".", 1)
            good = hmac.compare_digest(mac, hmac.new(self.form_key, ts.encode(), "sha256").hexdigest())
            return good and 0 <= time.time() - int(ts) < 3600
        except (ValueError, AttributeError):
            return False


AUTH = Auth()


def check_password(user, password):
    """Always does the bcrypt work, whatever the user name, and compares in constant time."""
    try:
        ok_pw = bcrypt.checkpw(password.encode()[:72], read_hash())
    except (OSError, ValueError):
        ok_pw = False
    ok_user = hmac.compare_digest(user.encode(), USER.encode())
    return ok_pw and ok_user


# ---------- jobs that run in the background ----------
JOBS = {}


def start_job(name, fn):
    if JOBS.get(name, {}).get("state") == "running":
        return False
    JOBS[name] = {"state": "running", "msg": "working on it…", "t": time.time()}

    def runner():
        try:
            JOBS[name].update(state="done", msg=fn())
        except Exception as err:  # shown to the owner, nothing sensitive in it
            JOBS[name].update(state="failed", msg=str(err)[:200])
        JOBS[name]["t"] = time.time()
    threading.Thread(target=runner, daemon=True).start()
    return True


def job_update_all():
    exts = data.gql("{extensions(condition:{isInstalled:true,hasUpdate:true}){nodes{pkgName name}}}")["extensions"]["nodes"]
    bad = 0
    for x in exts:
        try:
            data.gql("mutation($p:String!){updateExtension(input:{id:$p,patch:{update:true}}){extension{versionName}}}",
                     {"p": x["pkgName"]}, timeout=300)
        except data.SuwayomiError:
            bad += 1
    data.CACHE.drop("extlist")
    return "updated %d extension(s)%s" % (len(exts) - bad, (", %d failed" % bad) if bad else "")


def job_refresh():
    n = len(data.gql("mutation{fetchExtensions(input:{}){extensions{pkgName}}}", timeout=300)["fetchExtensions"]["extensions"])
    data.CACHE.drop("extlist", "sources", "extnames")
    return "extension list refreshed, %d in the repositories" % n


# ---------- HTML ----------
NAV = (("/", "Dashboard", "♡"), ("/extensions", "Extensions", "✿"), ("/repos", "Repos", "❀"), ("/server", "Server", "☁"))


def layout(title, active, body, sess=None):
    sess = sess or _cur.sess
    nav = "".join('<a href="%s" class="%s"><span class="ic">%s</span>%s</a>' % (h, "on" if h == active else "", i, n) for h, n, i in NAV)
    ui = ('<a class="btn ghost wide" href="%s" target="_blank" rel="noopener">Open Suwayomi ↗</a>' % e(UI_URL)) if UI_URL else ""
    return """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex"><meta name="csrf" content="%s"><title>%s · admin · makes moe</title>
<link rel="icon" href="/static/favicon.svg"><link rel="stylesheet" href="/static/style.css"><script src="/static/theme.js"></script></head>
<body><div class="shell"><aside class="side"><div class="brand">admin <small>· makes moe</small> ♡</div><nav>%s</nav>
<div class="side-foot">%s<div class="row"><button class="btn ghost" id="theme" type="button" title="Switch theme">◐ theme</button>
<form method="post" action="/logout"><input type="hidden" name="csrf" value="%s"><button class="btn ghost" type="submit">log out</button></form></div></div></aside>
<main class="main"><div id="banner" class="banner" hidden></div>%s</main></div>
<dialog id="dlg"><form method="dialog"><p id="dlg-text"></p><div class="row end"><button class="btn ghost" value="no">not now</button><button class="btn" value="yes" id="dlg-yes">yes, do it</button></div></form></dialog>
<script src="/static/app.js"></script></body></html>""" % (e(sess["csrf"]), e(title), nav, ui, e(sess["csrf"]), body)


def login_page(msg="", next_url=""):
    return """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex"><title>admin · makes moe</title><link rel="icon" href="/static/favicon.svg">
<link rel="stylesheet" href="/static/style.css"><script src="/static/theme.js"></script></head>
<body class="login-body"><form class="login card" method="post" action="/login" autocomplete="on">
<div class="face">(ᵔᴥᵔ)</div><h1>admin <small>· makes moe</small></h1><p class="muted">Hello you ♡ please tell me who you are.</p>
%s<label>name<input name="user" autocomplete="username" required autofocus></label>
<label>password<input name="password" type="password" autocomplete="current-password" required></label>
<input type="hidden" name="form" value="%s"><input type="hidden" name="next" value="%s">
<button class="btn big" type="submit">come in ✿</button><p class="tiny muted">tiny server, big feelings</p></form></body></html>""" % (
        ('<p class="err">%s</p>' % e(msg)) if msg else "", e(AUTH.form_token()), e(next_url))


def tile(label, value, sub="", cls=""):
    return '<div class="tile %s"><div class="tl">%s</div><div class="tv">%s</div><div class="ts">%s</div></div>' % (cls, e(label), e(value), e(sub))


def card(title, inner, note="", cls=""):
    return '<section class="card %s"><h2>%s</h2>%s%s</section>' % (cls, title, ('<p class="muted note">%s</p>' % note) if note else "", inner)


def dashboard(query):
    try:
        n = int(query.get("days", ["14"])[0])
    except ValueError:
        n = 14
    n = n if n in (7, 14, 30, 90) else 14
    days = data.load_days(n)
    s = data.summarize(days)
    today = days[-1]
    lab = lambda d: d["day"][5:]
    pts = lambda key: [(lab(d), key(d)) for d in days]
    rng = "".join('<a class="chip %s" href="/?days=%d">%dd</a>' % ("on" if k == n else "", k, k) for k in (7, 14, 30, 90))
    tiles = "".join((
        tile("Readers today", today["clients"], "different devices", "t-green"),
        tile("Chapters today", sum(today["chapters"].values()), "opened", "t-aqua"),
        tile("Traffic today", ch.human_bytes(today["image_bytes"]), "%d images through the server" % today["images"], "t-blue"),
        tile("Last %d days" % n, "%d" % s["chapters_sum"], "chapters · %s traffic" % ch.human_bytes(s["bytes"]), "t-yellow")))
    charts = "".join((
        card("Readers per day", ch.column_chart(pts(lambda d: d["clients"]), "c-green", unit="readers"),
             "Different devices per day. One person on two days counts twice."),
        card("Chapters opened per day", ch.column_chart(pts(lambda d: sum(d["chapters"].values())), "c-aqua", unit="chapters")),
        card("Images through the server per day", ch.column_chart(pts(lambda d: d["images"]), "c-purple", unit="images"),
             "Pages and covers the server had to hand out itself; most reading goes straight to the sites."),
        card("Traffic per day", ch.column_chart(pts(lambda d: d["image_bytes"]), "c-blue", fmt=ch.human_bytes), "")))
    lists = s["lists"].most_common(10)
    src_rows = sorted(set(s["lists"]) | set(s["read_by_source"]), key=lambda k: (-s["lists"][k], -s["read_by_source"][k], k))[:20]
    table = "".join("<tr><td>%s</td><td class=n>%d</td><td class=n>%d</td><td class=n>%d</td><td class=n>%d</td></tr>" % (
        e(k), s["lists"][k], s["read_by_source"][k], s["site"]["fetch"][k], s["site"]["cached"][k]) for k in src_rows)
    sources = card("Requests per source", ch.bar_chart(lists, "c-orange") +
                   '<table class="t"><tr><th>source</th><th class=n>list requests</th><th class=n>chapters read</th>'
                   '<th class=n>asked the site</th><th class=n>from memory</th></tr>%s</table>' % table,
                   "A list request is one page of results: every scroll to the next page, every search, every filter change and every "
                   "popular/latest tab counts once, so it is much higher than the number of people (e.g. 5 readers can make 50). "
                   "How many different readers used one source is not recorded, only the total number of readers per day.", "wide")
    installs = card("Extension installs", ch.bar_chart(s["installs"].most_common(10), "c-yellow"),
                    "Installs the app asked for (including re-installs after trimming).")
    MIN_SHOWN = 10  # k-privacy: a title read this rarely could be one person
    shown = [m for m in s["manga"] if m["chapters"] >= MIN_SHOWN]
    if shown:
        items = "".join('<li><img src="/cover/%d" alt="" loading="lazy" width="96" height="136"><div class="mt">%s</div>'
                        '<div class="ms">%s · %d chapter%s</div></li>' % (
                            m["id"], e(m["title"]), e(m["source"]), m["chapters"], "" if m["chapters"] == 1 else "s")
                        for m in shown[:12])
        top = card("Most read manga", '<ul class="covers">%s</ul>' % items,
                   "Chapter ids from the anonymous counts, matched to titles here. Titles with fewer than %d chapters are hidden." % MIN_SHOWN, "wide")
    else:
        top = card("Most read manga", '<div class="chart-empty">%s</div>' % (
            "Nothing read often enough to show yet ( ˘▽˘)" if s["names_ok"] else "Suwayomi is not answering, so no titles (・_・;)"), "", "wide")
    ops_names = {"fetchSourceManga": "result pages (browse/search)", "fetchMangaAndChapters": "manga details + chapters",
                 "fetchChapterPages": "chapter opened", "updateExtension": "extension installs/updates", "covers": "cover lookups",
                 "mangas": "manga list lookups", "manga": "manga lookups", "chapters": "chapter lookups", "pages": "page lookups"}
    ops = "".join("<tr><td>%s</td><td class=n>%d</td></tr>" % (e(ops_names.get(k, k)), v) for k, v in s["ops"].most_common(12))
    opscard = card("What the app asked for", '<details><summary>show request types</summary><table class="t">%s</table></details>' % ops,
                   "Every operation of every request counts once; one screen of the app sends several.")
    return layout("Dashboard", "/", '<header class="top"><h1>Hello %s ♡ <small>how is everyone doing</small></h1><div class="chips">%s</div></header>'
                  '<div class="tiles">%s</div><div class="grid">%s%s%s%s%s</div>' % (e(USER), rng, tiles, charts, sources, installs, top, opscard), None), None


def pill(name, state):
    cls = "ok" if state == "active" else ("warn" if state in ("activating", "reloading") else "bad")
    return '<span class="pill %s"><i></i>%s <small>%s</small></span>' % (cls, e(name), e(state))


def human_dur(sec):
    d, r = divmod(int(sec), 86400)
    h, r = divmod(r, 3600)
    return ("%dd %dh" % (d, h)) if d else ("%dh %dm" % (h, r // 60))


def server_page():
    m = data.machine()
    pills = "".join(pill(n, s) for n, s in data.services())
    used_mem = m["mem_total"] - m["mem_avail"]
    gauges = (
        '<div class="gauge"><div class="gl">Disk</div>%s<div class="gv">%s of %s</div></div>'
        '<div class="gauge"><div class="gl">RAM</div>%s<div class="gv">%s of %s used</div></div>'
        '<div class="gauge"><div class="gl">Swap</div>%s<div class="gv">%s of %s used</div></div>') % (
        ch.meter(m["disk_used"] / m["disk_total"], "c-orange" if m["disk_used"] / m["disk_total"] > .85 else "c-green"),
        ch.human_bytes(m["disk_used"]), ch.human_bytes(m["disk_total"]),
        ch.meter(used_mem / max(m["mem_total"], 1), "c-yellow"), ch.human_bytes(used_mem), ch.human_bytes(m["mem_total"]),
        ch.meter((m["swap_total"] - m["swap_free"]) / max(m["swap_total"], 1), "c-blue"),
        ch.human_bytes(m["swap_total"] - m["swap_free"]), ch.human_bytes(m["swap_total"]))
    up = '<p class="muted">Up %s · load %.2f %.2f %.2f</p>' % (human_dur(m["uptime"]), *m["load"])
    try:
        g = data.glance()
        glance = ('<div class="tiles small">%s</div>' % "".join((
            tile("Suwayomi", g["version"], "server version"), tile("Extensions", "%d / %d" % (g["installed"], g["extensions"]), "installed / known"),
            tile("Sources", g["sources"], "available"), tile("Library", g["library"], "in the library"),
            tile("Downloads", g["dl_queue"], "queued · %s" % g["dl_state"].lower()))))
    except data.SuwayomiError as err:
        glance = '<p class="err">%s (・_・;)</p>' % e(err)

    def last(unit, what):
        p = data.unit_info(unit)
        t = p.get("ExecMainExitTimestamp") or "never"
        nxt = data.unit_info(unit.replace(".service", ".timer")).get("NextElapseUSecRealtime", "")
        return "last run %s, %s%s" % (t.replace(" CET", "").replace(" CEST", "") or "never", p.get("Result", "?"),
                                      (" · next %s" % nxt) if nxt else "")
    buttons = """<div class="actions">
<div class="act"><b>Update extensions now</b><span class="muted">%s</span><button class="btn" data-act="/api/server/trigger" data-name="update-extensions" data-confirm="Run the extension update now?">run it</button></div>
<div class="act"><b>Trim extensions now</b><span class="muted">%s</span><button class="btn" data-act="/api/server/trigger" data-name="trim-extensions" data-confirm="Uninstall unused extensions until the folder fits its size limit?">run it</button></div>
<div class="act"><b>Restart Suwayomi</b><span class="muted">readers wait a minute while it starts again</span><button class="btn danger" data-act="/api/server/trigger" data-name="restart-suwayomi" data-confirm="Restart Suwayomi? Everyone using the server is interrupted for a minute.">restart</button></div></div>""" % (
        e(last("suwayomi-update-extensions.service", "")), e(last("suwayomi-trim-extensions.service", "")))
    ui = ('<p><a class="btn" href="%s" target="_blank" rel="noopener">Open Suwayomi web UI ↗</a></p>' % e(UI_URL)) if UI_URL else ""
    body = ('<header class="top"><h1>Server <small>keeping the lights on ✿</small></h1></header><div class="grid">%s%s%s%s</div>' % (
        card("Services", '<div class="pills">%s</div>' % pills, "", "wide"), card("This machine", up + '<div class="gauges">%s</div>' % gauges),
        card("Suwayomi at a glance", glance + ui, "", "wide"), card("Jobs", buttons, "These run on the server as the same units the timers use.")))
    return layout("Server", "/server", body, None), None


def ext_page(query):
    q = (query.get("q", [""])[0])[:60].strip()
    page = max(1, int((query.get("page", ["1"])[0] or "1")) if query.get("page", ["1"])[0].isdigit() else 1)
    try:
        exts = data.CACHE.get("extlist", 30, lambda: data.gql(
            "{extensions{nodes{pkgName name lang versionName isInstalled hasUpdate isObsolete isNsfw}}}")["extensions"]["nodes"])
    except data.SuwayomiError as err:
        return layout("Extensions", "/extensions", '<header class="top"><h1>Extensions</h1></header><p class="err">%s (・_・;)</p>' % e(err), None), None
    inst = sorted((x for x in exts if x["isInstalled"]), key=lambda x: (not x["hasUpdate"], x["name"].lower()))
    avail = [x for x in exts if not x["isInstalled"] and (not q or q.lower() in x["name"].lower() or q.lower() in x["pkgName"].lower() or q.lower() == x["lang"].lower())]
    avail.sort(key=lambda x: x["name"].lower())
    per = 40
    pages = max(1, (len(avail) + per - 1) // per)
    page = min(page, pages)
    shown = avail[(page - 1) * per: page * per]
    nupd = sum(1 for x in inst if x["hasUpdate"])

    def badges(x):
        return "".join(('<span class="tag">%s</span>' % e(t)) for t in ((x["lang"],) + (("18+",) if x["isNsfw"] else ()) + (("obsolete",) if x["isObsolete"] else ())))
    irows = "".join('<tr><td><b>%s</b><div class="tiny muted">%s</div></td><td>%s</td><td>%s%s</td><td class="end">%s<button class="btn ghost danger" data-act="/api/ext" data-name="uninstall" data-pkg="%s" data-confirm="Uninstall %s?">uninstall</button></td></tr>' % (
        e(x["name"]), e(x["pkgName"]), badges(x), e(x["versionName"]), ' <span class="tag up">update ready</span>' if x["hasUpdate"] else "",
        ('<button class="btn" data-act="/api/ext" data-name="update" data-pkg="%s" data-confirm="Update %s?">update</button> ' % (e(x["pkgName"]), e(x["name"]))) if x["hasUpdate"] else "",
        e(x["pkgName"]), e(x["name"])) for x in inst)
    arows = "".join('<tr><td><b>%s</b><div class="tiny muted">%s</div></td><td>%s</td><td>%s</td><td class="end"><button class="btn" data-act="/api/ext" data-name="install" data-pkg="%s" data-confirm="Install %s?">install</button></td></tr>' % (
        e(x["name"]), e(x["pkgName"]), badges(x), e(x["versionName"]), e(x["pkgName"]), e(x["name"])) for x in shown)
    pager = "".join('<a class="chip %s" href="/extensions?q=%s&page=%d">%d</a>' % ("on" if p == page else "", urllib.parse.quote(q), p, p)
                    for p in range(max(1, page - 3), min(pages, page + 3) + 1))
    top = ('<header class="top"><h1>Extensions <small>little helpers ✿</small></h1><div class="chips">'
           '<button class="btn" data-act="/api/ext/updateall" data-confirm="Update all %d extensions that have an update?" %s>update all (%d)</button> '
           '<button class="btn ghost" data-act="/api/ext/refresh" data-confirm="Fetch the extension list from the repositories again? This takes a little while.">refresh list</button></div></header>') % (
        nupd, "" if nupd else "disabled", nupd)
    body = top + '<div class="grid">%s%s</div>' % (
        card("Installed (%d)" % len(inst), '<table class="t ext"><tr><th>name</th><th>tags</th><th>version</th><th></th></tr>%s</table>' % (irows or "<tr><td colspan=4 class=muted>None installed.</td></tr>"), "", "wide"),
        card("Available (%d)" % len(avail),
             '<form class="search" method="get" action="/extensions"><input name="q" value="%s" placeholder="search by name or language code…" maxlength="60"><button class="btn" type="submit">search</button></form>'
             '<table class="t ext"><tr><th>name</th><th>tags</th><th>version</th><th></th></tr>%s</table><div class="chips pager">%s</div>' % (
                 e(q), arows or "<tr><td colspan=4 class=muted>Nothing matches (・_・;)</td></tr>", pager), "", "wide"))
    return layout("Extensions", "/extensions", body, None), None


def repos_page():
    try:
        repos = data.gql("{settings{extensionRepos}}")["settings"]["extensionRepos"]
    except data.SuwayomiError as err:
        return layout("Repos", "/repos", '<header class="top"><h1>Repos</h1></header><p class="err">%s (・_・;)</p>' % e(err), None), None
    rows = "".join('<tr><td class="url">%s</td><td class="end"><button class="btn ghost danger" data-act="/api/repo/remove" data-url="%s" data-confirm="Remove this repository?">remove</button></td></tr>' % (e(r), e(r)) for r in repos)
    body = ('<header class="top"><h1>Repos <small>where extensions come from ❀</small></h1></header><div class="grid">%s%s</div>' % (
        card("Extension repositories (%d)" % len(repos), '<table class="t">%s</table>' % (rows or "<tr><td class=muted>None.</td></tr>"), "", "wide"),
        card("Add one", '<form class="search" id="repo-add"><input name="url" placeholder="https://…/index.min.json" maxlength="300" required>'
             '<button class="btn" type="submit" data-confirm="Add this repository? Extensions from it can be installed by every reader.">add</button></form>',
             "After adding or removing, press “refresh list” on the Extensions page.")))
    return layout("Repos", "/repos", body, None), None




class Handler(BaseHTTPRequestHandler):
    server_version = "komahon-admin"
    sys_version = ""
    protocol_version = "HTTP/1.0"

    def log_message(self, fmt, *args):
        print("%s %s" % (self.client_ip(), fmt % args), flush=True)

    def client_ip(self):
        ip = self.client_address[0]
        if ip in ("127.0.0.1", "::1"):
            xff = self.headers.get("X-Forwarded-For", "")
            if xff:
                return xff.split(",")[0].strip()[:64]
        return ip

    # --- output helpers ---
    def send(self, code, body=b"", ctype="text/html; charset=utf-8", headers=()):
        if isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store" if ctype.startswith(("text/html", "application/json")) else "private, max-age=3600")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'self'; script-src 'self'; img-src 'self' data:; "
                         "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def redirect(self, where, headers=()):
        self.send(303, b"", headers=[("Location", where)] + list(headers))

    def json(self, code, obj):
        self.send(code, json.dumps(obj), "application/json")

    def cookie(self, value, age):
        c = "%s=%s; Path=/; Max-Age=%d; HttpOnly; SameSite=Strict" % (COOKIE, value, age)
        if SECURE:
            c += "; Secure"
        if COOKIE_DOMAIN:
            c += "; Domain=" + COOKIE_DOMAIN
        return ("Set-Cookie", c)

    def session(self):
        jar = self.headers.get("Cookie", "")
        m = re.search(r"(?:^|;\s*)%s=([A-Za-z0-9_-]{20,80})" % COOKIE, jar)
        return AUTH.session(m.group(1) if m else None)

    def deny(self):
        if self.command == "GET" and not self.path.startswith("/api/"):
            return self.redirect("/login?next=" + urllib.parse.quote(self.path[:200]))
        self.json(401, {"ok": False, "msg": "Please log in again."})

    # --- routing ---
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        u = urllib.parse.urlsplit(self.path)
        q = urllib.parse.parse_qs(u.query)
        if u.path.startswith("/static/"):
            return self.static(u.path[8:])
        if u.path == "/login":
            if self.session():
                return self.redirect("/")
            return self.send(200, login_page(next_url=q.get("next", [""])[0][:200]))
        if u.path == "/auth":  # for the reverse proxy's forward_auth on sibling hosts
            if self.session():
                return self.send(200, b"ok", "text/plain")
            return self.send(302, b"", headers=[("Location", "%s/login?next=%s" % (PUBLIC_URL, urllib.parse.quote(
                (self.headers.get("X-Forwarded-Proto", "https") + "://" + self.headers.get("X-Forwarded-Host", "") + self.headers.get("X-Forwarded-Uri", "/"))[:300], safe="")))])
        sess = self.session()
        if not sess:
            return self.deny()
        self.page_get(u.path, q, sess)

    def page_get(self, path, q, sess):
        try:
            if path == "/cover":
                return self.send(404, "not found")
            m = re.fullmatch(r"/cover/(\d{1,9})", path)
            if m:
                try:
                    body, ctype = data.thumbnail(int(m.group(1)))
                except data.SuwayomiError:
                    return self.send(404, "no cover")
                if ctype.split(";")[0] not in ("image/jpeg", "image/png", "image/webp", "image/avif", "image/gif"):
                    return self.send(404, "no cover")
                return self.send(200, body, ctype)
            if path == "/api/jobs":
                return self.json(200, JOBS)
            pages = {"/": lambda: dashboard(q), "/extensions": lambda: ext_page(q), "/repos": repos_page, "/server": server_page}
            if path not in pages:
                return self.send(404, layout("Lost", "", '<div class="card lost"><div class="face">(´･ω･`)?</div><p>Nothing lives here.</p><a class="btn" href="/">back home</a></div>', sess))
            _cur.sess = sess
            body, _ = pages[path]()
            self.send(200, body)
        except Exception as err:
            print("page error:", repr(err), flush=True)
            self.send(500, "Something went wrong (；′⌒`)")

    def static(self, name):
        if not re.fullmatch(r"[a-z0-9.]+", name) or name not in os.listdir(STATIC):
            return self.send(404, "not found")
        ctype = {"css": "text/css", "js": "text/javascript", "svg": "image/svg+xml"}.get(name.rsplit(".", 1)[-1], "application/octet-stream")
        with open(os.path.join(STATIC, name), "rb") as f:
            self.send(200, f.read(), ctype + "; charset=utf-8")

    def body(self):
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            n = -1
        if n < 0 or n > MAX_BODY:
            return None
        return self.rfile.read(n)

    def origin_ok(self):
        """Browsers say where a request comes from. Sec-Fetch-Site is trusted first; without it the Origin must
        be this site ("null" is what some browsers send when the page's referrer policy hides the origin).
        The CSRF tokens are the real protection; this is a second layer."""
        site = self.headers.get("Sec-Fetch-Site")
        if site:
            return site in ("same-origin", "none")
        origin = self.headers.get("Origin")
        return not origin or origin == "null" or not PUBLIC_URL or origin == PUBLIC_URL

    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path
        raw = self.body()
        if raw is None:
            return self.send(413, "too big")
        if not self.origin_ok():
            return self.send(403, "cross-site request refused")
        if path == "/login":
            return self.login(urllib.parse.parse_qs(raw.decode("utf-8", "replace")))
        sess = self.session()
        if not sess:
            return self.deny()
        ctype = self.headers.get("Content-Type", "")
        if ctype.startswith("application/json"):
            try:
                form = json.loads(raw or b"{}")
                token = self.headers.get("X-CSRF-Token", "")
            except ValueError:
                return self.json(400, {"ok": False, "msg": "bad request"})
        else:
            form = {k: v[0] for k, v in urllib.parse.parse_qs(raw.decode("utf-8", "replace")).items()}
            token = form.get("csrf", "")
        if not isinstance(form, dict) or not hmac.compare_digest(str(token), sess["csrf"]):
            return self.send(403, "bad or missing CSRF token")
        if path == "/logout":
            AUTH.end(sess["token"])
            return self.redirect("/login", [self.cookie("", 0)])
        try:
            self.json(200, self.action(path, form))
        except (data.SuwayomiError, ValueError) as err:
            self.json(200, {"ok": False, "msg": "%s (・_・;)" % err})
        except Exception as err:
            print("action error:", repr(err), flush=True)
            self.json(500, {"ok": False, "msg": "That did not work (；′⌒`)"})

    def login(self, form):
        ip = self.client_ip()
        g = lambda k: (form.get(k) or [""])[0][:200]
        time.sleep(AUTH.slowdown())
        if AUTH.locked(ip):
            return self.send(429, login_page("Too many tries from your address. Please wait ten minutes ( ˘︹˘ )"), headers=[("Retry-After", "600")])
        if not AUTH.form_ok(g("form")):
            return self.send(400, login_page("That form expired, please try again."))
        if check_password(g("user"), g("password")):
            AUTH.succeeded(ip)
            token, _ = AUTH.new_session()
            nxt = g("next")
            ok_next = nxt.startswith("/") and not nxt.startswith("//") or (UI_URL and (nxt == UI_URL or nxt.startswith(UI_URL + "/")))
            print("login ok from", ip, flush=True)
            return self.redirect(nxt if ok_next else "/", [self.cookie(token, SESSION_SECONDS)])
        AUTH.failed(ip)
        print("login failed from", ip, flush=True)
        self.send(401, login_page("That did not match (；ω；) try again?"))

    def action(self, path, f):
        s = lambda k, n=300: str(f.get(k, ""))[:n]
        pkg_ok = lambda p: re.fullmatch(r"[A-Za-z0-9_.]{3,200}", p)
        if path == "/api/ext":
            pkg, name = s("pkg"), s("name")
            if not pkg_ok(pkg) or name not in ("install", "update", "uninstall"):
                return {"ok": False, "msg": "bad request"}
            data.gql("mutation($p:String!){updateExtension(input:{id:$p,patch:{%s:true}}){extension{pkgName}}}" % name, {"p": pkg}, timeout=180)
            data.CACHE.drop("extlist")
            return {"ok": True, "msg": "%s done ✿" % name, "reload": True}
        if path == "/api/ext/updateall":
            return {"ok": True, "msg": "updating in the background…" if start_job("update-all", job_update_all) else "already running", "poll": True}
        if path == "/api/ext/refresh":
            return {"ok": True, "msg": "refreshing in the background…" if start_job("refresh", job_refresh) else "already running", "poll": True}
        if path in ("/api/repo/add", "/api/repo/remove"):
            url = s("url")
            if path.endswith("add") and not re.fullmatch(r"https://[^\s\"'<>\\]{4,280}", url):
                return {"ok": False, "msg": "That does not look like an https address."}
            repos = data.gql("{settings{extensionRepos}}")["settings"]["extensionRepos"]
            if path.endswith("add"):
                repos = repos if url in repos else repos + [url]
            else:
                repos = [r for r in repos if r != url]
            data.gql("mutation($r:[String!]!){setSettings(input:{settings:{extensionRepos:$r}}){settings{extensionRepos}}}", {"r": repos})
            return {"ok": True, "msg": "saved ❀", "reload": True}
        if path == "/api/server/trigger":
            data.trigger(s("name", 40))
            return {"ok": True, "msg": "asked the server to do it, give it a moment ♡"}
        return {"ok": False, "msg": "unknown action"}


def main():
    if not os.path.exists(HASH_FILE):
        print("no password hash at", HASH_FILE, flush=True)
        sys.exit(1)
    srv = ThreadingHTTPServer((BIND, PORT), Handler)
    srv.daemon_threads = True
    print("komahon-admin on %s:%d" % (BIND, PORT), flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
