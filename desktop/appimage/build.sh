#!/usr/bin/env bash
set -euo pipefail
umask 022
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
root="$PWD"
if [[ $(uname -s) != Linux || $(uname -m) != x86_64 ]]; then
  echo 'AppImage builds require x86_64 Linux.' >&2
  exit 1
fi
case "${1:-}" in
  '')
    uv python install 3.12
    pnpm --dir frontend install --frozen-lockfile --allow-build=esbuild
    desktop/linux/build_linux.sh --tar-only
    ;;
  --reuse-bundle) ;;
  -h|--help)
    echo 'Usage: desktop/appimage/build.sh [--reuse-bundle]'
    exit 0
    ;;
  *) echo "Unknown option: $1" >&2; exit 1 ;;
esac
if (( $# > 1 )); then exit 1; fi
version=$(sed -nE 's/^__version__[[:space:]]*=[[:space:]]*"([^"]+)"/\1/p' src/chavanni/__init__.py)
[[ -n "$version" ]]
name="Chavanni-$version-linux-x86_64"
archive="$root/dist/linux/$name.tar.gz"
[[ -f "$archive" ]] || { echo "Missing bundle: $archive" >&2; exit 1; }
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
out="$root/dist/appimage"
mkdir -p "$out" "$stage/AppDir"
tar -xzf "$archive" -C "$stage/AppDir" --strip-components=1
appdir="$stage/AppDir"
# Installation scripts in the tarball are not usable inside a read-only AppImage.
rm -f "$appdir"/{install.sh,uninstall.sh,README.txt,.chavanni-desktop-install}
install -m755 desktop/appimage/AppRun "$appdir/AppRun"
install -m644 "$appdir/share/icons/hicolor/256x256/apps/chavanni.png" "$appdir/chavanni.png"
ln -s chavanni.png "$appdir/.DirIcon"
sed -e 's|@EXEC_PATH@|chavanni-desktop|g' -e '/^TryExec=/d' \
  desktop/linux/chavanni.desktop.template > "$appdir/chavanni.desktop"
cp "$appdir/chavanni.desktop" "$appdir/share/applications/chavanni.desktop"
rm -f "$appdir/share/applications/chavanni.desktop.template"
install -Dm644 LICENSE "$appdir/share/licenses/chavanni/LICENSE"
install -Dm644 THIRD_PARTY_NOTICES.md "$appdir/share/licenses/chavanni/THIRD_PARTY_NOTICES.md"
chmod -R a+rX "$appdir"
test -x "$appdir/bin/chavanni-desktop"
test -x "$appdir/python/bin/python3.12"
desktop-file-validate "$appdir/chavanni.desktop"

# Pinned upstream release assets (SHA256 from their GitHub release metadata).
curl --fail --location --retry 3 -o "$stage/appimagetool" \
  https://github.com/AppImage/appimagetool/releases/download/1.9.1/appimagetool-x86_64.AppImage
curl --fail --location --retry 3 -o "$stage/runtime" \
  https://github.com/AppImage/type2-runtime/releases/download/20251108/runtime-x86_64
(
  cd "$stage"
  sha256sum --check <<'SUMS'
ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0  appimagetool
2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d  runtime
SUMS
)
chmod +x "$stage/appimagetool"
ARCH=x86_64 VERSION="$version" APPIMAGE_EXTRACT_AND_RUN=1 \
  "$stage/appimagetool" --runtime-file "$stage/runtime" "$appdir" "$stage/$name.AppImage"
install -m755 "$stage/$name.AppImage" "$out/$name.AppImage"
(cd "$out" && sha256sum "$name.AppImage" > SHA256SUMS.txt)
echo "Built $out/$name.AppImage"
