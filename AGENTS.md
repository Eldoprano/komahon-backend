# Notes for coding agents

Read README.md first.

- **No server names in git.** Use `config.env` (untracked; template
  `config.example.env`) and example.org in docs, tests and commit messages.
  The app side is `buildconfig.local.lua` in the plugin folder.
- **Shared server.** The PocketBase these hooks run in also serves other
  sites, and the same machine runs a SyncYomi server with a user's real
  manga library: never touch SyncYomi or its data. Restart only
  `$PB_SERVICE` (or the Suwayomi units when changing them).
- **Ask before deploying.** Deploy scripts back up `$PB_DIR` first; keep it
  that way. Add new migrations; never edit applied ones
  (`1790400000_device_logs.js` and `1790500000_device_logs_no_ip.js` are
  applied once deployed).
- **No IP addresses stored**, hashed or not, in records or PocketBase's
  request log: limits stay in memory, upload refusals are plain responses.
- **Logs are private.** Never make `device_logs` rules non-null, never print
  a stored log's content in chat beyond what is needed, never commit logs.
- **Tests run against an isolated temp PocketBase** (`logs/test_device_logs.py`),
  never the live one. They stream `PASS` lines and checkpoint to
  `*-results.json` (untracked).
- No Modal, no volumes.
