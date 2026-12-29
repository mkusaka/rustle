// x86-64 GNU/Linux callback. The runner owns the temporary regular file.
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
    if (path && clock_gettime(CLOCK_MONOTONIC, &ts) == 0) {
        uint64_t header[] = {
            (uint64_t)ts.tv_sec * 1000000000 + ts.tv_nsec,
            getpid(), syscall(SYS_gettid), kind, size
        };
        struct iovec parts[] = {{header, sizeof header}, {(void *)name, size}};
        int fd = open(path, O_WRONLY | O_APPEND | O_CLOEXEC | O_NOFOLLOW);
        if (fd >= 0) {
            ssize_t result;
            do {
                result = writev(fd, parts, 2);
            } while (result == -1 && errno == EINTR);
            close(fd);
        }
    }
    errno = saved;
    busy = 0;
}
