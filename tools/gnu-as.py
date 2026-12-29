"""Make GNU assembly unconditional in the pinned Cranelift source."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"
path = src / "global_asm.rs"
text = path.read_text()
start = text.index('    if option_env!("CG_CLIF_FORCE_GNU_AS").is_some() {')
fallback = text.index('    } else {\n        // Escape { and }', start)
end = text.index('\n    Ok(())', fallback)
if text[fallback:end].count('"-Zcodegen-backend=llvm"') != 1:
    raise SystemExit("Unexpected Cranelift assembler fallback")
body = text[text.index("\n", start) + 1:fallback]
text = text[:start] + "".join(line[4:] for line in body.splitlines(True)) + text[end:]
start = text.index("            target: match &sess.opts.target_triple {")
end = text.index("            },\n", start) + len("            },\n")
text = text[:start] + text[end:]
text = text.replace("    target: String,\n", "")
if "codegen-backend=llvm" in text or "config.target" in text:
    raise SystemExit("Unexpected assembler target dependency")
path.write_text(text)
path = src / "lib.rs"
text = path.read_text()
if text.count("Cranelift version: {}") != 1:
    raise SystemExit("Unexpected backend version declaration")
path.write_text(text.replace("Cranelift version: {}", "Cranelift version: {} (rustle-gnu-as-v1)"))
