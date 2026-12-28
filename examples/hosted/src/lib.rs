//! A byte filter that leaves line endings intact.

#[inline(never)]
pub fn transform(byte: u8, mask: u8) -> u8 {
    byte ^ mask
}

#[inline(never)]
pub fn line_ending(byte: u8) -> bool {
    matches!(byte, b'\n' | b'\r')
}

/// XOR each byte except carriage return and line feed.
///
/// ```
/// let mut bytes = b"Hello\n".to_vec();
/// byte_filter::apply(&mut bytes, 32);
/// assert_eq!(bytes, b"hELLO\n");
/// ```
pub fn apply(bytes: &mut [u8], mask: u8) {
    for byte in bytes {
        if !line_ending(*byte) {
            *byte = transform(*byte, mask);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn all_values() {
        for x in 0..=u8::MAX {
            assert_eq!(transform(x, 0x55), x ^ 0x55);
            assert_eq!(line_ending(x), x == 10 || x == 13);
        }
    }

    #[test]
    fn line_endings() {
        let mut bytes = b"abc\r\nXYZ".to_vec();
        apply(&mut bytes, 32);
        assert_eq!(bytes, b"ABC\r\nxyz");
    }
}
