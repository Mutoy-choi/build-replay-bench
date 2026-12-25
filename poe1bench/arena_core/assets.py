"""Stage benchmark source and data separately for one arena process."""

from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
PIN = "a41fec6c20f822a658ae5df1273e8c69d5969bac"
WINDOWS_LUA = "b11ad41b03d7aabe379fc38c1a490cfc53d7ab7d4d99c5bfadbbb27c09883e29"
LINUX_LUA = "2460b3ff93a1c955de3d62cfc825de7d68dc272e"
G1_SUFFIX = "-g1"
G1_LIFE_SUFFIX = "-g1-life"
G2_SUFFIX = "-g2"
G2_ROUTES_SUFFIX = "-g2-routes"
LEGACY_CATALOG_ROUTES = "routes-v7-actions"
CATALOG_ROUTES = "routes-v12-partial"
PUBLIC_SUITE = "poe1-synthetic-3.30-v0.7"
SAFETY_SECONDS = 10800
SUITE_TRACKS = ("templar", "ranger", "shadow")
STATEFUL_ROUTES = ("routes-v3", "routes-v3-catalog", LEGACY_CATALOG_ROUTES, CATALOG_ROUTES)
ROUTE_INTERFACES = ("routes", "routes-v2", *STATEFUL_ROUTES)


def suite_identity(track):
    """Self-contained public fixtures, distinct from both the demo and registered assets."""
    if track not in SUITE_TRACKS:
        raise ValueError("Unknown synthetic task")
    return {"version": f"{PUBLIC_SUITE}-{track}{G1_SUFFIX}", "interface": CATALOG_ROUTES}


def base_edition(version):
    return version.removesuffix(G2_ROUTES_SUFFIX).removesuffix(G2_SUFFIX).removesuffix(G1_LIFE_SUFFIX).removesuffix(G1_SUFFIX)


def g1_enabled(version):
    return version.endswith((G1_SUFFIX, G1_LIFE_SUFFIX)) or g2_enabled(version)


def g2_enabled(version):
    return version.endswith((G2_SUFFIX, G2_ROUTES_SUFFIX))

TRACKS = {"ranger": "Ice Shot", "templar": "Holy Flame Totem",
          "shadow": "Spark of the Nova + High-Impact Mine"}
PILOTS = Path("outputs/poe1-3.30-pilots")
ENGINE = PILOTS / "engine"
RAW = Path("outputs/poe1-raw-defense")
MINIMUM = Path("outputs/poe1-minimum-330")
EFFECTS = Path("work/min26_templar/gem_effects.json")


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def read(path):
    return json.loads(path.read_bytes())


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes((json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode())


def verify_engine(pob, runtime):
    def git(directory, *args):
        try:
            return subprocess.check_output(["git", "-C", directory, *args], stderr=subprocess.PIPE, text=True).strip()
        except subprocess.CalledProcessError as exc:
            raise ValueError(f"Cannot verify the local Git checkout at {directory}") from exc

    if not pob.is_dir():
        raise ValueError(f"PoB directory does not exist: {pob}")
    if git(pob, "rev-parse", "HEAD") != PIN:
        raise ValueError(f"Wrong PoB revision. Use English PoB Community 2.68.1 at {PIN}")
    if sys.platform == "win32":
        if runtime is not None:
            raise ValueError("On Windows the pinned PoB checkout provides the runtime")
        lua = pob / "runtime/lua51.dll"
        if not lua.is_file():
            raise ValueError("Missing Windows LuaJIT DLL at runtime/lua51.dll. Restore it from the pinned PoB checkout")
        if digest(lua) != WINDOWS_LUA:
            raise ValueError("Windows Lua runtime SHA-256 differs from the pinned runtime/lua51.dll")
    if not (pob / "src/HeadlessWrapper.lua").is_file():
        raise ValueError("Missing PoB src/HeadlessWrapper.lua. Use a complete pinned PoB checkout")
    for name in ("first.run", "installed.cfg", "Settings.xml"):
        if (pob / "src" / name).exists():
            raise ValueError(f"Found local PoB state src/{name}. Use an isolated source checkout")
    if git(pob, "status", "--porcelain", "--", "src", "runtime"):
        raise ValueError(f"Use an isolated, clean English PoB checkout at {PIN}")
    if sys.platform == "win32":
        return {"pob_commit": PIN, "lua_sha256": WINDOWS_LUA}
    if sys.platform != "linux":
        raise ValueError("This arena supports Windows and Linux")
    if runtime is None:
        raise ValueError("On Linux provide a pinned --runtime directory")
    if git(runtime / "build/luajit", "rev-parse", "HEAD") != LINUX_LUA:
        raise ValueError("Unexpected LuaJIT revision")
    return {"pob_commit": PIN, "luajit_commit": LINUX_LUA,
            "lua_sha256": digest(runtime / "build/luajit/src/luajit"),
            "utf8_sha256": digest(runtime / "build/lua-utf8.so")}


def stage_host(stage, parameters, track, kit, runtime):
    if parameters != suite_identity(track) or kit is not None:
        raise ValueError("Only the synthetic suite identity is supported")
    source = HERE / "host"
    if not source.is_dir():
        raise ValueError("Missing bundled synthetic host files")
    shutil.copytree(source, stage, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"))
    if runtime is not None:
        shutil.copyfile(HERE / "run_linux.py", stage / ENGINE / "run_lua.py")
