# Edit to exit latency

## Thirty edits with the optimized portable host

[CI run with the packed integer SIMD changes](https://github.com/mkusaka/rustle/actions/runs/52403746020/job/162098478139).
The timed interval starts at the source write and ends after execution.
Both sides used incremental dev builds with debug information disabled.
Rustle used the preloaded watcher, the Quick daemon and file fsync. The
LLVM control used a new Cargo command per edit. Each workload had a warmup
followed by 30 alternating comparisons. The tests verify program output.

| Edit | LLVM median / p95 (ms) | Rustle resident median / p95 (ms) | Median reduction |
|---|---:|---:|---:|
| std-32 | 64.59 / 66.21 | 52.46 / 53.78 | 18.8% |
| shlex 2.0.1 | 108.54 / 110.48 | 103.62 / 105.55 | 4.5% |

All 60 edits used differential linking. The std-32 demo changes one
integer constant. The shlex test alternates two versions of a byte
predicate. Both preserve object layout. In a separate ten-edit comparison,
starting a new Rustle command with the daemon already running took 73.93
and 124.77 ms at the median, slower than the corresponding LLVM commands
at 64.59 and 108.53 ms. The [measurements](benchmarks/portable-watch-30.json)
include an instrumented repeat and an optional run without file fsync.
The instrumented shlex run copied 5,030,968 bytes per 179-byte patch
at the median on a filesystem without reflinks.

### Generated program execution

The same runner executed 600,000 cases from the memchr 2.8.4 packed-pair
test generator. All output checks passed. With build time excluded,
median wall time over four runs was 567.765 ms for Cranelift and
59.335 ms for LLVM. The timed work includes input generation and search.
The Rustle compilation used 335 Cranelift items and zero Quick functions.
These runtime results limit what the edit timings tell us about overall
performance. Run `python3 tools/bench-packedpair.py --fetch` to repeat.

## Batched ELF writes

[Optimized CI run](https://github.com/mkusaka/rustle/actions/runs/52396527611/job/162074003475)
on x86-64 Linux, ten warm edits per workload with file fsync enabled.
The timer starts at the source write and includes Cargo, compilation,
linking and execution. The Rustle watcher is already running and the
LLVM control starts Cargo for each edit. All outputs were checked.

| Workload | LLVM median / p95 (ms) | Rustle resident median / p95 (ms) | Delta links |
|---|---:|---:|---:|
| std-32 | 69.02 / 69.77 | 55.76 / 56.96 | 10/10 |
| shlex 2.0.1 | 114.28 / 115.79 | 106.97 / 109.35 | 10/10 |

Median latency fell by 19.2% and 6.4% relative to the respective LLVM
controls. Launching Rustle via Cargo for each edit with only the backend
daemon running took 83.90 and 135.36 ms, both slower than the corresponding
LLVM commands. The shlex test alternates two versions of a single byte
predicate. Neither workload measures a clean build.

In the [instrumented repeat](benchmarks/portable-watch-batched.json),
the median shlex link took 10.82 ms including 6.56 ms in the daemon
exchange. The stock partition query took 20.27 ms. The patch changed
179 bytes and copied 5,064,032 bytes on a filesystem without reflinks.
The separate development run disabled file fsync and kept atomic rename.
Repeat with `python3 tools/bench-resident-edits.py --fetch -n 10`,
adding `--timings` or `--no-sync` for the additional runs.

### Repeat on another runner

[Second optimized CI run](https://github.com/mkusaka/rustle/actions/runs/52399421976/job/162083804353),
same application settings with file fsync enabled. This revision includes
additional SIMD fixes. All 20 measured resident edits used delta links.

| Workload | LLVM median / p95 (ms) | Rustle resident median / p95 (ms) | Median reduction |
|---|---:|---:|---:|
| std-32 | 46.91 / 47.93 | 37.81 / 39.02 | 19.4% |
| shlex 2.0.1 | 78.31 / 79.67 | 72.71 / 77.43 | 7.2% |

With ten samples per mode, the nearest-rank p95 is the maximum.
The [raw data](benchmarks/portable-watch-batched-repeat.json) also show
higher medians than LLVM when starting a new Rustle command on every
edit, even with the backend daemon running. The shlex instrumented repeat
spent 13.38 ms in the stock partition query and 7.58 ms in the backend link.

## Earlier portable Cranelift builds

[Optimized CI run](https://github.com/mkusaka/rustle/actions/runs/52385807953)
on Linux x86-64, ten edits after warmup, dev applications with incremental
compilation and debug info off. The compiler and Rustle tools used
optimization level 2. Each row pairs the median and p95 in milliseconds
from the same resident benchmark. The control is a fresh Cargo invocation
for each edit. The watcher launches Cargo and forks a preloaded compiler.

| Workload | LLVM median / p95 | Rustle resident median / p95 | Delta links |
|---|---:|---:|---:|
| std-32 | 44.55 / 46.25 | 51.22 / 53.77 | 10/10 |
| shlex 2.0.1 | 74.74 / 76.35 | 85.53 / 92.75 | 10/10 |

Both workloads were slower than LLVM in this run. The [raw results](benchmarks/portable-optimized.json)
also include separate command-line comparisons. Reproduce with
`python3 tools/bench-resident-edits.py --fetch -n 10` after building the
optimized portable compiler. These edits preserve the Quick object layout.

### Reusing the watcher and linker search paths

The [next optimized run](https://github.com/mkusaka/rustle/actions/runs/52389128527/job/162048898065)
retained the inotify subscription across file edits and cached directory
listings while checking each linker candidate. Each workload completed
ten delta links. Times are in milliseconds and exclude warmup.

| Workload | LLVM median / p95 | Rustle resident median / p95 |
|---|---:|---:|
| std-32 | 45.23 / 46.78 | 45.82 / 48.86 |
| shlex 2.0.1 | 76.57 / 79.40 | 82.25 / 85.19 |

The [measurements](benchmarks/portable-watch-reuse.json) also include a
separate instrumented repeat. With shlex, the stock partition query took
13.08 ms, the backend link 12.80 ms and the Quick request 5.71 ms at the
median. Those intervals include work in the caller, such as preparing
and validating the request. Timings from separate runs can vary with
runner load.

### Reusing a checked driver identity

In [this optimized run](https://github.com/mkusaka/rustle/actions/runs/52392360661/job/162059854416)
the watcher reused the driver identity after validating file stamps.
All 20 measured edits used differential linking. Times are in milliseconds.

| Workload | LLVM median / p95 | Rustle resident median / p95 |
|---|---:|---:|
| std-32 | 58.26 / 59.57 | 51.53 / 57.73 |
| shlex 2.0.1 | 98.39 / 99.69 | 111.20 / 112.97 |

The resident median was 11.6% lower for std-32 and 13.0% higher for
shlex. In the [separate instrumented repeat](benchmarks/portable-watch-identity.json)
the shlex Quick request took 0.99 ms, the stock partition query 16.84 ms
and the backend link 26.41 ms at the median. The change in the LLVM
control across runs makes comparisons between runners unreliable.

## Ohm driver and Cranelift optimization

The [full-driver run](https://github.com/mkusaka/rustle/actions/runs/52550001056)
timed `cargo test --lib` on shlex 2.0.1. Each cell is the median in
milliseconds of six runs with rotating order. All seven tests passed.
Cold starts with an empty target directory. Warm reuses fresh artifacts.
Touched changes the timestamp of `src/lib.rs` without changing its bytes
and verifies Cargo rebuilt the test executable. All timings include
running the tests. These builds use the Rustle plugin directly, without
the watcher, Quick or the MIR adapter.

| Compiler | Cold | Warm | Touched |
| --- | ---: | ---: | ---: |
| Nightly LLVM | 485.52 | 14.53 | 249.29 |
| Ohm with optimized driver and dependencies | 2083.22 | 15.37 | 368.59 |
| Same driver with tuned Cranelift | 1939.49 | 15.14 | 353.01 |

Tuning Cranelift reduced the cold median by 6.9% and the touched
median by 4.2%. Cold builds still took 3.99 times as long as nightly,
and timestamp rebuilds took 1.42 times as long. Compiler versions and
standard libraries differ between nightly and Ohm. Only the two Ohm
rows isolate the cost of tuning the backend.

The [measurements and separate compiler profiles](benchmarks/ohm-driver-all.json)
show 431.83 ms in monomorphization graph traversal within 469.20 ms in
stock partitioning on the tuned cold build. Backend code generation
took 362.95 ms. The touched profile spent 170.01 of 330.97 ms running
the linker, close to nightly's 167.99 ms. The graph walk took 16.97 ms
and backend code generation took 12.38 ms. These individual probes are
outside the timed series and their intervals can overlap.

To reproduce, follow the [Ohm source build](docs/ohm-source.md) with
`RUSTLE_OHM_PERF_DRIVER=all` set for `tools/check-ohm-build.sh` and a
stock nightly reference. The driver and dependencies use Cargo's dev
profile with optimization level 2. The first Ohm variant keeps
`cranelift-codegen`, `cranelift-frontend`, `regalloc2` and
`rustc_codegen_cranelift` at level 0. The second rebuilds those four at
level 2 and verifies Cargo reused the driver and Rustle plugin.

## Hosted source edits

The release Rustle plugin and native CLI compiled dev-profile applications on x86-64 Linux with nightly-2026-11-13. These measurements cover source writes, Cargo, compilation, linking and execution through process exit. Each cell shows median / p95 in milliseconds across 30 edits per mode. The first series shared the host with verification tasks. The repeat ran after the other builds finished. Both used Cargo incremental builds, dev debug info off, one discarded cold launch per mode, isolated targets and rotating order. The optional preloaded rustc watcher was off. All expected outputs were checked after timing.

| Series | Workload | Stock LLVM | Rustle one-shot | Rustle daemon |
|---|---|---:|---:|---:|
| shared | std-32 | 201.25 / 686.51 | 231.86 / 577.65 | 192.17 / 498.44 |
| shared | shlex-2.0.1 | 282.40 / 484.64 | 245.30 / 552.74 | 198.96 / 558.04 |
| repeat | std-32 | 138.95 / 186.12 | 156.95 / 229.43 | 124.12 / 278.39 |
| repeat | shlex-2.0.1 | 234.07 / 361.93 | 238.94 / 370.84 | 194.36 / 267.83 |

- **std-32** changes one integer constant per edit in a small binary. Each edit sent one new Quick body and reused 31. The output depends on every function.
- **shlex** changes a byte predicate in the published 2.0.1 source in a temporary directory. A fixed libtest probe calls the public quoting API. Edits alternate between two versions, so the first measured change sends one body and subsequent versions are cached. The other function is unchanged. This case measures a warm two-version edit loop.

Each series skipped the system linker on all 60 measured daemon edits, with one changed Quick symbol each time. Ordinary edits that change LLVM objects or function layouts still need a full link. Timing variability and the selected edit patterns limit how far these comparisons generalize. See [the measurements](benchmarks/hosted-edits.json), [compiler worker results](docs/resident.md#measurements) and [reuse rules](docs/hosted-link.md). Run `python3 tools/bench-hosted-edits.py --fetch -n 30` after setup to repeat one series.

## Hosted crates

This baseline predates the reference ABI and hosted daemon. The mixed backend ran unchanged crates.io sources on x86-64 Linux with nightly-2026-11-13. The release plugin and launcher built dev-profile programs. Both paths used the same Cargo and compiler, separate target directories, locked dependencies and offline builds. The times include Cargo startup, compilation when required and program or test execution. A smaller number is faster.

| Package | Cargo command | Quick functions | LLVM items in Rustle | Fresh LLVM ms | Fresh Rustle ms | Rebuild LLVM ms | Rebuild Rustle ms |
|---|---|---:|---:|---:|---:|---:|---:|
| autocfg-1.5.0 | `run --example versions` | 0 | 700 | 109.63 | 130.00 | 340.23 | 347.24 |
| autocfg-1.5.0 | `test --lib` | 0 | 162 | 27.71 | 48.02 | 324.22 | 353.90 |
| cfg-if-1.0.5 | `test --test xcrate` | 1 | 41 | 22.29 | 32.34 | 201.14 | 256.31 |
| rustfilt-0.2.2 | `run` | 8 | 6053 | 31.23 | 53.36 | 337.17 | 342.60 |
| shlex-2.0.1 | `test --lib` | 2 | 475 | 28.36 | 39.74 | 275.46 | 303.04 |

Each cell is the median of 30 samples with alternating order after one clean invocation per mode. The runner was shared with other checks, so small differences are inconclusive. [Results including p95 and single clean observations](benchmarks/hosted.json) record compilation counts from clean builds only, including dependencies. LLVM items can include statics and assembly. Quick counts individual emitted functions. Cargo can replay old diagnostics on a fresh invocation.

The cfg-if rows were remeasured after fixing a launcher heuristic. The dependency name `rustc-std-workspace-core` used to trigger the Python planner and an extra Cargo metadata query. Before the fix the median fresh launch was 154.85 ms with Rustle and 29.33 ms with stock Cargo. Machine load varied between runs.

Fresh runs require every Cargo artifact to be current. Rebuilds update the selected source timestamp without changing bytes and require a rebuild of that target in Cargo's JSON events. [A separate test](tests/test_mixed_edits.py) changes a function from Quick to LLVM and back, checking both the output and the backend on every edit. These one-shot hosted builds used rustc’s normal linker. The strict backend timings below concern a different workload.

The rustfilt binary demangled `_ZN3foo3barE` to `foo::bar` with both backends. Separate unfiltered test runs matched all 19 tests across shlex (8), cfg-if (4) and rustfilt (7), including two doctests. The autocfg example output matched and its five library tests passed. Its full suite failed with both backends in `rustflags::test_with_sysroot`, where a nested compiler probe could not load autocfg. Both measured autocfg targets used LLVM throughout.

After [setup](README.md#build-and-run), run `python3 tools/bench-crate.py --fetch` and then `python3 tools/bench-crate.py --dirty`. The first command populates Cargo's cache and verifies the package checksums. Keep all compiler tools unchanged across runs.

## Profile and changes

An initial five-edit nightly diagnostic measured 543.87 ms median for the old daemon. Lowering took 0.055 ms, the compiler/link step 17.64 ms and publication 22.48 ms. Tracing the remaining time exposed repeated Python launches and Cargo planning. The final sample copied 7,411,568 bytes for an 11-byte patch. This exploratory run had different machine load and tooling. Use the interleaved comparisons below for performance claims.

Rustle now handles common Cargo dispatch, rustc transport and scalar lowering in Rust. The direct adapter accepts binary MIR and retains Quick and linker state in daemon mode. Compact link reserves, shared snapshot blocks and sparse publication reduce copying. In the final two-function nightly daemon sample in direct mode, Rustle copied 149,688 bytes, rebuilt 65,536 snapshot bytes and applied a 10-byte patch. The filesystem did not provide a reflink. Atomic replacement can still require copying unchanged ranges.

## Results

Each cell shows **median / p95 in milliseconds**. These are measurements from a shared x86-64 Linux environment. Each row has its own interleaved reference. Source uses generated Rattle source. Direct uses RSU1. The daemon columns include IPC, incremental linking and publication with file sync enabled.

| Compiler and invocation | Functions | Reference | Source | Source daemon | Direct | Direct daemon |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| nightly Cargo | 2 | 70.55 / 113.70 | 68.63 / 107.81 | 83.93 / 250.12 | 63.05 / 100.50 | 64.87 / 118.19 |
| ohm Cargo | 2 | 84.68 / 141.45 | 82.48 / 158.83 | 100.47 / 189.38 | 78.55 / 153.80 | 74.99 / 153.49 |
| nightly standalone | 2 | 70.48 / 147.37 | 48.58 / 82.10 | 59.55 / 175.13 | 50.14 / 114.25 | 48.50 / 175.19 |
| ohm standalone | 2 | 87.39 / 143.09 | 66.40 / 121.21 | 77.03 / 167.25 | 66.18 / 101.94 | 61.96 / 104.64 |
| nightly Cargo | 100 | 87.34 / 167.38 | 89.32 / 184.31 | 93.98 / 237.94 | 75.40 / 131.95 | 75.27 / 123.56 |
| ohm Cargo | 100 | 101.01 / 163.50 | 105.98 / 176.17 | 116.86 / 239.36 | 98.81 / 229.53 | 94.78 / 131.62 |
| ohm Cargo (defaults off) | 2 | 77.51 / 136.12 | 84.62 / 233.51 | 106.81 / 215.77 | 82.50 / 163.97 | 78.46 / 135.03 |
| ohm standalone (defaults off) | 2 | 93.52 / 278.07 | 82.93 / 158.44 | 95.48 / 254.38 | 80.64 / 144.41 | 73.06 / 261.99 |
| ohm Cargo (defaults off) | 100 | 89.14 / 173.11 | 109.01 / 219.89 | 118.80 / 229.70 | 107.98 / 208.29 | 107.88 / 221.55 |

The nightly reference uses rustc with LLVM. The Ohm reference uses stock Ohm settings except in the final three rows, where both sides pass `-Zohm-defaults=no`. Rustle always disables Ohm defaults. Standalone runs `cargo-rustle run` directly and still invokes Cargo. Its reference remains `cargo run`. Other rows use the Cargo subcommand.

All direct daemon runs sent one changed body and published linker patches for all 30 edits. Quick reused machine code via `Kept.patch` on 23 of 30 edits for the first row and 30 of 30 for the nightly 100-function row. The compiler can renew the graph while the linker still patches. Rustc still visits reachable functions. The daemon assembles a full compact graph for the worker.

## Reproduce

Follow the [build instructions](README.md) with the release CLI and release backend. Install Ohm for the Ohm runs. Keep the default compact adapter and file sync. Run each command once.

```sh
python3 tools/bench.py --mir --raw
python3 tools/bench.py --mir --raw --ohm
python3 tools/bench.py --mir --raw --standalone
python3 tools/bench.py --mir --raw --standalone --ohm
python3 tools/bench.py --mir --raw --functions 100
python3 tools/bench.py --mir --raw --ohm --functions 100
python3 tools/bench.py --mir --raw --ohm-no-defaults
python3 tools/bench.py --mir --raw --ohm-no-defaults --standalone
python3 tools/bench.py --mir --raw --ohm-no-defaults --functions 100
```

Each independent package alternates one constant in a reachable function. The script rotates the order of the five modes, excludes two warmups and times 30 command launches through application exit, checking the expected status each time. Timing excludes the file write. The dev profile uses panic abort and no debug info. The reference uses a syscall entry stub and Rustle uses Rattle startup. This measures a small no_std workload. Tail latencies are noisy and the results do not predict cold builds or general Rust performance.

The [individual samples](benchmarks/edits.csv) use the table row numbers above. Each sample column is elapsed milliseconds for a measured edit.


## P5 measurements

These measurements use the release plugin and CLI on the same shared Linux environment. The [sample data](benchmarks/p5.json) contains all watch timings and generic summaries.

### Editing with a running watcher

Run `python3 tools/bench-watch.py --raw` and repeat with `--functions 100`. Each row alternates 30 edits per mode after two warmups. Time starts before the source write and ends at observed program exit. Rustle keeps the watcher and direct daemon alive. It launches Cargo on each change. The reference starts a new nightly Cargo run with LLVM. This compares complete workflows, including wrapper overhead and event delivery.

| Functions | LLVM median / p95 (ms) | Rustle watch median / p95 (ms) | Quick patches | ELF patches |
| ---: | ---: | ---: | ---: | ---: |
| 2 | 71.83 / 143.28 | 47.76 / 81.36 | 23/30 | 30/30 |
| 100 | 83.33 / 264.7 | 54.58 / 95.25 | 30/30 | 30/30 |

### Generic sharing

Run `python3 tools/bench-generics.py` for four interleaved one-shot builds. One function is instantiated for four unsigned types. The shared version passes each type size as a byte. The function count includes the entry point before Rattle optimization. Clean is a single initial build, edit and Fresh are Cargo build medians over 30 repetitions, and launch measures process startup through exit separately. All times are milliseconds.

| Profile | Sharing | Functions | Clean | Edit | Edit p95 | Fresh | Launch | ELF bytes |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| dev | off | 5 | 258.65 | 67.64 | 149.78 | 28.01 | 0.5545 | 78968 |
| dev | on | 2 | 114.58 | 65.93 | 99.53 | 28.09 | 0.5316 | 78968 |
| release | off | 5 | 107.05 | 66.16 | 98.91 | 28.25 | 0.5720 | 63344 |
| release | on | 2 | 101.58 | 63.26 | 103.01 | 29.08 | 0.5497 | 63344 |

These small samples do not establish an advantage for all profiles. Startup dominates the execution timing. Sharing stays opt-in. The release adapter reports its O3 work separately from Quick patches.

The sample file also retains a pre-integration run under concurrent build load. Its 100-function watch median was 66.42 ms against 86.16 ms for LLVM. Release sharing in that run took 91.33 ms against 85.89 ms for separate bodies. The direction of the sharing result changed across runs. Both the build and machine load changed, so this comparison cannot isolate a cause.
