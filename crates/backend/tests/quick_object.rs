//! Compare the direct writer with the assembler previously used by the plugin.
#[path = "../src/hosted/quick_object.rs"]
mod quick_object;
use object::{
    Architecture, Object, ObjectKind, ObjectSection, ObjectSymbol, SectionFlags, SymbolKind,
};
use quick_object::QuickObject;
use std::io::Write;
use std::process::{Command, Stdio};

#[test]
fn matches_gnu_assembler_layout() {
    let mut object = QuickObject::new();
    object
        .add("_Rpublic".into(), false, vec![0xb8, 42, 0, 0, 0, 0xc3])
        .unwrap();
    object
        .add("_Rprivate".into(), true, vec![0x31, 0xc0, 0xc3])
        .unwrap();
    let bytes = object.finish().unwrap();
    let actual = object::File::parse(&*bytes).unwrap();

    let tmp = tempfile::tempdir().unwrap();
    let path = tmp.path().join("reference.o");
    let mut assembler = Command::new("as")
        .args(["--64", "-o"])
        .arg(&path)
        .arg("-")
        .stdin(Stdio::piped())
        .spawn()
        .unwrap();
    assembler
        .stdin
        .take()
        .unwrap()
        .write_all(
            br#"
.section .text.rustle._Rpublic,"ax",@progbits
.p2align 4
.globl _Rpublic
.type _Rpublic,@function
_Rpublic:
.byte 184,42,0,0,0,195
.size _Rpublic,.-_Rpublic
.section .text.rustle._Rprivate,"ax",@progbits
.p2align 4
.globl _Rprivate
.type _Rprivate,@function
.hidden _Rprivate
_Rprivate:
.byte 49,192,195
.size _Rprivate,.-_Rprivate
.section .note.GNU-stack,"",@progbits
"#,
        )
        .unwrap();
    assert!(assembler.wait().unwrap().success());
    let reference = std::fs::read(path).unwrap();
    let expected = object::File::parse(&*reference).unwrap();
    for file in [&actual, &expected] {
        assert_eq!(file.kind(), ObjectKind::Relocatable);
        assert_eq!(file.architecture(), Architecture::X86_64);
        assert!(file.is_little_endian() && file.is_64());
        assert!(file.sections().all(|s| s.relocations().next().is_none()));
        let stack = file.section_by_name(".note.GNU-stack").unwrap();
        assert_eq!(stack.size(), 0);
        assert_eq!(stack.flags(), SectionFlags::Elf { sh_flags: 0 });
    }
    for name in ["_Rpublic", "_Rprivate"] {
        let a = actual.symbol_by_name(name).unwrap();
        let b = expected.symbol_by_name(name).unwrap();
        assert_eq!(a.kind(), SymbolKind::Text);
        assert_eq!(a.flags(), b.flags());
        assert_eq!(a.size(), b.size());
        assert_eq!(a.address(), b.address());
        let a = actual.section_by_index(a.section_index().unwrap()).unwrap();
        let b = expected
            .section_by_index(b.section_index().unwrap())
            .unwrap();
        assert_eq!(a.name().unwrap(), b.name().unwrap());
        assert_eq!(a.align(), 16);
        assert_eq!(a.flags(), b.flags());
        assert_eq!(a.data().unwrap(), b.data().unwrap());
    }
}

#[test]
fn rejects_invalid_or_duplicate_symbols() {
    let mut object = QuickObject::new();
    for name in ["", "name", "_Rbad\0symbol", "_Rbad.."] {
        assert!(object.add(name.into(), false, vec![0xc3]).is_err());
    }
    assert!(object.add("_Rname".into(), false, vec![]).is_err());
    object.add("_Rname".into(), false, vec![0xc3]).unwrap();
    assert!(object.add("_Rname".into(), true, vec![0xc3]).is_err());
}

#[test]
fn dwarf_maps_each_leaf_range_after_linking() {
    let mut object = QuickObject::new();
    for (name, len, file, line) in [
        ("_Rfirst", 3, "first.rs", 1),
        ("_Rsecond", 256, "second.rs", 65),
        ("_Rthird", 17, "third.rs", 16384),
    ] {
        let section = object.add(name.into(), false, vec![0xc3; len]).unwrap();
        object
            .source(section, b"mapped", file.as_bytes(), line)
            .unwrap();
    }
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    std::fs::write(root.join("quick.o"), object.finish().unwrap()).unwrap();
    assert!(
        Command::new("ld.bfd")
            .args(["-e", "_Rfirst", "-o", "quick", "quick.o"])
            .current_dir(root)
            .status()
            .unwrap()
            .success()
    );
    let data = std::fs::read(root.join("quick")).unwrap();
    let elf = object::File::parse(&*data).unwrap();
    for (name, expected) in [
        ("_Rfirst", "first.rs:1"),
        ("_Rsecond", "second.rs:65"),
        ("_Rthird", "third.rs:16384"),
    ] {
        let symbol = elf.symbol_by_name(name).unwrap();
        for address in [symbol.address(), symbol.address() + symbol.size() - 1] {
            let line = Command::new("addr2line")
                .args(["-e", "quick", &format!("{address:x}")])
                .current_dir(root)
                .output()
                .unwrap();
            assert!(line.status.success());
            assert_eq!(
                String::from_utf8(line.stdout).unwrap().trim(),
                format!("mapped/{expected}")
            );
        }
    }
}

fn frame_packet(body: u32, returns: &[u32], code: &[u8]) -> Vec<u8> {
    let mut packet = b"CFI1".to_vec();
    packet.extend(body.to_le_bytes());
    packet.extend((returns.len() as u32).to_le_bytes());
    for pc in returns {
        packet.extend(pc.to_le_bytes());
    }
    packet.extend(code);
    packet
}

#[test]
fn unwind_table_covers_real_returns_and_restores_the_next_block() {
    let mut code = vec![
        0x53, 0x55, 0x41, 0x54, 0x41, 0x55, // push rbx, rbp, r12, r13
        0x48, 0x81, 0xec, 136, 0, 0, 0, // sub rsp,136
        0x85, 0xff, 0x74, 14, // test edi,edi; je second
    ];
    let leave = [
        0x48, 0x81, 0xc4, 136, 0, 0, 0, 0x41, 0x5d, 0x41, 0x5c, 0x5d, 0x5b, 0xc3,
    ];
    code.extend(leave);
    code.extend(leave);
    let mut object = QuickObject::new();
    for (name, packet) in [
        ("_Rframed", frame_packet(13, &[31, 17], &code)),
        // 0xc3 inside the immediate is not a return.
        (
            "_Rconstant",
            frame_packet(0, &[5], &[0xb8, 0xc3, 0, 0, 0, 0xc3]),
        ),
    ] {
        let (bytes, rows) = quick_object::cfi::decode(&packet).unwrap();
        let id = object.add(name.into(), false, bytes.to_vec()).unwrap();
        object.unwind(id, rows).unwrap();
    }
    let tmp = tempfile::tempdir().unwrap();
    let root = tmp.path();
    std::fs::write(root.join("quick.o"), object.finish().unwrap()).unwrap();
    assert!(
        Command::new("ld.bfd")
            .args(["--eh-frame-hdr", "-e", "_Rframed", "-o", "quick", "quick.o"])
            .current_dir(root)
            .status()
            .unwrap()
            .success()
    );
    let data = std::fs::read(root.join("quick")).unwrap();
    let elf = object::File::parse(&*data).unwrap();
    assert!(elf.section_by_name(".eh_frame_hdr").is_some());
    let output = Command::new("readelf")
        .args(["-wf", "quick"])
        .env("LC_ALL", "C")
        .current_dir(root)
        .output()
        .unwrap();
    assert!(output.status.success());
    let frames = String::from_utf8(output.stdout).unwrap();
    for name in ["_Rframed", "_Rconstant"] {
        let symbol = elf.symbol_by_name(name).unwrap();
        let start = symbol.address();
        let end = start + symbol.size();
        assert!(frames.contains(&format!("pc={start:016x}..{end:016x}")));
    }
    assert!(frames.contains("DW_CFA_offset: r6 (rbp) at cfa-24"));
    assert_eq!(frames.matches("DW_CFA_def_cfa_offset: 176").count(), 1);
    assert_eq!(frames.matches("DW_CFA_remember_state").count(), 1);
    assert_eq!(frames.matches("DW_CFA_restore_state").count(), 1);
    assert_eq!(frames.matches("DW_CFA_same_value: r13").count(), 2);
}

#[test]
fn unknown_or_inconsistent_frames_stay_with_cranelift() {
    let code = [0x53, 0x48, 0x83, 0xec, 16, 0x48, 0x83, 0xc4, 16, 0x5b, 0xc3];
    assert!(quick_object::cfi::decode(&frame_packet(5, &[5], &code)).is_some());
    for packet in [
        vec![],
        b"CFI1".to_vec(),
        frame_packet(1, &[1], &[0x90, 0xc3]),
        frame_packet(1, &[1], &[0x53, 0x5d, 0xc3]),
        frame_packet(5, &[5, 5], &code),
        frame_packet(5, &[4], &code),
        frame_packet(5, &[u32::MAX], &code),
        frame_packet(5, &[5], &code[..10]),
    ] {
        assert!(quick_object::cfi::decode(&packet).is_none());
    }
}
