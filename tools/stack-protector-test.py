"""Check stack guards and execute ordinary and tail returns with the GNU ABI."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
env = dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C")
rustc = [compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "-Ccodegen-units=1",
         "--emit=obj", "--crate-type=lib", "-Cpanic=abort", "-Apartial_stack_protector",
         "-Zallow-partial-mitigations=stack-protector",
         Path(__file__).with_suffix(".rs").resolve(), "-o", "probe.o"]

with tempfile.TemporaryDirectory() as tmp:
    def run(*args):
        return subprocess.run(args, cwd=tmp, env=env, check=True, timeout=120,
                              text=True, stdout=subprocess.PIPE).stdout

    (Path(tmp) / "caller.c").write_text("""
extern unsigned long guarded(unsigned long, double);
extern unsigned long plain(unsigned long), direct(unsigned long), indirect(unsigned long);
int main(void) {
    return guarded(40, 2.5) != 42 || plain(41) != 42 ||
           direct(51) != 52 || indirect(61) != 62;
}
""")
    for level in ("0", "3"):
        for mode in ("none", "strong", "all"):
            run(*rustc, f"-Copt-level={level}", f"-Zstack-protector={mode}")
            asm = run("objdump", "-dr", "probe.o")
            for marker in ("__stack_chk_fail", "%fs:0x28", "__rustle_ssp_"):
                if (marker in asm) != (mode != "none"):
                    raise SystemExit(f"Unexpected {marker} status at {mode}, opt-level {level}")
            for name in ("guarded", "plain", "direct", "indirect"):
                body = asm.split(f"<{name}>:\n", 1)[1].split("\n\n", 1)[0]
                if mode == "all" or (mode == "strong" and name == "guarded"):
                    if not 0 <= body.find("_save") < body.find("_check"):
                        raise SystemExit(f"Missing guards for {name} at {mode}, opt-level {level}")
                if mode == "strong" and level == "3" and name == "plain" and "__rustle_ssp_" in body:
                    raise SystemExit("Strong mode unnecessarily guarded a register-only function")
            run("gcc", "-fuse-ld=bfd", "caller.c", "probe.o", "-o", "probe")
            run("./probe")
