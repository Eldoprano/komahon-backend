// Device logs (KomaHon "Send logs"). Loaded with require() inside handlers:
// PocketBase handlers do not share lexical closures.
//
//   POST /api/hub/public/logs   body {app, version, device, info, log} -> {code, expires}
//   GET  /api/hub/logs          superuser: the 100 newest logs (no log text)
//   GET  /api/hub/logs/{code}   superuser: one log as text/plain (?format=json for JSON)
//
// Superuser = Authorization header, or the sign-in cookie of a hub page on the
// same PocketBase (its hub_lib.js, when present), so the owner can open
// /api/hub/logs/KH-7Q4M in a browser after signing in.
//
// No IP address is stored, not even hashed: the per-IP limit lives in
// PocketBase's in-memory store (gone on restart), the upload route is left
// out of PocketBase's request log, and refusals are plain responses (not
// errors) so they are not logged either.

const KB = 1024, MB = 1024 * KB;
const MAX_LOG = 600 * KB;          // the plugin sends at most 512 KB
const MAX_INFO = 16 * KB;
const PER_IP_HOUR = 6;
const PER_IP_DAY = 20;
const ALL_HOUR = 60;               // all uploads together, from anywhere
const MAX_TRACKED_IPS = 5000;
const TOTAL_BYTES = 300 * MB;      // all stored logs together
const KEEP_DAYS = 30;
const ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ";  // no 0/O, 1/I/L

const sqlTime = (ms) => new Date(ms).toISOString().replace("T", " ");

function text(v, max) {
  return String(v === undefined || v === null ? "" : v).replace(/[\u0000-\u001f\u007f]/g, " ").trim().slice(0, max);
}

// Second line of defence; the device already redacts before sending.
function redact(s) {
  return s
    .replace(/((?:authorization|proxy-authorization|cookie|set-cookie)\s*[:=]\s*)[^\r\n]+/gi, "$1[redacted]")
    .replace(/(bearer\s+)[A-Za-z0-9._~+\/=-]{8,}/gi, "$1[redacted]")
    .replace(/([?&](?:token|access_token|refresh_token|api_key|apikey|key|password|secret|code|sig)=)[^&\s"'#]+/gi, "$1[redacted]")
    .replace(/(\/\/[^\/\s:@]+:)[^@\/\s]+@/g, "$1[redacted]@");
}

function isAdmin(e) {
  if (e.hasSuperuserAuth()) return true;
  try {
    return !!require(`${__hooks}/hub_lib.js`).superuserFromGate(e);
  } catch (_) {
    return false;  // no hub sign-in on this server: Authorization header or the dashboard only
  }
}

function count(app, sql, params) {
  const m = new DynamicModel({ n: 0 });
  app.db().newQuery(sql).bind(params || {}).one(m);
  return m.n;
}

function refuse(e, status, message) {
  return e.json(status, { status: status, message: message, data: {} });
}

// Per-IP upload times, in memory only. Returns false when over the limit.
function allowIp(ip, now) {
  let allowed = true;
  $app.store().setFunc("komahon_log_ips", (old) => {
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
    if (hour >= PER_IP_HOUR || mine.length >= PER_IP_DAY) allowed = false;
    else { mine.push(now); out[ip] = mine; }
    return JSON.stringify(out);
  });
  return allowed;
}

function upload(e) {
  // Go reads at most Content-Length bytes, so this bounds the body; chunked
  // uploads (no length) are refused.
  const len = e.request.contentLength;
  if (!(len > 0)) return refuse(e, 411, "Send the log with a Content-Length.");
  if (len > MB) return refuse(e, 413, "The log is too big.");
  let body;
  try { body = e.requestInfo().body || {}; } catch (_) { return refuse(e, 400, "The upload could not be read."); }
  let log = typeof body.log === "string" ? body.log : "";
  if (!log.trim()) return refuse(e, 400, "Nothing to send: the log is empty.");
  if (log.length > MAX_LOG) log = log.slice(log.length - MAX_LOG);  // keep the end
  let info = body.info && typeof body.info === "object" && !Array.isArray(body.info) ? body.info : {};
  if (JSON.stringify(info).length > MAX_INFO) info = { note: "info dropped: too big" };

  const now = Date.now();
  if (!isAdmin(e)) {
    if (count(e.app, "SELECT count(*) AS n FROM device_logs WHERE created > {:t}", { t: sqlTime(now - 3600 * 1000) }) >= ALL_HOUR) {
      return refuse(e, 429, "Too many logs right now. Try again in an hour.");
    }
    if (count(e.app, "SELECT COALESCE(SUM(size), 0) AS n FROM device_logs") + log.length > TOTAL_BYTES) {
      return refuse(e, 507, "Log storage is full right now. Try again later.");
    }
    if (!allowIp(e.realIP() || "?", now)) return refuse(e, 429, "Too many logs sent from here. Try again later.");
  }

  let code = "";
  e.app.runInTransaction((app) => {
    const col = app.findCollectionByNameOrId("device_logs");
    for (let i = 0; i < 20; i++) {
      const c = "KH-" + $security.randomStringWithAlphabet(4, ALPHABET);
      if (count(app, "SELECT count(*) AS n FROM device_logs WHERE code={:c}", { c }) > 0) continue;
      const rec = new Record(col);
      rec.set("code", c);
      rec.set("app", text(body.app, 40));
      rec.set("version", text(body.version, 120));
      rec.set("device", text(body.device, 120));
      rec.set("info", info);
      rec.set("log", redact(log));
      rec.set("size", log.length);
      app.save(rec);
      code = c;
      return;
    }
  });
  if (!code) return refuse(e, 503, "Could not make a code. Try again.");
  e.app.logger().info("device log received", "code", code, "bytes", log.length);
  return e.json(200, { code, expires: sqlTime(now + KEEP_DAYS * 86400 * 1000) });
}

function find(e, code) {
  if (!/^KH-[A-Z0-9]{4}$/.test(code)) return null;
  try { return e.app.findFirstRecordByData("device_logs", "code", code); } catch (_) { return null; }
}

function read(e) {
  if (!isAdmin(e)) throw new UnauthorizedError("Sign in to the hub to read logs.");
  const code = String(e.request.pathValue("code") || "").toUpperCase();
  const rec = find(e, code);
  if (!rec) throw new NotFoundError("No log with that code (logs are kept " + KEEP_DAYS + " days).");
  e.response.header().set("Cache-Control", "no-store");
  e.response.header().set("X-Robots-Tag", "noindex");
  const out = {
    code: rec.getString("code"), app: rec.getString("app"), version: rec.getString("version"),
    device: rec.getString("device"), created: rec.getString("created"), size: rec.getInt("size"),
    info: JSON.parse(rec.getString("info") || "{}"),
  };
  if (e.request.url.query().get("format") === "json") {
    out.log = rec.getString("log");
    return e.json(200, out);
  }
  const head = [
    "code:     " + out.code,
    "received: " + out.created,
    "app:      " + out.app + " " + out.version,
    "device:   " + out.device,
    "info:     " + JSON.stringify(out.info, null, 2).replace(/\n/g, "\n          "),
    "",
    "---- log (" + out.size + " bytes) ----",
    "",
  ].join("\n");
  e.response.header().set("Content-Type", "text/plain; charset=utf-8");
  return e.string(200, head + rec.getString("log"));
}

function list(e) {
  if (!isAdmin(e)) throw new UnauthorizedError("Sign in to the hub to read logs.");
  const recs = e.app.findRecordsByFilter("device_logs", "", "-created", 100, 0);
  return e.json(200, recs.map((r) => ({
    code: r.getString("code"), app: r.getString("app"), version: r.getString("version"),
    device: r.getString("device"), created: r.getString("created"), size: r.getInt("size"),
  })));
}

function cleanup(app) {
  const old = app.findRecordsByFilter("device_logs", "created < {:t}", "", 500, 0, { t: sqlTime(Date.now() - KEEP_DAYS * 86400 * 1000) });
  for (const r of old) app.delete(r);
  if (old.length) app.logger().info("device logs cleanup", "deleted", old.length);
  return old.length;
}

module.exports = { upload, read, list, cleanup, redact, MAX_LOG, KEEP_DAYS };
