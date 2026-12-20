"""Condition 0. Run from the candidate repository root."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest


EXPECTED_LANES = {
    "wiki.build_check": "build-check",
    "wiki.unit": "unit",
    "wiki.contracts": "contracts",
    "wiki.install": "install",
    "wiki.uninstall": "uninstall",
}


class FactoryContract(unittest.TestCase):
    def test_five_inventory_lanes_pass_and_publish_results(self):
        for script in ("ci/lane-inventory.sh", "ci/lane.sh"):
            self.assertTrue(os.access(script, os.X_OK), f"{script} must be executable")
        self.assertTrue(Path("ci/factory/Dockerfile").is_file())
        self.assertFalse(Path("ci/lane-build.sh").exists())

        inventory = subprocess.run(
            ["bash", "ci/lane-inventory.sh"],
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(inventory.returncode, 0, inventory.stderr)
        rows = inventory.stdout.splitlines()
        self.assertEqual(len(rows), len(EXPECTED_LANES))
        self.assertEqual(dict(row.split("\t") for row in rows), EXPECTED_LANES)

        with tempfile.TemporaryDirectory() as directory:
            results = Path(directory)
            for index, row in enumerate(rows):
                command = row.split("\t")[1]
                with self.subTest(command=command):
                    lane = subprocess.run(
                        ["bash", "ci/lane.sh", "--one", str(index), command],
                        env=dict(os.environ, FP_GATE_TMP=directory),
                        capture_output=True, text=True, timeout=60,
                    )
                    self.assertEqual(lane.returncode, 0, lane.stderr)
                    output = results / f"{index}.out"
                    self.assertTrue(output.is_file())
                    self.assertEqual(
                        (results / f"{index}.rc").read_text().strip(),
                        "0",
                        output.read_text(errors="replace")[-2000:],
                    )
                    self.assertGreaterEqual(float((results / f"{index}.sec").read_text()), 0)
                    self.assertFalse((results / f"{index}.rc.tmp").exists())


if __name__ == "__main__":
    unittest.main()
