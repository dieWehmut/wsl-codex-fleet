"""One process per live task, one state writer and no shell interpolation."""
from __future__ import annotations

import asyncio
from collections import Counter, deque
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import signal
import subprocess
import time

from .atomic_report import publish
from .fleet_events import EventStream
from .fleet_resources import admission_limit, available_mib
from .win_job import WindowsJob


def public_id(value):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", value):
        raise ValueError("use a simple run ID")
    if value.upper() in {"CON", "PRN", "NUL", "AUX"} or re.fullmatch(r"(?i)(COM|LPT)[1-9]", value):
        raise ValueError("reserved run ID")
    return value


def new_id():
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + secrets.token_hex(5)


def directory(root, run_id):
    folder = root / public_id(run_id)
    if folder.is_symlink() or (folder.exists() and folder.resolve().parent != root.resolve()):
        raise ValueError("invalid state directory")
    return folder


@contextmanager
def claim(path):
    """No pid-based signalling. An OS lock is released even after a crash."""
    if path.is_symlink():
        raise ValueError("invalid lock file")
    with path.open("a+b") as f:
        if not os.fstat(f.fileno()).st_size:
            f.write(b".")
            f.flush()
        f.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, PermissionError):
            yield False
        else:
            yield True


def read_json(file):
    if file.is_symlink() or not file.is_file():
        raise ValueError("missing or unsafe state file")
    return json.loads(file.read_bytes())


def status(folder):
    data = read_json(folder / "status.json")
    if data["run_id"] != folder.name:
        raise ValueError("run ID mismatch")
    if data["state"] == "running":
        with claim(folder / "owner.lock") as free:
            if free:
                data = read_json(folder / "status.json")
                if data["state"] == "running":
                    data["state"] = "interrupted"
                    for item in data["tasks"]:
                        if item["status"] in ("running", "starting", "queued"):
                            item["status"] = "unknown"
                    data["counts"] = dict(Counter(t["status"] for t in data["tasks"]))
    return data


def argv(cli, row, options):
    if getattr(options,"backend","codex")=="qodercn":
        from .qoder_cn import argv as qoder_argv
        return qoder_argv(cli,row,options)
    flags = ["--disable","multi_agent","--disable","multi_agent_v2",
             "-c","approval_policy=never","-C",row["cwd"],"-s",row["sandbox"]]
    if options.minimal:
        flags += ["--disable","plugins","--disable","apps",
                  "-c",'web_search="disabled"']
    flags += ["exec","--json"]
    if options.ephemeral:
        flags.append("--ephemeral")
    if options.skip_git_repo_check:
        flags.append("--skip-git-repo-check")
    return [*cli,*flags,"-"]


async def feed(proc, text):
    try:
        proc.stdin.write(text.encode("utf-8"))
        await proc.stdin.drain()
    except (BrokenPipeError, ConnectionResetError):
        pass
    finally:
        proc.stdin.close()


async def drain(proc, parser):
    exit_seen = None
    while True:
        try:
            line = await asyncio.wait_for(proc.stdout.readline(), timeout=.5)
        except asyncio.TimeoutError:
            if proc.returncode is not None:
                if exit_seen is None:
                    exit_seen=time.monotonic()
                elif time.monotonic()-exit_seen >= 1.:
                    raise RuntimeError("inherited output stream still open")
            continue
        if not line:
            break
        if line.strip():
            parser.feed(line.decode("utf-8"))
    return await proc.wait()


async def _diagnostics(proc, parser):
    """Drain errors concurrently. Keep no raw log or fragments in a receipt."""
    prefix=bytearray()
    while True:
        block=await proc.stderr.read(32768)
        if not block:
            parser.note_stderr(bytes(prefix))
            return
        prefix.extend(block[:max(0,16384-len(prefix))])


async def terminate(proc, job):
    if os.name == "nt":
        if job:
            job.close()
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
    else:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
            await asyncio.sleep(.3)
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if proc.returncode is None:
        async def flush():
            while await proc.stdout.read(65536):
                pass
            await proc.wait()
        try:
            await asyncio.wait_for(flush(),3)
        except asyncio.TimeoutError:
            if proc.returncode is None:
                raise RuntimeError("child exit unconfirmed")


class Coordinator:
    def __init__(self, options, cli, tasks, root):
        self.opts, self.cli = options, cli
        self.id = public_id(options.run_id) if options.run_id else new_id()
        self.folder = directory(root, self.id)
        self.queue = deque(tasks)
        self.live = {}
        self.rows = {t["id"]: {"id": t["id"], "status":"queued", "sandbox":t["sandbox"],
                     "prompt_sha256":hashlib.sha256(t["prompt"].encode()).hexdigest(),
                     "timeoutMs":t["timeoutMs"]} for t in tasks}
        self.stop = None
        self.cancel = asyncio.Event()
        self.peak = 0
        self.started_at = time.time()
        self.state = "running"
        self.changed = True
        self.active = 0
        self.worker_mib = getattr(options, "worker_mib", 0)
        self.guarded = bool(self.worker_mib or options.min_free_mib)
        self.initial_free = available_mib() if self.guarded else None
        self.capacity = admission_limit(options.jobs, self.initial_free,
                                        options.min_free_mib, self.worker_mib)
        self.min_observed_free = self.initial_free
        self.provider = getattr(options,"backend","codex")
        self.wait_seconds = getattr(options,"wait_memory_ms",0)/1000
        self.wait_start = None
        self.waiting = False
        self.elastic = getattr(options,"elastic",False)
        self.max_capacity = self.capacity

    def update(self, key, kind, **details):
        if self.rows[key]["status"] == "running":
            self.active -= 1
        if kind == "running":
            self.active += 1
            self.peak = max(self.peak, self.active)
        self.rows[key].update(status=kind, **details)
        self.changed = True

    def snapshot(self):
        rows = list(self.rows.values())
        extra = {}
        if self.provider=="qodercn":
            extra={"backend":"qodercn","model":self.opts.model,"reasoning_requested":"max",
                   "access":"read" if self.opts.read_files else "prompt",
                   "waiting_for_memory":self.waiting}
        if self.elastic:
            extra.update(elastic=True,peak_admission_limit=self.max_capacity)
        return {"schema":1,"run_id":self.id, "state":self.state, "limit":self.opts.jobs,
                "admission_limit":self.capacity, "worker_mib":self.worker_mib,
                "min_free_mib":self.opts.min_free_mib, "initial_free_mib":self.initial_free,
                "min_sampled_free_mib":self.min_observed_free,
                "started_at":self.started_at, "updated_at":time.time(), "peak_running":self.peak,
                "stop_reason":self.stop, "counts":dict(Counter(r["status"] for r in rows)),
                "tasks":rows,**extra}

    def save(self):
        publish(self.folder / "status.json", self.snapshot())
        self.changed = False

    async def work(self, task):
        key = task["id"]
        proc = job = pending = cancelling = sender = errors = None
        result = {"status":"failed", "reason":"launch_failed"}
        deadline = time.monotonic()+task["timeoutMs"]/1000
        try:
            params = ({"creationflags":subprocess.CREATE_NO_WINDOW} if os.name == "nt"
                      else {"start_new_session":True})
            if os.name == "nt":
                job = WindowsJob()
            if self.provider=="qodercn":
                from .qoder_cn import Result
                parser = Result(self.opts.model)
                params["env"]={**os.environ,"GOMAXPROCS":"1","GOGC":"45","GOMEMLIMIT":"80MiB"}
            else:
                parser = EventStream()
            launch = asyncio.create_subprocess_exec(
                *argv(self.cli, task, self.opts), cwd=task["cwd"],
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=subprocess.PIPE if self.provider=="qodercn" else subprocess.DEVNULL,
                limit=8*1024*1024, **params)
            proc = await asyncio.wait_for(launch, timeout=max(.001,deadline-time.monotonic()))
            if job:
                job.attach(proc.pid)
            self.update(key, "running", pid=proc.pid, started_at=time.time())
            if self.provider=="qodercn":
                errors=asyncio.create_task(_diagnostics(proc,parser))
            sender = asyncio.create_task(feed(proc, task["prompt"]))
            pending = asyncio.create_task(drain(proc, parser))
            cancelling = asyncio.create_task(self.cancel.wait())
            done,_ = await asyncio.wait((pending, cancelling), timeout=max(0,deadline-time.monotonic()),
                                        return_when=asyncio.FIRST_COMPLETED)
            if pending in done:
                rc = pending.result()
                if errors is not None:
                    await asyncio.wait_for(errors,timeout=max(.001,min(1.,deadline-time.monotonic())))
                result = parser.finish(rc)
                result["returncode"] = rc
                if result["status"] == "completed" and not result["answer"].strip():
                    result.update(status="failed",reason="missing_answer")
                if result["status"] == "limited":
                    self.stop = "model_limit"
            elif cancelling in done:
                result.update(status="cancelled",reason="cancel_requested")
            else:
                result.update(status="timeout",reason="deadline")
        except asyncio.TimeoutError:
            result.update(status="timeout",reason="launch_deadline")
        except UnicodeDecodeError:
            result.update(reason="invalid_event")
        except (OSError, RuntimeError, ValueError, OverflowError) as exc:
            result.update(reason=type(exc).__name__)
        finally:
            hanging = pending is None or not pending.done() or pending.cancelled() or pending.exception()
            watchers = [t for t in (cancelling, sender, pending,errors) if t]
            for t in watchers:
                t.cancel()
            if watchers:
                await asyncio.gather(*watchers, return_exceptions=True)
            if proc and hanging:
                await terminate(proc, job)
            if job:
                job.close()
        ended = time.time()
        publish(self.folder / (key+".result.json"), {**result,"id":key,"ended_at":ended})
        self.update(key, result["status"], ended_at=ended, reason=result["reason"],
                    usage=result.get("usage"), warnings=result.get("warnings",0))

    def interrupt(self):
        self.stop = "cancel_requested"
        self.cancel.set()

    async def run(self):
        self.folder.mkdir(mode=0o700, parents=False, exist_ok=False)
        with claim(self.folder / "owner.lock") as locked:
            if not locked:
                raise RuntimeError("run already active")
            return await self._run_locked()

    async def _run_locked(self):
        if not self.capacity and not self.wait_seconds:
            self.stop = "memory_reserve"
        self.save()
        tick = next_start = time.monotonic()
        print_id = self.opts.announce
        if print_id:
            print_id(self.id)
        loop = asyncio.get_running_loop()
        old = {}
        for sig in (signal.SIGTERM, signal.SIGINT):
            old[sig] = signal.getsignal(sig)
            signal.signal(sig, lambda *_: loop.call_soon_threadsafe(self.interrupt))
        try:
            while self.queue or self.live:
                if (self.folder / "cancel").exists():
                    self.interrupt()
                for future in tuple(self.live):
                    if future.done():
                        del self.live[future]
                        future.result()
                now = time.monotonic()
                if self.stop:
                    while self.queue:
                        record = self.queue.popleft()
                        self.update(record["id"], "not_started", reason=self.stop)
                while self.queue and len(self.live)<self.opts.jobs and now>=next_start:
                    if self.live and not self.elastic and len(self.live)>=self.capacity:
                        break
                    if self.guarded:
                        free = available_mib()
                        if free is not None:
                            self.min_observed_free = (free if self.min_observed_free is None else
                                                      min(self.min_observed_free,free))
                        # Count starting workers as well as running workers. Do not
                        # take credit for their RSS: pages may be shared. A low
                        # sample delays new admissions but never kills active jobs.
                        if self.elastic or (self.wait_seconds and not self.live):
                            self.capacity=admission_limit(self.opts.jobs,free,
                                                          self.opts.min_free_mib,self.worker_mib)
                            self.max_capacity=max(self.max_capacity,self.capacity)
                        if (len(self.live)>=self.capacity or free is None
                                or free < self.opts.min_free_mib+self.worker_mib):
                            if not self.live and not self.wait_seconds:
                                self.stop = "memory_reserve"
                            elif not self.live:
                                if self.wait_start is None:
                                    self.wait_start=now
                                    self.changed=True
                                self.waiting=True
                                if now-self.wait_start>=self.wait_seconds:
                                    self.stop="memory_reserve"
                            break
                    t = self.queue.popleft()
                    self.wait_start=None
                    self.waiting=False
                    self.update(t["id"], "starting")
                    self.live[asyncio.create_task(self.work(t))] = t["id"]
                    next_start = now + self.opts.stagger_ms/1000
                    if self.guarded:
                        next_start = max(next_start, now+0.1)
                if (self.changed and now>=tick) or now-tick>2:
                    self.save()
                    tick = now+0.12
                if self.live:
                    delay = .06
                    if self.queue and len(self.live) < self.capacity and next_start > now:
                        delay = min(delay, max(0, next_start - time.monotonic()))
                    await asyncio.wait(self.live, timeout=delay, return_when=asyncio.FIRST_COMPLETED)
                elif self.queue and not self.stop:
                    await asyncio.sleep(.4 if self.waiting else .05)
            self.waiting=False
            self.state = ("cancelled" if self.cancel.is_set() else "completed"
                          if all(r["status"]=="completed" for r in self.rows.values()) else "failed")
            self.save()
            return self.snapshot()
        finally:
            for sig, handler in old.items():
                signal.signal(sig, handler)
            if self.live:
                self.interrupt()
                await asyncio.gather(*self.live, return_exceptions=True)
