"""Client for the optional home image cache (homecache/komahon-home-cache).

The gate asks the cache for a page image before going to Suwayomi, and
stores what it fetched in the background. The cache is never required:
when it does not answer within TIMEOUT (about a second), every call
returns at once for the next BACKOFF seconds (a minute), so a machine at
home that is off, asleep or gone costs one short wait a minute.

The cache is far away in round trips (two per lookup), so the client keeps
a compact list of the keys the cache holds (8 bytes each, reloaded every
KEYS_EVERY seconds, plus what it stored itself) and asks only for those:
a miss costs no round trip.

    import home_cache_client as home_cache
    # sha256 of "<source id>\\n<original image url>"; skip while off or down
    key = home_cache.key(source_id, image_url) if home_cache.available() else None
    data = home_cache.get(key) if key else None  # bytes, or None
    if data is not None:  # reply with data, typed home_cache.content_type(data)
        ...
    else:                 # fetch it from Suwayomi as before, then
        home_cache.put_async(key, fetched_bytes)

Settings come from the environment (on the server: EnvironmentFile=
/etc/komahon/home-cache.env): KOMAHON_HOME_CACHE_URL (empty: off, every
call is a no-op), KOMAHON_HOME_CACHE_TOKEN, KOMAHON_HOME_CACHE_TIMEOUT (1.0 s),
KOMAHON_HOME_CACHE_BACKOFF (60 s), KOMAHON_HOME_CACHE_QUEUE_MB (16: bytes
waiting to be stored; more is dropped), KOMAHON_HOME_CACHE_KEYS_EVERY
(1800 s). Standard library only."""
import array, bisect, collections, hashlib, os, re, sys, threading, time, urllib.error, urllib.request

URL = TOKEN = ""
TIMEOUT, PUT_TIMEOUT, KEYS_TIMEOUT, BACKOFF = 1.0, 15.0, 30.0, 60.0
QUEUE_BYTES, MAX_ITEM, KEYS_EVERY = 16 * 10**6, 25 * 10**6, 1800.0
KEY = re.compile(r"^[0-9a-f]{64}$")
# hits, misses (asked, not there), absent (not in the key list: not asked),
# errors, skipped (off or down), puts, dropped
STATS = collections.Counter()

_lock = threading.Lock()
_wake = threading.Condition(_lock)
_down_until = 0.0
_queue = collections.deque()
_queued_bytes = 0
_worker = _loader = None
_index = None      # sorted array('Q') of key prefixes from the cache; None: not loaded
_added = set()     # prefixes stored since then
_gone = set()      # prefixes the cache no longer had
_generation = 0    # bumped by configure(), stops an old key loader
# No proxy from the environment: the cache is on 127.0.0.1.
_open = urllib.request.build_opener(urllib.request.ProxyHandler({})).open


def configure(url=None, token=None, timeout=None, backoff=None, queue_mb=None, keys_every=None):
    """Set the settings (from the environment when not given) and forget
    any earlier failure and key list."""
    global URL, TOKEN, TIMEOUT, BACKOFF, QUEUE_BYTES, KEYS_EVERY, _down_until, _index, _loader, _generation
    env = os.environ.get
    pick = lambda given, name, default: env(name, default) if given is None else given
    URL = pick(url, "KOMAHON_HOME_CACHE_URL", "").rstrip("/")
    TOKEN = pick(token, "KOMAHON_HOME_CACHE_TOKEN", "")
    TIMEOUT = float(pick(timeout, "KOMAHON_HOME_CACHE_TIMEOUT", "1.0"))
    BACKOFF = float(pick(backoff, "KOMAHON_HOME_CACHE_BACKOFF", "60"))
    QUEUE_BYTES = int(float(pick(queue_mb, "KOMAHON_HOME_CACHE_QUEUE_MB", "16")) * 10**6)
    KEYS_EVERY = float(pick(keys_every, "KOMAHON_HOME_CACHE_KEYS_EVERY", "1800"))
    with _lock:
        _down_until = 0.0
        _index, _loader = None, None
        _added.clear()
        _gone.clear()
        _generation += 1
        _wake.notify_all()


configure()


def key(source_id, image_url):
    """Cache key of a page: stays the same when Suwayomi's own ids change."""
    return hashlib.sha256(("%s\n%s" % (source_id, image_url)).encode()).hexdigest()


def enabled():
    return bool(URL and TOKEN)


def content_type(data):
    """Image type of cached bytes (the cache keeps only the bytes)."""
    head = data[:16]
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"\x89PNG"):
        return "image/png"
    if head.startswith(b"GIF8"):
        return "image/gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head[4:8] == b"ftyp" and head[8:12] in (b"avif", b"avis"):
        return "image/avif"
    if head[4:8] == b"ftyp" and head[8:12] in (b"heic", b"heix", b"mif1"):
        return "image/heif"
    if head.startswith(b"\xff\x0a") or head.startswith(b"\x00\x00\x00\x0cJXL "):
        return "image/jxl"
    return "application/octet-stream"


def _usable():
    return enabled() and time.monotonic() >= _down_until


def available():
    """Configured and not in a backoff: worth computing a key for."""
    return _usable()


def _failed(why):
    global _down_until
    with _lock:
        was_up = time.monotonic() >= _down_until
        _down_until = time.monotonic() + BACKOFF
    STATS["errors"] += 1
    if was_up:
        print("home cache not reachable (%s); not asking it for %.0f s" % (why, BACKOFF), flush=True)


def _why(e):
    return "HTTP %d" % e.code if isinstance(e, urllib.error.HTTPError) else type(e).__name__


def _request(method, path, data=None, timeout=None):
    req = urllib.request.Request("%s/%s" % (URL, path), data=data, method=method)
    req.add_header("Authorization", "Bearer " + TOKEN)
    if data is not None:
        req.add_header("Content-Type", "application/octet-stream")
    return _open(req, timeout=TIMEOUT if timeout is None else timeout)


def _prefix(k):
    return int(k[:16], 16)


def _maybe_there(p):
    """False only when the key list says the cache does not have it."""
    with _lock:
        if p in _gone:
            return False
        if _index is None or p in _added:
            return True
        i = bisect.bisect_left(_index, p)
        return i < len(_index) and _index[i] == p


def load_keys():
    """Fetch the cache's key list now. Returns True when loaded."""
    global _index
    gen = _generation  # settings changed meanwhile (configure): drop the answer
    try:
        with _request("GET", "keys", timeout=KEYS_TIMEOUT) as resp:
            data = resp.read()
    except Exception as e:
        # 404: a cache without a key list; then every key is asked for.
        if gen == _generation and getattr(e, "code", None) != 404:
            _failed(_why(e))
        return False
    arr = array.array("Q")
    arr.frombytes(data[: len(data) // 8 * 8])
    if sys.byteorder == "little":
        arr.byteswap()
    with _lock:
        if gen != _generation:
            return False
        _index = arr
        _gone.clear()
        if len(_added) > 50000:
            _added.clear()
    return True


def _keys_loop(gen):
    while True:
        wait = KEYS_EVERY
        if _usable():
            if not load_keys():
                wait = BACKOFF
        else:
            wait = BACKOFF
        with _lock:
            _wake.wait_for(lambda: _generation != gen, timeout=wait)
            if _generation != gen:
                return


def _start_loader():
    global _loader
    with _lock:
        if _loader is None:
            _loader = threading.Thread(target=_keys_loop, args=(_generation,), name="home-cache-keys", daemon=True)
            _loader.start()


def get(k):
    """The cached bytes for key k, or None: not cached, cache off, or cache
    down (then None comes at once for the next BACKOFF seconds)."""
    if not _usable() or not KEY.match(k or ""):
        STATS["skipped"] += 1
        return None
    _start_loader()
    p = _prefix(k)
    if not _maybe_there(p):
        STATS["absent"] += 1
        return None
    try:
        with _request("GET", k) as resp:
            data = resp.read()
        STATS["hits"] += 1
        return data
    except urllib.error.HTTPError as e:
        if e.code == 404:
            STATS["misses"] += 1
            with _lock:
                _added.discard(p)
                if _index is not None:
                    _gone.add(p)
        else:
            _failed(_why(e))
        return None
    except Exception as e:  # refused, timeout, reset, ...
        _failed(_why(e))
        return None


def put_async(k, data):
    """Store data under key k in the background. Returns False when it was
    not queued (cache off or down, too large, or the queue is full)."""
    global _queued_bytes, _worker
    if not _usable() or not KEY.match(k or "") or not data or len(data) > MAX_ITEM:
        return False
    _start_loader()
    with _lock:
        if _queued_bytes + len(data) > QUEUE_BYTES:
            STATS["dropped"] += 1
            return False
        _queue.append((k, bytes(data)))
        _queued_bytes += len(data)
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_put_loop, name="home-cache-put", daemon=True)
            _worker.start()
        _wake.notify_all()
    return True


def pending():
    """Bytes still waiting to be stored (for tests and stats)."""
    with _lock:
        return _queued_bytes


def _put_loop():
    global _queued_bytes
    while True:
        with _lock:
            while not _queue:
                _wake.wait()
            k, data = _queue.popleft()
            gen = _generation
        try:
            if _usable():
                _request("PUT", k, data, PUT_TIMEOUT).close()
                STATS["puts"] += 1
                with _lock:
                    if gen == _generation:
                        _added.add(_prefix(k))
                        _gone.discard(_prefix(k))
            else:
                STATS["dropped"] += 1
        except Exception as e:
            if gen == _generation:
                _failed(_why(e))
        finally:
            with _lock:
                _queued_bytes -= len(data)
