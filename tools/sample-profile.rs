// Read only flat, line-based LLVM text samples. Never fold call contexts,
// probe metadata or discriminators into unrelated source lines.
pub(crate) fn read_samples(
    input: &str,
) -> Result<std::collections::HashMap<String, std::collections::HashMap<u32, u64>>, String> {
    use std::collections::HashMap;

    fn number(text: &str, line: usize, field: &str) -> Result<u64, String> {
        let invalid = || format!("sample profile line {line}: invalid {field}");
        if !text.bytes().all(|byte| byte.is_ascii_digit()) {
            return Err(invalid());
        }
        text.parse().map_err(|_| invalid())
    }

    let mut lines = input
        .lines()
        .enumerate()
        .filter(|(_, line)| {
            let text = line.trim_start_matches(' ');
            !text.is_empty() && !text.starts_with('#')
        })
        .map(|(index, text)| (index + 1, text))
        .peekable();
    let mut samples = HashMap::new();
    while let Some((line, header)) = lines.next() {
        // Split from the right so Rust paths can contain ::.
        let malformed = || format!("sample profile line {line}: expected symbol:total:head");
        let (prefix, head) = header.rsplit_once(':').ok_or_else(malformed)?;
        let (symbol, total) = prefix.rsplit_once(':').ok_or_else(malformed)?;
        if symbol.is_empty()
            || symbol.starts_with(['[', '!', '+', '-'])
            || symbol.as_bytes()[0].is_ascii_digit()
            || symbol.chars().any(|c| c.is_control() || c.is_whitespace())
            || symbol.split("::").any(|part| part.is_empty() || part.contains(':'))
        {
            return Err(malformed());
        }
        number(total, line, "total count")?;
        number(head, line, "head count")?;
        if samples.contains_key(symbol) {
            return Err(format!("sample profile line {line}: duplicate symbol"));
        }
        let mut rows = HashMap::new();
        while let Some((line, row)) = lines.next_if(|(_, row)| row.starts_with(' ')) {
            let (location, count) = row[1..].split_once(": ").ok_or_else(|| {
                format!("sample profile line {line}: expected offset: count")
            })?;
            let offset = location.strip_suffix(".0").unwrap_or(location);
            if offset.contains('.') {
                return Err(format!("sample profile line {line}: unsupported discriminator"));
            }
            // LLVM's relative source line offset is limited to 16 bits.
            let offset = u16::try_from(number(offset, line, "line offset")?)
                .map_err(|_| format!("sample profile line {line}: line offset out of range"))?;
            let count = number(count, line, "sample count")?;
            if rows.insert(u32::from(offset), count).is_some() {
                return Err(format!("sample profile line {line}: duplicate line offset"));
            }
        }
        samples.insert(symbol.to_owned(), rows);
    }
    if samples.is_empty() {
        return Err("empty sample profile".to_owned());
    }
    Ok(samples)
}
