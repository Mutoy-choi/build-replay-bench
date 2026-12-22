"""Install the English PoB source and its pinned headless Linux runtime."""
import argparse
import hashlib
import io
import json
import os
import platform
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
from urllib.request import urlopen
from zipfile import ZipFile

POB_SOURCE = "https://github.com/PathOfBuildingCommunity/PathOfBuilding.git"
POB_COMMIT = "a41fec6c20f822a658ae5df1273e8c69d5969bac"
LUA_SOURCE = "https://github.com/LuaJIT/LuaJIT.git"
LUA_COMMIT = "2460b3ff93a1c955de3d62cfc825de7d68dc272e"
UTF8_SOURCE = "https://luarocks.org/manifests/xavier-wang/luautf8-0.1.6-1.src.rock"
UTF8_SHA256 = "37901bc127c4afe9f611bba58af7b12eda6599fc270e1706e2f767807dfacd82"


def git(root, *args):
    return subprocess.check_output(["git", "-c", "core.longpaths=true", "-C", root, *args])


def fetch(root, url, revision):
    root.mkdir()
    git(root, "init", "-q")
    git(root, "fetch", "--quiet", "--depth=1", url, revision)
    git(root, "-c", "core.autocrlf=false", "checkout", "--quiet", "--detach", revision)
    if git(root, "rev-parse", "HEAD").decode().strip() != revision:
        raise ValueError("Git checkout differs from the requested revision")


def install_checkout(dest):
    with tempfile.TemporaryDirectory(prefix=".poe1-pob-", dir=dest.parent) as temp:
        root = Path(temp) / dest.name
        fetch(root, POB_SOURCE, POB_COMMIT)
        os.rename(root, dest)


def install_linux_runtime(dest, jobs):
    if sys.platform != "linux" or platform.machine() != "x86_64":
        raise ValueError("The qualified headless build requires Linux on x86-64")
    with tempfile.TemporaryDirectory(prefix=".poe1-lua-", dir=dest.parent) as temp:
        root = Path(temp) / dest.name
        build = root / "build"
        build.mkdir(parents=True)
        luajit = build / "luajit"
        fetch(luajit, LUA_SOURCE, LUA_COMMIT)
        subprocess.run(["make", "-C", luajit, "-j", str(jobs)], check=True)
        with urlopen(UTF8_SOURCE, timeout=30) as loaded:
            rock = loaded.read(4 * 1024 * 1024)
        if hashlib.sha256(rock).hexdigest() != UTF8_SHA256:
            raise ValueError("The upstream Lua UTF-8 archive differs from its pinned hash")
        with ZipFile(io.BytesIO(rock)) as packaged:
            with tarfile.open(fileobj=io.BytesIO(packaged.read("0.1.6.tar.gz"))) as source:
                for name in ("lutf8lib.c", "unidata.h"):
                    member, = [m for m in source.getmembers() if m.isfile() and Path(m.name).name == name]
                    with source.extractfile(member) as upstream:
                        (build / name).write_bytes(upstream.read())
        translation = build / "lutf8lib.c"
        utf8_module = build / "lua-utf8.so"
        subprocess.run(["cc", "-O2", "-fPIC", "-shared", "-I", luajit/"src", translation,
                        "-o", utf8_module], check=True)
        receipt = {"luajit_commit": LUA_COMMIT, "luautf8_source_sha256": UTF8_SHA256,
                   "luajit_sha256": hashlib.sha256((luajit/"src/luajit").read_bytes()).hexdigest(),
                   "luautf8_module_sha256": hashlib.sha256(utf8_module.read_bytes()).hexdigest()}
        (root / "runtime.json").write_text(json.dumps(receipt, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        os.rename(root, dest)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    checkout = sub.add_parser("checkout", help="Fetch the pinned source from PoB Community")
    runtime = sub.add_parser("linux-runtime", help="Build the pinned headless Lua dependencies")
    for command in (checkout, runtime):
        command.add_argument("dest", type=Path, help="New directory under an existing parent")
    runtime.add_argument("--jobs", type=int, default=2)
    args = parser.parse_args(argv)
    dest = args.dest.resolve()
    if args.dest.exists() or args.dest.is_symlink():
        parser.error("Destination already exists")
    if not dest.parent.is_dir():
        parser.error("Destination parent must exist")
    if args.command == "checkout":
        install_checkout(dest)
    else:
        if args.jobs < 1:
            parser.error("--jobs must be positive")
        install_linux_runtime(dest, args.jobs)


if __name__ == "__main__":
    main()
