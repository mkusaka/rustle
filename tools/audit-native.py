"""Check installed native compiler and sysroot artifacts without executing them."""
import argparse
from collections import Counter
import mmap
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys

TARGET = "x86_64-unknown-linux-gnu"
ARM64 = "aarch64-unknown-linux-gnu"
HOST_TARGETS = (TARGET, ARM64)
SECTION = re.compile(rb"^\s*\[\s*[0-9]+\]\s+(\S+)", re.M)
LLVM_LIBS = ("libLLVM", "libclang", "liblld", "libLTO", "librustc_codegen_llvm", "LLVMgold",
             "libcompiler_rt", "libcompiler-rt")
DYNAMIC_LIBRARY = re.compile(
    rb"^[ \t]*0x[0-9a-fA-F]+[ \t]+\((NEEDED|SONAME|FILTER|AUXILIARY|AUDIT|DEPAUDIT)\).*?\[(.*)\]$", re.M
)
ELF_HEADER = re.compile(rb"^ *(Class|Machine|Data): +(.+)$", re.M)
HOST_FIELDS = {b"Class": b"ELF64", b"Machine": b"Advanced Micro Devices X86-64",
               b"Data": b"2's complement, little endian"}
BITCODE = (b"BC\xc0\xde", b"\xde\xc0\x17\x0b")


# Use fixed diagnostic labels even for target-prefixed or versioned tools.
LLVM_PROGRAM = re.compile(
    r"(?:(?:x86_64|i[3-6]86|aarch64|arm|riscv64|s390x|wasm32|wasm64)-[a-z0-9_-]*-)?"
    r"(rust-lld|rust-objcopy|ld\.lld|ld64\.lld|lld|lld-link|wasm-ld|llc|lli|opt|"
    r"clang(?:\+\+|-cl|-cpp)?|llvm-[a-zA-Z0-9_-]+)(?:-[0-9.]+)?"
)


def llvm_program(name):
    match = LLVM_PROGRAM.fullmatch(name)
    if match:
        tool = match[1]
        return "llvm-tool" if tool.startswith("llvm-") else tool
    return None


class AuditError(RuntimeError):
    """Diagnostics are fixed labels and counts, safe for public CI."""


def llvm_alias(name):
    # A distribution alternative can retain its generic argv[0] in loader
    # observations. Resolve only the executable PATH would actually use.
    tool = shutil.which(name)
    return tool is not None and llvm_program(Path(os.path.realpath(tool)).name) is not None


def guard_path(directory):
    """Catch PATH fallbacks even when a child ignores failure or clears LD_DEBUG."""
    # Shadow installed LLVM commands only. Inventing a missing llvm-config
    # would change feature detection in native build scripts.
    forbidden = set()
    for path in set(os.get_exec_path()):
        try:
            with os.scandir(path or ".") as entries:
                for entry in entries:
                    if llvm_program(entry.name) and os.access(entry.path, os.X_OK) and entry.is_file():
                        forbidden.add(entry.name)
        except (FileNotFoundError, NotADirectoryError, PermissionError):
            continue
    # Include binary inspection, not just compilation. Native build
    # scripts may use either host-prefixed or unprefixed binutils.
    tools = ("cc", "c++", "as", "ld", "ar", "nm", "ranlib", "ld.bfd",
             "gcc", "g++", "gcc-ar", "gcc-nm", "gcc-ranlib", "readelf",
             "objcopy", "objdump", "strip", "size", "strings", "addr2line", "c++filt")
    for prefix in ("", "x86_64-linux-gnu-", TARGET + "-", "aarch64-linux-gnu-", ARM64 + "-"):
        for name in tools:
            alias = prefix + name
            if llvm_alias(alias):
                forbidden.add(alias)
    directory.mkdir(mode=0o700)
    for names, marker in ((forbidden, "llvm-called"),
                          (("cargo", "rustc", "rustdoc", "rustup"), "called")):
        for name in names:
            stub = directory / name
            stub.write_text('#!/bin/sh\n: > "${0%/*}/' + marker + '"\nexit 99\n')
            stub.chmod(0o700)


# Match actual symbol names, not diagnostic strings or Rust paths that
# mention LLVM. These include common libLLVM exports and Itanium C++ names.
LLVM_SYMBOL = re.compile(
    rb"(?:LLVM(?:ContextCreate|ContextDispose|ModuleCreateWithName(?:InContext)?|"
    rb"CreateTargetMachine|TargetMachineEmitTo(?:File|MemoryBuffer)|RunPasses|"
    rb"Rust(?:CreateTargetMachine|WriteOutputFile|Optimize|ModuleSerialize|ParseBitcodeForLTO|"
    rb"CreateThinLTOData|FreeThinLTOData|RunRestrictionPass|SetDataLayoutFromTargetMachine)|"
    rb"Initialize(?:X86|AArch64|ARM|RISCV|WebAssembly|SystemZ|PowerPC|LoongArch|Mips|Sparc|"
    rb"AMDGPU|NVPTX|BPF|AVR|MSP430|Hexagon|CSKY|Xtensa|M68k)"
    rb"(?:Target(?:Info|MC)?|AsmPrinter|AsmParser|Disassembler)|CreateBuilderInContext|"
    rb"Build(?:Call2|Ret|Br)|ParseIRInContext|DisposeModule)|"
    rb"_ZN[K]?4llvm(?:11LLVMContext|13TargetMachine|6Module|11PassBuilder)[0-9CD].*)"
)


def has_llvm_symbols(path):
    # Skip the potentially large symbol dump for uninteresting files.
    with path.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data:
        if data.find(b"LLVM") < 0 and data.find(b"4llvm") < 0:
            return False
    found = False
    with subprocess.Popen(["readelf", "-Ws", "--", path], stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, env=dict(os.environ, LC_ALL="C")) as proc:
        for line in proc.stdout:
            if found or (b"LLVM" not in line and b"4llvm" not in line):
                continue
            fields = line.split()
            if (len(fields) >= 8 and fields[0][:-1].isdigit() and fields[0].endswith(b":")
                    and fields[3] not in (b"FILE", b"SECTION")
                    and LLVM_SYMBOL.fullmatch(fields[7].split(b"@", 1)[0])):
                found = True
        if proc.wait():
            raise AuditError("Native symbol inspection failed")
    return found


def _inspect(path, problems, *, target=TARGET):
    with path.open("rb") as stream:
        header = stream.read(8)
    if path.suffix == ".a":
        # A rebuilt sysroot ships rlibs, not the distribution's standalone
        # compiler-rt sanitizer archives. Reject unfamiliar static archives too.
        problems["unexpected-static-archive"] += 1
        return
    if header.startswith(BITCODE):
        problems["raw-bitcode"] += 1
        return
    # Check standalone modules only. Payloads inside native sections may
    # contain arbitrary application data and are not loaded by the host.
    if header.startswith(b"\0asm"):
        problems["foreign-target"] += 1
        return
    elf = header.startswith(b"\x7fELF")
    archive = header == b"!<arch>\n"
    dynamic = ".so." in path.name and not path.name.endswith(".rustc-version")
    expected_elf = (dynamic or path.suffix in (".o", ".so", ".dylib")
                    or os.access(path, os.X_OK))
    if ((expected_elf and not elf) or (path.suffix == ".rlib" and not archive)
            or path.suffix == ".bc" or header == b"!<thin>\n"):
        problems["unrecognized-artifact"] += 1
    if not (elf or archive):
        return
    if llvm_program(path.name):
        problems["llvm-tool"] += 1
    # GNU readelf walks every rlib member without loading binutils plugins.
    # A raw bitcode member or a malformed object must fail the whole audit.
    result = subprocess.run(["readelf", "-hSW", "-d", "--", path],
                            capture_output=True, env=dict(os.environ, LC_ALL="C"))
    if result.returncode or result.stderr or not SECTION.search(result.stdout):
        problems["readelf-failure"] += 1
    elif has_llvm_symbols(path):
        problems["llvm-symbol"] += 1
    # Include every member of an rlib, not only standalone objects. The
    # x32 ABI has the same machine number as the supported LP64 target.
    fields = HOST_FIELDS
    if target != TARGET:
        machine = {ARM64: b"AArch64",
                   "riscv64gc-unknown-linux-gnu": b"RISC-V",
                   "s390x-unknown-linux-gnu": b"IBM S/390"}[target]
        fields = {**HOST_FIELDS, b"Machine": machine}
        if target == "s390x-unknown-linux-gnu":
            fields[b"Data"] = b"2's complement, big endian"
    headers = ELF_HEADER.findall(result.stdout)
    if {key for key, _ in headers} != fields.keys() or any(value != fields[key] for key, value in headers):
        problems["foreign-target"] += 1
    # A copied library can have a different filename from its DT_SONAME.
    # Filters, auxiliary libraries and loader auditors are separate from
    # DT_NEEDED. Only audit tags carry colon-separated lists of objects.
    library = path.name.startswith(LLVM_LIBS)
    dependency = False
    for tag, value in DYNAMIC_LIBRARY.findall(result.stdout):
        names = value.split(b":") if tag in (b"AUDIT", b"DEPAUDIT") else (value,)
        if any(os.path.basename(os.fsdecode(name)).startswith(LLVM_LIBS) for name in names):
            if tag == b"SONAME":
                library = True
            else:
                dependency = True
    if library:
        problems["llvm-library"] += 1
    if dependency:
        problems["llvm-dependency"] += 1
    for name in SECTION.findall(result.stdout):
        if name in (b".llvmbc", b".llvmcmd", b".llvm.lto"):
            problems[name.decode("ascii")] += 1
        elif name.startswith((b".llvm", b"__llvm_", b".__llvm_")):
            problems["other-llvm-section"] += 1


# Exact files copied by build-ohm-cli.sh. Some have executable bits but
# are scripts, not ELF. Accept only the source bytes of this checkout.
OHM_RUNTIME = (
    "bin/rustle-cli.py", "bin/rustle-driver", "bin/rustle-rustdoc", "bin/rustle-wrapper",
    "bin/selected/rustc", "bin/selected/rustdoc",
    "rustle/__init__.py", "rustle/codegen.py", "rustle/daemon.py", "rustle/direct.py",
    "rustle/engine.py", "rustle/mixed.py", "rustle/verified.py",
    "tools/coverage.py", "tools/pgo.py", "tools/native_flags.py", "tools/native-coverage.c",
    "tools/xray.py", "tools/xray.c", "tools/xray-entry.c",
)


def _tree(root, host, problems, *, target=TARGET, ohm=False):
    sysroot = root if host else root / "sysroot"
    rustlib = sysroot / "lib/rustlib"
    target_lib = rustlib / target
    if host:
        programs = ["bin/cargo", "bin/rustc", "bin/rustdoc"]
        libraries = ["lib/librustc_driver*.so",
                     f"lib/rustlib/{target}/codegen-backends/librustc_codegen_cranelift*.so"]
    else:
        programs = ["cargo-rustle", "rustle-rustc"]
        libraries = ["librustc_codegen_rustle.so"]
    sources = set()
    if ohm:
        programs.extend(["bin/cargo-rustle", "bin/rustle-rustc"])
        libraries.append("lib/rustle/librustc_codegen_rustle.so")
        checkout = Path(__file__).resolve().parents[1]
        for relative in OHM_RUNTIME:
            path = root / relative
            reference = checkout / relative
            if (not path.is_file() or path.resolve() != root.resolve() / relative
                    or path.stat().st_size != reference.stat().st_size
                    or path.read_bytes() != reference.read_bytes()):
                problems["unexpected-ohm-source"] += 1
            else:
                sources.add(path)
    for program in programs:
        if not (root / program).is_file() or not os.access(root / program, os.X_OK):
            problems["missing-executable"] += 1
    for pattern in libraries:
        if not any(file.is_file() for file in root.glob(pattern)):
            problems["missing-artifact"] += 1
    if not any(file.is_file() for file in (target_lib / "lib").glob("libstd-*.rlib")):
        problems["missing-std"] += 1

    pending = [root]
    seen = set()
    while pending:
        directory = pending.pop()
        info = directory.stat()
        identity = info.st_dev, info.st_ino
        if identity in seen:
            continue
        seen.add(identity)
        for path in directory.iterdir():
            if path == rustlib / "src":
                # Vendored source fixtures are not installed runtime objects.
                continue
            mode = path.stat().st_mode
            if stat.S_ISDIR(mode):
                pending.append(path)
            elif stat.S_ISREG(mode):
                if path not in sources:
                    _inspect(path, problems, target=target)
            else:
                problems["unrecognized-artifact"] += 1


def native_triple():
    system, _, _, _, machine = os.uname()
    triple = machine + "-unknown-linux-gnu"
    if system != "Linux" or triple not in HOST_TARGETS:
        raise SystemExit("Expected a Linux x86-64 or AArch64 host")
    return triple


def audit(*, host=None, portable=None, ohm=None, host_target=TARGET):
    if host_target not in HOST_TARGETS:
        raise AuditError("Unsupported host audit target")
    if ohm is not None and (host is not None or portable is not None):
        raise AuditError("Audit an installed Ohm driver separately")
    if host is None and portable is None and ohm is None:
        raise AuditError("Select --host and/or --portable")
    # An llvm-readelf alternative could itself load LLVM before any
    # artifact has been checked, even when invoked outside the rebuild.
    if llvm_alias("readelf"):
        raise AuditError("Native artifact inspection requires GNU readelf")
    problems = Counter()
    try:
        if ohm is not None:
            _tree(Path(ohm), True, problems, target=host_target, ohm=True)
        for root, is_host in ((host, True), (portable, False)):
            if root is not None:
                _tree(Path(root), is_host, problems, target=host_target)
    except (OSError, ValueError, RuntimeError):
        raise AuditError("Native artifact inspection failed") from None
    if problems:
        counts = ", ".join(f"{key}={value}" for key, value in sorted(problems.items()))
        raise AuditError(f"Native artifact audit failed ({counts})")


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Expected --host DIR and/or --portable DIR, --ohm DIR, or --guard-path NEW_DIR\n")


def main():
    parser = Parser(description=__doc__)
    parser.add_argument("--host", type=Path)
    parser.add_argument("--host-target", choices=HOST_TARGETS,
                        help="require every host and portable artifact to match this triple (default x86-64)")
    parser.add_argument("--portable", type=Path)
    parser.add_argument("--ohm", type=Path, help="final Ohm driver with matching launcher sources")
    parser.add_argument("--guard-path", type=Path, help="create command guards for a clean build")
    args = parser.parse_args()
    if args.guard_path is not None:
        if any(v is not None for v in (args.host, args.portable, args.ohm, args.host_target)):
            parser.error("conflicting arguments")
        try:
            guard_path(args.guard_path)
        except OSError:
            sys.exit("Cannot create clean build command guards")
        return
    try:
        audit(host=args.host, portable=args.portable, ohm=args.ohm, host_target=args.host_target or TARGET)
    except AuditError as error:
        sys.exit(str(error))
    print("Native artifact audit passed")


if __name__ == "__main__":
    main()
