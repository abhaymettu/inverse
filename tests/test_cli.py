import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class CommandTests(unittest.TestCase):
    def test_disposable_cli(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "shop #1?.db"

            def run(command, *args, data=None, ok=True):
                proc = subprocess.run(
                    [sys.executable, "-m", "inverse", command, "shop", str(path), *args],
                    input=json.dumps(data),
                    text=True,
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0 if ok else 1, proc.stderr)
                return json.loads(proc.stdout if ok else proc.stderr)

            run("observe", ok=False)
            self.assertFalse(path.exists())
            initial = run("init")
            self.assertEqual(run("init", ok=False)["error"], "FileExistsError")
            request = {
                "target": {"total_cents": 5500},
                "max_steps": 1,
                "preserve": ["days_to_arrival"],
            }
            r = run("preview", data=request)
            run("apply", "--choose", "guess", data=r, ok=False)
            self.assertEqual(run("observe"), initial)
            choice = r["plans"][0]["id"]
            receipt = run("apply", "--choose", choice, data=r)
            self.assertEqual(receipt["status"], "applied")
            self.assertEqual(run("observe")["total_cents"], 5500)
            self.assertEqual(
                run("apply", "--choose", choice, data=r, ok=False)["error"], "StalePlan"
            )
