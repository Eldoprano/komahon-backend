# A KomaHon server of your own

One command starts everything KomaHon needs to browse, read and download
without the shared KomaHon server: Suwayomi (it runs the Mihon extensions),
its PostgreSQL database, the gate the Kobo talks to, and the AVIF to JPEG
converter. It runs in Docker on any machine that stays on: a home server, a
Raspberry Pi 4 or 5 (64-bit system), an old laptop, a small VPS.

The server only runs the extensions. Your library, read chapters and
downloads stay on the Kobo.

## What you need

- Docker with the Compose plugin
  ([install Docker](https://docs.docker.com/engine/install/)).
- About 3 GB of disk and 1 GB of free memory.
- The Kobo must be able to reach the machine: the same home network is
  enough.

## Start it

```sh
git clone https://github.com/Eldoprano/komahon-backend
cd komahon-backend/selfhost
./setup.sh
```

The first run downloads the images and takes a few minutes. It ends with:

```
KomaHon server
  Address   http://192.168.1.20:4569
  Username  komahon
  Password  (generated)
```

`./setup.sh show` prints this again.

The login is generated on the first run and kept in `.env`, next to
`compose.yaml`. The server takes no request without it. Extensions come
from the [Keiyoushi](https://keiyoushi.github.io/) repository; add more in
KomaHon under **Browse → Extensions → Extension repos**, or in `EXTENSION_STORES` in
`.env` before the first start.

## Point the Kobo at it

`setup.sh` also writes `mangalibrary-config.json` with the address and
login. Connect the Kobo by USB, copy that file to the top folder of the
Kobo, eject, and open KomaHon with Wi-Fi on: it shows what the file sets and
asks before applying. Delete the file from the Kobo afterwards; it holds the
password.

The file is written again on every run. To add more to it (a Mihon backup
to restore, SyncYomi, tracker tokens), work on a copy; the fields are in
`tools/config-template.json` of the [app](https://github.com/Eldoprano/KomaHon).

By hand instead: **Settings → Suwayomi server** in KomaHon, then type the
address, username and password, and tap **Test connection and load
sources**.

## Which address

- **Home network** (the default): `http://<this machine's address>:4569`,
  as printed. Give the machine a fixed address in your router, or the Kobo
  loses the server when the address changes.
- **Tailscale or another VPN**, when the Kobo is on it too: put the
  machine's name there into `.env` as `KOMAHON_URL=http://machine.example.ts.net:4569`.
- **A domain with HTTPS**, for a VPS or for reading away from home. Plain
  `http://` over the internet would send the password readable, so put
  [Caddy](https://caddyserver.com/) in front, which gets the certificate
  by itself:

  ```caddy
  komahon.example.org {
  	reverse_proxy 127.0.0.1:4569
  }
  ```

  and in `.env`:

  ```sh
  KOMAHON_URL=https://komahon.example.org
  KOMAHON_BIND=127.0.0.1
  TRUST_FORWARDED=1
  ```

After a change to `.env`, run `./setup.sh` again and copy the new
`mangalibrary-config.json` to the Kobo.

## Update

```sh
cd komahon-backend
git pull
selfhost/setup.sh
```

This gets the newest Suwayomi, rebuilds the gate and restarts what changed.
`.env` and the data stay. Extensions are updated from KomaHon (**Browse →
Extensions**).

## Good to know

- Suwayomi's own web page is at `http://127.0.0.1:4567` on the machine
  itself, with the same login. From another computer:
  `ssh -L 4567:127.0.0.1:4567 your-server`, then open that address.
- State: the Docker volumes `komahon_db` and `komahon_suwayomi`. Stop with
  `docker compose down`; `docker compose down -v` also deletes them.
- *Send logs*, the trackers' phone login and *Upload from your phone* are
  separate small services (`logs/`, `login/`, `backup/` in this repository).
  KomaHon keeps using the public ones for them whichever Suwayomi server it
  reads from, so there is nothing to set up. To run those yourself too, see
  "Your own server" in the main README.
- What runs: `compose.yaml`. The gate is `suwayomi/suwayomi-public-gate`
  with `GATE_LOGIN` set: with the login everything the app can ask for is
  allowed, without it nothing is.
