#!/usr/bin/env bash
set -euo pipefail
umask 022

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
output=${1:?absolute empty output directory is required}
recipe="$root/.github/rpg-runtime/candidate_descriptor.py"
python3 "$recipe" prepare "$output"
python3 "$root/.github/rpg-runtime/test-expose-content-io-asyncify.py"

mkdir -p "$root/.retrom-build"
work=$(mktemp -d "$root/.retrom-build/candidate.XXXXXX")
trap 'rm -rf "$work"' EXIT INT TERM
mkdir -p "$work/core" "$work/retroarch" "$work/EmulatorJS/data/cores" "$work/raw" "$work/stage"
source_digest=$(python3 "$recipe" digest "$output")
python3 "$recipe" paths "$output" > "$work/paths"
tar --mtime=@0 --owner=0 --group=0 --numeric-owner --mode=go-w -C "$root" \
  --null --verbatim-files-from -T "$work/paths" -cf "$work/source.tar"
tar -C "$work/core" -xf "$work/source.tar"

retroarch_commit=6dd4353937ef48b6ec0bfbdbb15d1c5992d86927
git -C "$work/retroarch" init -q
git -C "$work/retroarch" remote add origin https://github.com/EmulatorJS/RetroArch.git
git -C "$work/retroarch" fetch -q --depth=1 origin "$retroarch_commit"
git -C "$work/retroarch" checkout -q --detach FETCH_HEAD
test "$(git -C "$work/retroarch" rev-parse HEAD)" = "$retroarch_commit"

export RETROM_BUILD_JOBS="${RETROM_BUILD_JOBS:-4}"
if [[ -n "${RETROM_EMSDK_ROOT:-}" && -f "$RETROM_EMSDK_ROOT/emsdk_env.sh" ]]; then
  source "$RETROM_EMSDK_ROOT/emsdk_env.sh" >/dev/null 2>&1
  bash "$root/.github/rpg-runtime/build-core-inner.sh" "$work" "$work/raw" > "$work/build.log" 2>&1 \
    || { tail -120 "$work/build.log" >&2; exit 1; }
else
  export RETROM_HOST_UID="$(id -u)"
  export RETROM_HOST_GID="$(id -g)"
  docker run --rm --platform linux/amd64 --hostname retrom-puae \
    --env RETROM_HOST_UID --env RETROM_HOST_GID --env RETROM_BUILD_JOBS \
    --volume "$root/.github/rpg-runtime:/recipe:ro" \
    --volume "$work:/work" \
    --volume "$work/raw:/output" \
    emscripten/emsdk@sha256:af45409f3199d88db4b1b03af0098532c8fb33a375ac257463eeb0a622870d06 \
    bash /recipe/build-core-inner.sh /work /output > "$work/build.log" 2>&1 \
    || { tail -120 "$work/build.log" >&2; exit 1; }
fi
if grep -q 'undefined symbol:' "$work/build.log"; then tail -120 "$work/build.log" >&2; exit 1; fi

install -m 0644 "$work/raw/puae_libretro.js" "$work/stage/puae_libretro.js"
install -m 0644 "$work/raw/puae_libretro.wasm" "$work/stage/puae_libretro.wasm"
test -f "$work/stage/puae_libretro.js" && test -f "$work/stage/puae_libretro.wasm"
python3 "$root/.github/rpg-runtime/expose-content-io-asyncify.py" "$work/stage/puae_libretro.js"
python3 "$root/.github/rpg-runtime/test-expose-content-io-asyncify.py" \
  --built-js "$work/stage/puae_libretro.js" --built-wasm "$work/stage/puae_libretro.wasm"

{
  printf '%s\n\n' '# PUAE browser core license' '## PUAE'
  cat "$root/COPYING"
  printf '\n\n%s\n\n' '## EmulatorJS RetroArch frontend'
  cat "$work/retroarch/COPYING"
} > "$work/stage/license.txt"
printf '%s\n' '{"minimumEJSVersion":"4.2.3","version":"2.0.2"}' > "$work/stage/build.json"
printf '%s\n' '{"name":"puae","extensions":["adf","chd","iso"],"options":{"supportsMouse":true},"license":"COPYING","repo":"https://github.com/retrom-project/libretro-uae"}' > "$work/stage/core.json"
(
  cd "$work/stage"
  7z a -mtm=off -mta=off -mtc=off -bd -bso0 -bsp0 -t7z -m0=lzma2:d=24 \
    "$output/puae-thread-wasm.data" puae_libretro.js puae_libretro.wasm build.json core.json license.txt
) >/dev/null
install -m 0644 "$work/stage/license.txt" "$output/COPYING"
gzip -n -c "$work/source.tar" > "$output/source.tar.gz"
test "$source_digest" = "$(python3 "$recipe" digest "$output")"
python3 "$recipe" finalize "$output" --core-id puae
