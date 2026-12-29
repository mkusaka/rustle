// Standalone collector for the Rustle GNU/Linux executable. Each process
// writes its own records so concurrent Cargo test binaries cannot interleave.
#include <stdint.h>
#include <stdlib.h>
#include <stdio.h>
#include <unistd.h>

#ifdef RUSTLE_PGO
#define __start_rustle_cov __start_rustle_pgo
#define __stop_rustle_cov __stop_rustle_pgo
#define OUTPUT_DIR "RUSTLE_PGO_DIR"
#else
#define OUTPUT_DIR "RUSTLE_COVERAGE_DIR"
#endif

extern uint64_t __start_rustle_cov[] __attribute__((weak, visibility("hidden")));
extern uint64_t __stop_rustle_cov[] __attribute__((weak, visibility("hidden")));

__attribute__((destructor))
static void dump_regions(void) {
    const char *dir = getenv(OUTPUT_DIR);
    if (!dir || !__start_rustle_cov || !__stop_rustle_cov) return;
    char path[4096];
    int length = snprintf(path, sizeof path, "%s/regions.XXXXXX", dir);
    if (length < 0 || (size_t)length >= sizeof path) goto fail;
    int fd = mkstemp(path);
    if (fd < 0) goto fail;
    FILE *out = fdopen(fd, "wb");
    if (!out) goto fail;
    uintptr_t end = (uintptr_t)__stop_rustle_cov;
    for (uintptr_t addr = (uintptr_t)__start_rustle_cov; addr < end;) {
        uint64_t *record = (uint64_t *)addr;
        if (end - addr < 16) goto fail;
        uint64_t count = __atomic_load_n(record, __ATOMIC_RELAXED);
#ifdef RUSTLE_PGO
        const uint64_t len = 24;
#else
        uint64_t len = record[1];
#endif
        if (len < 16 || len > end - addr || len % 8) goto fail;
        if (fwrite(&count, 8, 1, out) != 1 ||
            fwrite(record + 1, 1, len - 8, out) != len - 8) goto fail;
        addr += len;
    }
    if (fclose(out) == 0) return;
fail:
    fputs("Rustle counter output failed\n", stderr);
    _Exit(125);
}
