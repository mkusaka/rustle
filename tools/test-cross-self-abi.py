"""Exercise GNU and musl Linux ABIs with only the supplied Rustle backend."""
from pathlib import Path
import runpy
import sys


def arm64(compiler, backend, target):
    variadic = runpy.run_path(str(Path(__file__).with_name("test-aarch64-valist.py")))
    mixed = variadic["mixed"]
    compile_code, execute = mixed["compile_code"], mixed["execute"]
    source, fixed = mixed["fixture"]()
    code = compile_code(compiler, target, backend, source)
    for send, recv, values, result, expected in fixed:
        actual = execute(code[send], code[recv], values, result)
        if actual != expected:
            raise AssertionError((target, recv, actual, expected))
    source, extra = variadic["fixture"]()
    code = compile_code(compiler, target, backend, source)
    for send, recv, result, expected in extra:
        actual = execute(code[send], code[recv], variadic["FP"], result)
        if actual != expected:
            raise AssertionError((target, recv, actual, expected))
    print(f"{target} passed {len(fixed)} fixed and {len(extra)} variadic Rustle calls", flush=True)


def rv64(compiler, backend, target):
    variadic = runpy.run_path(str(Path(__file__).with_name("test-riscv64-variadic.py")))
    rv = variadic["rv"]
    compile_code, execute = rv["compile_code"], rv["execute"]
    source, fixed = rv["fixture"]()
    code = compile_code(compiler, target, backend, source)
    for send, recv, result, expected in fixed:
        actual = execute(code[send], code[recv], result, "f32" in send)
        if actual != expected:
            raise AssertionError((target, recv, actual, expected))
    callers, receivers, extra = variadic["fixture"]()
    sender = compile_code(compiler, target, backend, callers)
    receiver = compile_code(compiler, target, backend, receivers, linked=True)
    for send, recv, result, expected in extra:
        actual = execute(sender[send], receiver[recv], result, False)
        if actual != expected:
            raise AssertionError((target, recv, actual, expected))
    print(f"{target} passed {len(fixed)} fixed and {len(extra)} variadic Rustle calls", flush=True)


if __name__ == "__main__":
    compiler, backend = (str(Path(arg).resolve(strict=True)) for arg in sys.argv[1:])
    for libc in ("gnu", "musl"):
        arm64(compiler, backend, f"aarch64-unknown-linux-{libc}")
        rv64(compiler, backend, f"riscv64gc-unknown-linux-{libc}")
