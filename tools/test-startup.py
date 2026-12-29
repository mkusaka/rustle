"""Check C and Rust startup, registration and TLS in the portable sysroot."""
import json
from pathlib import Path
import subprocess
import tempfile

BUILD = r"""
use std::{env, process::Command};
fn main() {
    let out = env::var("OUT_DIR").unwrap();
    let driver = env::current_dir().unwrap().join("driver.c");
    assert!(Command::new("gcc").current_dir(&out)
        .args(["-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-fPIC", "-pthread", "-c"])
        .arg(driver).status().unwrap().success());
    assert!(Command::new("gcc-ar").current_dir(&out).args(["crs", "libdriver.a", "driver.o"])
        .status().unwrap().success());
    println!("cargo::rustc-link-search=native={out}");
    println!("cargo::rustc-link-lib=static=driver");
    println!("cargo::rerun-if-changed=driver.c");
}
"""

DRIVER = r"""
#include <assert.h>
#include <pthread.h>
#include <stdint.h>

extern uint64_t METRICS[2];
static uint64_t (*callback)(uint64_t);
static _Thread_local uint64_t value = 7;

__attribute__((constructor(210)))
static void early(void) { METRICS[0] += 2; }

void register_item(uint64_t (*f)(uint64_t)) {
    METRICS[1] = 3 * METRICS[0];
    callback = f;
}

static void *worker(void *arg) {
    assert(callback(value++) == 17);
    assert(callback(value++) == 25);
    return arg;
}

void run_threads(void) {
    assert(callback != NULL);
    pthread_t threads[5];
    for (int i = 0; i < 5; ++i)
        assert(pthread_create(&threads[i], NULL, worker, NULL) == 0);
    for (int i = 0; i < 5; ++i)
        assert(pthread_join(threads[i], NULL) == 0);
    assert(value == 7);
}
"""

APP = r"""
use std::cell::Cell;
use std::sync::atomic::{AtomicU64, Ordering::SeqCst};

#[unsafe(no_mangle)]
#[unsafe(link_section = ".bss.metrics")]
static mut METRICS: [u64; 2] = [0; 2];

static DROPPED: AtomicU64 = AtomicU64::new(0);
struct Worker(Cell<u64>);
impl Drop for Worker {
    fn drop(&mut self) { DROPPED.fetch_add(self.0.get(), SeqCst); }
}
thread_local! { static LOCAL: Worker = const { Worker(Cell::new(10)) }; }

extern "C" fn tick(n: u64) -> u64 {
    LOCAL.with(|state| {
        let value = state.0.get() + n;
        state.0.set(value);
        value
    })
}

unsafe extern "C" {
    fn register_item(f: extern "C" fn(u64) -> u64);
    fn run_threads();
    static __start_rustle_items: u64;
    static __stop_rustle_items: u64;
}

// Run after the C constructor at priority 210.
extern "C" fn register() { unsafe { register_item(tick) } }
#[used]
#[unsafe(link_section = ".init_array.00220")]
static REGISTER: extern "C" fn() = register;

#[used]
#[unsafe(link_section = "rustle_items")]
static FIRST: u64 = 13;
#[used]
#[unsafe(link_section = "rustle_items")]
static SECOND: u64 = 15;
#[used]
#[unsafe(no_mangle)]
#[unsafe(link_section = ".bss.spare")]
static UNUSED_SLOT: u64 = 0;

fn main() {
    assert_eq!(unsafe { METRICS }, [2, 6]);
    let start = (&raw const __start_rustle_items).addr();
    let stop = (&raw const __stop_rustle_items).addr();
    assert_eq!(stop - start, 2 * size_of::<u64>());
    unsafe { run_threads() };
    assert_eq!(DROPPED.load(SeqCst), 5 * 25);
    assert_eq!(std::thread::spawn(|| tick(1)).join().unwrap(), 11);
    assert_eq!(DROPPED.load(SeqCst), 5 * 25 + 11);
}
"""


def check(host, env):
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        (root / "src").mkdir()
        (root / "Cargo.toml").write_text(
            '[package]\nname="startup"\nversion="0.1.0"\nedition="2024"\n')
        for name, text in (("build.rs", BUILD), ("driver.c", DRIVER), ("src/main.rs", APP)):
            (root / name).write_text(text)

        for profile in ("dev", "release"):
            proc = subprocess.run(
                [host / "bin/cargo", "rustle", "build", "--offline", "--profile", profile,
                 "--message-format=json"], cwd=root, env=env, text=True, capture_output=True,
                timeout=300)
            traces = [json.loads(line[8:]) for line in proc.stderr.splitlines()
                      if line.startswith("rustle: {")]
            if (proc.returncode or not traces or
                    any(t["backend"] != "cranelift" or t["llvm"] or t["llvm_items"] for t in traces)):
                if not env.get("CI"):
                    print(proc.stderr[-2500:])
                raise SystemExit(f"{profile} portable startup build failed")
            messages = map(json.loads, proc.stdout.splitlines())
            binary, = (m["executable"] for m in messages if m.get("executable")
                       and m["target"]["name"] == "startup")
            # Inspect the unreferenced symbol without keeping it alive through a relocation.
            symbols = subprocess.check_output(["gcc-nm", "--defined-only", binary], text=True,
                                              env=env, timeout=30)
            if not any(line.endswith(" UNUSED_SLOT") for line in symbols.splitlines()):
                raise SystemExit(f"{profile} discarded a retained BSS static")
            run = subprocess.run([binary], cwd=root, env=env, capture_output=True, timeout=30)
            if run.returncode:
                if not env.get("CI"):
                    print(run.stderr.decode(errors="replace")[-2000:])
                raise SystemExit(f"{profile} C/Rust startup or TLS check failed")
            print(f"{profile} C/Rust startup and TLS passed", flush=True)
