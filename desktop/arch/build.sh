#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
if [[ ${1:-} != --reuse-bundle ]]; then
  uv python install 3.12
  pnpm --dir frontend install --frozen-lockfile --allow-build=esbuild
  desktop/linux/build_linux.sh --tar-only
fi
version=$(awk -F'"' '/^__version__ = / {print $2}' src/chavanni/__init__.py)
out="$PWD/dist/arch"
mkdir -p "$out"
cp "dist/linux/Chavanni-$version-linux-x86_64.tar.gz" LICENSE THIRD_PARTY_NOTICES.md "$out/"
sed "s/^pkgver=.*/pkgver=$version/" desktop/arch/PKGBUILD > "$out/PKGBUILD"
cd "$out"
makepkg -g >> PKGBUILD
PKGEXT=.pkg.tar.zst makepkg --cleanbuild --force --noconfirm
