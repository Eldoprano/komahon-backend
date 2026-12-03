"""Data for the admin site: the gate's anonymous daily counts, Suwayomi's
GraphQL API, and the state of the machine. Standard library only."""
import base64, collections, datetime, json, os, re, shutil, subprocess, threading, time, urllib.request

STATS_DIR = os.environ.get("STATS_DIR", "/var/lib/komahon-gate")
SUWAYOMI_URL = os.environ.get("SUWAYOMI_URL", "http://127.0.0.1:4567")
SUWAYOMI_CONF = os.environ.get("SUWAYOMI_CONF", "/etc/komahon/suwayomi-server.conf")
SERVICES = [s for s in os.environ.get(
    "ADMIN_SERVICES", "suwayomi,suwayomi-public-gate,suwayomi-jpeg-proxy,pocketbase,postgresql,caddy").split(",") if s]
TRIGGER_DIR = os.environ.get("TRIGGER_DIR", "/run/komahon-triggers")
CACHE_DIR = os.environ.get("CACHE_DIR", "/var/cache/komahon-admin")


class SuwayomiError(Exception):
    pass


# ---------- Suwayomi ----------
_auth = {"value": None}


def _basic():
    if _auth["value"] is None:
        conf = open(SUWAYOMI_CONF).read()
        get = lambda k: (re.search(r'^server\.%s = "(.*?)"' % k, conf, re.M) or [None, ""])[1]
        _auth["value"] = "Basic " + base64.b64encode(("%s:%s" % (get("authUsername"), get("authPassword"))).encode()).decode()
    return _auth["value"]


def _open(path, data=None, timeout=60):
    headers = {"Authorization": _basic()}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(SUWAYOMI_URL + path, data, headers)
    return urllib.request.urlopen(req, timeout=timeout)


def gql(query, variables=None, timeout=60):
    try:
        with _open("/api/graphql", json.dumps({"query": query, "variables": variables or {}}).encode(), timeout) as r:
            out = json.load(r)
    except urllib.error.HTTPError as e:
        if e.code == 401:
            _auth["value"] = None
        raise SuwayomiError("Suwayomi said %s" % e.code)
    except (OSError, ValueError, KeyError) as e:
        raise SuwayomiError("Suwayomi is not answering (%s)" % type(e).__name__)
    if out.get("errors"):
        raise SuwayomiError(str(out["errors"][0].get("message", "error"))[:200])
    return out["data"]


def thumbnail(manga_id):
    """Cover bytes (and content type) of a manga, cached on disk."""
    path = os.path.join(CACHE_DIR, "cover-%d" % manga_id)
    try:
        with open(path, "rb") as f:
            raw = f.read()
        if raw:
            return raw[16:], raw[:16].rstrip(b"\0").decode() or "image/jpeg"
    except OSError:
        pass
    try:
        with _open("/api/v1/manga/%d/thumbnail" % manga_id, timeout=30) as r:
            body, ctype = r.read(3_000_000), r.headers.get("Content-Type", "image/jpeg")
    except (OSError, ValueError) as e:
        raise SuwayomiError("no cover")
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        with open(path, "wb") as f:
            f.write(ctype.encode()[:16].ljust(16, b"\0") + body)
    except OSError:
        pass
    return body, ctype


class Cache:
    def __init__(self):
        self.d, self.lock = {}, threading.Lock()

    def get(self, key, ttl, fn):
        with self.lock:
            hit = self.d.get(key)
            if hit and time.time() - hit[0] < ttl:
                return hit[1]
        val = fn()
        with self.lock:
            self.d[key] = (time.time(), val)
        return val

    def drop(self, *keys):
        with self.lock:
            for k in keys:
                self.d.pop(k, None)


CACHE = Cache()


def source_names():
    def load():
        nodes = gql("{sources{nodes{id displayName lang}}}")["sources"]["nodes"]
        return {n["id"]: n["displayName"] for n in nodes}
    try:
        return CACHE.get("sources", 600, load)
    except SuwayomiError:
        return {}


def extension_names():
    def load():
        return {n["pkgName"]: n["name"] for n in gql("{extensions{nodes{pkgName name}}}")["extensions"]["nodes"]}
    try:
        return CACHE.get("extnames", 600, load)
    except SuwayomiError:
        return {}


_chapters = {}  # chapter id -> (manga id, title, source name); ids never change meaning


def chapter_info(ids):
    todo = [int(i) for i in ids if str(i).lstrip("-").isdigit() and int(i) not in _chapters]
    for i in range(0, len(todo), 200):
        part = todo[i:i + 200]
        nodes = gql("query($ids:[Int!]){chapters(filter:{id:{in:$ids}}){nodes{id manga{id title source{displayName}}}}}",
                    {"ids": part})["chapters"]["nodes"]
        for n in nodes:
            m = n.get("manga") or {}
            _chapters[n["id"]] = (m.get("id"), m.get("title") or "?", (m.get("source") or {}).get("displayName", "?"))
        for p in part:  # chapters that no longer exist
            _chapters.setdefault(p, (None, "(removed)", "?"))
    return {str(i): _chapters.get(int(i)) for i in ids if str(i).lstrip("-").isdigit()}


# ---------- the gate's daily counts ----------
_day_cache = {}


def load_days(n):
    """The last n days (today last), missing days as zeros."""
    out, today = [], datetime.date.today()
    for back in range(n - 1, -1, -1):
        day = (today - datetime.timedelta(days=back)).isoformat()
        path = os.path.join(STATS_DIR, day + ".json")
        d = None
        try:
            mt = os.stat(path).st_mtime
            if _day_cache.get(day, (0, None))[0] != mt:
                with open(path) as f:
                    _day_cache[day] = (mt, json.load(f))
            d = _day_cache[day][1]
        except (OSError, ValueError):
            pass
        d = d or {}
        d.setdefault("day", day)
        for k in ("clients", "images", "image_bytes"):
            d[k] = d.get(k) or 0
        for k in ("ops", "sources", "installs", "chapters", "site_fetch", "site_cached", "site_image", "site_cover", "site_busy"):
            d[k] = d.get(k) or {}
        out.append(d)
    return out


def summarize(days):
    """Totals over the given days, with names resolved where Suwayomi answers."""
    src, ext = source_names(), extension_names()
    s = {"readers_sum": sum(d["clients"] for d in days), "chapters_sum": 0, "images": sum(d["images"] for d in days),
         "bytes": sum(d["image_bytes"] for d in days)}
    chap = collections.Counter()
    for d in days:
        chap.update(d["chapters"])
    s["chapters_sum"] = sum(chap.values())
    info = {}
    try:
        info = chapter_info(list(chap))
        s["names_ok"] = True
    except SuwayomiError:
        s["names_ok"] = False
    by_manga, read_by_source = {}, collections.Counter()
    for cid, n in chap.items():
        m = info.get(cid)
        if not m:
            continue
        read_by_source[m[2]] += n
        if m[0] is not None:
            e = by_manga.setdefault(m[0], {"id": m[0], "title": m[1], "source": m[2], "chapters": 0, "distinct": 0})
            e["chapters"] += n
            e["distinct"] += 1
    s["manga"] = sorted(by_manga.values(), key=lambda e: (-e["chapters"], e["title"]))
    s["read_by_source"] = read_by_source
    lists, site = collections.Counter(), {k: collections.Counter() for k in ("fetch", "cached", "image", "cover", "busy")}
    inst, ops = collections.Counter(), collections.Counter()
    for d in days:
        for sid, n in d["sources"].items():
            lists[src.get(sid, sid)] += n
        for k, c in site.items():
            for sid, n in d["site_" + k].items():
                c[src.get(sid, {"?": "(unknown)", "extensions": "(extension list)"}.get(sid, sid))] += n
        for pkg, n in d["installs"].items():
            inst[ext.get(pkg, pkg.rsplit(".", 1)[-1])] += n
        ops.update(d["ops"])
    s.update(lists=lists, site=site, installs=inst, ops=ops)
    return s


# ---------- the machine ----------
def run(cmd, timeout=10):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def services():
    out = run(["systemctl", "is-active"] + SERVICES).split()
    return [(name, out[i] if i < len(out) else "unknown") for i, name in enumerate(SERVICES)]


def unit_info(unit):
    props = dict(l.split("=", 1) for l in run(
        ["systemctl", "show", unit, "-p", "ActiveState,Result,ExecMainExitTimestamp,NextElapseUSecRealtime,LastTriggerUSec"]).splitlines() if "=" in l)
    return props


def machine():
    mem = {}
    try:
        for line in open("/proc/meminfo"):
            k, v = line.split(":")
            mem[k] = int(v.split()[0]) * 1024
    except OSError:
        pass
    du = shutil.disk_usage("/")
    try:
        up = float(open("/proc/uptime").read().split()[0])
        load = os.getloadavg()
    except (OSError, ValueError):
        up, load = 0, (0, 0, 0)
    return {"disk_used": du.used, "disk_total": du.total, "mem_total": mem.get("MemTotal", 0),
            "mem_avail": mem.get("MemAvailable", 0), "swap_total": mem.get("SwapTotal", 0),
            "swap_free": mem.get("SwapFree", 0), "uptime": up, "load": load}


def trigger(name):
    """Ask the root-side helper to run one of its fixed jobs."""
    if name not in ("update-extensions", "trim-extensions", "restart-suwayomi"):
        raise ValueError("unknown job")
    path = os.path.join(TRIGGER_DIR, name)
    try:
        with open(path, "x"):
            pass
    except FileExistsError:
        pass
    except OSError as e:
        raise SuwayomiError("could not ask for it (%s)" % e.strerror)


def glance():
    """Cheap overview of what Suwayomi holds."""
    d = gql("{aboutServer{version buildType} extensions{totalCount} installed:extensions(condition:{isInstalled:true}){totalCount}"
            " sources{totalCount} mangas(condition:{inLibrary:true}){totalCount} downloadStatus{state queue{chapter{id}}}}")
    return {"version": (d["aboutServer"] or {}).get("version", "?"), "extensions": d["extensions"]["totalCount"],
            "installed": d["installed"]["totalCount"], "sources": d["sources"]["totalCount"],
            "library": d["mangas"]["totalCount"], "dl_state": d["downloadStatus"]["state"],
            "dl_queue": len(d["downloadStatus"]["queue"])}
