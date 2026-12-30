"""Select AArch64 ISA flags and keep unsupported extensions out of cfg."""
from pathlib import Path
import sys

lib = Path(sys.argv[1]) / "src/lib.rs"
text = lib.read_text()


def insert(anchor, addition):
    global text
    if text.count(anchor) != 1:
        raise SystemExit("Unexpected AArch64 feature staging anchor")
    text = text.replace(anchor, addition + anchor)


insert("            } else if sess.target.arch == Arch::RiscV64 {", """            } else if sess.target.arch == Arch::AArch64 {
                rustle_aarch64_features(sess, &target_features)
""")
insert("    match isa_builder.finish(flags) {", """
    if sess.target.arch == Arch::AArch64 {
        for &(rust, flag) in RUSTLE_AARCH64_FLAGS {
            let enabled = sess.internal_target_features.contains(&Symbol::intern(rust));
            isa_builder.set(flag, if enabled { "true" } else { "false" }).unwrap();
        }
    }
""")

text += """

// Both pinned Cranelift arm64 backends expose these ISA settings.
const RUSTLE_AARCH64_FLAGS: &[(&str, &str)] = &[
    ("lse", "has_lse"), ("fp16", "has_fp16"),
    ("dotprod", "has_dotprod"), ("i8mm", "has_i8mm"),
];

fn rustle_aarch64_features(sess: &EarlySession, defaults: &[Symbol]) -> UnordSet<Symbol> {
    // Restrict the pinned compiler's CPU defaults to supported operations.
    // rustc expands architectural revisions and applies ordered user toggles.
    let cpu: &[&str] = match sess.target.cpu.as_ref() {
        "apple-a7" => &["aes", "sha2"],
        "apple-a12" => &["aes", "sha2", "v8.3a", "fp16"],
        "apple-m1" => &["v8.4a", "fp16"],
        _ => &[],
    };
    let features = rustc_codegen_ssa::target_features::internal_target_features::<0>(
        sess,
        |_| Default::default(),
        |name| {
            defaults.contains(&Symbol::intern(name)) || cpu.contains(&name)
                || sess.target.features.split(',').any(|flag| match flag {
                    "+v8r" => matches!(name, "crc" | "lse"),
                    "+crypto" => matches!(name, "aes" | "sha2"),
                    _ => flag.strip_prefix('+') == Some(name),
                })
        },
    );
    let abi = sess.target.abi_required_features();
    for &name in abi.required {
        if !features.contains(&Symbol::intern(name)) {
            sess.dcx().fatal(format!("Rustle AArch64 ABI requires feature {name}"));
        }
    }
    for &name in abi.incompatible {
        if features.contains(&Symbol::intern(name)) {
            sess.dcx().fatal(format!("Rustle AArch64 ABI forbids feature {name}"));
        }
    }
    // The backend provides dedicated lowering for these intrinsics in
    // llvm_aarch64.rs. Do not advertise whole CPU revisions or SVE.
    ["neon", "aes", "sha2", "sha3", "crc"].into_iter()
        .chain(RUSTLE_AARCH64_FLAGS.iter().map(|&(rust, _)| rust))
        .map(Symbol::intern)
        .filter(|sym| features.contains(sym))
        .collect()
}
"""
lib.write_text(text)
