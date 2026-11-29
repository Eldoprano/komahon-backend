# KomaHon backend

Server-side pieces for [KomaHon](https://github.com/Eldoprano/KomaHon), the
Mihon-style manga app for KOReader. Everything here is optional: the app
works offline with its bundled sources. Each part is independent.

| folder | what | runs as |
|---|---|---|
| `logs/` | *Send logs* endpoint: devices upload a redacted crash log, get a short code (`KH-7Q4M`); only the server owner can read it | PocketBase JS hooks + migration |
| `suwayomi/` | Suwayomi-Server units (any Mihon extension, for the app's Suwayomi bridge), AVIF→JPEG proxy for e-readers, a timer that updates installed extensions | systemd units, small scripts |

The static *extension server* (Lua sources with update notices) is built from
the plugin's own sources, so its builder stays in the app repository
(`tools/build_extension_repo.py`, see `EXTENSION-SERVER.md` there).

## Your own server

Server names are never committed. Copy the example config and fill it in:

```sh
cp config.example.env config.env    # SSH host, PocketBase dir and unit, public URL
```

In the app, point a build at your server in
`plugins/mangalibrary.koplugin/buildconfig.local.lua`:

```lua
return { log_url = "https://your.server/api/hub/public/logs" }
```

## logs/: device logs

Three files go into an existing PocketBase (0.30): `pb_hooks/hub_logs.js`,
`pb_hooks/hub_logs.pb.js`, `pb_migrations/1790400000_device_logs.js`.

- `POST /api/hub/public/logs` body `{app, version, device, info, log}` →
  `{code, expires}`. Codes look like `KH-7Q4M` (no 0/O/1/I/L).
- Limits: body 1 MB, log trimmed to its last 600 KB, info 16 KB, 300 MB for
  all logs together. Per IP (only a sha256 is stored): 6 an hour, 20 a day,
  plus a PocketBase rate-limit rule (10 an hour for guests). PocketBase must
  trust the reverse proxy's `X-Forwarded-For` (Settings → Trusted proxy), or
  every upload counts as the proxy's IP.
- The server masks `Authorization`/`Cookie` lines, bearer tokens,
  `?token=`-style values and `user:pass@` again; the app already did.
- Reading is owner-only. The `device_logs` collection has every rule null.
  `GET /api/hub/logs/{code}` (text; `?format=json`) and `GET /api/hub/logs`
  (newest 100, no log text) need a superuser `Authorization` header, or the
  sign-in cookie of a hub page on the same PocketBase (its `hub_lib.js`,
  when present). The PocketBase dashboard shows the collection too.
- Cron `hub_logs_cleanup` (hourly) deletes logs older than 30 days.
- Test (isolated temp data dir, 32 checks, includes migration rollback):
  `timeout 120 python3 logs/test_device_logs.py /path/to/pocketbase-0.30 [HUB_HOOKS_DIR]`
- Deploy: `logs/deploy_device_logs.sh` (first install; refuses if the files
  exist), `… update` (hook files only), `… rollback`. Each run stops
  PocketBase, tars `$PB_DIR` next to it, installs and starts it again.

## suwayomi/: Suwayomi-Server for the app

Reference deployment: a Debian VPS with 2 GB RAM. The app's docs
(`SYNC.md`, `SUWAYOMI.md`, `docs/EXTENSION-API.md`) describe the setup.

- `suwayomi.service`: release tarball with bundled JRE in `/opt/suwayomi`,
  data in `/var/lib/suwayomi/data`, `-Xmx384m`, listens on 127.0.0.1:4567
  behind a reverse proxy with Basic auth.
- `suwayomi-jpeg-proxy` + `.service`: port 4568, mount it at `/jpeg/` on the
  same host (Caddy `handle_path /jpeg/*`); turns AVIF pages into JPEG.
- `suwayomi-update-extensions` + `.service`/`.timer`: every 6 h, updates
  installed extensions; reads the Basic auth login from `server.conf`.

```sh
sudo install -m 755 suwayomi/suwayomi-jpeg-proxy suwayomi/suwayomi-update-extensions /usr/local/bin/
sudo install -m 644 suwayomi/*.service suwayomi/*.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now suwayomi suwayomi-jpeg-proxy suwayomi-update-extensions.timer
```

History: `logs/` started in the author's website backend (2026-11-29);
`suwayomi/` moved here from the app repository's `tools/suwayomi-vps/`.
