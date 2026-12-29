// Exercise both collector layouts in one process. The stand-in coverage
// records have different byte lengths and opaque payloads.
#include <pthread.h>
#include <stdint.h>
#include <sys/wait.h>
#include <unistd.h>

static uint64_t cov[] __attribute__((section("rustle_cov"), aligned(8))) =
    {0, 24, 11, 0, 32, 12, 13};
static uint64_t pgo[] __attribute__((section("rustle_pgo"), aligned(8))) =
    {0, 21, 22, 0, 23, 24};

static void hit(uint64_t n) {
    __atomic_fetch_add(&cov[0], n, __ATOMIC_RELAXED);
    __atomic_fetch_add(&cov[3], n * 2, __ATOMIC_RELAXED);
    __atomic_fetch_add(&pgo[0], n, __ATOMIC_RELAXED);
    __atomic_fetch_add(&pgo[3], n * 2, __ATOMIC_RELAXED);
}

static int ready, done;
static void *worker(void *unused) {
    (void)unused;
    hit(1);
    __atomic_store_n(&ready, 1, __ATOMIC_RELEASE);
    while (!__atomic_load_n(&done, __ATOMIC_RELAXED)) hit(1);
    return NULL;
}

int main(int argc, char **argv) {
    (void)argv;
    int threaded = argc > 1;
    pthread_t thread;
    hit(3);
    if (threaded) {
        if (pthread_create(&thread, NULL, worker, NULL)) return 1;
        while (!__atomic_load_n(&ready, __ATOMIC_ACQUIRE)) {}
    }
    pid_t child = fork();
    if (child < 0) return 2;
    if (child == 0) {
        if (__atomic_load_n(&cov[0], __ATOMIC_RELAXED) ||
            __atomic_load_n(&cov[3], __ATOMIC_RELAXED) ||
            __atomic_load_n(&pgo[0], __ATOMIC_RELAXED) ||
            __atomic_load_n(&pgo[3], __ATOMIC_RELAXED)) _exit(3);
        // A multithreaded fork must not run stdio-based destructors here.
        if (threaded) _exit(0);
        hit(5);
        // The same reset must run after a second fork, with the first
        // child's counts preserved in its own private address space.
        pid_t grandchild = fork();
        if (grandchild < 0) return 6;
        if (grandchild == 0) {
            hit(9);
            return 0;
        }
        int status;
        if (waitpid(grandchild, &status, 0) != grandchild || !WIFEXITED(status)) return 7;
        return WEXITSTATUS(status);
    }
    if (threaded) {
        __atomic_store_n(&done, 1, __ATOMIC_RELAXED);
        if (pthread_join(thread, NULL)) return 4;
    }
    hit(4);
    int status;
    if (waitpid(child, &status, 0) != child || !WIFEXITED(status)) return 5;
    return WEXITSTATUS(status);
}
