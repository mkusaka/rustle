"""Emit split DWARF 2 through 5 for x86-64, AArch64 and RV64 GNU/Linux ahead-of-time objects."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"


def replace(name, before, after):
    path = src / name
    text = path.read_text()
    if text.count(before) != 1:
        raise SystemExit(f"Unexpected split-DWARF anchor in {name}: {before[:40]}")
    path.write_text(text.replace(before, after))


replace("lib.rs", "Cranelift version: {}", "Cranelift version: {} (rustle-dwo-v1) (rustle-aarch64-dwo-v1) (rustle-rv64-dwo-v1)")
module = "debuginfo/mod.rs"
replace(module, "    embed_source: bool,", """    embed_source: bool,
    split: Option<(std::path::PathBuf, Vec<u8>)>,
    addresses: Vec<Address>,
    single_dwo: bool,""")
anchor = "        let producer = producer(tcx.sess);"
replace(module, anchor, """        let split = tcx.output_filenames(()).split_dwarf_path(
            tcx.sess.split_debuginfo(), tcx.sess.opts.unstable_opts.split_dwarf_kind, cgu_name,
        ).map(|path| {
            let map = tcx.sess.source_map();
            let name = map.path_mapping().to_real_filename(map.working_dir(), path.clone());
            let name = name.path(RemapPathScopeComponents::DEBUGINFO);
            (path, name.as_os_str().as_encoded_bytes().to_vec())
        });
""" + anchor)
replace(module, "            embed_source,", """            embed_source,
            split,
            addresses: Vec::new(),
            single_dwo: tcx.sess.opts.unstable_opts.split_dwarf_kind
                == rustc_session::config::SplitDwarfKind::Single,""")
anchor = "            root.set(gimli::DW_AT_producer,"
replace(module, anchor, """            if split.is_some() {
                // Reserve the first eight attribute bytes for the content ID.
                root.set(gimli::DW_AT_GNU_dwo_id, AttributeValue::Data8(0));
            }
""" + anchor)
replace(module, "        expr.op_addr(address_for_data(data_id));", """        if self.split.is_some() {
            use gimli::write::Writer;
            let mut code = gimli::write::EndianVec::new(self.endian);
            let opcode = if tcx.sess.dwarf_version() == 5 { gimli::DW_OP_addrx } else { gimli::DW_OP_GNU_addr_index };
            code.write_u8(opcode.0).unwrap();
            code.write_uleb128(self.addresses.len() as u64).unwrap();
            self.addresses.push(address_for_data(data_id));
            expr = Expression::raw(code.into_vec());
        } else {
            expr.op_addr(address_for_data(data_id));
        }""")
replace(module, "            entry.set(gimli::DW_AT_low_pc, AttributeValue::Address(address_for_func(func_id)));",
        """            let addr = address_for_func(func_id);
            let value = if debug_context.split.is_some() {
                let slot = debug_context.addresses.len();
                debug_context.addresses.push(addr);
                AttributeValue::Udata(slot as u64)
            } else {
                AttributeValue::Address(addr)
            };
            entry.set(gimli::DW_AT_low_pc, value);""")
# Before DWARF 4 DW_AT_high_pc must be an address, not a byte count.
anchor = "            let entry = debug_context.dwarf.unit.get_mut(entry_id);"
replace(module, anchor, "            let absolute_end = debug_context.dwarf.unit.version() < 4;\n" + anchor)
replace(module, """            // Using Udata for DW_AT_high_pc requires at least DWARF4
            entry.set(gimli::DW_AT_high_pc, AttributeValue::Udata(u64::from(end)));""", """            let high_pc = if absolute_end {
                let Address::Symbol { symbol, addend } = addr else { unreachable!() };
                let end_addr = Address::Symbol { symbol, addend: addend + i64::from(end) };
                if debug_context.split.is_some() {
                    let slot = debug_context.addresses.len();
                    debug_context.addresses.push(end_addr);
                    AttributeValue::Udata(slot as u64)
                } else {
                    AttributeValue::Address(end_addr)
                }
            } else {
                AttributeValue::Udata(u64::from(end))
            };
            entry.set(gimli::DW_AT_high_pc, high_pc);""")
emit = "debuginfo/emit.rs"
replace(emit, "pub(crate) fn emit(&mut self, product: &mut ObjectProduct) {",
        "pub(crate) fn emit(&mut self, product: &mut ObjectProduct) -> std::io::Result<()> {")
replace(emit, "        });\n    }\n}", "        });\n        Ok(())\n    }\n}")
anchor = "        let mut section_map = FxHashMap::default();"
replace(emit, anchor, anchor + """
        if self.dwarf.unit.version() == 5
            && self.dwarf.unit.get(self.dwarf.unit.root()).get(gimli::DW_AT_GNU_dwo_id).is_some()
        {
            let info = &mut sections.debug_info.writer;
            let mut bytes = info.take();
            split_header(&mut bytes, gimli::DW_UT_skeleton)?;
            info.write(&bytes).unwrap();
            let abbrev = &mut sections.debug_abbrev.writer;
            let bytes = split_abbrev(abbrev.slice(), 5, true)?;
            abbrev.take();
            abbrev.write(&bytes).unwrap();
        }
        if !self.addresses.is_empty() {
            self.write_addresses(product, &mut sections, &mut section_map);
        }""")
with (src / emit).open("a") as output:
    output.write("\n" + Path(__file__).with_suffix(".rs").read_text())
replace("driver/aot.rs", """    if let Some(mut debug) = debug {
        debug.emit(&mut product);
    }""", """    let mut dwarf_object = None;
    if let Some(mut debug) = debug {
        dwarf_object = debug.write_dwo(&mut product).map_err(|e| format!("writing split DWARF: {e}"))?;
        debug.emit(&mut product).map_err(|e| format!("writing debug information: {e}"))?;
    }""")
replace("driver/aot.rs", "        dwarf_object: None,", "        dwarf_object,")
# rustc discards allocator temporary objects even in unpacked mode. They
# have no source DIEs and must not reference a sidecar that will disappear.
anchor = "        let mut allocator_module = make_module(tcx, module_name, false);"
replace("driver/aot.rs", anchor, anchor + """
        if tcx.sess.split_debuginfo() != rustc_target::spec::SplitDebuginfo::Off {
            allocator_module.debug_context = None;
        }""")
