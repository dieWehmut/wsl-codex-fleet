"""Run the complete supervisor in Linux. No Windows prompts in process arguments."""
import argparse
import base64
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from wsl_paths import linux_path, valid_name

HERE = Path(__file__).resolve().parent
LINUX_SCRIPT = (
    'set -eu; command -v python3 >/dev/null; '
    'exec python3 -B "$1" --inside "$2"'
)


def convert_arguments(args):
    out = []
    for arg in args:
        if any(ord(ch) < 32 for ch in arg):
            raise ValueError("invalid control character in argument")
        key, eq, value = arg.partition("=")
        val = value if eq and key in ("--cwd", "--state", "--codex-bin") else arg
        if re.match(r"^[A-Za-z]:", val) or val.startswith(("//", "\\\\")):
            if key == "--codex-bin" or (out and out[-1] == "--codex-bin"):
                raise ValueError("select a Linux executable")
            val = linux_path(val)
        elif "\\" in val:
            if val.startswith("\\"):
                raise ValueError("ambiguous rooted path")
            val = val.replace("\\", "/")
        out.append((key+"="+val) if eq and key in ("--cwd", "--state", "--codex-bin") else val)
    return out


def launch_args(distro, user, launcher, cwd, args):
    if distro and not valid_name(distro):
        raise ValueError("invalid WSL distribution")
    if user and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]*", user):
        raise ValueError("invalid Linux user")
    payload = json.dumps([linux_path(cwd),convert_arguments(args)],ensure_ascii=True)
    packet = base64.urlsafe_b64encode(payload.encode("ascii")).decode("ascii")
    if len(packet)>23000:
        raise ValueError("oversized command line, pass tasks through a file or stdin")
    return (["wsl.exe"] + (["--distribution",distro] if distro else [])
            + (["--user",user] if user else [])
            + ["--exec","bash","-lc",LINUX_SCRIPT,"wsl-codex-fleet",linux_path(launcher),packet])


def main_linux(args):
    if not sys.platform.startswith("linux"):
        raise ValueError("Linux is required for the coordinator")
    sys.path.insert(0,str(HERE / "vendor"))
    from codex_fleet import __main__ as fleet
    from codex_fleet.native_codex import resolve_cli
    from codex_fleet.fleet_manifest import _object_without_duplicates, _reject_constant
    options = fleet.parser().parse_args(args)
    if options.action in ("run","doctor") and not getattr(options,"dry_run",False):
        requested = getattr(options,"codex_bin","codex")
        command = resolve_cli(requested)
        # A .py fake can live on an interop mount. The executable itself
        # must be Linux Python. Never fall back to a Windows Codex installation.
        exe = Path(command[0]).resolve()
        if not exe.is_absolute() or re.match(r"^/mnt/[A-Za-z]/", str(exe)) or exe.suffix.lower()==".exe":
            raise ValueError("Linux Codex unavailable in this login shell")
    def parse_paths(data, default_cwd, default_timeout_ms):
        if len(data)>8*1024*1024:
            raise ValueError("manifest too large")
        root = json.loads(data.decode("utf-8-sig"),object_pairs_hook=_object_without_duplicates,
                          parse_constant=_reject_constant)
        tasks = root.get("tasks") if type(root) is dict else root
        if isinstance(tasks,list):
            for row in tasks:
                if type(row) is dict and isinstance(row.get("cwd"),str):
                    path = row["cwd"]
                    if path.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:",path):
                        row["cwd"] = linux_path(path)
                    else:
                        row["cwd"] = path.replace("\\","/")
        return original(json.dumps(root,ensure_ascii=False,separators=(",",":")).encode(),
                        default_cwd,default_timeout_ms)
    original = fleet.parse_manifest
    fleet.parse_manifest = parse_paths
    try:
        return fleet.main(args)
    finally:
        fleet.parse_manifest = original


def main(argv):
    if argv and argv[0]=="--inside":
        cwd,args = json.loads(base64.urlsafe_b64decode(argv[1]))
        os.chdir(cwd)
        return main_linux(args)
    if not argv or argv == ["--help"] or argv==["-h"]:
        print("wsl-codex-fleet [--distro NAME] [--user USER] [--json] COMMAND ...\n"
              "Run one Linux coordinator. Commands: doctor, run, list, status, read, cancel.\n"
              "Use run --help for concurrency, input, sandbox and resource controls.\n"
              "Example: wsl-codex-fleet --distro Ubuntu --json run tasks.json --jobs 12 --dry-run")
        return 0
    p = argparse.ArgumentParser(add_help=False,allow_abbrev=False)
    p.add_argument("--distro","-d")
    p.add_argument("--user","-u")
    options,tail = p.parse_known_args(argv)
    if os.name == "nt":
        return subprocess.run(launch_args(options.distro,options.user,str(HERE/"bridge.py"),
                                          os.getcwd(),tail),check=False).returncode
    if options.distro or options.user:
        raise ValueError("select distribution/user from Windows")
    return main_linux(convert_arguments(tail))


def entry():
    try:
        return main(sys.argv[1:])
    except (OSError,ValueError,RuntimeError,TypeError,IndexError,RecursionError):
        message="Check the WSL distribution, login PATH, executable, working directory and arguments"
        if "--json" in sys.argv or "--inside" in sys.argv:
            print(json.dumps({"ok":False,"error":message}))
        else:
            print(message,file=sys.stderr)
        return 2


if __name__=="__main__":
    raise SystemExit(entry())
