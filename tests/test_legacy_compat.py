#!/usr/bin/env python3
"""K00 legacy reference contract. Builds only an isolated copy; no network."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
BASELINE = json.loads((ROOT / "docs/K00/legacy-baseline.json").read_text(encoding="utf-8"))
SITES = BASELINE["reference_sites"]


def snapshot(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*")) if p.is_file()
    }


class LegacyCompatibility(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="esf-k00-")
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.work = Path(cls.tmp.name)
        for folder in ("core", "scripts", "tests", "schemas", "site-types", "modules", "registry"):
            shutil.copytree(ROOT / folder, cls.work / folder, ignore=shutil.ignore_patterns("__pycache__"))
        for site in SITES:
            relative = Path("examples") / site["id"]
            shutil.copytree(ROOT / relative, cls.work / relative)
        (cls.work / "public").mkdir()
        for name in ("index.html", "styles.css", "app.js", ".nojekyll"):
            shutil.copy2(ROOT / "public" / name, cls.work / "public" / name)
        cls.run_script("tests/validate_examples.py")
        cls.run_script("scripts/build_all.py")
        cls.output = cls.work / "public"

    @classmethod
    def run_script(cls, path):
        result = subprocess.run(
            [sys.executable, str(cls.work / path)], cwd=cls.work,
            capture_output=True, text=True, encoding="utf-8", timeout=60,
        )
        if result.returncode:
            raise AssertionError(f"{path} failed: {result.stdout}\n{result.stderr}")

    def test_legacy_registry_and_routes(self):
        data = json.loads((self.work / "registry/site-group.json").read_text(encoding="utf-8"))
        by_id = {record["id"]: record for record in data["sites"]}
        index = (self.output / "index.html").read_text(encoding="utf-8")
        for site in SITES:
            with self.subTest(site=site["id"]):
                self.assertEqual(by_id[site["id"]]["path"], site["route"])
                self.assertIn(f'href="{site["route"]}"', index)
                self.assertTrue((self.output / site["route"] / "index.html").is_file())

    def test_generated_inventory_and_source_integrity(self):
        for site in SITES:
            with self.subTest(site=site["id"]):
                source = self.work / "examples" / site["id"]
                dest = self.output / site["route"]
                expected = {"index.html", "styles.css", "app.js", "theory.json", *site["documents"]}
                self.assertTrue(expected.issubset(snapshot(dest)))
                self.assertEqual(
                    json.loads((dest / "theory.json").read_text(encoding="utf-8")),
                    json.loads((source / "theory.json").read_text(encoding="utf-8")),
                )
                for doc in site["documents"]:
                    self.assertEqual((source / doc).read_bytes(), (dest / doc).read_bytes())

    def test_interactive_contract_markers(self):
        for site in SITES:
            with self.subTest(site=site["id"]):
                dest = self.output / site["route"]
                data = json.loads((dest / "theory.json").read_text(encoding="utf-8"))
                self.assertEqual(data["interactive"]["type"], site["interactive"])
                page = (dest / "index.html").read_text(encoding="utf-8")
                script = (dest / "app.js").read_text(encoding="utf-8")
                self.assertIn('src="app.js"', page)
                markers = ('id="score"', 'type="range"') if site["interactive"] == "weighted-risk" else ('id="maturity"', 'data-level=')
                for marker in markers:
                    self.assertIn(marker, page)
                self.assertIn("addEventListener", script)

    def test_rebuild_determinism(self):
        before = snapshot(self.output)
        self.run_script("scripts/build_all.py")
        self.assertEqual(before, snapshot(self.output))

    def test_public_root_preserved(self):
        for name in ("index.html", "styles.css", "app.js", ".nojekyll"):
            self.assertEqual((ROOT / "public" / name).read_bytes(), (self.output / name).read_bytes())


if __name__ == "__main__":
    unittest.main(verbosity=2)
