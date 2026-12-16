#!/usr/bin/env python3
"""Verify PUAE Asyncify, pthread fd_read bridge, and OpenAL patches."""

from __future__ import annotations

import argparse
import importlib.util
from pathlib import Path
import re
import subprocess
import sys

SCRIPT = Path(__file__).with_name("expose-content-io-asyncify.py")
spec = importlib.util.spec_from_file_location("expose_content_io_asyncify", SCRIPT)
assert spec and spec.loader
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def sample_payload() -> bytes:
    return (
        b'var Asyncify={instrumentWasmImports(i){var importPattern=/^(emscripten_sleep|fd_read|invoke_.*)$/;},StackSize:65536,};'
        b'function updateMemoryViews(){Module["HEAPU8"]=HEAPU8=new Uint8Array(wasmMemory.buffer);}'
        b'function GROWABLE_HEAP_U8(){return HEAPU8;}'
        b'function GROWABLE_HEAP_I8(){return HEAP8;}'
        b'function GROWABLE_HEAP_U32(){return HEAPU32;}'
        b'if(typeof MainLoop!="undefined"&&MainLoop.func){MainLoop.resume()}'
        + mod.READV_MARKER
        + b'function _fd_read(fd,iov,iovcnt,pnum){if(ENVIRONMENT_IS_PTHREAD)return proxyToMainThread(74,0,1,fd,iov,iovcnt,pnum);return 0;}'
        + b'function onMsg(d){var cmd=d.cmd;if(d.targetThread&&d.targetThread!=_pthread_self()){return;}}'
        + mod.AL_STATE_MARKER
        + mod.AL_PROCESSED_MARKER
        + mod.AL_BUF_START_MARKER
        + mod.AL_BUF_OFFSET_QUEUE_MARKER
        + mod.AL_BUF_OFFSET_FALLBACK_MARKER
    )


def run_unit_tests() -> None:
    patched = mod.patch_payload(sample_payload())
    for needle in [
        b'Module["retromContentIOAsyncify"]=()=>Asyncify;',
        b'Module["retromWhenAsyncifyDone"]=()=>Asyncify.currData?Asyncify.whenDone():Promise.resolve();',
        b"!Module.retromContentIOStartupPending",
        b"var retromReadvState=null;",
        b'postMessage({cmd:"retromContentRead",fd,iov,iovcnt,pnum,control:control.buffer});',
        b'if(cmd==="retromContentRead"){',
        b"GROWABLE_HEAP_U8();",
        b"AL.updateSourceTime(src);return src.state;",
        b"AL.updateSourceTime(src);return src.bufsProcessed;",
        b"var preRoll=0;",
        b"Math.max(0,(currentTime-src.audioQueue[0]._startTime)*src.playbackRate)",
        b"Math.max(0,(currentTime-src.bufStartTime)*src.playbackRate)",
    ]:
        assert needle in patched, f"missing expected patch snippet: {needle!r}"

    # Verify idempotency guard fails on double patch
    try:
        mod.patch_payload(patched)
        raise AssertionError("double patch must fail")
    except ValueError as err:
        assert "EMULATORJS_RUNTIME_ASYNCIFY_INVALID:marker" in str(err)

    # Verify stack size check fails on 8192
    try:
        mod.patch_payload(sample_payload().replace(b"StackSize:65536", b"StackSize:8192"))
        raise AssertionError("8192 stack size must fail")
    except ValueError as err:
        assert "EMULATORJS_RUNTIME_ASYNCIFY_STACK_SIZE_INVALID" in str(err)

    # Verify JS runtime behavior of patched doReadv + retromContentRead via node if available
    node = subprocess.run(["which", "node"], capture_output=True, text=True, check=False)
    if node.returncode == 0:
        js_test = f"""
const patched = {patched.decode("utf-8")!r};
const m = /var retromReadvState=null;.*?return ret\\}};/.exec(patched);
if (!m) throw new Error("doReadv missing");
const buf = new ArrayBuffer(1024);
const HEAP8 = new Int8Array(buf);
const HEAPU8 = new Uint8Array(buf);
const HEAPU32 = new Uint32Array(buf);
const GROWABLE_HEAP_U32 = () => HEAPU32;
const GROWABLE_HEAP_I8 = () => HEAP8;
const Asyncify = {{ state: 0, currData: 0, State: {{ Normal: 0, Unwinding: 1, Rewinding: 2 }} }};
let reads = 0;
const FS = {{
  read(stream, heap, ptr, len) {{
    reads++;
    if (reads === 1) {{ stream.position += len; return len; }}
    if (reads === 2) {{ Asyncify.state = Asyncify.State.Unwinding; Asyncify.currData = 1; stream.position += 999; return 0; }}
    stream.position += len;
    return len;
  }},
}};
const fn = new Function("GROWABLE_HEAP_U32", "GROWABLE_HEAP_I8", "Asyncify", "FS", m[0] + "; return doReadv;");
const doReadv = fn(GROWABLE_HEAP_U32, GROWABLE_HEAP_I8, Asyncify, FS);
// iov[0] = (ptr=64, len=16), iov[1] = (ptr=128, len=32)
HEAPU32[0] = 64; HEAPU32[1] = 16; HEAPU32[2] = 128; HEAPU32[3] = 32;
const stream = {{ position: 100 }};
const r1 = doReadv(stream, 0, 2);
if (r1 !== 0 || stream.position !== 116) throw new Error("unwind restore failed: " + r1 + " pos=" + stream.position);
Asyncify.state = Asyncify.State.Rewinding;
const r2 = doReadv(stream, 0, 2);
if (r2 !== 48 || stream.position !== 148 || reads !== 3) throw new Error("rewind resume failed: " + r2 + " pos=" + stream.position + " reads=" + reads);
// Verify OpenAL preRoll + fallback clamp never produces a negative bufOffset
const AL = {{ buffers: {{ 0: {{}}, 1: {{}}, 2: {{}}, 3: {{}}, 4: {{}} }} }};
const currentTime = 10.0;
const src = {{
  type: 4137,
  bufStartTime: Number.NEGATIVE_INFINITY,
  bufOffset: 0,
  playbackRate: 1,
  bufsProcessed: 0,
  audioQueue: [],
  bufQueue: [{{ id: 1, length: 1024, audioBuf: {{ duration: 0.016 }} }}],
}};
const startPatch = {mod.AL_BUF_START_REPLACEMENT.decode("utf-8")!r};
const fallbackPatch = {mod.AL_BUF_OFFSET_FALLBACK_REPLACEMENT.decode("utf-8")!r};
new Function("AL", "currentTime", "src", startPatch + ";var nextStartTime=src.bufStartTime+src.bufQueue[0].audioBuf.duration/src.playbackRate;for(var i=0;i<1;i++){{" + fallbackPatch + "}}")(AL, currentTime, src);
if (!(src.bufStartTime > currentTime)) throw new Error("expected preRoll > 0, got " + src.bufStartTime);
if (src.bufOffset !== 0) throw new Error("expected clamped bufOffset === 0, got " + src.bufOffset);
"""
        subprocess.run(["node", "-e", js_test], check=True)


def verify_built_artifacts(built_js: Path, built_wasm: Path) -> None:
    js_bytes = built_js.read_bytes()
    wasm_bytes = built_wasm.read_bytes()
    assert wasm_bytes[:4] == b"\x00asm", "invalid wasm magic"
    for required in [
        b'Module["retromContentIOAsyncify"]=()=>Asyncify;',
        b'Module["retromWhenAsyncifyDone"]=()=>Asyncify.currData?Asyncify.whenDone():Promise.resolve();',
        b"StackSize:65536,",
        b"!Module.retromContentIOStartupPending",
        b"var retromReadvState=null;",
        b'cmd:"retromContentRead"',
        b"AL.updateSourceTime(src);return src.state;",
        b"AL.updateSourceTime(src);return src.bufsProcessed;",
        b"Math.max(0,(currentTime-src.audioQueue[0]._startTime)*src.playbackRate)",
        b"Math.max(0,(currentTime-src.bufStartTime)*src.playbackRate)",
    ]:
        assert required in js_bytes, f"built JS missing {required!r}"
    assert re.search(rb"importPattern=/\^\([^)]*\bfd_read\b[^)]*\)\$/", js_bytes), "built JS missing fd_read in importPattern"
    assert re.search(rb"importPattern=/\^\([^)]*\bemscripten_sleep\b[^)]*\)\$/", js_bytes), (
        "built JS missing emscripten_sleep in importPattern"
    )
    assert b"proxyToMainThread(" not in js_bytes[js_bytes.find(b"function _fd_read("):js_bytes.find(b"function _fd_read(") + 240], (
        "_fd_read still uses proxyToMainThread"
    )
    fd_read_key = re.search(rb"[,{]([A-Za-z0-9_$]+):_fd_read\b", js_bytes)
    sleep_key = re.search(rb"[,{]([A-Za-z0-9_$]+):_emscripten_sleep\b", js_bytes)
    unwind_key = re.search(rb'_asyncify_start_unwind=wasmExports\["([^"]+)"\]', js_bytes)
    assert fd_read_key, "built JS missing _fd_read wasmImports binding"
    assert sleep_key, "built JS missing _emscripten_sleep wasmImports binding"
    assert unwind_key, "built JS missing _asyncify_start_unwind wasmExports binding"
    subprocess.run(
        [
            "node",
            "-e",
            (
                "const fs=require('fs');"
                "const mod=new WebAssembly.Module(fs.readFileSync(process.argv[1]));"
                "const imports=new Set(WebAssembly.Module.imports(mod).map(i=>i.name));"
                "const exports=new Set(WebAssembly.Module.exports(mod).map(e=>e.name));"
                "if(!imports.has(process.argv[2]))throw new Error('WASM missing fd_read import: '+process.argv[2]);"
                "if(!imports.has(process.argv[3]))throw new Error('WASM missing emscripten_sleep import: '+process.argv[3]);"
                "if(!exports.has(process.argv[4]))throw new Error('WASM missing asyncify_start_unwind export: '+process.argv[4]);"
            ),
            str(built_wasm),
            fd_read_key.group(1).decode("ascii"),
            sleep_key.group(1).decode("ascii"),
            unwind_key.group(1).decode("ascii"),
        ],
        check=True,
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--built-js", type=Path)
    parser.add_argument("--built-wasm", type=Path)
    args = parser.parse_args()
    run_unit_tests()
    if args.built_js or args.built_wasm:
        if not args.built_js or not args.built_wasm:
            raise SystemExit("both --built-js and --built-wasm are required")
        verify_built_artifacts(args.built_js, args.built_wasm)
    print("puae-asyncify-test: ok")


if __name__ == "__main__":
    main()
