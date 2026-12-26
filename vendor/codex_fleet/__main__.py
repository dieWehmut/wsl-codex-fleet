"""Portable front end for transparent, bounded Codex CLI batches."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

from . import __version__
from .engine import Coordinator, claim, directory, public_id, read_json, status
from .fleet_manifest import parse_manifest
from .fleet_resources import admission_limit, available_mib
from .native_codex import resolve_cli


class UsageError(ValueError):
    pass


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse may echo arbitrary user-controlled arguments.
        raise UsageError("invalid arguments, see --help")


def parser(backend="codex"):
    is_qoder=backend=="qodercn"
    cli = Parser(prog="qodercn-fleet" if is_qoder else "codex-fleet",
        description=("Run independent Qoder CLI CN sessions from UTF-8 tasks." if is_qoder
                     else "Run independent Codex CLI sessions from a UTF-8 task file."))
    cli.set_defaults(backend=backend)
    cli.add_argument("--version", action="version", version=__version__)
    common = Parser(add_help=False)
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                        help="emit a single JSON document")
    common.add_argument("--state", type=Path, default=argparse.SUPPRESS,
                        help="private state directory (default .qodercn-fleet for Qoder, .fleet for Codex)")
    if is_qoder:
        common.add_argument("--qoder-bin",default=argparse.SUPPRESS,
                            help="trusted native qoderclicn executable")
    else:
        common.add_argument("--codex-bin", default=argparse.SUPPRESS,
                            help="trusted Codex binary (default codex on PATH)")
    for action in common._actions:
        cli._add_action(action)
    sub = cli.add_subparsers(dest="action", required=True)
    def cmd(name, desc):
        return sub.add_parser(name, parents=[common], help=desc, description=desc)
    cmd("doctor", "Check the native executable and model catalog without generation." if is_qoder
        else "Check executable, CLI version, local login and memory without a model call.")
    cmd("list", "List recent batches in this state root.").add_argument("--limit", type=int, default=20)
    for action, desc in (
        ("status","Show the latest snapshot and distinguish queued, running and finished tasks."),
        ("read","Read a batch or one private result by task ID."),
        ("cancel","Request cancellation from this batch's live coordinator.")):
        sp = cmd(action, desc)
        sp.add_argument("run_id")
        if action == "read":
            sp.add_argument("task_id", nargs="?")
        elif action == "status":
            sp.add_argument("--tasks", action="store_true")
    run = cmd("run", "Validate a manifest, then run independent external sessions in the foreground.")
    run.add_argument("file", help="JSON path or - for stdin")
    run.add_argument("--run-id", help="unique name for this batch, otherwise automatic")
    run.add_argument("--cwd", default=".", help="base for relative task directories")
    run.add_argument("--jobs","-j","--concurrency",type=int,default=4,help="maximum live child processes")
    run.add_argument("--timeout-ms",type=int,default=600000,help="default per-task time limit")
    run.add_argument("--stagger-ms",type=int,default=30,help="minimum spacing between dispatches")
    run.add_argument("--min-free-mib",type=int,default=0,help="pause admission below this reserve")
    run.add_argument("--worker-mib",type=int,default=0,
                     help="estimated peak MiB per child, including its tools (0 disables the estimate)")
    run.add_argument("--dry-run",action="store_true",help="validate without launching or writing")
    run.add_argument("--wait-memory-ms",type=int,default=0,
                     help="wait at most this long when no workers can start (default 0)")
    run.add_argument("--elastic", action=argparse.BooleanOptionalAction, default=is_qoder,
                     help="recompute admission as memory changes, up to --jobs (default on for Qoder)")
    if is_qoder:
        from .qoder_cn import MODELS,DEFAULT
        run.add_argument("--model",choices=tuple(MODELS),default=DEFAULT,help="the exact requested model")
        run.add_argument("--read-files",action="store_true",
            help="permit only Qoder's Read tool. This does not confine filesystem access to the cwd.")
        run.set_defaults(allow_write=False,min_free_mib=4096,worker_mib=384,stagger_ms=350)
    else:
        run.add_argument("--allow-write",action="store_true",help="permit explicit workspace-write tasks in disjoint roots")
        run.add_argument("--skip-git-repo-check",action="store_true",help="allow approved non-repository workspaces")
        run.add_argument("--ephemeral",action="store_true",help="ask Codex not to retain its own session")
        run.add_argument("--minimal",action="store_true",help="disable plugins, apps and web search for this batch")
    return cli


def doctor(binary):
    cli = resolve_cli(binary)
    def check(args):
        return subprocess.run([*cli,*args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=12, check=False)
    version = check(["--version"])
    login = check(["login", "status"])
    import re
    text = version.stdout[:160].decode("utf-8","replace")
    match = re.search(r"\b\d+\.\d+\.\d+(?:[+.-][\w.-]+)?", text)
    return {"version":__version__, "codex_version":match.group(0) if match else None,
            "executable":version.returncode == 0, "login_exit":login.returncode,
            "login_reported":login.returncode == 0, "remote_auth_tested":False,
            "available_mib":available_mib(), "model":"inherited", "native_subagents":False}


def plan(args):
    if (args.jobs < 1 or args.stagger_ms < 0 or args.min_free_mib < 0 or args.worker_mib < 0
            or not 0<=getattr(args,"wait_memory_ms",0)<=86_400_000):
        raise UsageError("invalid concurrency, delay or memory budget")
    if args.run_id:
        public_id(args.run_id)
    if args.file == "-":
        raw = sys.stdin.buffer.read(8*1024**2+1)
    else:
        with Path(args.file).open("rb") as stream:
            raw = stream.read(8*1024**2+1)
    tasks = parse_manifest(raw, args.cwd, args.timeout_ms)
    if not args.allow_write and any(t["sandbox"]!="read-only" for t in tasks):
        raise UsageError("workspace-write requires --allow-write")
    report = {"state":"planned", "jobs":args.jobs, "count":len(tasks),
              "manifest_sha256":hashlib.sha256(raw).hexdigest(),
              "tasks":[{k:v for k,v in t.items() if k!="prompt"} for t in tasks]}
    if getattr(args,"backend","codex")=="qodercn":
        scope=lambda t:(t["prompt"].strip(),os.path.normcase(t["cwd"]) if args.read_files else "")
        if len({scope(t) for t in tasks})!=len(tasks):
            raise UsageError("duplicate prompts in Qoder tasks")
        report.update(backend="qodercn",model=args.model,reasoning_requested="max",
                      access="read" if args.read_files else "prompt")
    if args.min_free_mib or args.worker_mib:
        free = available_mib()
        report.update(available_mib=free, min_free_mib=args.min_free_mib, worker_mib=args.worker_mib,
                      admission_limit=admission_limit(args.jobs,free,args.min_free_mib,args.worker_mib))
    return tasks,report


def summary(report):
    return {k:v for k,v in report.items() if k!="tasks"}


def execute(args):
    is_qoder=getattr(args,"backend","codex")=="qodercn"
    if is_qoder:
        from . import qoder_cn
    binary = getattr(args,"codex_bin","codex")
    root = getattr(args,"state",Path(".qodercn-fleet" if is_qoder else ".fleet")).expanduser().absolute()
    if args.action == "doctor":
        if is_qoder:
            d=qoder_cn.doctor(getattr(args,"qoder_bin",None))
            return d, 0 if d["executable"] and d["available_models"] else 3
        d = doctor(binary)
        return d, 0 if d["executable"] and d["login_reported"] else 3
    if root.is_symlink():
        raise UsageError("state root must not be a symlink")
    if args.action == "run":
        tasks,dry = plan(args)
        if args.dry_run:
            return dry,0
        cli = qoder_cn.resolve(getattr(args,"qoder_bin",None)) if is_qoder else resolve_cli(binary)
        root.mkdir(mode=0o700,parents=True,exist_ok=True)
        with claim(root / "dispatch.lock") as acquired:
            if not acquired:
                raise UsageError("another coordinator owns this state root")
            args.announce = lambda name: print("run_id="+name, file=sys.stderr, flush=True)
            controller = Coordinator(args, cli, tasks, root)
            report = asyncio.run(controller.run())
        return summary(report), {"completed":0,"cancelled":130}.get(report["state"],1)
    if args.action == "list":
        if not 1 <= args.limit <= 10000:
            raise UsageError("--limit must be 1..10000")
        dirs = [d for d in root.iterdir() if not d.is_symlink() and d.is_dir()
                and (d/"status.json").is_file()] if root.exists() else []
        recent = sorted(dirs, key=lambda p:p.stat().st_mtime, reverse=True)[:args.limit]
        return {"runs":[summary(status(directory(root,d.name))) for d in recent]},0
    folder = directory(root, args.run_id)
    report = status(folder)
    if args.action == "status":
        return (report if args.tasks else summary(report)),0
    if args.action == "cancel":
        if report.get("backend","codex")!=getattr(args,"backend","codex"):
            raise UsageError("use the matching fleet command to cancel this run")
        if report["state"] != "running":
            return {"run_id":args.run_id,"requested":False,"state":report["state"]},0
        (folder/"cancel").touch(mode=0o600,exist_ok=True)
        return {"run_id":args.run_id,"requested":True},0
    if not args.task_id:
        return report,0
    row = next((r for r in report["tasks"] if r["id"]==args.task_id),None)
    if row is None or not isinstance(row["id"],str):
        raise UsageError("unknown task ID")
    from .fleet_manifest import _identifier
    key = _identifier({"id":row["id"]})
    path = folder / (key+".result.json")
    if (row["status"] in {"queued","not_started","starting","running","unknown"}):
        return row,0
    result = read_json(path)
    if result.get("id") != key or result.get("status") != row["status"]:
        raise UsageError("result identity mismatch")
    return result,0


def main(argv=None, *, backend="codex"):
    argv = list(sys.argv[1:] if argv is None else argv)
    as_json = "--json" in argv
    try:
        args = parser(backend).parse_args(argv)
        data,rc = execute(args)
    except KeyboardInterrupt:
        data,rc = {"error":"interrupted"},130
    except (OSError,ValueError,RuntimeError,subprocess.SubprocessError,TypeError,KeyError,OverflowError) as exc:
        if isinstance(exc, (FileNotFoundError, subprocess.TimeoutExpired)):
            message = "required file or executable unavailable, or probe timed out"
        elif isinstance(exc,UsageError):
            message = str(exc)
        elif isinstance(exc,ValueError):
            message = "invalid task manifest, run ID, state or path"
        else:
            message = "operation failed: " + type(exc).__name__
        data,rc = {"error":message},2
    if as_json:
        print(json.dumps({"ok":rc==0,**data},ensure_ascii=True,allow_nan=False))
    else:
        print(json.dumps(data,ensure_ascii=False,indent=2,allow_nan=False),
              file=sys.stderr if rc==2 else sys.stdout)
    return rc


def qoder_main(argv=None):
    return main(argv,backend="qodercn")


if __name__=="__main__":
    raise SystemExit(main())
