// Tracker login relay (KomaHon "Log in with your phone"). Loaded with
// require() inside handlers: PocketBase handlers do not share closures.
//
//   POST /api/komahon/login/start  {provider: "anilist"|"mal"}
//        -> {id, code, url, page, expires_in, interval}
//        id is the device's secret (only it can poll); code (ABCD-EFGH) is
//        what the phone opens: url = <public>/api/komahon/login/ABCDEFGH
//   GET  /api/komahon/login/{code} redirects to AniList / MyAnimeList
//   GET  /api/komahon/login        page to type the code by hand
//   GET  /api/komahon/oauth/callback?code=&state=
//        exchanges the code with this server's client secret, keeps the token
//        in the session
//   POST /api/komahon/login/poll   {id}
//        -> {status: "pending", opened} | {status: "done", provider,
//           access_token, refresh_token, expires_in, client_id}
//           | {status: "expired"} | {status: "error", message}
//        "done" is answered once: the session is deleted in the same step.
//
// Sessions (and the token, between the phone's login and the e-reader's next
// poll) live only in PocketBase's in-memory store: nothing is written to the
// database or disk, a restart forgets everything, and they are dropped
// 10 minutes after they were created. No IP address is stored; the per-IP
// limit for starting sessions is kept in memory like the device-log one.
//
// The OAuth apps are configured in komahon-login.json next to pb_hooks/
// (owner-only file; see README "login/"):
//   {"public_url": "https://example.org",
//    "anilist": {"client_id": "12345", "client_secret": "..."},
//    "mal": {"client_id": "...", "client_secret": ""}}
// A provider without client_id is reported as not set up.

const TTL_MS = 10 * 60 * 1000;
const POLL_INTERVAL = 3;               // seconds, sent to the device
const MAX_SESSIONS = 500;              // live sessions at once
const ALL_HOUR = 200;                  // sessions started per hour, from anywhere
const PER_IP_HOUR = 10;
const PER_IP_DAY = 30;
const MAX_TRACKED_IPS = 5000;
const MAX_BODY = 4096;
const CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ";  // no 0/O, 1/I/L
const SECRET_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789";
const STORE = "komahon_login_sessions";
const STORE_STARTS = "komahon_login_starts";
const STORE_IPS = "komahon_login_ips";
const COOKIE = "komahon_login";

const PROVIDERS = {
  anilist: {
    name: "AniList",
    authorize_url: "https://anilist.co/api/v2/oauth/authorize",
    token_url: "https://anilist.co/api/v2/oauth/token",
  },
  mal: {
    name: "MyAnimeList",
    authorize_url: "https://myanimelist.net/v1/oauth2/authorize",
    token_url: "https://myanimelist.net/v1/oauth2/token",
    pkce: true,
  },
};

// ------------------------------------------------------------------ config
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

// Provider settings merged with the config; null when not set up.
function provider(cfg, id) {
  const base = PROVIDERS[id];
  const own = cfg[id];
  if (!base || !own || typeof own.client_id !== "string" || !own.client_id) return null;
  return {
    id: id,
    name: base.name,
    pkce: !!base.pkce,
    client_id: own.client_id,
    client_secret: typeof own.client_secret === "string" ? own.client_secret : "",
    // Overrides exist for the isolated test (a mock provider); leave them out.
    authorize_url: own.authorize_url || base.authorize_url,
    token_url: own.token_url || base.token_url,
  };
}

// test_ttl_seconds exists for the isolated test only.
const ttl = (cfg) => (cfg.test_ttl_seconds > 0 ? cfg.test_ttl_seconds * 1000 : TTL_MS);

const redirectUri = (cfg) => publicUrl(cfg) + "/api/komahon/oauth/callback";

// ------------------------------------------------------------------- store
// mutate(fn): fn(sessions, now) runs atomically on the live sessions (expired
// ones already removed) and may change them; its return value is returned.
function mutate(fn) {
  let result;
  $app.store().setFunc(STORE, (old) => {
    let map = {};
    try { map = old ? JSON.parse(old) : {}; } catch (_) {}
    const now = Date.now();
    for (const id in map) if (!(map[id].expires > now)) delete map[id];
    result = fn(map, now);
    return JSON.stringify(map);
  });
  return result;
}

function cleanup() {
  return mutate((map) => Object.keys(map).length);
}

// Start limits: all sessions per hour, and per IP (in memory, never stored).
function allowStart(ip, now) {
  let allowed = true;
  $app.store().setFunc(STORE_STARTS, (old) => {
    let times = [];
    try { times = old ? JSON.parse(old) : []; } catch (_) {}
    times = times.filter((t) => now - t < 3600 * 1000);
    if (times.length >= ALL_HOUR) allowed = false;
    return JSON.stringify(times);
  });
  if (!allowed) return "Too many logins right now. Try again in an hour.";
  $app.store().setFunc(STORE_IPS, (old) => {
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
  if (!allowed) return "Too many logins from here. Try again later.";
  $app.store().setFunc(STORE_STARTS, (old) => {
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

function readBody(e) {
  const len = e.request.contentLength;
  if (len > MAX_BODY) return null;
  try {
    const body = e.requestInfo().body;
    return body && typeof body === "object" ? body : {};
  } catch (_) {
    return null;
  }
}

const normCode = (s) => String(s || "").toUpperCase().replace(/[^0-9A-Z]/g, "");
const showCode = (c) => c.slice(0, 4) + "-" + c.slice(4);

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

// Small page for the phone. `body` is trusted HTML built here.
function page(e, status, title, body) {
  noStore(e);
  e.response.header().set("Content-Type", "text/html; charset=utf-8");
  e.response.header().set("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'");
  return e.html(status, `<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer"><meta name="robots" content="noindex">
<title>${escapeHtml(title)} - KomaHon</title>
<style>
body{font:18px/1.5 system-ui,sans-serif;max-width:30em;margin:3em auto;padding:0 1em;color:#111;background:#fafafa}
h1{font-size:1.4em}input{font:inherit;font-size:1.4em;letter-spacing:.1em;text-transform:uppercase;width:9em;padding:.3em}
button{font:inherit;padding:.4em 1.2em;margin-left:.3em}.muted{color:#555;font-size:.9em}
</style></head><body><h1>${escapeHtml(title)}</h1>${body}
<p class="muted">KomaHon tracker login</p></body></html>`);
}

const startAgain = "<p>Start again on your e-reader: it shows a new QR code.</p>";

function guard(e, fn) {
  try {
    return fn();
  } catch (err) {
    // Never rethrow: PocketBase logs errors with the request URL.
    try { $app.logger().warn("login relay: handler failed", "error", String(err).slice(0, 200)); } catch (_) {}
    return refuse(e, 500, "Something went wrong on the server. Try again.");
  }
}

// ----------------------------------------------------------------- routes
function start(e) {
  return guard(e, () => {
    const body = readBody(e);
    if (!body) return refuse(e, 400, "The request could not be read.");
    const cfg = config();
    const id = typeof body.provider === "string" ? body.provider : "";
    if (!PROVIDERS[id]) return refuse(e, 400, "Unknown tracker.");
    const p = provider(cfg, id);
    const base = publicUrl(cfg);
    if (!p || !base) return refuse(e, 503, PROVIDERS[id].name + " login is not set up on this server.");
    const now = Date.now();
    const limit = allowStart(e.realIP() || "?", now);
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
        state: $security.randomStringWithAlphabet(32, SECRET_ALPHABET),
        provider: id,
        verifier: p.pkce ? $security.randomStringWithAlphabet(64, SECRET_ALPHABET) : "",
        created: now,
        expires: now + ttl(cfg),
        status: "pending",
        opened: false,
      };
      map[sess.id] = sess;
      return sess;
    });
    if (!s) return refuse(e, 503, "The login server is busy. Try again in a few minutes.");
    $app.logger().info("login relay: session started", "provider", id);
    noStore(e);
    return e.json(200, {
      id: s.id,
      code: showCode(s.code),
      url: base + "/api/komahon/login/" + s.code,
      page: base + "/api/komahon/login",
      expires_in: Math.floor(ttl(cfg) / 1000),
      interval: POLL_INTERVAL,
    });
  });
}

function poll(e) {
  return guard(e, () => {
    const body = readBody(e);
    if (!body) return refuse(e, 400, "The request could not be read.");
    const id = typeof body.id === "string" ? body.id : "";
    if (!/^[A-Za-z0-9]{40}$/.test(id)) return refuse(e, 400, "Unknown login session.");
    const cfg = config();
    const out = mutate((map) => {
      const s = map[id];
      if (!s) return { status: "expired" };
      if (s.status === "done") {
        delete map[id];  // handed over once
        const r = { status: "done", provider: s.provider };
        for (const k in s.tokens) r[k] = s.tokens[k];
        return r;
      }
      if (s.status === "error") {
        delete map[id];
        return { status: "error", message: s.message };
      }
      return { status: "pending", opened: !!s.opened };
    });
    if (out.status === "done") {
      const p = provider(cfg, out.provider);
      if (p && out.provider === "mal") out.client_id = p.client_id;  // the device renews MAL tokens itself
      $app.logger().info("login relay: token handed over", "provider", out.provider);
    }
    noStore(e);
    return e.json(200, out);
  });
}

function enter(e) {
  return guard(e, () => {
    const typed = normCode(e.request.url.query().get("code"));
    if (typed) return e.redirect(302, "/api/komahon/login/" + encodeURIComponent(typed));
    return page(e, 200, "Log in to your tracker", `
<p>Enter the code your e-reader shows:</p>
<form method="get" action="/api/komahon/login"><input name="code" autocomplete="off" autocapitalize="characters"
 placeholder="ABCD-EFGH" maxlength="12" required><button>Continue</button></form>`);
  });
}

function open(e) {
  return guard(e, () => {
    const code = normCode(e.request.pathValue("code"));
    const cfg = config();
    const found = code.length === 8 ? mutate((map) => {
      for (const id in map) {
        const s = map[id];
        if (s.code !== code) continue;
        if (s.status !== "pending") return { done: true };
        s.opened = true;
        return { provider: s.provider, state: s.state, verifier: s.verifier };
      }
      return null;
    }) : null;
    if (!found) {
      return page(e, 404, "Code not found", "<p>This code is wrong or has expired (codes last 10 minutes).</p>" + startAgain);
    }
    if (found.done) {
      return page(e, 200, "Already used", "<p>This code was already used. Check your e-reader.</p>");
    }
    const p = provider(cfg, found.provider);
    if (!p) return page(e, 503, "Not set up", "<p>This tracker's login is not set up on this server.</p>");
    const q = [
      "client_id=" + encodeURIComponent(p.client_id),
      "redirect_uri=" + encodeURIComponent(redirectUri(cfg)),
      "response_type=code",
      "state=" + encodeURIComponent(found.state),
    ];
    if (p.pkce) {
      // MyAnimeList supports only the "plain" method.
      q.push("code_challenge=" + encodeURIComponent(found.verifier), "code_challenge_method=plain");
    }
    // The state also goes into a short-lived cookie for the callback, in case
    // a provider does not send `state` back.
    e.response.header().add("Set-Cookie", COOKIE + "=" + found.state + "; Max-Age=" + Math.floor(TTL_MS / 1000) +
      "; Path=/api/komahon/oauth; HttpOnly; SameSite=Lax" + (/^https:/.test(publicUrl(cfg)) ? "; Secure" : ""));
    noStore(e);
    return e.redirect(302, p.authorize_url + (p.authorize_url.indexOf("?") >= 0 ? "&" : "?") + q.join("&"));
  });
}

// Exchange the authorization code. Returns {tokens} or {message}.
function exchange(cfg, p, code, verifier) {
  const fields = {
    grant_type: "authorization_code",
    client_id: p.client_id,
    redirect_uri: redirectUri(cfg),
    code: code,
  };
  if (p.client_secret) fields.client_secret = p.client_secret;
  if (p.pkce) fields.code_verifier = verifier;
  let res;
  try {
    if (p.id === "anilist") {
      res = $http.send({ url: p.token_url, method: "POST", timeout: 20, body: JSON.stringify(fields),
        headers: { "Content-Type": "application/json", "Accept": "application/json" } });
    } else {
      const form = Object.keys(fields).map((k) => encodeURIComponent(k) + "=" + encodeURIComponent(fields[k])).join("&");
      res = $http.send({ url: p.token_url, method: "POST", timeout: 20, body: form,
        headers: { "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json" } });
    }
  } catch (_) {
    return { message: p.name + " could not be reached. Try again." };
  }
  const data = res.json;
  if (res.statusCode !== 200 || !data || typeof data.access_token !== "string" || !data.access_token
      || data.access_token.length > 8192) {
    $app.logger().warn("login relay: token exchange refused", "provider", p.id, "http", res.statusCode);
    return { message: p.name + " did not accept the login (HTTP " + res.statusCode + "). Try again." };
  }
  const tokens = { access_token: data.access_token };
  if (typeof data.refresh_token === "string" && data.refresh_token.length <= 8192) tokens.refresh_token = data.refresh_token;
  if (typeof data.expires_in === "number" && data.expires_in > 0) tokens.expires_in = Math.floor(data.expires_in);
  return { tokens: tokens };
}

function callback(e) {
  return guard(e, () => {
    const q = e.request.url.query();
    let state = String(q.get("state") || "");
    if (!state) {
      try { state = String(e.request.cookie(COOKIE).value || ""); } catch (_) {}
    }
    e.response.header().add("Set-Cookie", COOKIE + "=; Max-Age=0; Path=/api/komahon/oauth; HttpOnly; SameSite=Lax");
    const code = String(q.get("code") || "");
    const denied = String(q.get("error") || "");
    const cfg = config();
    const s = /^[A-Za-z0-9]{32}$/.test(state) ? mutate((map) => {
      for (const id in map) {
        const x = map[id];
        if (x.state !== state) continue;
        if (x.status !== "pending") return { used: true };
        // Claim it, so a reloaded callback cannot exchange the code twice.
        x.status = "exchanging";
        return { id: x.id, provider: x.provider, verifier: x.verifier };
      }
      return null;
    }) : null;
    if (!s) return page(e, 404, "Login expired", "<p>This login is no longer open (logins last 10 minutes).</p>" + startAgain);
    if (s.used) return page(e, 200, "Already done", "<p>This login was already handled. Check your e-reader.</p>");
    const p = provider(cfg, s.provider);
    let result;
    if (denied || !code) {
      result = { message: "The login was cancelled on " + (p ? p.name : "the tracker") + "." };
    } else if (!p) {
      result = { message: "This tracker's login is not set up on this server." };
    } else if (code.length > 4096) {
      result = { message: "The tracker sent an invalid answer. Try again." };
    } else {
      result = exchange(cfg, p, code, s.verifier);
    }
    mutate((map) => {
      const x = map[s.id];
      if (!x) return;
      if (result.tokens) { x.status = "done"; x.tokens = result.tokens; }
      else { x.status = "error"; x.message = result.message; }
      x.verifier = "";
    });
    if (result.tokens) {
      return page(e, 200, "Done!", "<p>You are logged in to " + escapeHtml(p.name) +
        ". Your e-reader finishes the login in a few seconds; you can close this page.</p>");
    }
    return page(e, 400, "Login failed", "<p>" + escapeHtml(result.message) + "</p>" + startAgain);
  });
}

module.exports = { start, poll, enter, open, callback, cleanup, TTL_MS };
