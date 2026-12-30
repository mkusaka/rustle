"""Check Darwin AArch64 variadic callers without invoking a reference backend."""
from pathlib import Path
import runpy
import sys


def main(compiler, plugin):
    vector = runpy.run_path(str(Path(__file__).with_name("test-aarch64-va-vector.py")))
    half = runpy.run_path(str(Path(__file__).with_name("test-aarch64-va-half.py")))
    source, _ = half["fixture"]()
    senders = half["mixed"]["compile_code"](compiler, "aarch64-apple-darwin", plugin, source)
    half["check_all_promotions"](senders, "Rustle")

    full = ("darwin", "ios-sim")
    extra = ("ios", "ios-macabi", "tvos", "tvos-sim", "visionos",
             "visionos-sim", "watchos", "watchos-sim")
    for targets, prefixes in ((full, None), (extra, ((1, 0), (7, 7), (9, 9)))):
        source, cases = vector["fixture"](prefixes)
        for suffix in targets:
            target = f"aarch64-apple-{suffix}"
            vector["check"](compiler, target, plugin, source, cases)
            print(f"{target} passed {len(cases)} variadic stack words")


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))
