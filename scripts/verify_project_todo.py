#!/usr/bin/env python3
"""Validate the single project TODO ledger before a release is accepted."""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path


VALID_STATUSES = {"OPEN", "IN_PROGRESS", "VERIFY", "BLOCKED", "DONE"}
DATE_RE = re.compile(r"^Last reviewed:\s+(\d{4}-\d{2}-\d{2})\s+\(Asia/Shanghai\)\s*$")
ITEM_RE = re.compile(r"^(\d+)\.\s+`([A-Z_]+)`\s+(.+)$")
DONE_EVIDENCE_RE = re.compile(
    r"(?i)(evidence:|commit `?[0-9a-f]{7,40}`?|passed|ok\b|sha-?256|backup|"
    r"verified|readback|actions run|deployed|production|tests? \d+|exit 0)"
)
NEXT_RE = re.compile(r"(?i)(next:|blocked by:|remaining:)")
EVIDENCE_RE = re.compile(r"(?i)evidence:")


@dataclass(frozen=True)
class TodoItem:
    number: int
    status: str
    text: str


def parse_ledger(path: Path) -> tuple[date | None, list[TodoItem], list[str]]:
    text = path.read_text(encoding="utf-8")
    errors: list[str] = []
    reviewed: date | None = None
    items: list[TodoItem] = []

    for line_number, raw_line in enumerate(text.splitlines(), 1):
        line = raw_line.strip()
        if not reviewed and line.startswith("Last reviewed:"):
            match = DATE_RE.match(line)
            if not match:
                errors.append("line %d: Last reviewed must use YYYY-MM-DD (Asia/Shanghai)" % line_number)
            else:
                try:
                    reviewed = date.fromisoformat(match.group(1))
                except ValueError:
                    errors.append("line %d: invalid date" % line_number)
            continue

        match = ITEM_RE.match(line)
        if not match:
            continue
        number = int(match.group(1))
        status = match.group(2)
        body = match.group(3)
        items.append(TodoItem(number=number, status=status, text=body))
        if status not in VALID_STATUSES:
            errors.append("item %d: invalid status %s" % (number, status))
        if not body:
            errors.append("item %d: missing objective" % number)
        if not EVIDENCE_RE.search(body):
            errors.append("item %d: missing evidence field" % number)
        if status == "DONE" and not DONE_EVIDENCE_RE.search(body):
            errors.append("item %d: DONE requires explicit verification evidence" % number)
        if status in {"OPEN", "IN_PROGRESS", "VERIFY", "BLOCKED"} and not NEXT_RE.search(body):
            errors.append("item %d: active item must state next: or blocked by:" % number)

    if reviewed is None:
        errors.append("missing Last reviewed line")
    numbers = [item.number for item in items]
    duplicates = sorted({number for number in numbers if numbers.count(number) > 1})
    if duplicates:
        errors.append("duplicate item numbers: %s" % ", ".join(map(str, duplicates)))
    if not items:
        errors.append("ledger contains no numbered items")
    return reviewed, items, errors


def validate(path: Path, max_age_days: int | None = None, today: date | None = None) -> list[str]:
    reviewed, items, errors = parse_ledger(path)
    if reviewed is not None and max_age_days is not None:
        current = today or date.today()
        age = (current - reviewed).days
        if age > max_age_days:
            errors.append("Last reviewed is %d days old; max age is %d" % (age, max_age_days))
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", nargs="?", type=Path, default=Path(__file__).resolve().parents[1] / "PROJECT_TODO.md")
    parser.add_argument("--max-age-days", type=int, default=None)
    parser.add_argument("--today", type=date.fromisoformat, default=None)
    args = parser.parse_args(argv)

    errors = validate(args.path, max_age_days=args.max_age_days, today=args.today)
    if errors:
        print("TODO ledger validation failed:", file=sys.stderr)
        for error in errors:
            print("- " + error, file=sys.stderr)
        return 1

    _, items, _ = parse_ledger(args.path)
    active = [item for item in items if item.status != "DONE"]
    print("TODO ledger valid: %d items, %d active" % (len(items), len(active)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
