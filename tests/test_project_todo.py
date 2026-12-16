import importlib.util
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "scripts" / "verify_project_todo.py"
SPEC = importlib.util.spec_from_file_location("verify_project_todo", MODULE_PATH)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
# The module has to be in sys.modules before it is executed: the dataclass
# decorator looks the module up by name, and on Python 3.11 a module that is
# not registered yet makes it fail with
# "AttributeError: 'NoneType' object has no attribute '__dict__'".
# That is why the trading pipeline has been red since 2026-12-15 and the
# collector was never deployed.
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)


class ProjectTodoValidationTests(unittest.TestCase):
    def validate_text(self, text: str, *, max_age_days=None, today=None):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "PROJECT_TODO.md"
            path.write_text(text, encoding="utf-8")
            return MODULE.validate(path, max_age_days=max_age_days, today=today)

    def test_valid_ledger(self):
        errors = self.validate_text(
            "Last reviewed: 2026-12-15 (Asia/Shanghai)\n\n"
            "1. `OPEN` Do the work. Evidence: initial state. Next: execute.\n"
        )
        self.assertEqual(errors, [])

    def test_duplicate_number_fails(self):
        errors = self.validate_text(
            "Last reviewed: 2026-12-15 (Asia/Shanghai)\n\n"
            "1. `OPEN` First. Evidence: none. Next: execute.\n"
            "1. `OPEN` Second. Evidence: none. Next: execute.\n"
        )
        self.assertTrue(any("duplicate item numbers" in error for error in errors))

    def test_invalid_status_fails(self):
        errors = self.validate_text(
            "Last reviewed: 2026-12-15 (Asia/Shanghai)\n\n"
            "1. `HISTORICAL` Historical rows are no longer accepted. Evidence: old ledger. Next: migrate.\n"
        )
        self.assertTrue(any("invalid status" in error for error in errors))

    def test_every_item_requires_evidence(self):
        errors = self.validate_text(
            "Last reviewed: 2026-12-15 (Asia/Shanghai)\n\n"
            "1. `OPEN` Work without evidence. Next: execute.\n"
        )
        self.assertTrue(any("missing evidence field" in error for error in errors))

    def test_done_requires_evidence(self):
        errors = self.validate_text(
            "Last reviewed: 2026-12-15 (Asia/Shanghai)\n\n"
            "1. `DONE` Claimed complete without proof.\n"
        )
        self.assertTrue(any("DONE requires explicit verification evidence" in error for error in errors))

    def test_active_item_requires_next(self):
        errors = self.validate_text(
            "Last reviewed: 2026-12-15 (Asia/Shanghai)\n\n"
            "1. `OPEN` Work without a next action. Evidence: none.\n"
        )
        self.assertTrue(any("active item must state next" in error for error in errors))

    def test_stale_ledger_fails(self):
        errors = self.validate_text(
            "Last reviewed: 2026-12-01 (Asia/Shanghai)\n\n"
            "1. `OPEN` Work. Evidence: none. Next: execute.\n",
            max_age_days=7,
            today=date(2026, 12, 15),
        )
        self.assertTrue(any("Last reviewed is" in error for error in errors))


if __name__ == "__main__":
    unittest.main()
