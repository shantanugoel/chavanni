# Arch Linux package (x86_64)

Run as a regular user on Arch Linux with base-devel, gtk3, librsvg,
desktop-file-utils, xdg-utils, hicolor-icon-theme, uv, Node.js 24 and pnpm 12.
The optional libappindicator package enables tray integration.

```bash
desktop/arch/build.sh
pacman -Qip dist/arch/chavanni-*.pkg.tar.zst
```

The script builds the existing Linux bundle, stages it with the licenses and
generates checksums for makepkg. It replaces the staged recipe and any package
of the same version in dist/arch. To reuse a trusted local tarball already
built from this checkout in dist/linux, pass `--reuse-bundle`.

Install the resulting file with `sudo pacman -U <path-to-package>`.
Launch Chavanni from the application menu or use `chavanni start`.
Remove the package with `sudo pacman -R chavanni`. User data stays in place.
