"""Run a Lua script with the exact Windows LuaJIT DLL bundled by PoB."""
import argparse
import ctypes
import json
import os
from pathlib import Path
import subprocess
import sys
import time

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("script", type=Path)
    ap.add_argument("--repo", type=Path, default=Path(__file__).parent / "PathOfBuilding")
    ap.add_argument("--output-dir", type=Path, default=Path(__file__).parent / "probe-output")
    ns = ap.parse_args()
    repo = ns.repo.resolve()
    script = ns.script.resolve()
    output_dir = ns.output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    runtime = repo / "runtime"
    commit = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    if (repo / "src" / "first.run").exists():
        raise RuntimeError("Refusing a checkout with first.run: it could trigger an update")
    if (repo / "src" / "installed.cfg").exists():
        raise RuntimeError("Use an isolated source checkout, not an installed application")
    dll_search = os.add_dll_directory(str(runtime))
    dll = ctypes.CDLL(str(runtime / "lua51.dll"))
    dll.luaL_newstate.restype = ctypes.c_void_p
    dll.luaL_openlibs.argtypes = [ctypes.c_void_p]
    dll.luaL_loadbuffer.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p]
    dll.luaL_loadbuffer.restype = ctypes.c_int
    dll.lua_pcall.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int]
    dll.lua_pcall.restype = ctypes.c_int
    dll.lua_tolstring.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_size_t)]
    dll.lua_tolstring.restype = ctypes.c_char_p
    dll.lua_close.argtypes = [ctypes.c_void_p]
    state = dll.luaL_newstate()
    if not state:
        raise RuntimeError("Lua state allocation failed")
    os.chdir(repo / "src")
    q = lambda p: json.dumps(Path(p).as_posix())
    bootstrap = f'''
arg = {{}}
PROBE_OUTPUT_DIR = {q(output_dir)}
PROBE_SOURCE_COMMIT = {json.dumps(commit)}
package.path = {q(runtime / 'lua' / '?.lua')} .. ";" .. {q(runtime / 'lua' / '?' / 'init.lua')} .. ";./?.lua;" .. package.path
package.cpath = {q(runtime / '?.dll')} .. ";" .. package.cpath
local original_dofile = dofile
function dofile(path)
    local result = original_dofile(path)
    if path == "_SimpleGraphic.def.lua" then
        function GetScriptPath() return {q(repo / 'src')} end
        function GetRuntimePath() return {q(runtime)} end
        function GetUserPath() return {q(repo.parent / 'state')} end
        function GetWorkDir() return {q(repo / 'src')} end
    end
    return result
end
local ok, err = xpcall(function() dofile({q(script)}) end, debug.traceback)
if not ok then error(err) end
'''.encode("utf-8")
    started = time.perf_counter()
    try:
        dll.luaL_openlibs(state)
        rc = dll.luaL_loadbuffer(state, bootstrap, len(bootstrap), b"@pob_probe_bootstrap")
        if not rc:
            rc = dll.lua_pcall(state, 0, 0, 0)
        if rc:
            err = dll.lua_tolstring(state, -1, None)
            print((err or b"Unknown Lua error").decode("utf-8", "replace"), file=sys.stderr)
            return 1
        return 0
    finally:
        dll.lua_close(state)
        dll_search.close()
        elapsed = time.perf_counter() - started
        timing = {"script": script.name, "source_commit": commit, "wall_seconds_including_initialization": elapsed}
        (output_dir / (script.stem + "_timing.json")).write_text(json.dumps(timing, indent=2), encoding="utf-8")
        if location := os.environ.get("POE_ARENA_POB_TIMING"):
            Path(location).write_text(json.dumps(timing, indent=2), encoding="utf-8")

if __name__ == "__main__":
    raise SystemExit(main())
