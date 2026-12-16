#!/usr/bin/env bash
set -euo pipefail

# Runs inside Emscripten 3.1.74 environment (either pinned Docker image or RETROM_EMSDK_ROOT).
work=${1:?work directory is required}
output=${2:?output directory is required}
jobs="${RETROM_BUILD_JOBS:-4}"

if [[ -n "${RETROM_HOST_UID:-}" && -n "${RETROM_HOST_GID:-}" ]]; then
  restore_host_ownership() {
    chown -R "${RETROM_HOST_UID}:${RETROM_HOST_GID}" "$work" "$output"
  }
  trap restore_host_ownership EXIT
fi

export SOURCE_DATE_EPOCH=1722900000
export EMSCRIPTEN="$(dirname "$(command -v emcc)")"

python3 - "$work/retroarch/Makefile.emulatorjs" "$work/retroarch/emulatorjs/build-emulatorjs.sh" <<'PY'
from pathlib import Path
import sys

mk_path = Path(sys.argv[1])
mk = mk_path.read_text()
old_async = "LDFLAGS += -s ASYNCIFY=1 -s ASYNCIFY_STACK_SIZE=8192\n"
if mk.count(old_async) != 1:
    raise SystemExit("pinned RetroArch Asyncify LDFLAGS setting changed")
mk = mk.replace(
    old_async,
    "LDFLAGS += -s ASYNCIFY=1 -s ASYNCIFY_STACK_SIZE=65536 "
    "-s ASYNCIFY_IMPORTS=emscripten_sleep,wasi_snapshot_preview1.fd_read,wasi_snapshot_preview1.fd_pread\n",
    1,
)
mk_path.write_text(mk)

sh_path = Path(sys.argv[2])
sh = sh_path.read_text()
old_pool = "    pthread=4\n"
if sh.count(old_pool) != 1:
    raise SystemExit("pinned RetroArch build-emulatorjs.sh pthread pool setting changed")
sh = sh.replace(old_pool, "    pthread=6\n", 1)
old_pack = "    7z a ${out_dir}/${out_name} ../${name}_libretro.wasm ../${name}_*.js\n"
if sh.count(old_pack) != 1:
    raise SystemExit("pinned RetroArch build-emulatorjs.sh 7z pack step changed")
sh = sh.replace(old_pack, "    cp -f ../${name}_libretro.wasm ../${name}_*.js ${out_dir}/\n", 1)
sh_path.write_text(sh)
PY

emmake make -C "$work/core" -f Makefile clean platform=emscripten EMULATORJS_THREADS=1
emmake make -C "$work/core" -j"$jobs" -f Makefile platform=emscripten EMULATORJS_THREADS=1 \
  INITIAL_HEAP=268435456 AUTO_MEMORY_GROWTH=1
install -m 0644 "$work/core/puae_libretro_emscripten.bc" "$work/retroarch/emulatorjs/"
(
  cd "$work/retroarch/emulatorjs"
  emmake ./build-emulatorjs.sh --threads --clean
)
install -m 0644 "$work/EmulatorJS/data/cores/puae_libretro.js" "$output/puae_libretro.js"
install -m 0644 "$work/EmulatorJS/data/cores/puae_libretro.wasm" "$output/puae_libretro.wasm"
