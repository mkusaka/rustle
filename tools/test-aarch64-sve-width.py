from aarch64_api import run


if __name__ == "__main__":
    # These public stdarch wrappers require MIR inlining so their scalable
    # vector arguments and returns remain local to the caller.
    run(__file__, "10368 SVE width checks passed", emulate=True, levels=(3,))
