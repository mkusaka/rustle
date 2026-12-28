# Edit to exit latency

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
