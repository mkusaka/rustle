// GNU as supports DIT in Armv8.4-A, but rejects LLVM's standalone
// .arch_extension dit. Preserve the active ISA and scope by translating
// only a balanced, single-instruction block. Let GAS validate registers.
fn rustle_gnu_dit(input: &str) -> String {
    fn instruction(line: &str) -> Option<String> {
        let line = line.trim();
        let (op, operands) = line.split_once(char::is_whitespace)?;
        let (lhs, rhs) = operands.split_once(',')?;
        let (lhs, rhs) = (lhs.trim(), rhs.trim());
        let register = |name: &str| {
            name == "xzr" || name.strip_prefix('x').is_some_and(|n| {
                n.parse::<u8>().is_ok_and(|value| value < 31 && value.to_string() == n)
            })
        };
        match (op, lhs, rhs) {
            ("msr", "dit", "#0" | "#0x0") => Some(".inst 0xd503405f".into()),
            ("msr", "dit", "#1" | "#0x1") => Some(".inst 0xd503415f".into()),
            ("msr", "dit", reg) if register(reg) => Some(format!("msr S3_3_C4_C2_5, {reg}")),
            ("mrs", reg, "dit") if register(reg) => Some(format!("mrs {reg}, S3_3_C4_C2_5")),
            _ => None,
        }
    }

    let mut result = String::with_capacity(input.len());
    let mut lines = input.split_inclusive('\n');
    while let Some(line) = lines.next() {
        if line.trim() == ".arch_extension dit" {
            let mut lookahead = lines.clone();
            if let (Some(op), Some(end)) = (lookahead.next(), lookahead.next()) {
                if end.trim() == ".arch_extension nodit" {
                    if let Some(replacement) = instruction(op) {
                        result.push_str("\n");
                        result.push_str(&replacement);
                        result.push_str("\n\n");
                        lines = lookahead;
                        continue;
                    }
                }
            }
        }
        result.push_str(line);
    }
    result
}
