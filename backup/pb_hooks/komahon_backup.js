// Backup drop (KomaHon "Restore from your phone"). Loaded with require()
// inside handlers: PocketBase handlers do not share closures.
//
// The e-reader makes a random 256-bit key and asks for a session; its QR code
// is <url>#k=<key>. The fragment never reaches a server. The phone page
// (app.js) encrypts the chosen Mihon backup in the browser (AES-256-GCM,
// WebCrypto) and uploads only the ciphertext; the e-reader downloads it,
// decrypts it and restores it, then tells the server to delete it.
//
//   POST /api/komahon/backup/start   -> {id, code, url, expires_in, interval, max_bytes}
//        id: the device's secret (polls, fetches, deletes); code: in the URL
//   GET  /api/komahon/backup/{code}  the phone page
//   GET  /api/komahon/backup/app.js  its script
//   POST /api/komahon/backup/{code}  the upload: "KHB1:<iv b64>:<ciphertext+tag b64>"
//   POST /api/komahon/backup/poll    {id} -> {status: "pending", opened} |
//                                    {status: "uploaded", size} | {status: "expired"}
//   GET  /api/komahon/backup/fetch   header X-KomaHon-Session: <id> -> the upload (text)
//   POST /api/komahon/backup/done    {id} -> deletes the upload and the session
//
// Sessions live in PocketBase's in-memory store (15 minutes). The upload is a
// file in komahon-backups/ next to pb_hooks/ (0600), holding only ciphertext;
// it is deleted on "done", when the session expires, and by a cron that
// removes any file older than the session lifetime (so a restart cannot
// leave one behind). Nothing about the upload is logged; no IP is stored
// (per-IP limits stay in memory).

const TTL_MS = 15 * 60 * 1000;
const POLL_INTERVAL = 3;
const MAX_PLAIN = 20 * 1024 * 1024;        // backup size the phone may pick
// base64 of iv + ciphertext + tag, plus the header; under PocketBase's 32 MB body limit
const MAX_UPLOAD = Math.ceil((MAX_PLAIN + 16) / 3) * 4 + 64;
const MAX_SESSIONS = 50;
const MAX_STORED = 300 * 1024 * 1024;      // all uploads waiting together
const MAX_FETCHES = 5;
const START_LIMITS = { key: "komahon_backup_starts", all_hour: 100, ip_hour: 10, ip_day: 20 };
const MAX_TRACKED_IPS = 5000;
const CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ";
const SECRET_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789";
const STORE = "komahon_backup_sessions";
const UPLOAD_RE = /^KHB1:[A-Za-z0-9+\/]{16}:[A-Za-z0-9+\/]+={0,2}$/;

// ------------------------------------------------------------------ config
// Shares komahon-login.json (public_url) with the login relay.
function config() {
  const path = $os.getenv("KOMAHON_LOGIN_CONFIG") || `${__hooks}/../komahon-login.json`;
  try {
    const cfg = JSON.parse(toString($os.readFile(path)));
    return cfg && typeof cfg === "object" ? cfg : {};
  } catch (_) {
    return {};
  }
}

function publicUrl(cfg) {
  const u = typeof cfg.public_url === "string" ? cfg.public_url.replace(/\/+$/, "") : "";
  return /^https?:\/\/[^\s\/]+/.test(u) ? u : "";
}

const ttl = (cfg) => (cfg.test_backup_ttl_seconds > 0 ? cfg.test_backup_ttl_seconds * 1000 : TTL_MS);
const dir = () => $os.getenv("KOMAHON_BACKUP_DIR") || `${__hooks}/../komahon-backups`;
const fileOf = (s) => dir() + "/" + s.file + ".khb";

function removeFile(name) {
  try { $os.remove(dir() + "/" + name + ".khb"); } catch (_) {}
}

// ------------------------------------------------------------------- store
// mutate(fn): fn(sessions, now) on the live sessions; expired ones are
// dropped first and their files deleted.
function mutate(fn) {
  let result;
  const gone = [];
  $app.store().setFunc(STORE, (old) => {
    let map = {};
    try { map = old ? JSON.parse(old) : {}; } catch (_) {}
    const now = Date.now();
    for (const id in map) {
      if (!(map[id].expires > now)) { gone.push(map[id].file); delete map[id]; }
    }
    result = fn(map, now, gone);
    return JSON.stringify(map);
  });
  for (const f of gone) removeFile(f);
  return result;
}

// Cron: expire sessions, then delete any upload file that no live session
// owns and that is older than a session can live (restart leftovers).
function cleanup() {
  const live = {};
  mutate((map) => { for (const id in map) live[map[id].file] = true; });
  let removed = 0;
  let entries = [];
  try { entries = $os.readDir(dir()); } catch (_) { return 0; }
  const now = Date.now(), maxAge = ttl(config());
  for (const ent of entries) {
    const name = ent.name();
    const m = /^([A-Za-z0-9]{32})\.khb$/.exec(name);
    if (!m || live[m[1]]) continue;
    let old = true;
    try { old = now - ent.info().modTime().unixMilli() > maxAge; } catch (_) {}
    if (old) { removeFile(m[1]); removed++; }
  }
  return removed;
}

function allow(limits, ip, now) {
  let allowed = true;
  const allKey = limits.key + "_all", ipKey = limits.key + "_ips";
  $app.store().setFunc(allKey, (old) => {
    let times = [];
    try { times = old ? JSON.parse(old) : []; } catch (_) {}
    times = times.filter((t) => now - t < 3600 * 1000);
    if (times.length >= limits.all_hour) allowed = false;
    return JSON.stringify(times);
  });
  if (!allowed) return "Too many backups right now. Try again in an hour.";
  $app.store().setFunc(ipKey, (old) => {
    let map = {};
    try { map = old ? JSON.parse(old) : {}; } catch (_) {}
    const out = {};
    let n = 0;
    for (const k in map) {
      const times = map[k].filter((t) => now - t < 86400 * 1000);
      if (times.length && n < MAX_TRACKED_IPS) { out[k] = times; n++; }
    }
    const mine = out[ip] || [];
    const hour = mine.filter((t) => now - t < 3600 * 1000).length;
    if (hour >= limits.ip_hour || mine.length >= limits.ip_day) allowed = false;
    else { mine.push(now); out[ip] = mine; }
    return JSON.stringify(out);
  });
  if (!allowed) return "Too many backups from here. Try again later.";
  $app.store().setFunc(allKey, (old) => {
    let times = [];
    try { times = old ? JSON.parse(old) : []; } catch (_) {}
    times.push(now);
    return JSON.stringify(times);
  });
  return "";
}

// ---------------------------------------------------------------- helpers
function noStore(e) {
  const h = e.response.header();
  h.set("Cache-Control", "no-store");
  h.set("X-Robots-Tag", "noindex");
  h.set("Referrer-Policy", "no-referrer");
}

function refuse(e, status, message) {
  noStore(e);
  return e.json(status, { status: "error", message: message });
}

function readJson(e) {
  if (e.request.contentLength > 4096) return null;
  try {
    const body = e.requestInfo().body;
    return body && typeof body === "object" ? body : {};
  } catch (_) {
    return null;
  }
}

function guard(e, fn) {
  try {
    return fn();
  } catch (err) {
    // Never rethrow: PocketBase logs errors with the request URL. Messages
    // never contain upload data.
    try { $app.logger().warn("backup drop: handler failed", "error", String(err).slice(0, 200)); } catch (_) {}
    return refuse(e, 500, "Something went wrong on the server. Try again.");
  }
}

const normCode = (s) => String(s || "").toUpperCase().replace(/[^0-9A-Z]/g, "");
const showCode = (c) => c.slice(0, 4) + "-" + c.slice(4);
const validId = (id) => typeof id === "string" && /^[A-Za-z0-9]{40}$/.test(id);

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

const CSP = "default-src 'none'; script-src 'self'; connect-src 'self'; style-src 'unsafe-inline'; form-action 'self'";

function page(e, status, title, body, attrs) {
  noStore(e);
  const h = e.response.header();
  h.set("Content-Type", "text/html; charset=utf-8");
  h.set("Content-Security-Policy", CSP);
  return e.html(status, `<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer"><meta name="robots" content="noindex">
<title>${escapeHtml(title)} - KomaHon</title>
<style>
body{font:18px/1.5 system-ui,sans-serif;max-width:30em;margin:3em auto;padding:0 1em;color:#111;background:#fafafa}
h1{font-size:1.4em}input{font:inherit;padding:.3em;box-sizing:border-box;width:100%}
button{font:inherit;padding:.4em 1.2em;margin:.8em .3em 0 0}button:disabled{opacity:.5}
.muted{color:#555;font-size:.9em}.err{color:#a00}.ok{color:#060}
progress{width:100%;height:1.2em;margin-top:.8em}
</style></head><body${attrs || ""}><h1>${escapeHtml(title)}</h1>${body}
<p class="muted">KomaHon backup upload</p></body></html>`);
}

const startAgain = "<p>Start again on your e-reader: it shows a new QR code.</p>";

// ----------------------------------------------------------------- routes
function start(e) {
  return guard(e, () => {
    const cfg = config();
    const base = publicUrl(cfg);
    if (!base) return refuse(e, 503, "Backup upload is not set up on this server.");
    const now = Date.now();
    const limit = allow(START_LIMITS, e.realIP() || "?", now);
    if (limit) return refuse(e, 429, limit);
    const s = mutate((map) => {
      if (Object.keys(map).length >= MAX_SESSIONS) return null;
      const used = {};
      for (const k in map) used[map[k].code] = true;
      let code = "";
      for (let i = 0; i < 20 && !code; i++) {
        const c = $security.randomStringWithAlphabet(8, CODE_ALPHABET);
        if (!used[c]) code = c;
      }
      if (!code) return null;
      const sess = {
        id: $security.randomStringWithAlphabet(40, SECRET_ALPHABET),
        code: code,
        file: $security.randomStringWithAlphabet(32, SECRET_ALPHABET),
        created: now,
        expires: now + ttl(cfg),
        status: "pending",
        opened: false,
        size: 0,
        fetches: 0,
      };
      map[sess.id] = sess;
      return sess;
    });
    if (!s) return refuse(e, 503, "The server is busy. Try again in a few minutes.");
    $app.logger().info("backup drop: session started");
    noStore(e);
    return e.json(200, {
      id: s.id,
      code: showCode(s.code),
      url: base + "/api/komahon/backup/" + s.code,
      expires_in: Math.floor(ttl(cfg) / 1000),
      interval: POLL_INTERVAL,
      max_bytes: MAX_PLAIN,
    });
  });
}

function open(e) {
  return guard(e, () => {
    const code = normCode(e.request.pathValue("code"));
    const s = code.length === 8 ? mutate((map) => {
      for (const id in map) {
        const x = map[id];
        if (x.code !== code) continue;
        if (x.status !== "pending") return { used: true };
        x.opened = true;
        return { code: x.code };
      }
      return null;
    }) : null;
    if (!s) return page(e, 404, "Code not found", "<p>This link is wrong or has expired (links last 15 minutes).</p>" + startAgain);
    if (s.used) return page(e, 200, "Already uploaded", "<p>A backup was already uploaded with this code. Check your e-reader.</p>");
    return page(e, 200, "Restore a backup", `
<p>Choose your Mihon backup (a <b>.tachibk</b> file, made in Mihon under Settings → Data and storage → Create backup).
It is encrypted on this phone before it is uploaded; only your e-reader can read it.</p>
<p id="msg" class="err" hidden></p>
<form id="f"><input id="file" type="file" required><button id="go" type="submit">Upload</button></form>
<progress id="bar" max="100" value="0" hidden></progress>
<p class="muted">The upload is deleted from this server as soon as your e-reader has it, or after 15 minutes.</p>
<script src="/api/komahon/backup/app.js"></script>`,
      ` data-code="${escapeHtml(s.code)}" data-max="${MAX_PLAIN}"`);
  });
}

function upload(e) {
  return guard(e, () => {
    const code = normCode(e.request.pathValue("code"));
    const len = e.request.contentLength;
    if (!(len > 0)) return refuse(e, 411, "Send the backup with a Content-Length.");
    if (len > MAX_UPLOAD) return refuse(e, 413, "This backup is too big (at most " + Math.floor(MAX_PLAIN / 1048576) + " MB).");
    // Claim the session first: one upload per session, and the storage cap.
    const s = code.length === 8 ? mutate((map) => {
      let stored = 0;
      for (const id in map) if (map[id].status === "uploaded" || map[id].status === "uploading") stored += map[id].size || MAX_UPLOAD;
      for (const id in map) {
        const x = map[id];
        if (x.code !== code) continue;
        if (x.status !== "pending") return { used: true };
        if (stored + len > MAX_STORED) return { full: true };
        x.status = "uploading";
        x.size = len;
        return { id: x.id, file: x.file };
      }
      return null;
    }) : null;
    if (!s) return refuse(e, 404, "This link is wrong or has expired. Start again on your e-reader.");
    if (s.used) return refuse(e, 409, "A backup was already uploaded with this code.");
    if (s.full) return refuse(e, 507, "The server is full right now. Try again later.");
    let ok = false;
    try {
      const text = toString(e.request.body, MAX_UPLOAD);
      if (text.length === len && UPLOAD_RE.test(text)) {
        $os.mkdirAll(dir(), 0o700);
        $os.writeFile(dir() + "/" + s.file + ".khb", text, 0o600);
        ok = true;
      }
    } catch (_) {}
    mutate((map) => {
      const x = map[s.id];
      if (!x) return;
      x.status = ok ? "uploaded" : "pending";
      x.size = ok ? len : 0;
    });
    if (!ok) {
      removeFile(s.file);
      return refuse(e, 400, "The upload was not a KomaHon backup upload. Try again.");
    }
    $app.logger().info("backup drop: upload stored");
    noStore(e);
    return e.json(200, { status: "ok" });
  });
}

function poll(e) {
  return guard(e, () => {
    const body = readJson(e);
    const id = body && body.id;
    if (!validId(id)) return refuse(e, 400, "Unknown session.");
    const out = mutate((map) => {
      const x = map[id];
      if (!x) return { status: "expired" };
      if (x.status === "uploaded") return { status: "uploaded", size: x.size };
      return { status: "pending", opened: !!x.opened };
    });
    noStore(e);
    return e.json(200, out);
  });
}

function fetch(e) {
  return guard(e, () => {
    const id = e.request.header.get("X-KomaHon-Session");
    if (!validId(id)) return refuse(e, 400, "Unknown session.");
    const s = mutate((map) => {
      const x = map[id];
      if (!x) return null;
      if (x.status !== "uploaded") return { notyet: true };
      if (x.fetches >= MAX_FETCHES) return { many: true };
      x.fetches++;
      return { file: x.file };
    });
    if (!s) return refuse(e, 404, "This backup has expired.");
    if (s.notyet) return refuse(e, 409, "Nothing uploaded yet.");
    if (s.many) return refuse(e, 429, "This backup was downloaded too often.");
    let text;
    try { text = toString($os.readFile(dir() + "/" + s.file + ".khb")); } catch (_) { return refuse(e, 404, "This backup has expired."); }
    noStore(e);
    e.response.header().set("Content-Type", "text/plain; charset=us-ascii");
    return e.string(200, text);
  });
}

function done(e) {
  return guard(e, () => {
    const body = readJson(e);
    const id = body && body.id;
    if (!validId(id)) return refuse(e, 400, "Unknown session.");
    const file = mutate((map) => {
      const x = map[id];
      if (!x) return null;
      delete map[id];
      return x.file;
    });
    if (file) removeFile(file);
    $app.logger().info("backup drop: upload deleted after pickup");
    noStore(e);
    return e.json(200, { status: "deleted" });
  });
}

// The phone page's script: reads the key from the URL fragment, checks the
// file is gzip (Mihon backups are), encrypts it with AES-256-GCM (the session
// code as additional data) and uploads "KHB1:<iv>:<ciphertext+tag>".
const APP_JS = `(function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };
  var code = document.body.getAttribute("data-code"), max = +document.body.getAttribute("data-max");
  var form = $("f"), file = $("file"), go = $("go"), msg = $("msg"), bar = $("bar");
  if (!form) return;
  function show(text, ok) { msg.textContent = text; msg.className = ok ? "ok" : "err"; msg.hidden = false; }
  var m = /(?:^#|&)k=([A-Za-z0-9_-]{43})(?:&|$)/.exec(location.hash);
  if (!m || !window.crypto || !crypto.subtle) {
    show(m ? "This browser cannot encrypt the backup. Try another browser." :
      "Open this page by scanning the QR code on your e-reader: the link carries the key that protects your backup.");
    go.disabled = true; file.disabled = true;
    return;
  }
  function fromB64url(s) {
    s = s.replace(/-/g, "+").replace(/_/g, "/"); while (s.length % 4) s += "=";
    var bin = atob(s), out = new Uint8Array(bin.length);
    for (var i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out;
  }
  function toB64(bytes) {
    var parts = [];
    for (var i = 0; i < bytes.length; i += 0x8000) parts.push(String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000)));
    return btoa(parts.join(""));
  }
  var keyBytes = fromB64url(m[1]);
  form.addEventListener("submit", function (ev) {
    ev.preventDefault();
    var f = file.files[0];
    if (!f) return;
    if (f.size > max) return show("This file is too big (at most " + Math.floor(max / 1048576) + " MB).");
    go.disabled = true; file.disabled = true;
    show("Encrypting…", true);
    f.arrayBuffer().then(function (buf) {
      var data = new Uint8Array(buf);
      if (data.length < 2 || data[0] !== 0x1f || data[1] !== 0x8b) throw new Error("This is not a Mihon backup (.tachibk).");
      var iv = crypto.getRandomValues(new Uint8Array(12));
      return crypto.subtle.importKey("raw", keyBytes, "AES-GCM", false, ["encrypt"]).then(function (key) {
        return crypto.subtle.encrypt({ name: "AES-GCM", iv: iv, additionalData: new TextEncoder().encode("komahon-backup:" + code) }, key, data);
      }).then(function (ct) { return "KHB1:" + toB64(iv) + ":" + toB64(new Uint8Array(ct)); });
    }).then(function (body) {
      return new Promise(function (resolve, reject) {
        var xhr = new XMLHttpRequest();
        xhr.open("POST", location.pathname);
        xhr.setRequestHeader("Content-Type", "text/plain");
        bar.hidden = false;
        xhr.upload.onprogress = function (p) { if (p.lengthComputable) bar.value = Math.round(100 * p.loaded / p.total); };
        xhr.onload = function () {
          if (xhr.status === 200) return resolve();
          var why = "Upload failed (HTTP " + xhr.status + ").";
          try { why = JSON.parse(xhr.responseText).message || why; } catch (_) {}
          reject(new Error(why));
        };
        xhr.onerror = function () { reject(new Error("Upload failed. Check your connection and try again.")); };
        show("Uploading…", true);
        xhr.send(body);
      });
    }).then(function () {
      bar.value = 100;
      show("Done! Your e-reader restores the backup in a few seconds. You can close this page.", true);
    }, function (err) {
      show(err.message || String(err));
      go.disabled = false; file.disabled = false; bar.hidden = true;
    });
  });
})();
`;

function script(e) {
  noStore(e);
  e.response.header().set("Content-Type", "application/javascript; charset=utf-8");
  return e.string(200, APP_JS);
}

module.exports = { start, open, upload, poll, fetch, done, script, cleanup, MAX_PLAIN, TTL_MS };
