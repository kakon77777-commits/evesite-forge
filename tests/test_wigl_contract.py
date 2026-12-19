"""WIGL-00: strictly offline contract tests; no import-time I/O."""
import json
import unittest
from pathlib import Path

from core.infrastructure_governance.contract import EvidenceError, load_bytes, validate


FIXTURE = Path(__file__).resolve().parents[1] / "examples/infrastructure-governance/synthetic-observation.json"


class ContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.example = json.loads(FIXTURE.read_text(encoding="utf-8"))

    def test_valid_fixture(self):
        self.assertEqual(validate(self.example), self.example)
        self.assertEqual(load_bytes(FIXTURE.read_bytes()), self.example)

    def test_unknown_is_not_zero(self):
        record = dict(self.example, state="unknown", value=None, sample_count=0)
        self.assertIsNone(validate(record)["value"])
        with self.assertRaises(EvidenceError):
            validate(dict(record, value=0))

    def test_observed_zero_is_legal(self):
        self.assertEqual(validate(dict(self.example, value=0))["value"], 0)

    def test_disallow_missing_or_unknown_fields(self):
        for record in (dict(self.example, surprise="x"), {k: v for k, v in self.example.items() if k != "source"}):
            with self.assertRaises(EvidenceError):
                validate(record)

    def test_bad_window(self):
        with self.assertRaises(EvidenceError):
            validate(dict(self.example, window_end="2026-11-01T00:00:00Z"))
        with self.assertRaises(EvidenceError):
            validate(dict(self.example, window_end="2026-12-08"))

    def test_unit_and_count_type(self):
        for record in (dict(self.example, unit="usd"), dict(self.example, value=True), dict(self.example, sample_count=True)):
            with self.assertRaises(EvidenceError):
                validate(record)

    def test_duplicate_and_nonfinite(self):
        raw = FIXTURE.read_text(encoding="utf-8").replace('"site_id":', '"site_id": "duplicate", "site_id":')
        with self.assertRaises(EvidenceError):
            load_bytes(raw.encode())
        raw = FIXTURE.read_text(encoding="utf-8").replace('1200,', 'NaN,', 1)
        with self.assertRaises(EvidenceError):
            load_bytes(raw.encode())

    def test_byte_limit(self):
        with self.assertRaises(EvidenceError):
            load_bytes(b" " * 65537)


if __name__ == "__main__":
    unittest.main()
