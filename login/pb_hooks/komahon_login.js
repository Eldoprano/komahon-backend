// Tracker login relay (KomaHon "Log in with your phone"). Loaded with
// require() inside handlers: PocketBase handlers do not share closures.
//
//   POST /api/komahon/login/start  {provider}
//        provider: anilist, mal, shikimori, bangumi (OAuth with this server's
//        registered app) or kitsu, mangaupdates (a login form on the phone)
//        -> {id, code, url, page, expires_in, interval}
//        id is the device's secret (only it can poll); code (ABCD-EFGH) is
//        what the phone opens: url = <public>/api/komahon/login/ABCDEFGH
//   GET  /api/komahon/login/{code}  OAuth: redirect to the provider;
//                                   password providers: the login form
//   POST /api/komahon/login/{code}  password providers: the form's answer;
//                                   the server logs in once, keeps the token
//   GET  /api/komahon/login         page to type the code by hand
//   GET  /api/komahon/oauth/callback?code=&state=
//        exchanges the code with this server's client secret, keeps the token
//        in the session
//   POST /api/komahon/login/poll    {id}
//        -> {status: "pending", opened} | {status: "done", provider,
//           access_token, refresh_token?, expires_in?, created_at?, user_id?,
//           client_id? (MAL), app_name? (Shikimori), relay_refresh?}
//           | {status: "expired"} | {status: "error", message}
//        "done" is answered once: the session is deleted in the same step.
//   POST /api/komahon/login/refresh {provider, refresh_token}
//        renews a token for providers whose renewal needs the client secret
//        (Shikimori, Bangumi, MAL when it has a secret: "relay_refresh" in the
//        done answer). Stateless: nothing is kept.
//
// Sessions (and the token, between the phone's login and the e-reader's next
// poll) live only in PocketBase's in-memory store: nothing is written to the
// database or disk, a restart forgets everything, and they are dropped
// 10 minutes after they were created. Passwords typed on the phone go to the
// provider once and are never stored or logged. No IP address is stored; the
// per-IP limits are kept in memory like the device-log one.
//
// Configured in komahon-login.json next to pb_hooks/ (owner-only file; see
// README "login/"):
//   {"public_url": "https://example.org",
//    "anilist":   {"client_id": "12345", "client_secret": "..."},
//    "mal":       {"client_id": "...", "client_secret": ""},
//    "shikimori": {"client_id": "...", "client_secret": "...", "app_name": "KomaHon"},
//    "bangumi":   {"client_id": "...", "client_secret": "..."},
//    "kitsu":        {"enabled": true},
//    "mangaupdates": {"enabled": true}}
// A provider missing there is reported as not set up.

const TTL_MS = 10 * 60 * 1000;
const POLL_INTERVAL = 3;               // seconds, sent to the device
const MAX_SESSIONS = 500;              // live sessions at once
const START_LIMITS = { key: "komahon_login_starts", all_hour: 200, ip_hour: 10, ip_day: 30 };
const REFRESH_LIMITS = { key: "komahon_login_refresh", all_hour: 3000, ip_hour: 60, ip_day: 300 };
const MAX_TRACKED_IPS = 5000;
const MAX_BODY = 16 * 1024;
const MAX_PASSWORD_TRIES = 5;          // per session
const CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ";  // no 0/O, 1/I/L
const SECRET_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789";
const STORE = "komahon_login_sessions";
const COOKIE = "komahon_login";

// Kitsu's public first-party client, as Mihon and the app itself use it: not a
// secret of this server.
const KITSU_CLIENT_ID = "dd031b32d2f56c990b1425efe6c42ad847e7fe3ab46bf1299f05ecd856bdb7dd";
const KITSU_CLIENT_SECRET = "54d7307928f63414defd96399fc31ba847961ceaecef3a5fd93144e960c0e151";

const PROVIDERS = {
  anilist: {
    name: "AniList", kind: "oauth", secret: true, body: "json",
    authorize_url: "https://anilist.co/api/v2/oauth/authorize",
    token_url: "https://anilist.co/api/v2/oauth/token",
  },
  mal: {
    name: "MyAnimeList", kind: "oauth", pkce: true, refreshable: true,
    authorize_url: "https://myanimelist.net/v1/oauth2/authorize",
    token_url: "https://myanimelist.net/v1/oauth2/token",
  },
  shikimori: {
    name: "Shikimori", kind: "oauth", secret: true, refreshable: true, scope: "user_rates", user_agent: true,
    authorize_url: "https://shikimori.io/oauth/authorize",
    token_url: "https://shikimori.io/oauth/token",
  },
  bangumi: {
    name: "Bangumi", kind: "oauth", secret: true, refreshable: true, refresh_redirect: true,
    authorize_url: "https://bgm.tv/oauth/authorize",
    token_url: "https://bgm.tv/oauth/access_token",
  },
  kitsu: {
    name: "Kitsu", kind: "password", user_label: "E-mail", user_type: "email",
    token_url: "https://kitsu.app/api/oauth/token",
    note: "Accounts made with Google or Facebook sign-in need a Kitsu password first (kitsu.app settings).",
  },
  mangaupdates: {
    name: "MangaUpdates", kind: "password", user_label: "Username", user_type: "text",
    token_url: "https://api.mangaupdates.com/v1/account/login",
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

const str = (v) => (typeof v === "string" ? v : "");

// Provider settings merged with the config; null when not set up.
function provider(cfg, id) {
  const base = PROVIDERS[id];
  const own = cfg[id];
  if (!base || !own || typeof own !== "object") return null;
  const p = {
    id: id, name: base.name, kind: base.kind, pkce: !!base.pkce, scope: base.scope || "",
    body: base.body || "form", user_label: base.user_label, user_type: base.user_type, note: base.note || "",
    refresh_redirect: !!base.refresh_redirect,
    // Overrides exist for the isolated test (a mock provider); leave them out.
    authorize_url: str(own.authorize_url) || base.authorize_url,
    token_url: str(own.token_url) || base.token_url,
  };
  if (base.kind === "password") {
    if (own.enabled !== true) return null;
    if (id === "kitsu") { p.client_id = KITSU_CLIENT_ID; p.client_secret = KITSU_CLIENT_SECRET; }
    return p;
  }
  p.client_id = str(own.client_id);
  p.client_secret = str(own.client_secret);
  if (!p.client_id || (base.secret && !p.client_secret)) return null;
  // Renewing needs the secret: the device asks this server (refresh()).
  p.relay_refresh = !!base.refreshable && !!p.client_secret;
  if (base.user_agent) p.app_name = str(own.app_name) || "KomaHon";
  return p;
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

// Counts requests overall and per IP (in memory, never stored). Returns ""
// when allowed (and counts it), else the refusal message.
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
  if (!allowed) return "Too many logins right now. Try again in an hour.";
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
  if (!allowed) return "Too many logins from here. Try again later.";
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
h1{font-size:1.4em}input{font:inherit;padding:.3em;box-sizing:border-box}
input.code{font-size:1.4em;letter-spacing:.1em;text-transform:uppercase;width:9em}
label{display:block;margin:.8em 0 .2em}form.login input{width:100%}
button{font:inherit;padding:.4em 1.2em;margin:.8em .3em 0 0}.muted{color:#555;font-size:.9em}.err{color:#a00}
</style></head><body><h1>${escapeHtml(title)}</h1>${body}
<p class="muted">KomaHon tracker login</p></body></html>`);
}

const startAgain = "<p>Start again on your e-reader: it shows a new QR code.</p>";

function guard(e, fn) {
  try {
    return fn();
  } catch (err) {
    // Never rethrow: PocketBase logs errors with the request URL. The message
    // never carries a request body (passwords) or token.
    try { $app.logger().warn("login relay: handler failed", "error", String(err).slice(0, 200)); } catch (_) {}
    return refuse(e, 500, "Something went wrong on the server. Try again.");
  }
}

function send(p, url, method, fields, json) {
  const headers = { "Accept": "application/json" };
  if (p.app_name) headers["User-Agent"] = p.app_name;  // Shikimori wants the app's name
  let body;
  if (json) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(fields);
  } else {
    headers["Content-Type"] = "application/x-www-form-urlencoded";
    body = Object.keys(fields).map((k) => encodeURIComponent(k) + "=" + encodeURIComponent(fields[k])).join("&");
  }
  return $http.send({ url: url, method: method, timeout: 20, body: body, headers: headers });
}

// Token answer -> the fields handed to the device.
function tokensFrom(data) {
  if (!data || typeof data.access_token !== "string" || !data.access_token || data.access_token.length > 8192) return null;
  const t = { access_token: data.access_token };
  if (typeof data.refresh_token === "string" && data.refresh_token.length <= 8192) t.refresh_token = data.refresh_token;
  if (typeof data.expires_in === "number" && data.expires_in > 0) t.expires_in = Math.floor(data.expires_in);
  if (typeof data.created_at === "number" && data.created_at > 0) t.created_at = Math.floor(data.created_at);
  if ((typeof data.user_id === "number" || typeof data.user_id === "string") && String(data.user_id).length <= 40) t.user_id = data.user_id;
  return t;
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
        state: $security.randomStringWithAlphabet(32, SECRET_ALPHABET),
        provider: id,
        verifier: p.pkce ? $security.randomStringWithAlphabet(64, SECRET_ALPHABET) : "",
        created: now,
        expires: now + ttl(cfg),
        status: "pending",
        opened: false,
        tries: 0,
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
      if (p) {
        // MAL: the client id is public (search headers; without a secret the
        // device renews with it itself).
        if (out.provider === "mal") out.client_id = p.client_id;
        if (p.relay_refresh) out.relay_refresh = true;
        if (p.app_name) out.app_name = p.app_name;
      }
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
<form method="get" action="/api/komahon/login"><input class="code" name="code" autocomplete="off" autocapitalize="characters"
 placeholder="ABCD-EFGH" maxlength="12" required><button>Continue</button></form>`);
  });
}

function passwordForm(e, status, p, error) {
  return page(e, status, "Log in to " + p.name, `
<p>Log in with your ${escapeHtml(p.name)} account to connect your e-reader.</p>
${error ? '<p class="err">' + escapeHtml(error) + "</p>" : ""}
<form class="login" method="post" autocomplete="on">
<label for="u">${escapeHtml(p.user_label)}</label>
<input id="u" name="username" type="${p.user_type}" autocomplete="username" autocapitalize="none" maxlength="200" required>
<label for="p">Password</label>
<input id="p" name="password" type="password" autocomplete="current-password" maxlength="200" required>
<button>Log in</button></form>
<p class="muted">Your password goes from this page to ${escapeHtml(p.name)} once, to get a login for your
e-reader. This server does not keep or log it; your e-reader only receives the login token.</p>
${p.note ? '<p class="muted">' + escapeHtml(p.note) + "</p>" : ""}`);
}

// Finds a pending session by code and marks it opened. null when none.
function findOpen(code) {
  return code.length === 8 ? mutate((map) => {
    for (const id in map) {
      const s = map[id];
      if (s.code !== code) continue;
      if (s.status !== "pending") return { done: true };
      s.opened = true;
      return { id: s.id, provider: s.provider, state: s.state, verifier: s.verifier };
    }
    return null;
  }) : null;
}

function open(e) {
  return guard(e, () => {
    const code = normCode(e.request.pathValue("code"));
    const cfg = config();
    const found = findOpen(code);
    if (!found) {
      return page(e, 404, "Code not found", "<p>This code is wrong or has expired (codes last 10 minutes).</p>" + startAgain);
    }
    if (found.done) {
      return page(e, 200, "Already used", "<p>This code was already used. Check your e-reader.</p>");
    }
    const p = provider(cfg, found.provider);
    if (!p) return page(e, 503, "Not set up", "<p>This tracker's login is not set up on this server.</p>");
    if (p.kind === "password") return passwordForm(e, 200, p, "");
    const q = [
      "client_id=" + encodeURIComponent(p.client_id),
      "redirect_uri=" + encodeURIComponent(redirectUri(cfg)),
      "response_type=code",
      "state=" + encodeURIComponent(found.state),
    ];
    if (p.scope) q.push("scope=" + encodeURIComponent(p.scope));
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

// Logs in to a password provider. Returns {tokens} or {message, wrong}.
function passwordLogin(p, username, password) {
  let res;
  try {
    if (p.id === "kitsu") {
      res = send(p, p.token_url, "POST", { grant_type: "password", username: username, password: password,
        client_id: p.client_id, client_secret: p.client_secret }, false);
    } else {
      res = send(p, p.token_url, "PUT", { username: username, password: password }, true);
    }
  } catch (_) {
    return { message: p.name + " could not be reached. Try again." };
  }
  if (res.statusCode === 400 || res.statusCode === 401) {
    return { wrong: true, message: "Wrong " + p.user_label.toLowerCase() + " or password." };
  }
  let tokens = null;
  if (res.statusCode === 200 && res.json) {
    if (p.id === "kitsu") tokens = tokensFrom(res.json);
    else {
      const ctx = res.json.context;
      if (ctx && typeof ctx.session_token === "string") tokens = tokensFrom({ access_token: ctx.session_token, user_id: ctx.uid });
    }
  }
  if (!tokens) {
    $app.logger().warn("login relay: password login refused", "provider", p.id, "http", res.statusCode);
    return { message: p.name + " did not accept the login (HTTP " + res.statusCode + "). Try again later." };
  }
  return { tokens: tokens };
}

// POST /api/komahon/login/{code}: the password form.
function submit(e) {
  return guard(e, () => {
    const code = normCode(e.request.pathValue("code"));
    const cfg = config();
    const body = readBody(e);
    const username = body && typeof body.username === "string" ? body.username.trim() : "";
    const password = body && typeof body.password === "string" ? body.password : "";
    // Claim the session while this login runs, so two submits cannot race.
    const s = code.length === 8 ? mutate((map) => {
      for (const id in map) {
        const x = map[id];
        if (x.code !== code) continue;
        if (x.status !== "pending") return { busy: true };
        x.status = "checking";
        x.opened = true;
        x.tries = (x.tries || 0) + 1;
        return { id: x.id, provider: x.provider, tries: x.tries };
      }
      return null;
    }) : null;
    if (!s) return page(e, 404, "Code not found", "<p>This code is wrong or has expired (codes last 10 minutes).</p>" + startAgain);
    if (s.busy) return page(e, 200, "Already used", "<p>This code was already used. Check your e-reader.</p>");
    const p = provider(cfg, s.provider);
    const release = (status, extra) => mutate((map) => {
      const x = map[s.id];
      if (!x) return;
      x.status = status;
      for (const k in extra || {}) x[k] = extra[k];
    });
    if (!p || p.kind !== "password") {
      release("pending");
      return page(e, 400, "Not available", "<p>This login does not use a password form.</p>");
    }
    if (!username || !password || username.length > 200 || password.length > 200) {
      release("pending");
      return passwordForm(e, 400, p, "Enter your " + p.user_label.toLowerCase() + " and password.");
    }
    const r = passwordLogin(p, username, password);
    if (r.tokens) {
      release("done", { tokens: r.tokens });
      return page(e, 200, "Done!", "<p>You are logged in to " + escapeHtml(p.name) +
        ". Your e-reader finishes the login in a few seconds; you can close this page.</p>");
    }
    if (s.tries >= MAX_PASSWORD_TRIES) {
      release("error", { message: "Too many failed logins on the phone." });
      return page(e, 400, "Login failed", "<p>" + escapeHtml(r.message) + " That was the last try for this code.</p>" + startAgain);
    }
    release("pending");
    return passwordForm(e, r.wrong ? 401 : 502, p, r.message);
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
    res = send(p, p.token_url, "POST", fields, p.body === "json");
  } catch (_) {
    return { message: p.name + " could not be reached. Try again." };
  }
  const tokens = res.statusCode === 200 ? tokensFrom(res.json) : null;
  if (!tokens) {
    $app.logger().warn("login relay: token exchange refused", "provider", p.id, "http", res.statusCode);
    return { message: p.name + " did not accept the login (HTTP " + res.statusCode + "). Try again." };
  }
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
    } else if (!p || p.kind !== "oauth") {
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

// POST /api/komahon/login/refresh {provider, refresh_token}: renew with the
// client secret. 200 tokens | 401 the provider refused (log in again) |
// 502 provider unreachable | 503 not set up.
function refresh(e) {
  return guard(e, () => {
    const body = readBody(e);
    if (!body) return refuse(e, 400, "The request could not be read.");
    const id = typeof body.provider === "string" ? body.provider : "";
    const rt = typeof body.refresh_token === "string" ? body.refresh_token : "";
    if (!PROVIDERS[id] || !rt || rt.length > 8192) return refuse(e, 400, "Unknown tracker or token.");
    const cfg = config();
    const p = provider(cfg, id);
    if (!p || !p.relay_refresh) return refuse(e, 503, PROVIDERS[id].name + " renewal is not set up on this server.");
    const limit = allow(REFRESH_LIMITS, e.realIP() || "?", Date.now());
    if (limit) return refuse(e, 429, limit);
    const fields = { grant_type: "refresh_token", refresh_token: rt, client_id: p.client_id, client_secret: p.client_secret };
    if (p.refresh_redirect) fields.redirect_uri = redirectUri(cfg);
    let res;
    try {
      res = send(p, p.token_url, "POST", fields, p.body === "json");
    } catch (_) {
      return refuse(e, 502, p.name + " could not be reached.");
    }
    if (res.statusCode === 400 || res.statusCode === 401) return refuse(e, 401, "login expired; log in again");
    const tokens = res.statusCode === 200 ? tokensFrom(res.json) : null;
    if (!tokens) {
      $app.logger().warn("login relay: refresh refused", "provider", p.id, "http", res.statusCode);
      return refuse(e, 502, p.name + " did not renew the login (HTTP " + res.statusCode + ").");
    }
    noStore(e);
    tokens.status = "ok";
    return e.json(200, tokens);
  });
}

module.exports = { start, poll, enter, open, submit, callback, refresh, cleanup, TTL_MS };
