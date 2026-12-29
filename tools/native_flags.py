"""Send a native collector to both Cargo targets and rustdoc test binaries."""


def counter_flags(*objects):
    # rustc passes -Clink-arg objects after its own -lc. Rescan libc for
    # the pthread_atfork wrapper in libc_nonshared.a or static libc.a.
    return [*(f"-Clink-arg={obj}" for obj in objects), "-Clink-arg=-lc"]


def instrument(env, flags):
    # Cargo builds doctests through rustdoc instead of reusing RUSTFLAGS.
    # Keep unrelated options scoped to their original driver.
    for kind in ("RUSTFLAGS", "RUSTDOCFLAGS"):
        encoded = "CARGO_ENCODED_" + kind
        extra = env.get(encoded)
        if extra is None:
            extra = "\x1f".join(env.get(kind, "").split())
        env[encoded] = "\x1f".join(([extra] if extra else []) + flags)
