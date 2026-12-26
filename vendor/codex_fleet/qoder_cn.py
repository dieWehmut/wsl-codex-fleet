"""A narrow adapter for the standalone Qoder CLI CN.

Use stdin, a single attempt, the requested model and explicit tool permissions.
Only a terminal JSON result is accepted. Do not persist stdout, stderr, session
IDs, tool arguments or unrecognized provider metadata.
"""
from __future__ import annotations
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from .fleet_events import _bounded_answer, _is_model_limit, _reject_constant
from .fleet_resources import available_mib

# Observed modelUsage aliases. Refuse an unknown routing ID instead of
# silently crediting the job to the wrong model.
MODELS = {"Kimi-K3.1-Pro": "kmodel_latest", "DeepSeek-Flash": "dfmodel"}
DEFAULT = "DeepSeek-Flash"


def resolve(binary=None):
    if not binary:
        binary = "qoderclicn"
    absolute = os.path.isabs(binary)
    hit = binary if absolute else shutil.which(binary)
    if not hit and not absolute and binary == "qoderclicn":
        name = "qoderclicn.exe" if os.name == "nt" else "qoderclicn"
        candidate = Path.home()/".qoder-cn"/"bin"/"qoderclicn"/name
        if candidate.is_file():
            hit = str(candidate)
    if not hit or not Path(hit).is_file():
        raise FileNotFoundError("Qoder CLI CN executable missing")
    path = Path(hit).resolve(strict=True)
    suffix = path.suffix.casefold()
    if suffix == ".py" and absolute:
        return [sys.executable,"-B",str(path)]
    if suffix in (".cmd",".bat",".ps1",".py") or (os.name=="nt" and suffix!=".exe"):
        raise ValueError("use the native executable")
    if not os.access(path,os.X_OK):
        raise ValueError("not executable")
    return [str(path)]


def doctor(binary):
    cli = resolve(binary)
    def probe(arg):
        return subprocess.run([*cli,arg], stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, timeout=25, check=False,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name=="nt" else 0)
    v=probe("--version")
    listing=probe("--list-models")
    version=re.search(r"\b\d+\.\d+\.\d+\b",v.stdout[:256].decode("utf8","replace"))
    available={s.strip() for s in listing.stdout.decode("utf8","replace").splitlines()}
    supported=[key for key in MODELS if key in available] if listing.returncode==0 else []
    return {"backend":"qodercn","executable":v.returncode==0,
            "qoder_version":version.group() if version else None,
            "available_models":supported,"catalog_exit":listing.returncode,
            "available_mib":available_mib(),"generation_tested":False,
            "native_subagents":False}


def argv(cli,task,options):
    if task["sandbox"]!="read-only" or options.model not in MODELS:
        raise ValueError("invalid Qoder assignment")
    permitted="Read" if options.read_files else ""
    return [*cli,"-w",task["cwd"],"-m",options.model,"--reasoning-effort","max",
            "--strict-mcp-config","--permission-mode","dont_ask","--tools",permitted,
            "-p","--max-model-request-retries","0","--no-session-persistence",
            "--output-format","json"]


def unique(pairs):
    out={}
    for k,v in pairs:
        if k in out:
            raise ValueError("duplicate result field")
        out[k]=v
    return out


def _count(d,key):
    n=d.get(key,0)
    if type(n) is not int or n<0 or n>2**63-1:
        raise ValueError("unexpected usage")
    return n


def _is_limit(obj):
    if _is_model_limit(obj):
        return True
    fields=("code","message","result","status","error","subtype")
    msg=" ".join(str(obj.get(k,""))[:16384] for k in fields).casefold()
    return _is_model_limit({"message":msg}) or "too many requests" in msg or bool(re.search(
        r"\b429\b|insufficient (?:credits?|balance)|quota exhausted|额度(?:不足|耗尽)|请求过于频繁|达到用量上限",msg))


class Result:
    """Decode one non-streaming JSON envelope, keeping multiline answers intact."""
    def __init__(self,model):
        self.model=model
        self.parts=[]
        self.size=0
        self.limit_seen=False

    def feed(self,line):
        self.size+=len(line.encode("utf8"))
        if self.size <= 2*1024**2:
            self.parts.append(line)

    def note_stderr(self,raw):
        if _is_limit({"result":raw.decode("utf8","replace")}):
            self.limit_seen=True

    def finish(self,rc):
        def failed(reason):
            return {"status":"failed","reason":reason,"answer":""}
        def limited():
            return {"status":"limited","reason":"model_limit","answer":""}
        if self.size > 2*1024**2:
            return failed("response_over_limit")
        try:
            data=json.loads("".join(self.parts),object_pairs_hook=unique,parse_constant=_reject_constant)
        except (ValueError,RecursionError):
            return limited() if self.limit_seen else failed("invalid_event")
        if isinstance(data,dict) and data.get("type")=="error" and _is_limit(data):
            return limited()
        if not isinstance(data,dict) or data.get("type")!="result":
            return limited() if self.limit_seen else failed("missing_result")
        if rc!=0 or data.get("is_error") is not False or data.get("subtype")!="success":
            return limited() if self.limit_seen or _is_limit(data) else failed("provider_error")
        if data.get("permission_denials"):
            return failed("tool_denied")
        result=data.get("result")
        if not isinstance(result,str) or not result.strip():
            return failed("missing_answer")
        usage=data.get("modelUsage")
        expect=MODELS[self.model]
        if not isinstance(usage,dict) or len(usage)!=1 or next(iter(usage)) not in (expect,self.model):
            return failed("unexpected_model")
        identity=next(iter(usage))
        actual=usage[identity]
        if not isinstance(actual,dict):
            return failed("invalid_usage")
        try:
            counts={name:_count(actual,key) for name,key in (
                ("input_tokens","inputTokens"),("output_tokens","outputTokens"),
                ("cached_input_tokens","cacheReadInputTokens"))}
            credits=actual.get("credits")
            if credits is not None:
                if type(credits) not in (float,int) or not 0<=credits<=1e15 or not math.isfinite(credits):
                    return failed("invalid_usage")
                counts["credits"]=credits
            answer=_bounded_answer(result)
            if answer!=result:
                return failed("oversized_or_invalid_answer")
        except (UnicodeError,OverflowError,ValueError):
            return failed("invalid_usage")
        return {"status":"completed","reason":"ok","answer":answer,"usage":counts,
                "backend":"qodercn","model":self.model,"model_id":identity,"warnings":0}
