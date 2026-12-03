<p align="center">
  <img src="docs/logo.png" alt="KomaHon logo" width="200">
</p>

# KomaHon backend

Server-side pieces for [KomaHon](https://github.com/Eldoprano/KomaHon), the
Mihon-style manga app for KOReader. The app uses a public KomaHon server
built from these parts by default; this repository is for running your own.
Each part is independent.

| folder | what | runs as |
|---|---|---|
| `logs/` | *Send logs* endpoint: devices upload a redacted crash log, get a short code (`KH-7Q4M`); only the server owner can read it | PocketBase JS hooks + migration |
| `login/` | Phone login relay for the app's trackers (AniList, MyAnimeList, Shikimori, Bangumi, Kitsu, MangaUpdates): the e-reader shows a QR code, the user logs in on the phone, the e-reader picks up the token | PocketBase JS hooks (no migration) |
| `backup/` | Backup drop: the e-reader shows a QR code, the phone uploads a Mihon backup it encrypted in the browser, the e-reader downloads and restores it, the server deletes it | PocketBase JS hooks (no migration) |
| `suwayomi/` | Suwayomi-Server, shared safely: a public gate that lets anyone read and install extensions but not change the server, AVIF→JPEG proxy for e-readers, timers that update installed extensions and keep them under a size limit | systemd units, small scripts |
| `ops/` | A usage alert (ntfy) for when CPU, memory, traffic or disk use is high | systemd timer, small script |
| `selfhost/` | A server for yourself in one command: Suwayomi, PostgreSQL, the gate (with a login) and the JPEG proxy | Docker Compose |

## A server for yourself

If the shared KomaHon server is slow, blocked or gone, run your own on any
machine that stays on (a home server, a Raspberry Pi, an old laptop, a VPS):

```sh
git clone https://github.com/Eldoprano/komahon-backend
cd komahon-backend/selfhost
./setup.sh
```

It needs Docker, starts everything, and prints the address and login for
the Kobo. It also writes a settings file that sets up KomaHon when copied
to the Kobo. Details, HTTPS and updating: [selfhost/README.md](selfhost/README.md).

### Let an agent do it

Paste one of these into a coding agent that can run commands (Claude Code,
for example), on the machine named in the prompt.

On the machine that will be the server:

```text
Set up a KomaHon server on this machine. Clone
https://github.com/Eldoprano/komahon-backend (or use your copy) and follow
selfhost/README.md. Check first that Docker with the Compose plugin is
installed and running; if not, tell me how to install it and wait. Run
selfhost/setup.sh, check that the server answers, then tell me the address,
username and password to put on my Kobo and where mangalibrary-config.json
is. Don't open ports on my router and change nothing else on this machine.
```

To update it later:

```text
Update my KomaHon server: in my komahon-backend folder run git pull, then
selfhost/setup.sh, as selfhost/README.md says. Keep selfhost/.env and the
Docker volumes. Tell me whether it is up again and which Suwayomi version
it runs now.
```

On the computer the Kobo is plugged into:

```text
Set up my Kobo for my own KomaHon server. The settings file is
selfhost/mangalibrary-config.json in my komahon-backend folder on the
server (selfhost/setup.sh show writes it again); if the server is another
machine, ask me how to get the file. Ask me whether to add a Mihon backup
to restore, SyncYomi or tracker tokens, and fill those into a copy as
tools/config-template.json in https://github.com/Eldoprano/KomaHon
describes; a backup file goes next to it on the Kobo, with "backup" set to
its file name. Copy the result to the top folder of the Kobo as
mangalibrary-config.json. Never print the passwords and tokens in it, and
delete your working copies. Then tell me to eject the Kobo, open KomaHon
with Wi-Fi on and tap Apply.
```

## Your own shared server

The rest of this README is the reference deployment behind the public
KomaHon server: the parts as systemd units and PocketBase hooks, for a
server that many readers share.

Server names are never committed. Copy the example config and fill it in:

```sh
cp config.example.env config.env    # SSH host, PocketBase dir and unit, public URL
```

In the app, point a build at your server in
`plugins/mangalibrary.koplugin/buildconfig.local.lua`:

```lua
return {
    log_url = "https://your.server/api/hub/public/logs",
    login_url = "https://your.server/api/komahon/login",   -- login/ below
}
```

## logs/: device logs

These go into an existing PocketBase (0.30): `pb_hooks/hub_logs.js`,
`pb_hooks/hub_logs.pb.js`, and the migrations in `pb_migrations/`.

- `POST /api/hub/public/logs` body `{app, version, device, info, log}` →
  `{code, expires}`. Codes look like `KH-7Q4M` (no 0/O/1/I/L).
- Limits: body 1 MB (`Content-Length` required), log trimmed to its last
  600 KB, info 16 KB, 300 MB for all logs together, 60 uploads an hour from
  anywhere, and per IP 6 an hour and 20 a day. PocketBase must trust the
  reverse proxy's `X-Forwarded-For` (Settings → Trusted proxy), or every
  upload counts as the proxy's IP.
- **No IP address is stored**, not even hashed (an IPv4 hash is reversed in
  seconds). The per-IP counter lives in PocketBase's in-memory store and is
  gone on restart. The upload route is left out of PocketBase's request log
  (`skipSuccessActivityLog`), and refusals are plain responses rather than
  errors, so they are not logged either. Migration `1790500000` dropped the
  old `ip_hash` column, PocketBase's own rate-limit rule for the route (its
  refusals were logged with the IP), and earlier uploads' request-log entries.
  Reading a log (`/api/hub/logs/...`) is logged as usual.
- The app removes personal data before sending: manga titles and ids, file
  names, URL paths, the user's server names, usernames, emails, IP and MAC
  addresses (`logreport.lua` in the app).
- The server masks `Authorization`/`Cookie` lines, bearer tokens,
  `?token=`-style values and `user:pass@` again; the app already did.
- Reading is owner-only. The `device_logs` collection has every rule null.
  `GET /api/hub/logs/{code}` (text; `?format=json`) and `GET /api/hub/logs`
  (newest 100, no log text) need a superuser `Authorization` header, or the
  sign-in cookie of a hub page on the same PocketBase (its `hub_lib.js`,
  when present). The PocketBase dashboard shows the collection too.
- Cron `hub_logs_cleanup` (hourly) deletes logs older than 30 days.
- Test (isolated temp data dir, starts from the 1790400000 state, 40 checks,
  includes both migrations' rollback):
  `timeout 120 python3 logs/test_device_logs.py /path/to/pocketbase-0.30 [HUB_HOOKS_DIR]`
- Deploy: `logs/deploy_device_logs.sh` (first install; refuses if the files
  exist), `… update` (hook files and new migrations; refuses if an applied
  migration differs), `… rollback`. Each run stops
  PocketBase, tars `$PB_DIR` next to it, installs and starts it again.

## login/: phone login for trackers

Logging in to a tracker on an e-reader is painful: AniList, MyAnimeList,
Shikimori and Bangumi only let registered apps log in (each user would
register their own and paste long codes), and Kitsu and MangaUpdates want an
e-mail and password typed on the e-ink keyboard. This relay holds one
registered app per service and lets the user log in on their phone:

1. The app asks for a session: `POST /api/komahon/login/start {provider}` →
   `{id, code, url, page, expires_in: 600, interval: 3}`. `id` is the device's
   secret (40 chars, only it can poll); `code` (`ABCD-EFGH`, no 0/O/1/I/L) is
   for people; `url` (`/api/komahon/login/ABCDEFGH`) goes into the QR code.
2. The phone opens `url` (or `/api/komahon/login` and types the code).
   - **AniList, MyAnimeList, Shikimori, Bangumi**: redirected to the service
     (code grant; MAL with PKCE "plain"; Shikimori with scope `user_rates`),
     which sends the phone back to `/api/komahon/oauth/callback`; the server
     exchanges the code with its client secret.
   - **Kitsu, MangaUpdates** (no web login for apps): a login form on this
     server. The server logs in once (Kitsu: password grant with Kitsu's public
     client, as the app does itself; MangaUpdates: `PUT /v1/account/login`).
     Five wrong passwords end the session.
3. The token waits in the session. The device polls
   `POST /api/komahon/login/poll {id}` every 3 s and gets it once
   (`{status: "done", access_token, refresh_token?, expires_in?, created_at?,
   user_id?, client_id? (MAL), app_name? (Shikimori), relay_refresh?}`); the
   session is deleted in the same step.
4. Shikimori (1-day tokens), Bangumi (1 week) and MAL when its app has a secret
   need the client secret to renew: the device calls
   `POST /api/komahon/login/refresh {provider, refresh_token}` (`relay_refresh`
   in the done answer). Stateless; 60 an hour per IP. 401 means the service
   refused (log in again).

- **Nothing is stored.** Sessions, and a token between the phone's login and
  the device's next poll, live only in PocketBase's in-memory store: no
  collection, no migration, nothing on disk, a restart forgets them, and they
  are dropped 10 minutes after creation (also by a cron every minute).
  **Passwords** typed into the form go to Kitsu / MangaUpdates once and are
  dropped; the device only gets the token, not the e-mail or password. The
  form says so. Turn the form on per service (`KITSU_PHONE_LOGIN`,
  `MANGAUPDATES_PHONE_LOGIN`): it means users trust this server with that
  password for one request.
- **Nothing is logged.** Every route skips PocketBase's request log (the
  callback URL holds the OAuth code, the form holds a password, the poll answer
  holds the token), and handlers never throw (errors are logged with their
  URL); they answer with plain responses. The PocketBase log gets only
  "session started" / "token handed over" / "token exchange refused" and the
  like with the provider name and an HTTP status, never a code, state, token,
  password or IP.
- **No IP address is stored.** Starting a session is limited to 10 an hour and
  30 a day per IP (in memory, like `logs/`), 200 an hour from anywhere, and 500
  live sessions; renewals to 60 an hour per IP.
- A reloaded callback cannot exchange the code twice; a code is useless after
  pickup or expiry; client secrets never leave the server. MAL's client id
  goes to the device (it is public; without a secret the device renews MAL
  tokens itself). A state cookie covers providers that drop `state`.
- The pages for the phone are tiny HTML with `no-store`, `no-referrer` and a
  CSP that allows no scripts.
- Config: `komahon-login.json` next to `pb_hooks/` (mode 0600), written by the
  deploy script from `config.env`. It is read on every request, so
  `deploy_login_relay.sh config` changes ids, secrets or the password forms
  without a restart.
- Test (isolated temp PocketBase, mock services, 73 checks: every service,
  PKCE, renewals, the password form and its limit, state cookie, reloads,
  cancel, refusals, limits, expiry, restart, nothing in the request log or
  databases): `timeout 240 python3 login/test_login_relay.py /path/to/pocketbase-0.30`.
  The app repository's `tools/manga-tests/relay_e2e.py` runs the same hooks
  against the app's real HTTP client and tracker code for all six services.
- Deploy: `login/deploy_login_relay.sh` (first install; refuses if the files
  exist), `… update`, `… config`, `… rollback`. Install and update stop
  PocketBase, tar `$PB_DIR` next to it, install and start it again.

### Registering the OAuth apps (once, by the server owner)

Use your own address for `https://your.server`. The redirect URL must match
exactly, including `https://` and no trailing slash:

    https://your.server/api/komahon/oauth/callback

Register only the services you want; the others show their manual login in
the app.

**AniList**

1. Sign in at <https://anilist.co>, open <https://anilist.co/settings/developer>
   and choose **Create New Client**.
2. Name: `KomaHon`. Redirect URL: the callback above. Save.
3. The client list now shows its **ID** (a number) and **Secret**. Put them
   into `config.env` as `ANILIST_CLIENT_ID` and `ANILIST_CLIENT_SECRET`.

**MyAnimeList**

1. Sign in at <https://myanimelist.net>, open <https://myanimelist.net/apiconfig>
   and choose **Create ID**.
2. Fill in the form:
   - App Name: `KomaHon`
   - App Type: **other** (no client secret: devices renew their tokens
     themselves. With "web" you get a secret; put it in `MAL_CLIENT_SECRET`
     and renewals then go through this server.)
   - App Description: `Updates manga reading progress from KomaHon, a manga app for e-readers.`
   - App Redirect URL: the callback above
   - Homepage URL: your server's address or the app's page
   - Commercial / Non-Commercial: Non-Commercial
   - Name / Company Name: your name
   - Purpose of Use: Hobbyist
3. Accept the API license agreement and submit. Open the new entry with **Edit**:
   copy its **Client ID** into `config.env` as `MAL_CLIENT_ID`.

**Shikimori**

1. Sign in at <https://shikimori.io>, open <https://shikimori.io/oauth/applications>
   and create a new application.
2. Name: `KomaHon` (put the same name into `SHIKIMORI_APP_NAME`; Shikimori wants
   it as the User-Agent). Redirect URI: the callback above. Scopes: tick
   **user_rates** only. Save.
3. The application page shows **Client ID** and **Client Secret**: put them into
   `SHIKIMORI_CLIENT_ID` and `SHIKIMORI_CLIENT_SECRET`.

**Bangumi**

1. Sign in at <https://bgm.tv>, open <https://bgm.tv/dev/app> and create an app
   (创建应用): name `KomaHon`, type 应用 (application), a short description.
2. Open the app's settings, set the callback URL (回调地址) to the callback
   above, and save.
3. Copy **App ID** and **App Secret** into `BANGUMI_CLIENT_ID` and
   `BANGUMI_CLIENT_SECRET`.

**Kitsu and MangaUpdates** need no registration: set `KITSU_PHONE_LOGIN=yes`
and/or `MANGAUPDATES_PHONE_LOGIN=yes` to show the login form on the phone.

**Deploy and point the app at it**

```sh
login/deploy_login_relay.sh                 # first time; later: update / config
curl -s -X POST -H 'Content-Type: application/json' -d '{"provider":"anilist"}' \
  https://your.server/api/komahon/login/start   # {"id":…,"code":"ABCD-EFGH",…}
```

Then add `login_url = "https://your.server/api/komahon/login"` to the app's
`buildconfig.local.lua` and copy that file next to the plugin on the device.
Without it the app shows only the manual logins. Trackers the server has not
set up fall back to the manual login in the app automatically.

## backup/: restore a backup from the phone

The app's restore screen offers *Upload from your phone*:

1. The e-reader makes a random 256-bit key and asks for a session:
   `POST /api/komahon/backup/start` → `{id, code, url, expires_in: 900, interval: 3, max_bytes}`.
   `id` (40 chars) is the e-reader's secret; it shows `url#k=<key>` as a QR code.
2. The phone opens `/api/komahon/backup/ABCDEFGH` (a page with a file picker;
   strict CSP, the script is `/api/komahon/backup/app.js`). The browser never
   sends the `#k=` part, so the server never sees the key. The page checks the
   file is gzip (Mihon backups are) and at most 20 MB, encrypts it with
   WebCrypto AES-256-GCM (the session code as additional data) and POSTs
   `KHB1:<iv>:<ciphertext>` as text. One upload per session.
3. The e-reader polls `POST /api/komahon/backup/poll {id}` until `uploaded`,
   downloads it with `GET /api/komahon/backup/fetch` (header `X-KomaHon-Session: <id>`),
   decrypts it, and calls `POST /api/komahon/backup/done {id}`, which deletes it.

- Uploads are files in `$PB_DIR/komahon-backups/` (0700; env
  `KOMAHON_BACKUP_DIR` overrides), named at random, never after the session.
  Sessions live in memory for 15 minutes; a cron job every minute deletes
  expired uploads and any file no session owns (e.g. after a restart).
- Limits: 10 sessions per IP per hour, 20 per day, 100 per hour overall, 50
  open sessions, 300 MB stored, 5 downloads per upload. No IP is stored;
  routes skip the request log and never throw; upload content is never logged.
- Config: none of its own. It reads `public_url` from the login relay's
  `komahon-login.json`, so deploy `login/` first.
- Test (isolated temp PocketBase, 35 checks: session, page and headers,
  upload format, one upload, fetch and delete, size cap, expiry, restart
  cleanup, limits, nothing in the request log or databases):
  `timeout 240 python3 backup/test_backup_drop.py /path/to/pocketbase-0.30`.
  The app repository's `tools/manga-tests/backup_e2e.py` runs the same hooks
  against the app's real HTTP client and decryption (`--wait-browser` checks
  the page's own WebCrypto code in a browser).
- Deploy: `backup/deploy_backup_drop.sh` (first install), `… update`,
  `… rollback`. The app finds it next to `login_url`
  (`…/api/komahon/backup`), or set `backup_url` in `buildconfig.local.lua`.

## suwayomi/: Suwayomi-Server for the app

Reference deployment: a Debian VPS with 2 GB RAM. The app's docs
(`SYNC.md`, `SUWAYOMI.md`, `docs/EXTENSION-API.md`) describe the setup.

- `suwayomi.service`: release tarball with bundled JRE in `/opt/suwayomi`,
  data in `/var/lib/suwayomi/data`, `-Xmx384m`, listens on 127.0.0.1:4567.
  Keep Suwayomi's own Basic auth on: only the gate and the timers below use
  that login.
- `suwayomi-public-gate` + `.service`: port 4569, the server's public front
  door (point the reverse proxy here, not at 4567). Anyone can read without
  a login; it allows the GraphQL reads the app uses, fetching from sources,
  installing and updating extensions, and cover/page images. It refuses
  everything that would change the server for everybody: settings,
  extension repositories, uninstalling, backups, source preferences, the
  web UI. Refused requests get 403 with a message the app shows. It also
  caps the request rate per client (generous, for the burst of installs a
  new user makes) and the number of requests Suwayomi works on at once.
  With `STATS_DIR` set it keeps anonymous daily counts: different clients
  (a hash with a salt that lives only in memory and changes daily; no
  address is stored), chapters opened, sources browsed, extensions
  installed, image traffic. `komahon-stats [days]` prints them by source.
  The admin site (`admin/`) matches the stored chapter ids to titles to show the most read manga;
  nothing beyond these counts is collected for it.
  With `STATS_TOKEN` set (in `/etc/komahon/gate.env`, mode 600) the same
  report is a web page at `/komahon/stats?k=<token>` (`&days=30` for more).
  `GET /komahon/v1/chapter/<id>/pages` gives the address of each page image
  on the source's own site (after the app fetched the chapter's pages) and
  the Referer that site expects. The app downloads pages from there first
  and from the server only when that fails, so most image traffic never
  touches the server. Pages behind a local proxy or private address (some
  extensions, e.g. Hitomi) come back as `null`.
  `GET /komahon/v1/covers?ids=1,2,3` does the same for covers, up to 100
  manga in one request: the app asks once per screen of covers and
  downloads each from its site, the server's thumbnail being the fallback.
  Both need Suwayomi on
  PostgreSQL (`server.databaseType = POSTGRESQL`; H2 cannot be read while
  Suwayomi runs) and `python3-psycopg2`; the gate reads the database login
  from `server.conf`, read-only. Needs `python3-graphql-core` (Debian package, 2.x).
  All readers reach the manga sites from the server's one address, so the
  gate keeps what Suwayomi asks of them small:
  - The answer to a fetch mutation is kept in memory and given to everybody
    who sends the same request: a source's popular or search page for 6
    hours, its latest page for 1, a manga's details for 24, its chapter
    list for 1 (a new chapter shows up within an hour), a chapter's page
    list for 1 (10 minutes for sites whose image addresses expire soon,
    `SHORT_PAGES`, default MangaDex), the extension list for 1. Readers
    asking at the same moment wait for the one request on its way. Errors
    and empty lists are not kept; changing read marks or the library
    forgets what is kept. At most `FETCH_CACHE_MB` (128) of memory, the
    least recently used going first; `0` turns it off.
  - Per source, at most 2 fetches a second (20 at once) and 5 images a
    second (60 at once) go on to Suwayomi, for all readers together; images
    are the pages and covers readers could not download themselves. More
    than that waits its turn for up to 20 seconds, then gets 503. This
    needs the database too (to tell a manga's source); without it only
    browsing and searching are limited.
  - `komahon-stats` lists per source what still reached the site through
    the server: fetches passed on and answered from memory, chapters
    opened, page images and covers the server fetched, requests refused.

  With `GATE_LOGIN=user:password` the gate is the front door of a server
  for one person instead (`selfhost/`): every request needs that login as
  HTTP Basic auth (the Suwayomi login of the app; 401 without it, and
  wrong tries are slowed down), and with it nothing is refused, so the
  owner changes repositories and settings and uninstalls extensions from
  the app. Page and cover addresses and the per-source limits work as
  above. More settings for a gate without systemd and Caddy around it:
  `LISTEN_HOST`; `JPEG_PROXY` (the gate answers `/jpeg/…` through the JPEG
  proxy itself, so one port is enough); `TRUST_FORWARDED=0` (ignore
  `X-Forwarded-For` when clients connect directly); and Suwayomi's login
  and database from `AUTH_USERNAME`, `AUTH_PASSWORD`, `DATABASE_URL`,
  `DATABASE_USERNAME`, `DATABASE_PASSWORD` instead of `server.conf`.
  Checks: `uv run --with graphql-core==2.3.2 python3 suwayomi/test_public_gate.py`.
- `suwayomi-jpeg-proxy` + `.service`: port 4568, mount it at `/jpeg/` on the
  same host (Caddy `handle_path /jpeg/*`); turns AVIF pages into JPEG. On a
  shared server set `UPSTREAM=http://127.0.0.1:4569` (a drop-in) so it goes
  through the gate too.
- `suwayomi-update-extensions` + `.service`/`.timer`: every 6 h, updates
  installed extensions to their newest version; reads the Basic auth login
  from `server.conf`. An extension is installed the first time somebody
  needs it, always at its newest version.
- `suwayomi-trim-extensions` + `.service`/`.timer`: daily, keeps installed
  extensions under `LIMIT_MB` (500). Over the limit, the least recently
  used ones go first (used = a manga from it was opened or refreshed); one
  used in the last `KEEP_DAYS` (7) days stays. `DRY_RUN=1` only prints.

Caddy for a shared server:

```caddy
suwayomi.example.org {
	encode gzip
	handle_path /jpeg/* {
		reverse_proxy 127.0.0.1:4568
	}
	handle {
		reverse_proxy 127.0.0.1:4569
	}
}
```

The web UI is not reachable from outside then; use it through SSH:
`ssh -L 4567:127.0.0.1:4567 your-server`, then open http://localhost:4567.

```sh
sudo apt install python3-graphql-core python3-psycopg2
# Suwayomi on PostgreSQL (before its first start, or it starts over empty):
sudo -u postgres psql -c "CREATE ROLE suwayomi LOGIN PASSWORD '<random>'" -c "CREATE DATABASE suwayomi OWNER suwayomi"
# server.conf: server.databaseType = POSTGRESQL, databaseUsername = "suwayomi", databasePassword = "<random>"
sudo install -m 755 suwayomi/suwayomi-public-gate suwayomi/komahon-stats suwayomi/suwayomi-jpeg-proxy suwayomi/suwayomi-update-extensions suwayomi/suwayomi-trim-extensions /usr/local/bin/
sudo install -m 644 suwayomi/*.service suwayomi/*.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now suwayomi suwayomi-public-gate suwayomi-jpeg-proxy suwayomi-update-extensions.timer suwayomi-trim-extensions.timer
```

## flaresolverr/: Cloudflare-protected sources, on demand

Some sources sit behind Cloudflare. Suwayomi can solve the challenge through
[FlareSolverr](https://github.com/FlareSolverr/FlareSolverr) (a Chrome), but Chrome
is too heavy to keep running on a 2 GB server. Here it only runs while it is used.

How it fits together:

- `komahon-flaresolverr-router` listens on `127.0.0.1:8191`, the address Suwayomi
  already uses (`server.flareSolverrUrl`). It tries the home server first (see
  below) and otherwise hands the request to the local, on-demand FlareSolverr.
- `flaresolverr.socket` listens on `127.0.0.1:8194` (the router's fallback). The
  first request starts `flaresolverr-proxy.service` (`systemd-socket-proxyd`),
  which starts `flaresolverr.service` on `127.0.0.1:8192` and waits until it listens
  (about 15 s, so the first request after a pause is slow).
- The proxy exits after 10 minutes without a connection (`--exit-idle-time`), and
  systemd then stops FlareSolverr (`StopWhenUnneeded`). One connection at a time.
- `flaresolverr.service`: own user `flaresolverr`, `MemoryHigh=600M`, `MemoryMax=700M`,
  `MemorySwapMax=400M`, hardened (no new privileges, read-only system, private /tmp).
- `flaresolverr-egress.nft` (loaded by `komahon-flaresolverr-egress.service`): Chrome
  opens arbitrary sites, so the `flaresolverr` user cannot reach private ranges, the
  server's own address, or other local services (only port 8192 and the ephemeral
  range Chrome and its driver use between themselves).
- `suwayomi/` egress: add `8191` to the loopback ports of the `suwayomi` user in
  `/etc/komahon/egress.nft` (only `ct state new`).

Install (as root):

```sh
useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin flaresolverr
curl -fLO https://github.com/FlareSolverr/FlareSolverr/releases/download/v3.5.2/flaresolverr_linux_x64.tar.gz
tar xzf flaresolverr_linux_x64.tar.gz -C /opt && chown -R root:root /opt/flaresolverr   # 750 MB
apt install --no-install-recommends xvfb xauth libatk1.0-0 libatk-bridge2.0-0 libcups2 \
  libxcomposite1 libxdamage1 libatspi2.0-0 libxrandr2 libxkbcommon0 libasound2 \
  libpango-1.0-0 libcairo2 libxfixes3 libdrm2
cp flaresolverr/flaresolverr*.service flaresolverr/komahon-flaresolverr-egress.service /etc/systemd/system/
cp flaresolverr/flaresolverr-egress.nft /etc/komahon/   # edit the server's own address in it
systemctl daemon-reload
systemctl enable --now komahon-flaresolverr-egress.service
# then the router and socket: sh flaresolverr/install-vps.sh '<public key>' (see the next section;
# without a home server, skip the key step and the home-server units, the router falls back at once)
# egress.nft: tcp dport { 4567, 5432, 8191 }, then: systemctl restart komahon-egress
# Suwayomi's own server.conf (in its data dir): server.flareSolverrEnabled = true, restart suwayomi
```

Test: `curl -X POST -H 'Content-Type: application/json' -d '{"cmd":"request.get","url":"https://nowsecure.nl","maxTimeout":60000}' http://127.0.0.1:8191/v1`.
The answer carries an `X-Solver-Route: home` or `local` header (use `curl -i`).
Measured on the 2 GB server: cold start to answer about 18 s, about 500 MB more RAM
at the peak while Chrome loads a page, back to normal after the idle exit.

### Solving at home, exiting through the server

Cloudflare binds its pass cookie to the address that solved the challenge, and
Suwayomi fetches from the server. So a spare machine at home (Debian with Docker)
can run the Chrome, as long as everything Chrome sends leaves through the server.

```
Suwayomi -> router :8191 --reverse SSH port :8193--> FlareSolverr (home, Docker)
                                                       | Chrome, SOCKS5 only
home tunnel container <== SSH (-D SOCKS) ==> server ---+--> manga site
```

- `home-server/`: two systemd units (system level, started at boot, restarted on
  failure). `komahon-solver-flaresolverr.service` runs FlareSolverr v3.5.2 in a Docker
  network created with `--internal` (no gateway): Chrome has no route to the internet
  and no DNS, so if the tunnel is down, requests fail instead of leaving from the home
  address. `komahon-solver-tunnel.service` runs a small `ssh` container on that network
  and on the default bridge: `-D` (SOCKS5, bound to the internal network only) is
  Chrome's only way out, `-R 127.0.0.1:8193:...` gives the server a way in
  (`ServerAliveInterval 15`, `ExitOnForwardFailure yes`). Nothing listens on the
  home machine's own addresses.
- The server user `solver` has no shell. Its key is `restrict,port-forwarding,
  permitlisten="127.0.0.1:8193"`, so the reverse port binds only to the server's
  loopback. `solver-egress.nft` (`komahon-solver-egress.service`) lets it open
  connections to the public internet only: no loopback services, no private ranges,
  not the server's own address.
- `komahon-flaresolverr-router` (stdlib Python, `DynamicUser`, loopback only)
  asks the home FlareSolverr `GET /` (2 s connect, 3 s read) before each request and
  falls back to the local one if that fails or the call breaks before an answer; a
  failed probe is remembered for 5 s. On the home route it adds
  `"proxy": {"url": "socks5://172.29.77.2:1080"}` and, for requests with a `session`,
  first sends `sessions.create` with the proxy (FlareSolverr ignores a request's
  `proxy` on a session that already runs). All other fields pass through.
  Environment: `HOME_PROXY_URL`, `HOME_PORT`, `LOCAL_PORT`, `PROBE_TIMEOUT`.

Install, home machine (as root; the address is the server's SSH address):

```sh
SOLVER_VPS_HOST=<server address> sh flaresolverr/home-server/install-home.sh
# prints the public key and the server's host key fingerprint; compare the latter with
# `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` on the server
```

Install, server (as root, key = the line printed above):

```sh
sh flaresolverr/install-vps.sh 'ssh-ed25519 AAAA... komahon-solver'
```

Check: `curl -si -X POST -H 'Content-Type: application/json' -d '{"cmd":"request.get","url":"https://api.ipify.org","maxTimeout":60000}' http://127.0.0.1:8191/v1`
returns `X-Solver-Route: home` and the server's address as the page content.

Turn the home route off: on the home machine `systemctl disable --now
komahon-solver-tunnel komahon-solver-flaresolverr` (the router then uses the local
FlareSolverr within a second; Suwayomi needs no change), or on the server remove the
key from `/var/lib/solver/.ssh/authorized_keys`. To remove the router entirely: stop
and disable it, set `ListenStream=127.0.0.1:8191` in `flaresolverr.socket` again.
Limit: a solve in progress when the tunnel drops is repeated on the local FlareSolverr.

## homecache/: optional image cache at home

A spare machine at home (an old laptop) can keep page images for the gate,
so pages read before are not fetched from the manga site again. It is
never required: when the machine is off, asleep or gone, the gate works as
before and loses at most one ~1 s timeout a minute.

- `komahon-home-cache` + `.service`: GET/HEAD/PUT `/<key>` on 127.0.0.1:4570
  with a shared token. A key is the sha256 of `<source id>\n<original image
  url>`, so keys survive a reset of Suwayomi's database. Files go to
  `/home/komahon-home-cache`; beyond `KOMAHON_HOME_CACHE_MAX_GB` (20) the
  least recently used go first. Stdlib Python.
- `komahon-home-cache-tunnel.service`: a reverse SSH tunnel from the home
  machine, so the server reaches the cache on its own 127.0.0.1:4570 and the
  home machine needs no open port. Restarts forever.
- `suwayomi/home_cache_client.py`, imported by the gate: `get(key)` returns
  the bytes or None; on a miss the gate fetches from Suwayomi as before and
  calls `put_async(key, data)`, so a miss never crosses the home upload
  twice. A lookup takes two round trips, so the client keeps the cache's key
  list (8 bytes a key, reloaded every 30 minutes) and asks only for keys the
  cache has: a miss costs nothing. After a failure it does not ask for 60 s.

On the home machine (Debian), with the token and
`KOMAHON_HOME_CACHE_TUNNEL_TARGET=root@suwayomi.example.org` filled in:

```sh
sudo useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin komahon-cache
sudo install -d -m 700 -o komahon-cache -g komahon-cache /home/komahon-home-cache
sudo install -d /etc/komahon
sudo install -m 600 homecache/home-cache.example.env /etc/komahon/home-cache.env   # token: openssl rand -hex 32
sudo install -m 755 homecache/komahon-home-cache /usr/local/bin/
sudo install -m 644 homecache/*.service /etc/systemd/system/
sudo ssh-keygen -t ed25519 -N '' -C komahon-home-cache-tunnel -f /etc/komahon/home-cache-tunnel-key
sudo chown komahon-cache: /etc/komahon/home-cache-tunnel-key /etc/komahon/home-cache-tunnel-key.pub
ssh-keyscan -t ed25519 suwayomi.example.org | sudo tee /etc/komahon/home-cache-known-hosts   # check the fingerprint
sudo systemctl daemon-reload && sudo systemctl enable --now komahon-home-cache komahon-home-cache-tunnel
```

On the server, the tunnel's key goes in `/root/.ssh/authorized_keys`,
limited to this one forward:

```
restrict,port-forwarding,permitlisten="127.0.0.1:4570",permitopen="127.0.0.1:4570",command="/bin/false" ssh-ed25519 AAAA... komahon-home-cache-tunnel
```

and `/etc/komahon/home-cache.env` (mode 600) holds
`KOMAHON_HOME_CACHE_URL=http://127.0.0.1:4570` and the same
`KOMAHON_HOME_CACHE_TOKEN`. The gate reads it with
`EnvironmentFile=-/etc/komahon/home-cache.env` and loads the client from
`/usr/local/lib/komahon/`. An empty URL, or no file, turns the cache off.
Another machine takes over by running the same two units with its own key.
`ClientAliveInterval 30` in the server's sshd_config frees the port within
a minute or two when a tunnel's machine disappears without closing it.

Checks (they start their own cache in a temp folder):
`python3 homecache/test_home_cache.py`.

## ops/: usage alert

`usage-alert` runs every 5 minutes (`usage-alert.timer`) and sends an ntfy
notification when CPU is more than 85% busy, less than 150 MB of memory is
free, outgoing traffic averages over 40 Mbit/s or passes 20 GB in a day, or
the disk is over 90% full; once more when it is back to normal, and at most
every 3 hours per kind. Thresholds and the ntfy topic go in
`/etc/komahon/usage-alert.env` (see `usage-alert.env.example`, mode 600).

```sh
sudo install -m 755 ops/usage-alert /usr/local/bin/komahon-usage-alert
sudo install -m 644 ops/usage-alert.service ops/usage-alert.timer /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now usage-alert.timer
```

### How much one server handles

Measured on the reference VPS (1 vCPU, 2 GB RAM): one chapter is about
6 MB and under 1 second of server CPU (Suwayomi plus the gate), so the CPU
alone allows a couple of thousand chapters an hour, on the order of 150
people reading at the same moment. Long before that, traffic and the
manga sites themselves set the limit: every chapter passes through the
server twice (in from the site, out to the reader), and many readers on
one server all reach the sites from one address, which some sites slow
down or block. Page images the app can download from the site itself
(about 80% in a first test: MangaFire, NHentai, MangaDex yes; Hitomi no)
skip the server, and so do covers. That leaves it lists, details and page
lists, of which the gate passes each on once an hour or less however many
readers ask, and never faster than a few a second per source.

History: `login/` and `backup/` added 2026-11-29; `logs/` started in a separate website backend (2026-11-29);
`suwayomi/` moved here from the app repository's `tools/suwayomi-vps/`.

## admin/: admin site

A small web app for the server owner: login page, charts of the anonymous
daily counts (readers, chapters, images, traffic, list requests per source,
extension installs, most read manga with covers), and controls for the shared
Suwayomi (install, update and remove extensions, extension repositories,
service status, run the update/trim jobs, restart Suwayomi). Python standard
library plus `python3-bcrypt`; about 30 MB of RAM.

- `komahon_admin.py` + `kh_charts.py` + `kh_data.py` + `static/`: the service,
  copied to `/opt/komahon-admin/`. Charts are inline SVG drawn on the server.
- `komahon-admin.service`: own user `komahon-admin` (member of the group that
  can read the Suwayomi login copy), hardened (no new privileges, read-only
  file system, private tmp, no capabilities).
- Settings in `/etc/komahon/admin.env`, see `config.example.env`. The bcrypt
  password hash (for example from `caddy hash-password`) goes in
  `/etc/komahon/admin-hash`, `root:komahon-admin` mode 640.
- Login: one user, password checked with bcrypt, a random 12 hour session
  cookie (`HttpOnly`, `Secure`, `SameSite=Strict`), a CSRF token on every
  POST, 5 failed logins per address in 10 minutes lock that address, and
  every failure anywhere slows all login answers a little.
- Jobs: under `NoNewPrivileges` the site cannot use sudo, so it creates an
  empty file in `/run/komahon-triggers/` (`komahon-admin.tmpfiles`);
  `komahon-admin-trigger.path` starts `komahon-admin-trigger`, a root script
  that knows exactly three jobs (update extensions, trim extensions, restart
  Suwayomi) and ignores everything else.
- `Caddyfile.example`: the reverse proxy block, plus an optional second host
  that shows Suwayomi's own web UI behind the same login (`forward_auth` to
  `/auth`; Caddy adds Suwayomi's Basic login from `SUWAYOMI_BASIC`, set in a
  root-only file loaded by `caddy-suwayomi-ui.dropin.conf`, never in the
  Caddyfile).
- A "list request" in the charts is one page of results of a source, not a
  person: scrolling, searching and changing a filter each count.
