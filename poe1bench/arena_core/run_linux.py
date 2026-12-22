"""Linux OS launcher for the two archived Windows adapters; no grading rules."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import time

PIN = "a41fec6c20f822a658ae5df1273e8c69d5969bac"

if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("script",type=Path)
    p.add_argument("--repo",type=Path,required=True)
    p.add_argument("--output-dir",type=Path,required=True)
    a = p.parse_args()
    repo = a.repo.resolve()
    run = Path(os.environ["POE_LINUX_RUNTIME"]).resolve()
    out = a.output_dir.resolve()
    out.mkdir(parents=True,exist_ok=True)
    (out/"state").mkdir(exist_ok=True)
    revision = subprocess.check_output(["git","-C",str(repo),"rev-parse","HEAD"],text=True).strip()
    if revision != PIN or any((repo/"src"/name).exists() for name in ("installed.cfg","first.run")):
        raise ValueError("Unexpected PoB source")
    env = {**os.environ,"POB_SOURCE":str(repo),"POB_SOURCE_COMMIT":revision,"POB_EVIDENCE_OUTPUT":str(out),
           "POB_READ_SCRIPT":str(a.script.resolve()),"LUA_CPATH":f"{run}/build/?.so;;",
           "LUA_PATH":f"{repo}/runtime/lua/?.lua;{repo}/runtime/lua/?/init.lua;./?.lua;;"}
    before = time.perf_counter()
    subprocess.run([run/"build/luajit/src/luajit",os.environ["POE_LINUX_BOOTSTRAP"]],cwd=repo/"src",env=env,check=True,timeout=120)
    data = {"script":a.script.name,"source_commit":revision,"wall_seconds_including_initialization":time.perf_counter()-before}
    (out/(a.script.stem+"_timing.json")).write_text(json.dumps(data,indent=2),encoding="utf8")
    if location := os.environ.get("POE_ARENA_POB_TIMING"):
        Path(location).write_text(json.dumps(data, indent=2), encoding="utf8")
