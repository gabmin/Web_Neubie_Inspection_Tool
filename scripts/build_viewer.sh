#!/usr/bin/env bash
# 브라우저 뷰어(Lichtblick) 정적 파일을 빌드해서 vendor/lichtblick-web 에 둔다 (CLAUDE.md 5.4).
# 필요: git, node(corepack 포함). 빌드에 10~20분, 내려받는 패키지 약 2GB.
set -euo pipefail

VERSION="${LICHTBLICK_VERSION:-v1.30.0}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SRC="$ROOT/vendor/lichtblick-src"
OUT="$ROOT/vendor/lichtblick-web"

if [ ! -d "$SRC/.git" ]; then
  git clone --depth 1 --branch "$VERSION" https://github.com/lichtblick-suite/lichtblick.git "$SRC"
fi
cd "$SRC"
export COREPACK_ENABLE_DOWNLOAD_PROMPT=0
corepack yarn install --immutable
corepack yarn run web:build:prod

# 소스맵(.map)은 서버에 두지 않는다
rm -rf "$OUT"
mkdir -p "$OUT"
(cd web/.webpack && find . -type f ! -name '*.map' -exec cp --parents {} "$OUT" \;)
echo "$VERSION" > "$OUT/VERSION"
du -sh "$OUT"
