//! Validate the shape of a Rattle executable before publication. Only the
//! ELF and program headers are read, not a second copy of the code image.
use std::fs::File;
use std::io;
use std::os::unix::fs::FileExt;

const ELF_HEADER: u64 = 64;
const PROGRAM_HEADER: u64 = 56;
const SECTION_HEADER: u64 = 64;

fn invalid() -> io::Error {
    io::Error::new(
        io::ErrorKind::InvalidData,
        "invalid or truncated Rattle ELF",
    )
}

fn word(bytes: &[u8], offset: usize) -> u64 {
    u16::from_le_bytes(bytes[offset..offset + 2].try_into().unwrap()).into()
}

fn long(bytes: &[u8], offset: usize) -> u64 {
    u64::from_le_bytes(bytes[offset..offset + 8].try_into().unwrap())
}

fn fits(offset: u64, size: u64, length: u64) -> bool {
    offset.checked_add(size).is_some_and(|end| end <= length)
}

pub(super) fn validate(file: &File) -> io::Result<()> {
    let length = file.metadata()?.len();
    if length < ELF_HEADER {
        return Err(invalid());
    }
    let mut header = [0; ELF_HEADER as usize];
    file.read_exact_at(&mut header, 0)?;
    let phoff = long(&header, 32);
    let phnum = word(&header, 56);
    let shoff = long(&header, 40);
    let shnum = word(&header, 60);
    let shstr = word(&header, 62);
    if &header[..7] != b"\x7fELF\x02\x01\x01"
        || !matches!(word(&header, 16), 2 | 3) // ET_EXEC or ET_DYN
        || word(&header, 18) != 62 // EM_X86_64
        || header[20..24] != 1u32.to_le_bytes()
        || word(&header, 52) != ELF_HEADER
        || word(&header, 54) != PROGRAM_HEADER
        || phoff < ELF_HEADER
        || !(1..65535).contains(&phnum)
        || !fits(phoff, phnum * PROGRAM_HEADER, length)
    {
        return Err(invalid());
    }
    // A stripped image may omit sections. Rattle doesn't emit extended counts.
    if shoff == 0 {
        if shnum != 0 || shstr != 0 {
            return Err(invalid());
        }
    } else if shoff < ELF_HEADER
        || shstr >= shnum
        || word(&header, 58) != SECTION_HEADER
        || !fits(shoff, shnum * SECTION_HEADER, length)
    {
        return Err(invalid());
    }

    let entry = long(&header, 24);
    let mut executable_entry = false;
    let mut program = [0; PROGRAM_HEADER as usize];
    for index in 0..phnum {
        file.read_exact_at(&mut program, phoff + index * PROGRAM_HEADER)?;
        if program[..4] != 1u32.to_le_bytes() {
            // PT_LOAD
            continue;
        }
        let offset = long(&program, 8);
        let address = long(&program, 16);
        let disk = long(&program, 32);
        let memory = long(&program, 40);
        if disk > memory || !fits(offset, disk, length) || address.checked_add(memory).is_none() {
            return Err(invalid());
        }
        // PF_X, with a file-backed entry byte rather than a BSS address.
        if program[4] & 1 != 0 && entry.checked_sub(address).is_some_and(|delta| delta < disk) {
            executable_entry = true;
        }
    }
    if !executable_entry {
        return Err(invalid());
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fixture() -> [u8; 128] {
        let mut bytes = [0; 128];
        bytes[..7].copy_from_slice(b"\x7fELF\x02\x01\x01");
        bytes[16] = 3;
        bytes[18] = 62;
        bytes[20] = 1;
        bytes[24] = 120;
        bytes[32] = 64;
        bytes[52] = 64;
        bytes[54] = 56;
        bytes[56] = 1;
        bytes[64] = 1;
        bytes[68] = 5;
        bytes[96] = 128;
        bytes[104] = 144;
        bytes
    }

    fn valid(data: &[u8]) -> bool {
        let file = tempfile::tempfile().unwrap();
        file.write_all_at(data, 0).unwrap();
        validate(&file).is_ok()
    }

    #[test]
    fn rejects_truncation_at_every_offset() {
        let data = fixture();
        assert!(valid(&data));
        for n in 0..data.len() {
            assert!(!valid(&data[..n]), "truncated to {n}");
        }
    }

    #[test]
    fn checks_header_and_file_backed_executable_entry() {
        for (offset, byte) in [
            (4, 1),
            (5, 2),
            (16, 1),
            (18, 0),
            (24, 128),
            (52, 0),
            (54, 0),
            (56, 0),
            (60, 1),
            (64, 0),
            (68, 4),
            (72, 1),
            (104, 127),
        ] {
            let mut data = fixture();
            data[offset] = byte;
            assert!(!valid(&data), "invalid byte at {offset}");
        }
        for offset in [32, 40, 72, 80, 96, 104] {
            let mut data = fixture();
            data[offset..offset + 8].fill(255);
            if offset == 104 {
                data[80] = 1;
            }
            assert!(!valid(&data), "overflow at {offset}");
        }
    }
}
