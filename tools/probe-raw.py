import os
from pathlib import Path
import runpy
import subprocess
import tempfile

case = 'linkage-attr/raw-dylib/elf/glibc-x86_64.rs'
runner = runpy.run_path('tools/test-rust-run-pass.py')
keys = ('memcpy memcmp memmove memset bcmp _Unwind_Resume rust_eh_personality '
        '__rust_no_alloc_shim_is_unstable nftw GLIBC_2.2.5 GLIBC_2.3.3 '
        '__libc_start_main __stack_chk_fail exit undefined duplicate '
        'cannot failed unsupported linking panic personality').split()
with tempfile.TemporaryDirectory() as d:
    archive = Path(d) / 'src.tar.xz'
    subprocess.run(['curl', '-fsSL', '--retry', '3',
                    'https://static.rust-lang.org/dist/2026-11-13/rustc-nightly-src.tar.xz',
                    '-o', archive], check=True)
    src = Path(d) / 'probe.rs'
    src.write_bytes(runner['read_cases'](archive, [case])['ui/' + case])
    for backend in ['llvm', 'cranelift']:
        for custom in [False, True]:
            for extra in [[], ['-Clink-arg=-lc']]:
                cmd = ['rustc', '+nightly-2026-11-13', '-Clinker=gcc', '-Clinker-features=-lld',
                       '-Clink-arg=-fuse-ld=bfd', '--edition=2024', '-Cpanic=abort',
                       '-Zcodegen-backend=' + backend, src, '-o', Path(d) / 'out']
                if custom:
                    cmd.extend(['--sysroot', os.environ['RUSTLE_SYSROOT']])
                proc = subprocess.run(cmd + extra, capture_output=True)
                print(backend, custom, extra, proc.returncode,
                      [key for key in keys if key.encode() in proc.stderr])
                if not proc.returncode:
                    print('runtime', subprocess.run([Path(d) / 'out'], cwd=d,
                                                    capture_output=True).returncode)
                    break
