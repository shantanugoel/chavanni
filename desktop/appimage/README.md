# Chavanni AppImage (x86_64)

This experimental fork package reuses the Linux desktop bundle, including the
compiled frontend, Python 3.12 and its locked dependencies, and GTK launcher.
It does not need a system Python, Node.js, or an installation step at runtime.
It still uses the host GTK 3/GLib, standard C/C++ runtime, `xdg-open`, and a
browser (AppIndicator is optional for tray integration). FUSE is optional
when using extract-and-run. Build on Ubuntu 22.04 for the same glibc baseline
as the upstream Linux desktop packages.

## Run

Download the AppImage and SHA256SUMS.txt from this fork's AppImage workflow
artifact, extract the artifact ZIP, then:

```sh
sha256sum -c SHA256SUMS.txt
chmod +x Chavanni-*-linux-x86_64.AppImage
./Chavanni-*-linux-x86_64.AppImage
```

On systems without working FUSE, launch with `--appimage-extract-and-run`.
For CachyOS/Arch, install `gtk3`, `xdg-utils` and (if needed) `fuse2` using
pacman. This package uses the system GTK and is not guaranteed to run on every
Linux distribution.

The existing tray/control window and default browser are used. Keep the file
at a stable path if you enable **Start at login**; toggle it off and on after
moving the file. The app uses the same data and config locations as other
Chavanni installs. Quit any running Chavanni before switching packages.
The upstream desktop update notification is disabled because it advertises
other package formats. To update, quit, replace the AppImage with a verified
new one (at the same path if autostart is enabled), and launch it. Removing the
AppImage does not remove your data; disable Start at login before deleting it.

## Build

On Linux x86_64 with the upstream Linux build dependencies (GTK 3 development
headers, compiler, pkg-config, librsvg, desktop-file-utils, uv, Node 24 and
pnpm 12), plus curl and standard GNU utilities:

```sh
desktop/appimage/build.sh
```

Use `--reuse-bundle` only with a trusted tarball built from **this checkout**;
older bundles do not contain the launcher autostart fix. Outputs are in
`dist/appimage/`. The build verifies pinned AppImage tooling checksums.

To smoke-test without touching your actual portfolio:

```sh
scratch=$(mktemp -d)
CHAVANNI_DATA_DIR="$scratch/data" CHAVANNI_CONFIG_DIR="$scratch/config" \
  ./dist/appimage/Chavanni-*-linux-x86_64.AppImage --appimage-extract-and-run --cli desktop-helper paths
rm -rf "$scratch"
```

The workflow checks the packaged CLI and checksum but does not replace testing
GUI startup, tray integration, and start-at-login on a real desktop.
