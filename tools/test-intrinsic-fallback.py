"""Check integer and hint intrinsics, forced fallback bodies and black_box opacity."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile

compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
tools = Path(__file__).resolve().parent
env = dict(os.environ, RUSTC_BOOTSTRAP="1")
with tempfile.TemporaryDirectory() as tmp:
    binary = Path(tmp) / "intrinsics"
    obj = Path(tmp) / "intrinsics.o"
    for source, opt, force in (
        ("test-integer-intrinsics.rs", "0", "no"),
        ("test-integer-intrinsics.rs", "0", "yes"),
        ("test-integer-intrinsics.rs", "3", "no"),
        ("test-integer-intrinsics.rs", "3", "yes"),
        ("test-select-unpredictable.rs", "0", "no"),
        ("test-select-unpredictable.rs", "3", "yes"),
        ("test-select-unpredictable.rs", "3", "no"),
        ("test-black-box.rs", "3", "no"),
    ):
        subprocess.run(
            [compiler, f"-Zcodegen-backend={backend}", "--edition=2024",
             "-Clinker=gcc", "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd",
             f"-Zforce-intrinsic-fallback={force}", f"-Copt-level={opt}", "-Ccodegen-units=1",
             f"--emit=obj={obj},link={binary}", tools / source], cwd=tmp, env=env, check=True)
        subprocess.run([binary], cwd=tmp, env=env, check=True, timeout=30)
        if source == "test-integer-intrinsics.rs" and opt == "0":
            # The same fallback body can be emitted elsewhere in the object.
            # Check the relocation at each actual call site before MIR inlining.
            dump = subprocess.check_output(["objdump", "-dr", obj], text=True)
            for name, intrinsic in (("signed_mac", "carrying_mul_add"), ("unsigned_mac", "carrying_mul_add"),
                                    ("signed_min", "integer_min"), ("unsigned_max", "integer_max"),
                                    ("merge_u128", "disjoint_bitor")):
                code = dump.partition(f"<{name}>:")[2].partition("\n\n")[0]
                if not code or (intrinsic in code) != (force == "yes"):
                    raise SystemExit(f"{name}: unexpected fallback selection with force={force}")
        if source == "test-select-unpredictable.rs" and opt == "3" and force == "no":
            dump = subprocess.check_output(["objdump", "-d", "-Mintel", obj], text=True)
            word = dump.partition("<choose_word>:")[2].partition("\n\n")[0]
            if "cmov" not in word or "call" in word:
                raise SystemExit("select_unpredictable on u64 should use a conditional move")
    # Returning the right answer cannot distinguish an opaque barrier from
    # an identity function optimized to a constant. Check the final probe.
    dump = subprocess.check_output(["objdump", "-d", "-Mintel", obj], text=True)
    scalar = dump.partition("<opaque_difference>:")[2].partition("\n\n")[0]
    pointer = dump.partition("<opaque_pointer>:")[2].partition("\n\n")[0]
    if "QWORD PTR [" not in scalar or "xor" not in scalar or "call" not in pointer:
        raise SystemExit("optimized black_box failed to retain the scalar load or pointer barrier")

    # No global or function-local CX16. Exercise the explicit GNU runtime
    # fallback even on hosts that could run a direct instruction instead.
    for opt in ("0", "3"):
        subprocess.run(
            [compiler, f"-Zcodegen-backend={backend}", "--edition=2024",
             "-Clinker=gcc", "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd",
             "-Ctarget-feature=-cmpxchg16b", "-latomic", "--cfg", "rustle_libatomic",
             f"-Copt-level={opt}", "-Ccodegen-units=1", f"--emit=obj={obj},link={binary}",
             tools / "test-atomic128.rs"], cwd=tmp, env=env, check=True)
        imports = subprocess.check_output(["nm", "-u", obj], text=True)
        dump = subprocess.check_output(["objdump", "-d", obj], text=True)
        if "__atomic_compare_exchange_16" not in imports or "cmpxchg16b " in dump:
            raise SystemExit("baseline -latomic must use libatomic without CX16 instructions")
        subprocess.run([binary], cwd=tmp, env=env, check=True, timeout=30)
