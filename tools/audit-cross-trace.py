"""Require positive Cranelift code generation and reject mixed backend traces."""
import json
from pathlib import Path
import sys


def audit(lines):
    items = 0
    for line in lines:
        line = line.strip()
        if not line.startswith("rustle:") or not line[7:].lstrip().startswith("{"):
            continue
        record = json.loads(line[7:])
        count = record.get("cranelift_items")
        if (record.get("backend") != "cranelift" or record.get("llvm") is not False
                or any(type(record.get(key)) is not int or record[key] != 0
                       for key in ("llvm_items", "rattle_functions"))
                or type(count) is not int or count < 0):
            raise RuntimeError("Expected Cranelift-only code generation in every target trace")
        items += count
    # Empty crates are valid, but each probe builds a nonempty target.
    if not items:
        raise RuntimeError("Missing positive Cranelift item count")
    return items


if __name__ == "__main__":
    with Path(sys.argv[1]).open(errors="replace") as log:
        audit(log)
