import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from bridge import convert_arguments, launch_args
from wsl_paths import linux_path

ROOT = Path(__file__).resolve().parents[1]


class BridgeTests(unittest.TestCase):
    def test_snapshot_integrity(self):
        vendor=ROOT/"vendor"
        doc=json.loads((vendor/"manifest.json").read_text())
        names={p.relative_to(vendor).as_posix() for p in vendor.rglob("*.py")}
        self.assertEqual(names|{"LICENSE"},set(doc["files"]))
        for key,expected in doc["files"].items():
            self.assertEqual(hashlib.sha256((vendor/key).read_bytes()).hexdigest(),expected)

    def test_windows_paths_are_data(self):
        args=["--json","run",r"D:\Co op\试验 $x\tasks.json","--state=C:\\temp\\my space"]
        call=launch_args("Ubuntu-22.04","worker",r"D:\fleet\bridge.py",r"C:\repo",args)
        self.assertEqual(call[:5],["wsl.exe","--distribution","Ubuntu-22.04","--user","worker"])
        self.assertNotIn("tasks.json"," ".join(call))
        self.assertEqual(call[-2],"/mnt/d/fleet/bridge.py")
        cwd,actual=json.loads(base64.urlsafe_b64decode(call[-1]))
        self.assertEqual(cwd,"/mnt/c/repo")
        self.assertEqual(actual[2],"/mnt/d/Co op/试验 $x/tasks.json")
        self.assertEqual(actual[-1],"--state=/mnt/c/temp/my space")

    def test_reject_ambiguous_launcher_options(self):
        for distribution,user in [("-x",None),("a;echo",None),(None,"--exec"),(None,"a\nb")]:
            with self.assertRaises(ValueError):
                launch_args(distribution,user,r"D:\tool.py",r"D:\work",["doctor"])
        with self.assertRaises(ValueError):
            convert_arguments(["run","t.json","--codex-bin",r"C:\codex.exe"])
        with self.assertRaises(ValueError):
            convert_arguments(["run",r"\\network\tasks"])

    def test_relative_path_and_unicode(self):
        self.assertEqual(convert_arguments([r".\a b\x.json","--state","/tmp/α"]),
                         ["./a b/x.json","--state","/tmp/α"])

    @unittest.skipUnless(sys.platform.startswith("linux") or os.environ.get("FLEET_TEST_WSL")=="1",
                         "set FLEET_TEST_WSL=1 to run actual Windows-to-WSL fake-host test")
    def test_offline_end_to_end(self):
        program=[sys.executable,"-B",str(ROOT/"bridge.py"),"--json"]
        if os.name=="nt":
            # The fake runs on Linux with no real model call.
            program.extend(["--distro",os.environ["FLEET_TEST_DISTRO"]])
        def invoke(*args, stdin=b"", expected=0):
            p=subprocess.run([*program,*args],input=stdin,capture_output=True,
                             cwd=ROOT,timeout=45)
            self.assertEqual(p.returncode,expected,(p.stdout,p.stderr))
            return json.loads(p.stdout)
        with tempfile.TemporaryDirectory(dir=ROOT,prefix="case Ω ") as tmp:
            common=["--state",tmp]
            fake=linux_path(str(ROOT/"tests"/"fake_codex.py"))
            original="ok 两行\n' | & $() 😀"
            data=json.dumps([{"name":"first","cwd":str(ROOT),"prompt":original}],
                            ensure_ascii=False).encode()
            self.assertEqual(invoke(*common,"run","-","--dry-run",stdin=data)["count"],1)
            limited=invoke(*common,"run","-","--worker-mib","999999999",
                           "--min-free-mib","512","--dry-run",stdin=data)
            self.assertEqual(limited["admission_limit"],0)
            self.assertEqual(limited["min_free_mib"],512)
            r=invoke(*common,"--codex-bin",fake,"run","-","--run-id","batch",stdin=data)
            self.assertEqual(r["counts"],{"completed":1})
            result=invoke(*common,"read","batch","first")
            self.assertEqual(result["answer"],hashlib.sha256(original.encode()).hexdigest())
            bad=b'[{"id":"x","id":"y","prompt":"ok"}]'
            invoke(*common,"run","-","--dry-run",stdin=bad,expected=2)


if __name__=="__main__":
    unittest.main()
