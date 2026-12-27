import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class CommandTests(unittest.TestCase):
    def test_custom_cli_only_offers_init_for_seedable_apps(self):
        def help_for(apps, *commands):
            code = f"from inverse import cli; cli.main({apps})"
            return subprocess.check_output(
                [sys.executable, "-c", code, *commands, "--help"], text=True
            )

        custom = "{'stock': object()}"
        self.assertNotIn("init", help_for(custom))
        self.assertIn("stock", help_for(custom, "preview"))
        mixed = "{'stock': object(), 'shop': cli.shop}"
        self.assertIn("shop", help_for(mixed, "init"))
        self.assertNotIn("stock", help_for(mixed, "init"))
        self.assertIn("stock", help_for(mixed, "observe"))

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
            bounded = run(
                "preview",
                data={
                    "where": [
                        {"field": "total_cents", "op": "<=", "value": 5500},
                        {"field": "shipping_cents", "op": "<", "other": "tax_cents"},
                    ],
                    "always": [{"field": "total_cents", "op": "<=", "value": 6200}],
                    "preserve": ["units.lamp", "units.cable", "service", "days_to_arrival"],
                    "minimize": {"units.clips": 3, "units.fuse": 1, "units.bulb": 2},
                    "max_steps": 2,
                    "max_observations": 100,
                },
            )
            self.assertEqual(
                bounded["frontier"], [{"steps": 1, "cost": 3}, {"steps": 2, "cost": 1}]
            )
            self.assertTrue(bounded["exhaustive"])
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
