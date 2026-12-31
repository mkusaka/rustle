from aarch64_api import run


if __name__ == "__main__":
    # These public stdarch wrappers require MIR inlining so their scalable
    # vector arguments and returns remain local to the caller.
    run(__file__, "1260 SVE integer permutations passed", emulate=True, levels=(3,))
