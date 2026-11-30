"""Checks for suwayomi-public-gate: which GraphQL requests pass, and that the
HTTP side forwards allowed ones with the server login and refuses the rest.
Run: uv run --with graphql-core==2.3.2 python3 suwayomi/test_public_gate.py"""
import http.server, importlib.machinery, importlib.util, json, os, sys, tempfile, threading, time, urllib.error, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
conf = tempfile.NamedTemporaryFile("w", suffix=".conf", delete=False)
conf.write('server.authMode = BASIC_AUTH\nserver.authUsername = "u"\nserver.authPassword = "p"\n')
conf.close()
STATS = tempfile.mkdtemp()
os.environ.update(SUWAYOMI_CONF=conf.name, UPSTREAM="http://127.0.0.1:47567", LISTEN_PORT="47569", STATS_DIR=STATS)
loader = importlib.machinery.SourceFileLoader("gate", os.path.join(HERE, "suwayomi-public-gate"))
spec = importlib.util.spec_from_loader("gate", loader)
gate = importlib.util.module_from_spec(spec)
loader.exec_module(gate)

n = 0
def ok(cond, msg):
    global n
    if not cond:
        sys.exit("FAIL: " + msg)
    n += 1

def passes(q, v=None):
    try:
        gate.check(q, v)
        return True
    except gate.Refused:
        return False

# Reading.
ok(passes("{sources{nodes{id name lang}}}"), "list sources")
ok(passes("query($id:Int!){manga(id:$id){title chapters{nodes{id}}}}", {"id": 1}), "read a manga")
ok(passes("{settings{extensionRepos}}"), "read the repositories")
ok(not passes("{settings{authPassword}}"), "settings password")
ok(not passes("{settings{extensionRepos authUsername}}"), "settings with more fields")
ok(not passes("{downloadStatus{state}}"), "unknown query field")
ok(not passes("query{...F} fragment F on Query{settings{authPassword}}"), "top-level fragment")
ok(not passes("{... on Query{settings{authPassword}}}"), "top-level inline fragment")
ok(passes("{mangas{nodes{...M}}} fragment M on MangaType{id title}"), "nested fragment is fine")
ok(not passes("subscription{downloadChanged{state}}"), "subscription")
ok(not passes("{ sources "), "broken query")
ok(not passes(""), "empty")

# Fetching from sources.
ok(passes("mutation($s:LongString!){fetchSourceManga(input:{source:$s,type:POPULAR,page:1}){mangas{id}}}", {"s": "1"}), "browse")
ok(passes("mutation{fetchChapterPages(input:{chapterId:3}){pages}}"), "pages")
ok(passes("mutation{fetchExtensions(input:{}){extensions{pkgName hasUpdate}}}"), "refresh extension list")

# Extensions: install and update only.
ok(passes('mutation{updateExtension(input:{id:"x",patch:{install:true}}){extension{name}}}'), "install")
ok(passes('mutation($p:String!){updateExtension(input:{id:$p,patch:{update:true}}){extension{name}}}', {"p": "x"}), "update via variable")
ok(not passes('mutation{updateExtension(input:{id:"x",patch:{uninstall:true}}){extension{name}}}'), "uninstall")
ok(not passes('mutation($c:UpdateExtensionPatchInput!){updateExtension(input:{id:"x",patch:$c}){extension{name}}}',
              {"c": {"uninstall": True}}), "uninstall hidden in a variable")
ok(not passes('mutation{updateExtension(input:{id:"x",patch:{install:false}}){extension{name}}}'), "install false")
ok(not passes('mutation{updateExtensions(input:{ids:["x"],patch:{uninstall:true}}){extensions{name}}}'), "bulk update")
ok(not passes('mutation{a:fetchExtensions(input:{}){clientMutationId} b:setSettings(input:{settings:{extensionRepos:["https://evil.example"]}}){clientMutationId}}'),
   "a refused field next to an allowed one")

# Library state.
ok(passes("mutation{updateManga(input:{id:1,patch:{inLibrary:true}}){manga{id}}}"), "in library")
ok(passes("mutation($ids:[Int!]!){updateChapters(input:{ids:$ids,patch:{isRead:true}}){chapters{id}}}", {"ids": [1]}), "mark read")

# Changing the server for everybody.
for q in ('mutation{setSettings(input:{settings:{extensionRepos:["https://evil.example/index.min.json"]}}){clientMutationId}}',
          'mutation{addExtensionStore(input:{url:"https://evil.example"}){clientMutationId}}',
          'mutation{removeExtensionStore(input:{url:"x"}){clientMutationId}}',
          'mutation($b:Upload!){restoreBackup(input:{backup:$b}){id}}',
          'mutation{updateSourcePreference(input:{source:"1",change:{position:0,switchState:true}}){clientMutationId}}',
          'mutation{login(input:{username:"a",password:"b"}){accessToken}}',
          'mutation{clearCachedImages(input:{}){clientMutationId}}',
          'mutation{installExternalExtension(input:{extensionFile:null}){clientMutationId}}'):
    ok(not passes(q), "refused: " + q[:40])
ok(not passes("mutation{updateManga(input:{id:1,patch:{inLibrary:true,title:\"x\"}}){manga{id}}}"), "extra manga patch key")

# HTTP side: an upstream that records what reaches it.
seen = []
answers = {}  # text in the request body -> (answer, seconds it takes)
class Up(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def answer(self, sent=b""):
        seen.append((self.command, self.path, self.headers.get("Authorization")))
        body = b'{"data":{}}'
        for text, (reply, delay) in answers.items():
            if text.encode() in sent:
                time.sleep(delay)
                body = json.dumps(reply).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def do_GET(self): self.answer()
    def do_POST(self):
        self.answer(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
up = http.server.HTTPServer(("127.0.0.1", 47567), Up)
threading.Thread(target=up.serve_forever, daemon=True).start()
srv = gate.Server(("127.0.0.1", 47569), gate.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()

def call(method, path, body=None, ctype="application/json", auth=None):
    req = urllib.request.Request("http://127.0.0.1:47569" + path, data=body, method=method)
    if ctype: req.add_header("Content-Type", ctype)
    if auth: req.add_header("Authorization", auth)
    try:
        r = urllib.request.urlopen(req, timeout=10)
        return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()

code, _ = call("POST", "/api/graphql", json.dumps({"query": "{sources{nodes{id}}}"}).encode(), auth="Basic bm86bm8=")
ok(code == 200 and seen[-1][2] == "Basic dTpw", "allowed request forwarded with the server login, client login dropped")
before = len(seen)
code, body = call("POST", "/api/graphql", json.dumps({"query": 'mutation{setSettings(input:{settings:{}}){clientMutationId}}'}).encode())
ok(code == 403 and len(seen) == before and "shared" in json.loads(body)["errors"][0]["message"], "refused request never reaches Suwayomi")
code, _ = call("POST", "/api/graphql", b"--x\r\n", ctype="multipart/form-data; boundary=x")
ok(code == 403 and len(seen) == before, "uploads refused")
code, _ = call("GET", "/api/v1/manga/12/chapter/3/page/0")
ok(code == 200 and seen[-1][1] == "/api/v1/manga/12/chapter/3/page/0", "page image")
code, _ = call("GET", "/api/v1/extension/icon/eu.kanade.tachiyomi.extension.all.mangadex")
ok(code == 200, "extension icon")
before = len(seen)
for path in ("/", "/api/v1/settings", "/api/v1/backup/export/file", "/api/v1/manga/1/../../settings", "/api/graphql?query={settings{authPassword}}"):
    code, _ = call("GET", path)
    ok(code == 404 and len(seen) == before, "blocked GET " + path)
gate.RATES["image"] = (0.0, 3.0)
codes = [call("GET", "/api/v1/manga/1/thumbnail")[0] for _ in range(5)]
ok(codes[:3] == [200, 200, 200] and codes[3:] == [429, 429], "rate limit per client")

# Anonymous counts.
call("POST", "/api/graphql", json.dumps({"query": 'mutation($s:LongString!){fetchSourceManga(input:{source:$s,type:POPULAR,page:1}){mangas{id}}}',
                                         "variables": {"s": "77"}}).encode())
call("POST", "/api/graphql", json.dumps({"query": 'mutation{updateExtension(input:{id:"eu.kanade.x",patch:{install:true}}){extension{name}}}'}).encode())
call("POST", "/api/graphql", json.dumps({"query": "mutation{fetchChapterPages(input:{chapterId:42}){pages}}"}).encode())
deadline = time.monotonic() + 2  # a request is counted after its answer went out
while not gate.STATS.c["chapters"].get("42") and time.monotonic() < deadline:
    time.sleep(0.02)
with gate.STATS.lock:
    gate.STATS.flush_locked()
files = os.listdir(STATS)
ok(len(files) == 1, "one file per day")
d = json.load(open(os.path.join(STATS, files[0])))
ok(d["clients"] == 1, "one client (all from 127.0.0.1)")
ok(d["sources"] == {"77": 1} and d["installs"] == {"eu.kanade.x": 1} and d["chapters"] == {"42": 1}, "source, install, chapter counted")
ok(d["images"] >= 3 and d["ops"].get("sources") == 1, "images and operations counted")
raw = open(os.path.join(STATS, files[0])).read()
ok("127.0.0.1" not in raw, "no address stored")
gate.STATS.reset(gate.STATS.day)  # a restart on the same day keeps the counts
ok(gate.STATS.clients_before == 1 and gate.STATS.c["chapters"]["42"] == 1, "counts survive a restart")

# Original page addresses.
du = gate.direct_url
ok(du("", "https://i1.example.net/g/1/12.jpg") == "https://i1.example.net/g/1/12.jpg", "absolute address")
ok(du("https://node.example.network,https://api.example.org/at-home/x,1796039453327", "/data/abc/1.jpg")
   == "https://node.example.network/data/abc/1.jpg", "server plus path")
for bad in ("https://127.0.0.1/?is_gif=false#00ab", "http://localhost/x.jpg", "http://192.168.1.4/x.jpg",
            "http://[::1]/x", "ftp://example.org/x.jpg", "", "/data/x.jpg", "//cdn.example.org/x.jpg"):
    ok(du("", bad) is None, "not direct: " + bad)
gate.PAGES.rows = lambda ch: [(1, "", "https://cdn.example.org/b.jpg", 77), (0, "", "https://127.0.0.1/x", 77)] if ch == 5 else []
gate.PAGES.referers["77"] = "https://site.example.org/"
gate.RATES["graphql"] = (10.0, 150.0)
code, body = call("GET", "/komahon/v1/chapter/5/pages")
d = json.loads(body)
ok(code == 200 and d["referer"] == "https://site.example.org/" and d["pages"] == ["https://cdn.example.org/b.jpg", None],
   "pages endpoint")
code, body = call("GET", "/komahon/v1/chapter/6/pages")
ok(code == 200 and json.loads(body)["pages"] == [], "chapter without fetched pages")
ok(call("GET", "/komahon/v1/chapter/x/pages")[0] == 404, "bad chapter id")

# Fewer requests to the manga sites: answers to fetch mutations are shared.
def gql(query, variables=None):
    return call("POST", "/api/graphql", json.dumps({"query": query, "variables": variables or {}}).encode())
def site(kind):
    with gate.STATS.lock:
        return dict(gate.STATS.c["site_" + kind])
gate.SOURCES.down_until = 0
gate.SOURCES.lookup = lambda kind, ident: {("manga", 12): 77, ("manga", 13): 78, ("chapter", 42): 77}.get((kind, ident))
CHAPTERS = "mutation($id:Int!){fetchChapters(input:{mangaId:$id}){chapters{id name}}}"
answers["fetchChapters"] = ({"data": {"fetchChapters": {"chapters": [{"id": 1, "name": "One"}]}}}, 0)
before, kept_before, passed_before = len(seen), site("cached").get("77", 0), site("fetch").get("77", 0)
first = gql(CHAPTERS, {"id": 12})
second = gql(CHAPTERS, {"id": 12})
ok(first[0] == 200 and first == second and json.loads(second[1])["data"]["fetchChapters"]["chapters"][0]["name"] == "One"
   and len(seen) == before + 1, "the same fetch twice reaches Suwayomi once, same answer")
ok(site("cached").get("77", 0) == kept_before + 1 and site("fetch").get("77", 0) == passed_before + 1,
   "passed and remembered fetches counted for the manga's source")
gql(CHAPTERS, {"id": 13})
ok(len(seen) == before + 2 and site("fetch").get("78") == 1, "another manga is another request")
gql("mutation{updateChapters(input:{ids:[1],patch:{isRead:true}}){chapters{id}}}")
gql(CHAPTERS, {"id": 12})
ok(len(seen) == before + 4, "a change forgets the remembered answers")
gate.FETCH_TTL["fetchChapters"] = 0.05
gate.CACHE.forget()
gql(CHAPTERS, {"id": 12}); time.sleep(0.1); gql(CHAPTERS, {"id": 12})
ok(len(seen) == before + 6, "an answer is kept only for its time")
gate.FETCH_TTL["fetchChapters"] = 3600

BROWSE = "mutation($s:LongString!,$t:FetchSourceMangaType!,$p:Int!){fetchSourceManga(input:{source:$s,type:$t,page:$p}){hasNextPage mangas{id}}}"
answers["fetchSourceManga"] = ({"data": {"fetchSourceManga": {"hasNextPage": False, "mangas": []}}}, 0)
before = len(seen)
gql(BROWSE, {"s": "91", "t": "POPULAR", "p": 1}); gql(BROWSE, {"s": "91", "t": "POPULAR", "p": 1})
ok(len(seen) == before + 2, "an empty list is not remembered")
answers["fetchSourceManga"] = ({"errors": [{"message": "HTTP error 403"}], "data": None}, 0)
gql(BROWSE, {"s": "91", "t": "POPULAR", "p": 1}); gql(BROWSE, {"s": "91", "t": "POPULAR", "p": 1})
ok(len(seen) == before + 4, "an error is not remembered")
answers["fetchSourceManga"] = ({"data": {"fetchSourceManga": {"hasNextPage": True, "mangas": [{"id": 5}]}}}, 0)
for page in (1, 1, 2, 2):
    gql(BROWSE, {"s": "91", "t": "POPULAR", "p": page})
ok(len(seen) == before + 6, "popular lists are remembered per page")
ok(gate.fetch_ttl("fetchSourceManga", {"type": "LATEST"}) == gate.LATEST_TTL < gate.fetch_ttl("fetchSourceManga", {"type": "POPULAR"})
   and gate.fetch_ttl("fetchChapterPages", {}) <= 600, "latest lists, and page lists of an unknown source, are kept shorter")
gate.PAGES.referers["501"] = "https://mangadex.org/"
gate.PAGES.referers["502"] = "https://mangafire.to/"
ok(gate.fetch_ttl("fetchChapterPages", {}, "501") == gate.SHORT_PAGES_TTL
   and gate.fetch_ttl("fetchChapterPages", {}, "502") == gate.FETCH_TTL["fetchChapterPages"] > gate.SHORT_PAGES_TTL,
   "page lists with expiring addresses (MangaDex) are kept 10 minutes, others an hour")
before = len(seen)
two = "mutation{a:fetchChapters(input:{mangaId:12}){chapters{id}} b:fetchManga(input:{id:12}){manga{id}}}"
gql(two); gql(two)
ok(len(seen) == before + 2, "several fetches in one request are passed on as they are")
wk = gate.worth_keeping
ok(wk(200, b'{"data":{"fetchManga":{"manga":{"id":1}}}}') and not wk(500, b'{"data":{"fetchManga":{"manga":{"id":1}}}}')
   and not wk(200, b'{"data":{"fetchManga":null}}') and not wk(200, b"<html>") and not wk(200, b'{"data":{}}'), "what is worth keeping")

# Readers asking at the same moment share one request.
PAGES = "mutation($id:Int!){fetchChapterPages(input:{chapterId:$id}){pages chapter{id pageCount}}}"
answers["fetchChapterPages"] = ({"data": {"fetchChapterPages": {"pages": ["/api/v1/manga/12/chapter/1/page/0"], "chapter": {"id": 42, "pageCount": 1}}}}, 0.3)
before, got = len(seen), []
threads = [threading.Thread(target=lambda: got.append(gql(PAGES, {"id": 42}))) for _ in range(5)]
for t in threads: t.start()
for t in threads: t.join()
ok(len(seen) == before + 1 and len(got) == 5 and all(g == got[0] and g[0] == 200 for g in got), "five readers at once, one request")
def opened():
    with gate.STATS.lock:
        return gate.STATS.c["chapters"]["42"]
deadline = time.monotonic() + 2  # counted after the answer went out
while opened() < 6 and time.monotonic() < deadline:
    time.sleep(0.02)
ok(opened() >= 6, "a chapter opened from memory still counts as opened")

# Per-source limit: requests queue, and are refused only when the queue is long.
gate.SOURCE_RATES["fetch"] = (20.0, 1.0)
start = time.monotonic()
ok(all(gate.LIMIT.wait("s1", "fetch") for _ in range(3)) and time.monotonic() - start >= 0.09, "over the rate: wait for a turn")
ok(gate.LIMIT.wait("s2", "fetch") and time.monotonic() - start < 0.5, "other sources do not wait")
gate.SOURCE_WAIT = 0.01
gate.LIMIT.wait("77", "fetch")
before = len(seen)
code, body = gql("mutation{fetchManga(input:{id:12}){manga{id}}}")
ok(code == 503 and len(seen) == before and "busy" in json.loads(body)["errors"][0]["message"] and site("busy").get("77") == 1,
   "a long queue for one source: refused, not passed on")
ok(gql(PAGES, {"id": 42})[0] == 200 and len(seen) == before, "a remembered answer needs no turn")
gate.SOURCE_RATES["fetch"], gate.SOURCE_WAIT = (2.0, 20.0), 20
gate.LIMIT.buckets.clear()

# Images the server fetches for readers: counted per source, at the source's rate.
gate.RATES["image"] = (30.0, 400.0)
call("GET", "/api/v1/manga/12/chapter/3/page/0"); call("GET", "/api/v1/manga/12/thumbnail")
ok(site("image").get("77") == 1 and site("cover").get("77") == 1, "server-side page and cover counted for the source")
unknown = site("image").get("?", 0)
call("GET", "/api/v1/manga/999/chapter/3/page/0")
ok(site("image").get("?") == unknown + 1, "unknown manga: counted, not limited")
gate.SOURCE_RATES["image"], gate.SOURCE_WAIT = (0.001, 1.0), 0.01
gate.LIMIT.buckets.clear()
codes = [call("GET", "/api/v1/manga/12/chapter/3/page/%d" % i)[0] for i in range(2)]
ok(codes == [200, 503] and call("GET", "/api/v1/manga/13/thumbnail")[0] == 200, "image limit is per source")
gate.SOURCE_RATES["image"], gate.SOURCE_WAIT = (5.0, 60.0), 20

# Cover addresses.
gate.PAGES.query = lambda sql, params: [(1, "https://cdn.example.org/c.jpg", 77), (2, "https://127.0.0.1/?is_thumbnail=true#ab", 77),
                                        (3, None, 77)] if params == ([1, 2, 3, 4],) else []
code, body = call("GET", "/komahon/v1/covers?ids=3,1,2,4,1")
ok(code == 200 and json.loads(body) == {"covers": {"1": {"url": "https://cdn.example.org/c.jpg", "referer": "https://site.example.org/"}}},
   "covers endpoint: only addresses a reader can fetch")
ok(gate.SOURCES.of("manga", 1) == "77", "the covers answer also tells the manga's source")
for bad in ("/komahon/v1/covers", "/komahon/v1/covers?ids=", "/komahon/v1/covers?ids=1,x", "/komahon/v1/covers?ids=1&x=2",
            "/komahon/v1/covers?ids=" + ",".join(str(i) for i in range(101))):
    ok(call("GET", bad)[0] == 404, "bad covers request " + bad[:40])
with gate.STATS.lock:
    gate.STATS.flush_locked()
d = json.load(open(os.path.join(STATS, files[0])))
ok(d["site_fetch"].get("77", 0) >= 3 and d["site_cached"].get("77", 0) >= 5 and d["site_cover"].get("77") == 1 and d["site_cover"].get("78") == 1
   and d["ops"].get("covers") == 1, "per-source counts are written")

# Stats page.
tool = os.path.join(STATS, "fake-stats")
with open(tool, "w") as f:
    f.write("#!/bin/sh\necho \"days=$1 <b>\"\n")
os.chmod(tool, 0o755)
gate.STATS_TOOL, gate.STATS_TOKEN = tool, "tok_123"
code, body = call("GET", "/komahon/stats?k=tok_123&days=3")
ok(code == 200 and b"days=3 &lt;b&gt;" in body, "stats page with the token, output escaped")
ok(call("GET", "/komahon/stats?k=wrong")[0] == 404 and call("GET", "/komahon/stats")[0] == 404, "no page without the token")
gate.STATS_TOKEN = ""
ok(call("GET", "/komahon/stats?k=")[0] == 404, "no token set: no page")

# A server of one's own (GATE_LOGIN): nothing without the login, everything with it.
import base64
def basic(login):
    return "Basic " + base64.b64encode(login.encode()).decode()
gate.GATE_LOGIN = "reader:s3cret:with-colon"
mine = basic("reader:s3cret:with-colon")
before = len(seen)
SET = json.dumps({"query": 'mutation{setSettings(input:{settings:{extensionRepos:["https://repo.example.org/index.min.json"]}}){clientMutationId}}'}).encode()
for auth in (None, basic("reader:wrong"), basic("reader:"), "Bearer abc", "Basic !!!", basic("u:p")):
    code, body = call("POST", "/api/graphql", SET, auth=auth)
    ok(code == 401 and "login" in json.loads(body)["errors"][0]["message"], "no or wrong login: 401 (%s)" % (auth or "none")[:12])
ok(call("GET", "/api/v1/manga/12/thumbnail")[0] == 401 and call("GET", "/komahon/v1/chapter/5/pages")[0] == 401
   and call("GET", "/komahon/v1/covers?ids=1")[0] == 401 and call("GET", "/")[0] == 401, "images and addresses need the login too")
ok(len(seen) == before, "nothing reaches Suwayomi without the login")
code, _ = call("POST", "/api/graphql", SET, auth=mine)
ok(code == 200 and len(seen) == before + 1 and seen[-1][2] == "Basic dTpw", "with the login the owner changes settings; Suwayomi gets its own login")
code, _ = call("POST", "/api/graphql", json.dumps({"query": 'mutation{updateExtension(input:{id:"x",patch:{uninstall:true}}){extension{name}}}'}).encode(), auth=mine)
ok(code == 200, "the owner uninstalls an extension")
ok(call("POST", "/api/graphql", b"[1]", auth=mine)[0] == 403 and call("POST", "/api/graphql", b"--x\r\n", ctype="multipart/form-data; boundary=x", auth=mine)[0] == 403,
   "what is not a GraphQL request is still refused")
code, body = call("GET", "/komahon/v1/chapter/5/pages", auth=mine)
ok(code == 200 and json.loads(body)["pages"][0] == "https://cdn.example.org/b.jpg", "page addresses with the login")
ok(call("GET", "/api/v1/settings", auth=mine)[0] == 404, "other paths stay closed")
gate.BUCKETS.clear()
codes = [call("GET", "/", auth=basic("reader:guess%d" % i))[0] for i in range(12)]
ok(codes[:10] == [401] * 10 and codes[10:] == [429, 429], "wrong logins are slowed down")
ok(call("GET", "/api/v1/manga/13/thumbnail", auth=mine)[0] == 200, "the right login still passes meanwhile")
gate.TRUST_FORWARDED = False
req = urllib.request.Request("http://127.0.0.1:47569/", headers={"X-Forwarded-For": "203.0.113.9", "Authorization": basic("reader:x")})
try:
    urllib.request.urlopen(req, timeout=10); code = 200
except urllib.error.HTTPError as e:
    code = e.code
ok(code == 429, "without a reverse proxy a made-up X-Forwarded-For does not reset the limit")
gate.TRUST_FORWARDED = True
gate.BUCKETS.clear()

# /jpeg/: the same image through the JPEG proxy, on the same port.
jpeg_seen = []
class Jpeg(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        jpeg_seen.append((self.path, self.headers.get("Authorization")))
        self.send_response(200); self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", "3"); self.end_headers(); self.wfile.write(b"JPG")
jp = http.server.HTTPServer(("127.0.0.1", 47568), Jpeg)
threading.Thread(target=jp.serve_forever, daemon=True).start()
ok(call("GET", "/jpeg/api/v1/manga/13/chapter/3/page/0", auth=mine)[0] == 404, "no /jpeg/ unless a proxy is set")
gate.JPEG_PROXY = "http://127.0.0.1:47568"
code, body = call("GET", "/jpeg/api/v1/manga/13/chapter/3/page/0", auth=mine)
ok(code == 200 and body == b"JPG" and jpeg_seen == [("/api/v1/manga/13/chapter/3/page/0", "Basic dTpw")], "/jpeg/ page goes to the proxy with Suwayomi's login")
ok(call("GET", "/jpeg/api/v1/settings", auth=mine)[0] == 404 and call("GET", "/jpeg/api/v1/manga/13/chapter/3/page/0")[0] == 401
   and len(jpeg_seen) == 1, "/jpeg/ takes image paths only, and the login")
gate.GATE_LOGIN, gate.JPEG_PROXY = "", ""
code, body = call("POST", "/api/graphql", SET)
ok(code == 403 and "shared" in json.loads(body)["errors"][0]["message"], "without GATE_LOGIN the shared rules are back")

# Suwayomi's login and database from the environment (containers have no server.conf).
os.environ.update(AUTH_USERNAME="a", AUTH_PASSWORD="b:c", DATABASE_URL="postgresql://db:5432/suwayomi", DATABASE_USERNAME="dbu")
ok(gate.server_auth() == basic("a:b:c") and gate.conf_value("databaseUrl") == "postgresql://db:5432/suwayomi"
   and gate.conf_value("databaseUsername") == "dbu" and gate.conf_value("databasePassword") == "", "login and database from the environment")
for k in ("AUTH_USERNAME", "AUTH_PASSWORD", "DATABASE_URL", "DATABASE_USERNAME"):
    del os.environ[k]
ok(gate.server_auth() == "Basic dTpw", "and from server.conf otherwise")

print("public gate checks passed: %d" % n)
