"""Checks for komahon-home-cache and suwayomi/home_cache_client.py, against a
server started here in a temp folder (never the installed one).
Run: python3 homecache/test_home_cache.py
Streams PASS lines and writes homecache/test_home_cache-results.json."""
import hashlib, importlib.util, json, os, secrets, shutil, socket, subprocess, sys, tempfile, threading, time, urllib.error, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.join(HERE, "komahon-home-cache")
RESULTS = os.path.join(HERE, "test_home_cache-results.json")
spec = importlib.util.spec_from_file_location("home_cache_client", os.path.join(HERE, "..", "suwayomi", "home_cache_client.py"))
client = importlib.util.module_from_spec(spec)
spec.loader.exec_module(client)

TOKEN = secrets.token_hex(24)
CAP = 500_000  # bytes
results, t_start = [], time.time()


def ok(cond, msg):
    results.append({"check": msg, "pass": bool(cond), "t": round(time.time() - t_start, 2)})
    with open(RESULTS, "w") as f:
        json.dump(results, f, indent=1)
    print(("PASS " if cond else "FAIL ") + msg, flush=True)
    if not cond:
        stop(clean=True)
        sys.exit(1)


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


PORT, DIR = free_port(), tempfile.mkdtemp(prefix="home-cache-test-")
BASE = "http://127.0.0.1:%d" % PORT
proc = None


def start():
    global proc
    env = dict(os.environ, KOMAHON_HOME_CACHE_TOKEN=TOKEN, KOMAHON_HOME_CACHE_DIR=DIR,
               KOMAHON_HOME_CACHE_PORT=str(PORT), KOMAHON_HOME_CACHE_MAX_GB=str(CAP / 1e9),
               KOMAHON_HOME_CACHE_MIN_FREE_GB="0")
    proc = subprocess.Popen([sys.executable, "-I", SERVER], env=env)
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            socket.create_connection(("127.0.0.1", PORT), 0.2).close()
            return
        except OSError:
            time.sleep(0.05)
    stop()
    sys.exit("FAIL: server did not start")


def stop(clean=False):
    if proc and proc.poll() is None:
        proc.terminate()
        proc.wait(5)
    if clean:
        shutil.rmtree(DIR, ignore_errors=True)


def req(method, path, data=None, token=TOKEN):
    r = urllib.request.Request(BASE + path, data=data, method=method)
    if token:
        r.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(r, timeout=5) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def k(n):
    return hashlib.sha256(b"test %d" % n).hexdigest()


def stats():
    return json.loads(req("GET", "/stats")[1])


start()
img = os.urandom(120_000)

# Put and get.
ok(req("PUT", "/" + k(1), img)[0] == 204, "put")
ok(req("GET", "/" + k(1)) == (200, img), "get returns the same bytes")
ok(req("HEAD", "/" + k(1))[0] == 200, "head of a stored key")
ok(req("GET", "/" + k(2))[0] == 404, "get of a missing key is 404")
ok(req("GET", "/../etc/passwd")[0] == 404 and req("PUT", "/abc", b"x")[0] == 404, "bad keys refused")

# Token.
ok(req("PUT", "/" + k(3), img, token="wrong-token-wrong-token")[0] == 401, "put with a wrong token refused")
ok(req("PUT", "/" + k(3), img, token=None)[0] == 401, "put without a token refused")
ok(req("GET", "/" + k(1), token="wrong-token-wrong-token")[0] == 401, "get with a wrong token refused")
ok(req("GET", "/" + k(3))[0] == 404, "refused put stored nothing")
ok(req("PUT", "/" + k(4), os.urandom(CAP + 1))[0] == 413, "item larger than the cap refused")

# Eviction: cap 500 kB, 120 kB items, so 4 fit. k(1) is used again before
# the cap is reached, so k(5) (oldest use) goes first.
for n in (5, 6, 7):
    req("PUT", "/" + k(n), img)
req("GET", "/" + k(1))
req("PUT", "/" + k(8), img)  # 5 items = 600 kB > cap: one must go
s = stats()
ok(s["bytes"] <= CAP and s["files"] == 4, "stays under the cap (%d files, %d bytes)" % (s["files"], s["bytes"]))
ok(req("GET", "/" + k(5))[0] == 404, "least recently used file evicted")
ok(req("GET", "/" + k(1))[0] == 200, "recently used file kept")
on_disk = sum(len(fs) for _, _, fs in os.walk(os.path.join(DIR, "data")))
ok(on_disk == 4, "evicted file deleted from disk (%d files left)" % on_disk)

# Restart: the index is rebuilt from the files.
stop()
start()
s = stats()
ok(s["files"] == 4 and req("GET", "/" + k(8)) == (200, img), "files survive a restart")

# Client against the running server.
client.configure(url=BASE, token=TOKEN, timeout=1, backoff=60, keys_every=3600)
ok(client.load_keys(), "client loads the key list")
ok(client.get(k(8)) == img, "client get hit")
ok(client.get(k(99)) is None and client.STATS["absent"] == 1 and client.STATS["misses"] == 0,
   "client miss costs no round trip (key not in the list)")
req("PUT", "/" + k(30), img)  # stored by someone else: not in the list yet
ok(client.get(k(30)) is None and client.STATS["absent"] == 2, "key stored elsewhere is unknown until the list reloads")
ok(client.load_keys() and client.get(k(30)) == img, "after reloading the list it is a hit")
os.unlink(os.path.join(DIR, "data", k(30)[:2], k(30)))  # list is now stale
ok(client.get(k(30)) is None and client.STATS["misses"] == 1, "stale list entry: one 404")
ok(client.get(k(30)) is None and client.STATS["misses"] == 1 and client.STATS["absent"] == 3, "then not asked again")
ok(client.put_async(k(20), img), "client put_async queued")
deadline = time.time() + 5
while client.pending() and time.time() < deadline:
    time.sleep(0.02)
ok(req("GET", "/" + k(20)) == (200, img), "client put_async stored")
ok(client.get(k(20)) == img, "client get of what it stored")
ok(client.key(123, "https://example.org/a.jpg") == hashlib.sha256(b"123\nhttps://example.org/a.jpg").hexdigest(),
   "client key is sha256 of source id and url")

ok(client.content_type(b"\xff\xd8\xff\xe0rest") == "image/jpeg"
   and client.content_type(b"RIFF\0\0\0\0WEBPVP8 ") == "image/webp"
   and client.content_type(b"\0\0\0\x1cftypavif") == "image/avif"
   and client.content_type(b"\x89PNG\r\n") == "image/png", "client tells the image type")

# Client with a wrong token: backs off like down.
client.configure(url=BASE, token="wrong-token-wrong-token", timeout=1, backoff=60)
ok(client.get(k(8)) is None, "client with a wrong token gets None")
t = time.monotonic(); client.get(k(8))
ok(time.monotonic() - t < 0.05, "and then backs off")

# Cache down: nothing listening (machine off, tunnel gone).
stop()
client.configure(url=BASE, token=TOKEN, timeout=1, backoff=60)
t = time.monotonic(); r = client.get(k(8)); dt = time.monotonic() - t
ok(r is None and dt < 1.5, "client falls back when the server is down (%.3f s)" % dt)
t = time.monotonic()
for _ in range(100):
    client.get(k(8))
dt = time.monotonic() - t
ok(dt < 0.05, "down is remembered: 100 more lookups in %.4f s" % dt)
ok(client.put_async(k(21), img) is False, "put_async skipped while down")

# Cache hanging: a socket that accepts but never answers (machine asleep,
# stale tunnel).
hang = socket.socket()
hang.bind(("127.0.0.1", 0))
hang.listen(16)
client.configure(url="http://127.0.0.1:%d" % hang.getsockname()[1], token=TOKEN, timeout=1, backoff=60)
t = time.monotonic(); r = client.get(k(8)); dt = time.monotonic() - t
ok(r is None and 0.9 < dt < 1.6, "client gives up on a hanging cache after the timeout (%.3f s)" % dt)
t = time.monotonic(); client.get(k(8))
ok(time.monotonic() - t < 0.05, "and then backs off")
hang.close()

# Backoff ends.
client.configure(url=BASE, token=TOKEN, timeout=1, backoff=0.3)
client.get(k(8))
start()
time.sleep(0.4)
ok(client.get(k(8)) == img, "client uses the cache again after the backoff")

# Off: no URL.
client.configure(url="", token="")
ok(not client.enabled() and client.get(k(8)) is None and client.put_async(k(8), img) is False, "no URL: off")

stop(clean=True)
print("all %d checks passed in %.1f s" % (len(results), time.time() - t_start), flush=True)
