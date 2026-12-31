from aarch64_api import run


if __name__ == "__main__":
    # These public stdarch wrappers require MIR inlining so their scalable
    # predicate arguments and returns remain local to the caller.
    run(__file__, "6264 stdarch SVE lane counts passed", emulate=True, levels=(3,))
