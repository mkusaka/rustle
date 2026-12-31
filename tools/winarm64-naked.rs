// rustc surrounds a public naked function with COFF-only directives.
// Give each one its own ELF section until we can attach its COFF COMDAT.
// Keep unknown forms intact so GNU as diagnoses them.
fn rustle_arm64_naked(asm: &mut String, start: usize) {
    let mut lines = asm[start..].trim_start().lines();
    let Some(name) = lines.next().and_then(|s| s.strip_prefix(".def ")) else {
        return;
    };
    if name.is_empty()
        || !name
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"_.$".contains(&c))
        || lines.next() != Some(".scl 2")
        || lines.next() != Some(".type 32")
        || lines.next() != Some(".endef")
    {
        return;
    }
    let Some(section) = lines.next() else { return };
    let flavor = if section == format!(r#".section .text${name},"xr",one_only,{name}"#) {
        "gnu"
    } else if section == format!(r#".section .text,"xr",one_only,{name}"#) {
        "ms"
    } else {
        return;
    };
    if lines.next() != Some(&format!(".globl {name}")) {
        return;
    }
    let Some(align) = lines
        .next()
        .and_then(|s| s.strip_prefix(".balign "))
        .and_then(|s| s.parse::<u32>().ok())
    else {
        return;
    };
    if lines.next() != Some(&format!("{name}:")) || !align.is_power_of_two() || align > 8192 {
        return;
    }
    let mut text = format!(
        ".pushsection .rustle.coff.{flavor}.{name},\"ax\",%progbits\n.globl {name}\n.balign {align}\n{name}:\n"
    );
    for line in lines {
        text.push_str(line);
        text.push('\n');
    }
    text.push_str(".popsection\n");
    asm.truncate(start);
    asm.push_str(&text);
}
