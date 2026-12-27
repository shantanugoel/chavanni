# Update or switch

**Your data is safe.** It's kept apart from the app, so updating, switching or removing Chavanni doesn't delete it. Chavanni also saves a backup before it changes your data for a new version.

When a new version is out, **Summary** says so and shows the steps for your computer.

- [Update the Mac or Linux app](#update-the-mac-or-linux-app)
- [Update Docker](#update-docker)
- [Update a source install](#update-a-source-install)
- [Switch to another way of installing](#switch-to-another-way-of-installing)

## Update the Mac or Linux app

**On a Mac,** click the Chavanni icon in the menu bar and choose **Check for updates…**, then **Update and restart**. Chavanni closes and opens again by itself.

**On Linux,** or on a Mac with 0.5.0 or older:

1. **Quit Chavanni** from its icon in the menu bar (Mac) or system tray (Linux). Closing the browser tab isn't enough.
2. **Download the new version** from the [latest release](https://github.com/shantanugoel/chavanni/releases/latest).
3. **Install it over the old one:**
   - **Mac:** open the file, drag Chavanni to Applications and choose **Replace**.
   - **Ubuntu, Debian or Linux Mint:** double-click the `.deb` file.
   - **Other Linux:** extract the `.tar.gz` file and run `./install.sh`.
4. **Open Chavanni.**

## Update Docker

1. **First time only:** in the folder that has `docker-compose.yml`, open the `.env` file. Make sure it has this line, without a `#` in front:

   ```bash
   CHAVANNI_IMAGE=ghcr.io/shantanugoel/chavanni:latest
   ```

   Without it, the next step keeps the version you have.
2. **Open a terminal in that folder** and run:

   ```bash
   docker compose pull
   docker compose up -d
   ```

If you'd rather build the image yourself, leave that line out, and run `git pull --ff-only` and `docker compose up -d --build` instead.

## Update a source install

1. **Stop Chavanni** with Ctrl+C.
2. **In the `chavanni` folder, run `git status`.** The first line says what you have:
   - **`On branch main`** (most people). Run:

     ```bash
     git pull --ff-only
     ```

   - **`HEAD detached at v…`** (a release). Run:

     ```bash
     git fetch
     git checkout "$(git describe --tags --abbrev=0 --exclude '*-*' origin/main)"
     ```

3. **Build and start it:**

   ```bash
   uv sync --python 3.12
   pnpm --dir frontend install --frozen-lockfile && pnpm --dir frontend build
   uv run chavanni start
   ```

**If you use systemd,** stop it with `systemctl --user stop chavanni-web chavanni-scheduler` instead of Ctrl+C. Instead of the last line, run `systemctl --user start chavanni-web chavanni-scheduler`.

## Switch to another way of installing

For example, from Docker to the Mac app. On the same computer, the new install finds your data by itself. To move to another computer, use an [encrypted full backup](operations.md#encrypted-full-backup-and-recovery).

1. **Check that you can switch now.** The latest release opens data from any older version. But if you have a source install and `git status` says `On branch main`, wait for the next release: the current one may not open your data, even if it shows the same version number.
2. **Stop and remove the old install.** Never run two at once.

   | You have | Do this |
   | --- | --- |
   | Mac app | Turn off **Start at login**, quit, then drag Chavanni to the Trash |
   | Linux `.deb` | Turn off **Start at login**, quit, then run `sudo apt remove chavanni` |
   | Linux `.tar.gz` | Quit, then run `~/.local/opt/chavanni/uninstall.sh` |
   | Docker | Run `docker compose down` |
   | Source | Press Ctrl+C |
   | Source with systemd | Run `systemctl --user disable --now chavanni-web chavanni-scheduler` |

3. **Install the latest release** by following [Getting started](getting-started.md).

### After you switch

- **Signing in:** the app signs you in by itself. Docker asks for a one-time token: run `docker compose exec web chavanni auth bootstrap`, paste the token and create a passkey.
- **Start at login:** turn it on again in the new app.
- **AI apps and connected apps:** set them up again from **Settings → Connected apps & AI**.
- **Second backup folder:** Docker can't see it until you [add it to Docker](operations.md#second-backup-folder).
- **Docker on Linux:** if it can't write to your data folder, [set your user ID](getting-started.md#host-uidgid).

### If you chose your own data folders

The app looks for your data in two folders: `~/.local/share/chavanni` and `~/.config/chavanni`. If you told Docker or a source install to use others, stop Chavanni before you open the app, then:

1. If either of those folders is already there, rename it. Don't mix old and new files.
2. Move your data folder so that it becomes `~/.local/share/chavanni`.
3. Move your config folder so that it becomes `~/.config/chavanni`. It holds the key to your saved passwords, so don't leave it behind.

## Go back to an older version

An older version can't open your data after an update has changed it. You need the backup from before the update, and **you lose anything you added since**.

- **Docker or source:** install the older version, then [restore with the command line](operations.md#restoring-a-local-backup). In `backups/pre-migration/` in your data folder, pick the backup made from the old version's database number, which is the first number in its name. For 0.6.0 that is 9, as in `chavanni-v9-to-v14-….db`; if there are several, take the newest of them. Don't just take the newest file: an interrupted update can leave one the old version refuses.
- **Mac or Linux app:** the app can't do this yet. [Open an issue](https://github.com/shantanugoel/chavanni/issues) if an update causes you trouble.

## How database upgrades work

This part is for people who use the command line.

- **What upgrades the database:** `chavanni migrate` and the services that keep running (`start`, `web`, `scheduler`, `mcp`). Other commands refuse an out-of-date database and leave it as it is.
- **In scripts,** use `chavanni migrate --yes`. Without `--yes` it asks first.
- **Backups** go to `backups/pre-migration/` in the data folder. If only the app version changed, `chavanni start` and the apps save one in `backups/pre-upgrade/`.
- **If a step fails,** that step is undone and the message names the backup.
