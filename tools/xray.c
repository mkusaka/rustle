// x86-64 or AArch64 GNU/Linux callback. The runner owns the temporary regular file.
// Append one whole event per syscall so concurrent writers cannot interleave
// the fixed header and symbol. Avoid allocating or using Rust code here.
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdlib.h>
#include <sys/syscall.h>
#include <sys/uio.h>
#include <time.h>
#include <unistd.h>

void __rustle_trace_v1(const char *name, uint64_t size, uint64_t kind) {
    static _Thread_local int busy;
    if (busy) return;
    busy = 1;
    int saved = errno;
    const char *path = getenv("RUSTLE_TRACE_FILE");
    struct timespec ts;
    if (path) {
        if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0) goto fail;
        uint64_t header[] = {
            (uint64_t)ts.tv_sec * 1000000000 + ts.tv_nsec,
            getpid(), syscall(SYS_gettid), kind, size
        };
        struct iovec parts[] = {{header, sizeof header}, {(void *)name, size}};
        int fd;
        do {
            fd = open(path, O_WRONLY | O_APPEND | O_CLOEXEC | O_NOFOLLOW);
        } while (fd == -1 && errno == EINTR);
        if (fd < 0) goto fail;
        ssize_t result;
        do {
            result = writev(fd, parts, 2);
        } while (result == -1 && errno == EINTR);
        // Retrying a partial append could interleave it with another event.
        if (close(fd) != 0 || result < 0 || (uint64_t)result != sizeof header + size)
            goto fail;
    }
    errno = saved;
    busy = 0;
    return;
fail: {
        static const char message[] = "Rustle trace output failed\n";
        ssize_t ignored = write(STDERR_FILENO, message, sizeof message - 1);
        (void)ignored;
        _Exit(125);
    }
}
