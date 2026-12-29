"""Stage optional outlined GNU libasan memory checks on x86-64 Linux."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"
lib = src / "lib.rs"
base = src / "base.rs"
text = lib.read_text()
source = base.read_text()
start = "        let system_lsan = "
end = "        for (requested, flag) in ["
anchor = "    *pool = fx.constants_cx.finalize(fx.tcx, &mut *fx.module);"
if text.count(start) != 1 or source.count(anchor) != 1:
    raise SystemExit("Unexpected CLIF sanitizer staging")
gate = text[text.index(start):text.index(end, text.index(start))]
address = gate.replace("system_lsan", "system_asan").replace("::LEAK", "::ADDRESS").replace("liblsan.so", "libasan.so")
text = text.replace(gate, gate + address)
text = text.replace("!system_lsan,", "!system_lsan && !system_asan,")
text = text.replace("(system_lsan && !z.sanitizer_", "((system_asan || system_lsan) && !z.sanitizer_")
recover = "(system_asan || system_lsan) && !z.sanitizer_recover.is_empty()"
if text.count(recover) != 1:
    raise SystemExit("Unexpected sanitizer recovery gate")
text = text.replace(recover, recover + " && !(system_asan && z.sanitizer_recover == rustc_target::spec::SanitizerSet::ADDRESS)")
text = text.replace("System LeakSanitizer requires", "System sanitizer requires")
lib.write_text(text.replace("(rustle-lsan-v1)", "(rustle-lsan-v1) (rustle-asan-access-v1)"))
source = source.replace(anchor, anchor + """
    if tcx.sess.sanitizers().contains(rustc_target::spec::SanitizerSet::ADDRESS)
        && !tcx.codegen_instance_attrs(instance.def).sanitizers.disabled
            .contains(rustc_target::spec::SanitizerSet::ADDRESS)
    {
        let recover = tcx.sess.opts.unstable_opts.sanitizer_recover.contains(rustc_target::spec::SanitizerSet::ADDRESS);
        rustle_address_checks(module, &mut func, recover);
    }
""")
base.write_text(source + "\n" + Path(__file__).with_suffix(".rs").read_text())
