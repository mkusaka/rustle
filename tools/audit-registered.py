"""Require complete observations for every registered toolchain route."""
from pathlib import Path
import runpy
import sys

audit = runpy.run_path(str(Path(__file__).with_name("verify-cranelift.py")))["audit_loader"]
if len(sys.argv) < 2:
    raise SystemExit("Provide at least one loader trace directory")
for directory in sys.argv[1:]:
    audit(Path(directory), strict=True)
