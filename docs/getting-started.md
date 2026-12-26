# Getting started

Chavanni runs on macOS and Linux. For most people on a personal computer, the **Desktop app** (signed DMG on Mac, `.deb` or `.tar.gz` on Linux) is the easiest way to start — no terminal or developer tools required. Developers and server operators can also use a direct source install (`uv` + `pnpm`) or Docker Compose (`web` + `scheduler`). No paid APIs or external accounts are needed.

## Desktop app (Mac & Linux)

Already have Chavanni? See [Update or switch](updating.md).

Download the [latest release](https://github.com/shantanugoel/chavanni/releases/latest) (checksums are published in `SHA256SUMS.txt`).

### macOS (Apple silicon, macOS 13+)

1. Download `Chavanni-<version>-macos-arm64.dmg` from GitHub Releases.
2. Open the DMG and drag **Chavanni.app** into **Applications**.
3. Open **Chavanni** from Applications (the app is signed and notarized with Apple).

Chavanni opens your normal web browser already signed in. A menu bar icon stays running with quick actions for **Open Chavanni**, **Back up now**, **Start at login**, update notifications, **Open Data Folder**, and **Quit**.

- **Uninstalling:** quit Chavanni and drag `Chavanni.app` to the Trash. Your portfolio database, backups, and settings stay untouched in `~/.local/share/chavanni` and `~/.config/chavanni`.
- **Architecture note:** Intel Macs are not supported by the packaged DMG (use a direct source install instead).

### Linux (x86_64)

- **Ubuntu 22.04+, Debian, Linux Mint (`.deb`):** download `Chavanni-<version>-linux-x86_64.deb` and double-click it to install graphically (or run `sudo apt install ./Chavanni-<version>-linux-x86_64.deb`).
- **Other Linux distributions (portable `.tar.gz`):** download and extract `Chavanni-<version>-linux-x86_64.tar.gz`, then run `./install.sh` (installs under `~/.local/opt/chavanni` without sudo).

Open **Chavanni** from your applications menu. It opens your default web browser already signed in and adds a system tray icon (or a compact control window when your desktop environment has no tray host).

- **Uninstalling:** remove the `chavanni` package (or run `~/.local/opt/chavanni/uninstall.sh` for the portable install). Uninstalling leaves `~/.local/share/chavanni` and `~/.config/chavanni` untouched and reminds you where they are.

### Good to know (desktop limits)

- **Background jobs need the app running:** price updates, alerts, and email imports only run while your computer is on and Chavanni is open; missed jobs catch up once on the next start.
- **Single-computer access:** accessing Chavanni from a phone or another computer requires a server setup (`chavanni web`, Docker Compose, or systemd below).
- **Back up off the machine:** a lost or broken computer means lost data — configure a second backup folder (such as an external drive or synced folder) in **Settings → Sync & Backups** and set a passphrase for it. Copies are then encrypted and include your master key, `config.toml`, and saved statements.

## Requirements (source & Docker installs)

- `git`
- Direct install: [`uv`](https://docs.astral.sh/uv/) (Python 3.12 is provisioned automatically), Node.js 24+, and [`pnpm`](https://pnpm.io/installation)
- Docker install: Docker Engine with Compose v2, plus Caddy or another TLS reverse proxy for network access

## Direct install

```bash
git clone https://github.com/shantanugoel/chavanni.git
cd chavanni
git checkout "$(git describe --tags --abbrev=0 --exclude '*-*')"
uv sync --python 3.12
pnpm --dir frontend install --frozen-lockfile
pnpm --dir frontend build
uv run chavanni start
```

The third line picks the latest release. `chavanni start` creates or upgrades the database, runs the web app and scheduler together, and opens `http://chavanni.localhost:8765` in your browser already signed in — no separate `migrate`, `auth bootstrap`, `CHAVANNI_COOKIE_SECURE=0`, or `chavanni scheduler` command is needed.

- If port 8765 is busy, `chavanni start` takes the next free one, from 8766 to 8774, and then any free port.
- Running `chavanni start` again while an instance is already running opens that existing instance in your browser.
- Passkeys are optional in local mode and can be added any time under **Settings → Security & Secrets**.
- Stop with Ctrl+C.

For headless servers or always-on deployments, use `chavanni web` (with `chavanni auth bootstrap` and `chavanni scheduler`), Docker Compose, or native systemd below:

```bash
uv run chavanni migrate
uv run chavanni auth bootstrap   # 15-minute, single-use registration token
CHAVANNI_COOKIE_SECURE=0 uv run chavanni web --host 127.0.0.1 --port 8765
```

When using `chavanni web`, open `http://localhost:8765` (use `localhost`, not an IP address; WebAuthn rejects IP addresses as relying parties), paste the bootstrap token, create a passkey, and save the recovery key shown once. `CHAVANNI_COOKIE_SECURE=0` is only for local plain HTTP; leave the default Secure cookie for HTTPS deployments.

Data defaults to `~/.local/share/chavanni` (`CHAVANNI_DATA_DIR`) and config to `~/.config/chavanni` (`CHAVANNI_CONFIG_DIR`). Set both before every command if you move them.

To seed a made-up portfolio from the CLI:

```bash
uv run chavanni seed-demo
```

This writes into your **real** ledger. Prefer **Explore with sample data** on the first screen unless the data folder is disposable.

## Docker Compose

```bash
git clone https://github.com/shantanugoel/chavanni.git
cd chavanni
mkdir -p ~/.local/share/chavanni ~/.config/chavanni
cp .env.example .env
# Set CHAVANNI_HOSTNAME, CHAVANNI_RP_ID and CHAVANNI_ORIGIN to your HTTPS domain.
docker compose up -d
docker compose exec web chavanni auth bootstrap
```

Open your configured domain and paste the token. The `web` and `scheduler` services share the same image and host bind mounts; start only the web app with `docker compose up -d web`.

`.env.example` uses the published image, `ghcr.io/shantanugoel/chavanni:latest` (`linux/amd64` and `linux/arm64`). It never updates by itself; see [Update or switch](updating.md#update-docker). Each release is also tagged with its version. To build the image yourself, comment out `CHAVANNI_IMAGE` in `.env` and run `docker compose up -d --build`.

### Local HTTP trial

For a local plain-HTTP trial without Caddy, set:

```bash
CHAVANNI_HOSTNAME=localhost
CHAVANNI_RP_ID=localhost
CHAVANNI_ORIGIN=http://localhost:8765
CHAVANNI_COOKIE_SECURE=0
```

Then run `docker compose up -d` and open `http://localhost:8765`.

### Host UID/GID

Compose reads `.env` as plain values. If your host user is not UID/GID 1000, add your IDs so bind mounts are writable:

```bash
echo "CHAVANNI_UID=$(id -u)" >> .env
echo "CHAVANNI_GID=$(id -g)" >> .env
```

For rootless Docker or Podman, use `CHAVANNI_UID=0` and `CHAVANNI_GID=0`.

## First run and sample data

An empty installation starts with two choices:

- **Import statements** — recommended for your own portfolio. Use a **detailed** CAMS/KFintech/MFCentral CAS (MFCentral Detailed CAS covers 1 Jan 2023 onwards) with folio dates and transactions; a summary CAS lacks dates and prices.
- **Explore with sample data** — opens a made-up household portfolio with a permanent **Sample data** banner and a one-click **Leave** button. It holds every kind of asset Chavanni tracks, US shares with dividends and Schedule FA figures, splits, demergers, gifts and transfers, and sales taxed in different ways. Trades, a bonus and a correction wait in the Inbox for you to approve, reject and undo, one balance doesn't match in **Reconcile**, and plugin cards and alerts show what those look like.

Sample data lives under `<data_dir>/sample/` with its own database, imports, backups, locks, and master key. Leaving deletes only that folder. While sample mode is active, writes, jobs, backups, and exports stay in the sample folder and feeds do not run.

CLI and MCP default to real data and print the data source; pass `--sample` to use sample data. Auth and MCP tokens always belong to the real installation.

## HTTPS, hostname and passkeys

Passkeys bind to a site address, and WebAuthn requires `localhost` or a domain name — never an IP.

1. Give the host a permanent DNS name (for example `chavanni.home.example.com`) reachable from your browser.
2. Configure the address:
   - `CHAVANNI_HOSTNAME` — hostname, e.g. `chavanni.home.example.com`
   - `CHAVANNI_RP_ID` — same bare hostname, no scheme or port
   - `CHAVANNI_ORIGIN` — `https://` plus the hostname
   - `CHAVANNI_COOKIE_SECURE=1` — default Secure `__Host-` cookie
3. Terminate HTTPS on port 443 and forward to `127.0.0.1:8765`. `deploy/Caddyfile` is a Caddy example using Cloudflare DNS-01 so TLS is issued without proxying LAN traffic through the cloud. It needs a Caddy build with the Cloudflare DNS module and a `CLOUDFLARE_API_TOKEN` with DNS edit rights.
4. Open the HTTPS URL, register a passkey with the bootstrap token, and save the recovery key.
5. After a hostname change or restore at a different address, sign in with the recovery key under **Settings → Security & Secrets**, or run `chavanni auth create-session` (Docker: `docker compose exec web chavanni auth create-session`), open the link it prints and register a new passkey.

Never expose plain HTTP on a network without a TLS proxy.

## Native systemd

`deploy/` also provides `deploy/Caddyfile` and systemd user units for `chavanni-web.service` and `chavanni-scheduler.service`.

```bash
mkdir -p ~/.local/bin ~/.config/systemd/user
ln -sf "$PWD/.venv/bin/chavanni" ~/.local/bin/chavanni
cp deploy/systemd/chavanni-web.service deploy/systemd/chavanni-scheduler.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now chavanni-web.service chavanni-scheduler.service
loginctl enable-linger "$USER"   # keep running while logged out
```

Both units read optional `KEY=value` lines from `~/.config/chavanni/chavanni.env`. Job times come from **Settings → Sync & Backups** and need no restart. To use another `chavanni` binary, override `ExecStart` with `systemctl --user edit <unit>`.

Earlier releases shipped separate `chavanni-{sync-nav,sync-bhavcopy,sync-mf-portfolios,backup}.{service,timer}` units. They ignore Settings and would double-run jobs. Remove them before using the scheduler:

```bash
systemctl --user disable --now chavanni-sync-nav.timer chavanni-sync-bhavcopy.timer \
  chavanni-sync-mf-portfolios.timer chavanni-backup.timer
rm -f ~/.config/systemd/user/chavanni-{sync-nav,sync-bhavcopy,sync-mf-portfolios,backup}.{service,timer}
systemctl --user daemon-reload
```

## Update or switch

To update, or to move between the app, Docker and a source install, see [Update or switch](updating.md).
