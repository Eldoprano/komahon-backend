# Notes for coding agents

Read README.md first.

- **No server names in git.** Use `config.env` (untracked; template
  `config.example.env`) and example.org in docs, tests and commit messages.
  The app side is `buildconfig.local.lua` in the plugin folder.
- **Shared server.** The PocketBase these hooks run in also serves other
  sites, and the same machine may run other services (for example a SyncYomi
  server holding real user data): never touch them or their data. Restart only
  `$PB_SERVICE` (or the Suwayomi units when changing them).
- **Ask before deploying.** Deploy scripts back up `$PB_DIR` first; keep it
  that way. Add new migrations; never edit applied ones
  (`1790400000_device_logs.js` and `1790500000_device_logs_no_ip.js` are
  applied once deployed).
- **No IP addresses stored**, hashed or not, in records or PocketBase's
  request log: limits stay in memory, upload refusals are plain responses.
- **Login relay (`login/`) keeps tokens in memory only**, never in a
  collection, file or log line; its routes skip the request log and never
  throw. Passwords typed into its Kitsu / MangaUpdates form go to that
  service once and are never stored, logged or put into an error message. The OAuth secrets live in `config.env` and, on the server,
  `$PB_DIR/komahon-login.json` (0600): never print them or commit them.
- **Backup drop (`backup/`) stores only ciphertext**, for at most 15
  minutes; the key stays in the QR code's URL fragment. Never log upload
  content or session ids, and never add a way to read uploads besides the
  e-reader's fetch.
- **Logs are private.** Never make `device_logs` rules non-null, never print
  a stored log's content in chat beyond what is needed, never commit logs.
- **Tests run against an isolated temp PocketBase** (`logs/test_device_logs.py`,
  `login/test_login_relay.py`, `backup/test_backup_drop.py`),
  never the live one. They stream `PASS` lines and checkpoint to
  `*-results.json` (untracked).
- **`selfhost/`** is the Docker Compose setup for one person's server.
  `setup.sh` writes `selfhost/.env` and `selfhost/mangalibrary-config.json`
  (a login; untracked, never print them). To try it next to a running one:
  `COMPOSE_PROJECT_NAME=komahon-test KOMAHON_BIND=127.0.0.1 KOMAHON_PORT=45690 SUWAYOMI_PORT=45670 selfhost/setup.sh`,
  and afterwards `docker compose -p komahon-test down -v --rmi all` (the
  images take about 3 GB). The shared server keeps running the systemd
  units; `GATE_LOGIN` is never set there.
- No Modal, no volumes.
