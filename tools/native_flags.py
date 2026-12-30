"""Send a native collector to both Cargo targets and rustdoc test binaries."""
import os


def collector_compiler(command):
    """Pick the target C compiler for the object Cargo links into each binary."""
    targets = []
    args = iter(command)
    for arg in args:
        if arg == "--":
            break  # Workload arguments do not select a Cargo target.
        if arg == "--target":
            targets.append(next(args, ""))
        elif arg.startswith("--target="):
            targets.append(arg.split("=", 1)[1])
    if not targets:
        targets = [os.getenv("CARGO_BUILD_TARGET", "")]
    host = os.uname().machine
    triples = {
        "x86_64-unknown-linux-gnu": "x86_64",
        "aarch64-unknown-linux-gnu": "aarch64",
        "riscv64gc-unknown-linux-gnu": "riscv64",
        "aarch64-unknown-linux-musl": "aarch64",
        "riscv64gc-unknown-linux-musl": "riscv64",
    }
    arches = {triples.get(target, host) for target in targets}
    if len(arches) != 1:
        raise SystemExit("Run the native collector separately for each target architecture")
    arch = arches.pop()
    return "gcc" if arch == host else f"{arch}-linux-gnu-gcc"


def counter_flags(*objects):
    # Resolve collector references (including pthread_atfork) with rustc's
    # own libc selection. A trailing -lc can add a dynamic libc dependency
    # to an otherwise static GNU executable with no dynamic loader.
    return [f"-Zpre-link-arg={obj}" for obj in objects]


def instrument(env, flags, collector=None):
    # Cargo builds doctests through rustdoc instead of reusing RUSTFLAGS.
    # Keep unrelated options scoped to their original driver.
    for kind in ("RUSTFLAGS", "RUSTDOCFLAGS"):
        encoded = "CARGO_ENCODED_" + kind
        extra = env.get(encoded)
        if extra is None:
            extra = "\x1f".join(env.get(kind, "").split())
        options = ([extra] if extra else []) + flags
        if collector is not None:
            # ASan, TSan and LSan require exactly one pre-link argument
            # and reject static CRTs. Keep the dynamic libc rescan there.
            runtimes = tuple(f"-Wl,--push-state,--no-as-needed,-l:lib{name}.so,--pop-state"
                             for name in ("asan", "tsan", "lsan"))
            if any(arg.endswith(runtimes) for arg in extra.split("\x1f")):
                options.extend((f"-Clink-arg={collector}", "-Clink-arg=-lc"))
            else:
                options.extend(counter_flags(collector))
        env[encoded] = "\x1f".join(options)
