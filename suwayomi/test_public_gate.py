"""Checks for suwayomi-public-gate: which GraphQL requests pass, and that the
HTTP side forwards allowed ones with the server login and refuses the rest.
Run: uv run --with graphql-core==2.3.2 python3 suwayomi/test_public_gate.py"""
import http.server, importlib.machinery, importlib.util, json, os, sys, tempfile, threading, urllib.error, urllib.request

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
class Up(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def answer(self):
        seen.append((self.command, self.path, self.headers.get("Authorization")))
        body = b'{"data":{}}'
        self.send_response(200); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def do_GET(self): self.answer()
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0)); self.answer()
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

print("public gate checks passed: %d" % n)
