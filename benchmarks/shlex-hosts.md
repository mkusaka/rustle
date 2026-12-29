# shlex 2.0.1 on x86-64 GNU/Linux

The [measurements](shlex-hosts.json) cover two different workflows.
Compare each row with the control on the same runner. An edit in a running
watcher and a fresh Cargo invocation have different costs.

## Edit to test result

[Four fresh builds](https://github.com/mkusaka/rustle/actions/runs/52521752175)
each had 30 edits. The test changed a quoting decision in a temporary copy
and checked the result of a focused test. Each timer started before writing
the source. The Rustle timer stopped on the watcher's completion marker.
The LLVM timer stopped when the Cargo command exited. Cold builds are
excluded. Compiler order alternated, with the initial order reversed
on successive runs. The staged compiler used the optimized CI profile.

| Run | LLVM median (ms) | Resident median (ms) | Median paired difference (ms) |
| --- | ---: | ---: | ---: |
| 1 | 80.48 | 66.81 | −13.590 |
| 2 | 80.56 | 67.38 | −13.485 |
| 3 | 79.92 | 66.50 | −13.397 |
| 4 | 81.59 | 67.78 | −13.462 |

Across 120 pairs, Rustle finished a median 13.488 ms earlier. The median
advantage was 13.043 ms with LLVM first and 13.707 ms with Rustle first.
Every edit used a delta link with sync enabled and prewrite disabled.
The median patch was 179 bytes. Publication still copied 4,961,424 bytes
per hit on this filesystem.

```sh
python3 tools/bench-resident-edits.py --package shlex --fetch --paired-runs 4 -n 30
```

## Ohm compiler with the seed Cargo frontend

[Six samples per mode](https://github.com/mkusaka/rustle/actions/runs/52513544603)
ran all seven library tests with Cargo. Each fresh target was reused for a
warm run and a rebuild after a timestamp change. No source bytes changed.
These measurements use Cranelift without Quick or the resident watcher.

| Median (ms) | LLVM nightly | Ohm Rustle |
| --- | ---: | ---: |
| Fresh target | 448.81 | 3755.49 |
| Unchanged | 13.50 | 14.08 |
| Timestamp change | 234.04 | 521.88 |

The host drivers, backend builds and compiler versions differ, so these
numbers cannot isolate the cost of code generation alone. The initial
compiler in this run was an LLVM-linked nightly. The audit of the installed
compiler does not cover that bootstrap.

## Isolating Cranelift optimization in Ohm

[The three-way run](https://github.com/mkusaka/rustle/actions/runs/52525053868)
kept the same Ohm compiler driver for both Rustle variants and rebuilt
the backend for the tuned variant. All three configurations ran the same
seven library tests six times per condition. Quick was disabled.

| Median (ms) | LLVM nightly | Ohm Rustle | Ohm tuned |
| --- | ---: | ---: | ---: |
| Fresh target | 318.61 | 1966.08 | 1887.60 |
| Unchanged | 9.69 | 9.92 | 9.63 |
| Timestamp change | 171.42 | 314.29 | 300.21 |

The separate phase profiles are single observations. With a fresh target,
backend code generation took 375 ms before tuning and 318 ms after.
The tuned compiler spent 510 ms in the partitioning query, including
work requested by that query. After a timestamp change, backend code
generation took 10 ms and the linker took 116 ms. Timings can overlap.
Compare variants within this run because runner speeds vary across jobs.

## Optimizing the driver as well

[The driver run](https://github.com/mkusaka/rustle/actions/runs/52538468902)
compiled 17 compiler packages at optimization level 2. Both Ohm variants
used this driver. Each median again covers six invocations of the seven
library tests.

| Median (ms) | LLVM nightly | Ohm driver | Ohm driver and tuned backend |
| --- | ---: | ---: | ---: |
| Fresh target | 333.47 | 1778.90 | 1699.63 |
| Unchanged | 9.65 | 10.29 | 10.63 |
| Timestamp change | 184.16 | 303.26 | 294.58 |

In the profile of the tuned timestamp rebuild, code generation in the
backend took 8 ms and the linker took 119 ms. The full compiler invocation
took 271 ms. Cranelift-only Ohm remained slower than the nightly control.
These measurements do not include the resident Rattle path.
