// Standalone collector for the Rustle GNU/Linux executable. Each process
// writes its own records so concurrent Cargo test binaries cannot interleave.
#include <stdint.h>
#include <stdlib.h>
#include <stdio.h>
#include <unistd.h>

#ifdef RUSTLE_PGO
#define __start_rustle_cov __start_rustle_pgo
#define __stop_rustle_cov __stop_rustle_pgo
#include <errno.h>
#include <string.h>
#include <sys/stat.h>

extern const char __start_rustle_pgo_dir[] __attribute__((weak, visibility("hidden")));
extern const char __stop_rustle_pgo_dir[] __attribute__((weak, visibility("hidden")));

// An explicit runtime directory overrides the compiled-in default. Otherwise
// all linked training units must agree on one directory for the combined data.
static const char *profile_dir(void) {
    const char *dir = getenv("RUSTLE_PGO_DIR");
    if (dir) return dir;
    uintptr_t end = (uintptr_t)__stop_rustle_pgo_dir;
    for (uintptr_t pos = (uintptr_t)__start_rustle_pgo_dir; pos && pos < end;) {
        const char *path = (const char *)pos;
        const char *nul = memchr(path, 0, end - pos);
        if (!nul || !*path || (dir && strcmp(dir, path))) return "";
        dir = path;
        pos = (uintptr_t)nul + 1;
    }
    // Bare -Cprofile-generate writes in the workload's current directory.
    return dir ? dir : ".";
}

static int make_dirs(char *path) {
    for (char *p = path + 1; *p; ++p) {
        if (*p != '/') continue;
        *p = 0;
        if (mkdir(path, 0700) && errno != EEXIST) return -1;
        *p = '/';
    }
    return 0;
}
#endif

extern uint64_t __start_rustle_cov[] __attribute__((weak, visibility("hidden")));
extern uint64_t __stop_rustle_cov[] __attribute__((weak, visibility("hidden")));

static inline uint64_t record_length(const uint64_t *record, uintptr_t remaining) {
#ifdef RUSTLE_PGO
    (void)record;
    return remaining >= 24 ? 24 : 0;
#else
    if (remaining < 16) return 0;
    uint64_t len = record[1];
    return len > 16 && len <= remaining && len % 8 == 0 ? len : 0;
#endif
}

// A child returning from fork() inherits a snapshot of all parent threads'
// counters. Reset just its private copies before instrumented code resumes.
// Only read immutable lengths and issue lock-free stores in the child hook.
_Static_assert(__atomic_always_lock_free(8, 0), "Rustle counters must be lock-free");
static void reset_child_counts(void) {
    uintptr_t end = (uintptr_t)__stop_rustle_cov;
    for (uintptr_t addr = (uintptr_t)__start_rustle_cov; addr < end;) {
        uint64_t *record = (uint64_t *)addr;
        uint64_t len = record_length(record, end - addr);
        if (!len) return; // The normal exit path diagnoses malformed data.
        // Leave untouched counter pages shared for fork followed by exec.
        if (__atomic_load_n(record, __ATOMIC_RELAXED))
            __atomic_store_n(record, 0, __ATOMIC_RELAXED);
        addr += len;
    }
}

// rustc places -Clink-arg objects after -lc. By then the linker has
// already scanned libc_nonshared.a for pthread_atfork. Use the same
// glibc entry point and DSO cookie as its x86-64 wrapper.
extern void *__dso_handle;
extern int __register_atfork(void (*prepare)(void), void (*parent)(void),
                             void (*child)(void), void *dso);

// Register before ordinary constructors install their own child handlers.
__attribute__((constructor(101)))
static void register_child_reset(void) {
    if (__start_rustle_cov && __stop_rustle_cov &&
        __register_atfork(NULL, NULL, reset_child_counts, __dso_handle) != 0) {
        fputs("Rustle counter fork registration failed\n", stderr);
        _Exit(125);
    }
}

__attribute__((destructor))
static void dump_regions(void) {
    if (!__start_rustle_cov || !__stop_rustle_cov) return;
#ifdef RUSTLE_PGO
    const char *dir = profile_dir();
#else
    const char *dir = getenv("RUSTLE_COVERAGE_DIR");
#endif
    if (!dir) return;
    if (!*dir) goto fail;
    char path[4096];
    int length = snprintf(path, sizeof path, "%s/regions.XXXXXX", dir);
    if (length < 0 || (size_t)length >= sizeof path) goto fail;
    int fd = mkstemp(path);
#ifdef RUSTLE_PGO
    if (fd < 0 && errno == ENOENT) {
        // mkstemp may have modified the template even on failure.
        if (make_dirs(path)) goto fail;
        memcpy(path + length - 6, "XXXXXX", 6);
        fd = mkstemp(path);
    }
#endif
    if (fd < 0) goto fail;
    FILE *out = fdopen(fd, "wb");
    if (!out) goto fail;
    uintptr_t end = (uintptr_t)__stop_rustle_cov;
    for (uintptr_t addr = (uintptr_t)__start_rustle_cov; addr < end;) {
        uint64_t *record = (uint64_t *)addr;
        uint64_t len = record_length(record, end - addr);
        if (!len) goto fail;
        uint64_t count = __atomic_load_n(record, __ATOMIC_RELAXED);
        if (fwrite(&count, 8, 1, out) != 1 ||
            fwrite(record + 1, 1, len - 8, out) != len - 8) goto fail;
        addr += len;
    }
    if (fclose(out) == 0) return;
fail:
    fputs("Rustle counter output failed\n", stderr);
    _Exit(125);
}
