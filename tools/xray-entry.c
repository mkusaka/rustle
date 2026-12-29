/* Link only into the main GNU/Linux executable. Activate once, before
 * constructors run. Timed mode adds a header, PID and monotonic clock. */
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <link.h>
#include <signal.h>
#include <stdint.h>
#include <string.h>
#include <sys/auxv.h>
#include <unistd.h>

#if !defined(__linux__) || !defined(__x86_64__) || defined(__ILP32__)
#error "Rustle XRay entries require x86-64 GNU/Linux"
#endif

struct entry {
    int64_t sled, function;
    unsigned char flags[16];
};
#define MAP __attribute__((weak, visibility("hidden")))
extern const struct entry __start_xray_instr_map[] MAP, __stop_xray_instr_map[] MAP;
static int trace_fd __attribute__((used));
static int timed __attribute__((used));
static uintptr_t bias __attribute__((used));

static void __attribute__((noreturn)) unavailable(void) {
    static const char message[] = "Rustle XRay entry tracing unavailable\n";
    ssize_t ignored = write(STDERR_FILENO, message, sizeof(message) - 1);
    (void)ignored;
    _exit(125);
}

/* Entry and tail sleds end with CALL. Return sleds end with CALL, RET.
 * Round the return address back to its even sled address. Preserve all
 * argument registers, return values and the static chain.
 * No SIMD, x87, PLT calls, TLS or allocation on the event path. */
extern void rustle_entry_event(void) __attribute__((visibility("hidden")));
__asm__(
    ".pushsection .text.rustle_event,\"ax\",@progbits\n"
    ".type rustle_entry_event,@function\n"
    "rustle_entry_event:\n"
    "pushfq; push %rax; push %rcx; push %r11; push %rdi; push %rsi; push %rdx\n"
    "sub $32,%rsp\n"
    "mov 88(%rsp),%rdx; sub $10,%rdx; and $-2,%rdx; sub bias(%rip),%rdx; mov %rdx,8(%rsp)\n"
    "mov $186,%eax; syscall; mov %rax,(%rsp)\n" /* gettid */
    "test %rax,%rax; jle 2f\n"
    "mov $16,%edx; cmpl $0,timed(%rip); je 3f\n"
    /* Reuse the second half of the record for the kernel timespec.
     * Query the PID on each event to distinguish children after fork. */
    "mov $228,%eax; mov $1,%edi; lea 16(%rsp),%rsi; syscall\n" /* clock_gettime */
    "test %rax,%rax; jne 2f\n"
    "imul $1000000000,16(%rsp),%rax; add %rax,24(%rsp)\n"
    "mov $39,%eax; syscall; test %rax,%rax; jle 2f; mov %rax,16(%rsp)\n"
    "mov $32,%edx\n"
    "3: mov trace_fd(%rip),%edi; mov %rsp,%rsi\n"
    "1: mov $1,%eax; syscall\n" /* single O_APPEND write per event */
    "cmp $-4,%rax; je 1b\n" /* EINTR */
    "cmp %rdx,%rax; jne 2f\n"
    "add $32,%rsp\n"
    "pop %rdx; pop %rsi; pop %rdi; pop %r11; pop %rcx; pop %rax; popfq; ret\n"
    "2: mov $231,%eax; mov $125,%edi; syscall; ud2\n"
    ".size rustle_entry_event,.-rustle_entry_event\n"
    ".popsection\n");

/* The startup patcher must stay executable even when the compiler, libc
 * PLT and target share a page. Execute the entire RW interval from this
 * separately aligned page, with no external calls. Never request RWX. */
extern long rustle_arm_entry(uintptr_t page, size_t len, uintptr_t pc, int32_t disp, int returning)
    __attribute__((visibility("hidden")));
__asm__(
    ".pushsection .text.rustle_arm,\"ax\",@progbits\n"
    ".balign 4096\n"
    ".type rustle_arm_entry,@function\n"
    "rustle_arm_entry:\n"
    "mov %r8d,%r10d; mov %rdx,%r8; mov %ecx,%r9d\n"
    "mov $10,%eax; mov $3,%edx; syscall\n" /* mprotect RW */
    "test %rax,%rax; jne 1f\n"
    "movl $0x90909090,(%r8); movw $0x9090,4(%r8)\n"
    "test %r10d,%r10d; jne 2f\n"
    "movb $0xe8,6(%r8); mov %r9d,7(%r8); jmp 3f\n"
    "2: movb $0xe8,5(%r8); mov %r9d,6(%r8); movb $0xc3,10(%r8)\n"
    "3:\n"
    "mov $10,%eax; mov $5,%edx; syscall\n" /* mprotect RX */
    "test %rax,%rax; je 1f\n"
    /* Returning into a non-executable page is unsafe. */
    "mov $231,%eax; mov $125,%edi; syscall; ud2\n"
    "1: ret\n"
    ".size rustle_arm_entry,.-rustle_arm_entry\n"
    ".balign 4096\n"
    ".popsection\n");

static int executable(const struct dl_phdr_info *image, uintptr_t pc) {
    for (int i = 0; i < image->dlpi_phnum; ++i) {
        const ElfW(Phdr) *p = &image->dlpi_phdr[i];
        if (p->p_type == PT_LOAD && p->p_flags == (PF_R | PF_X) &&
            p->p_filesz >= 11 && pc - (bias + p->p_vaddr) <= p->p_filesz - 11)
            return 1;
    }
    return 0;
}

/* An optional ENDBR64 and at most 255 patch NOPs, rounded up to
 * keep the sled aligned. Never step over arbitrary instructions. */
static int valid_entry_gap(const struct dl_phdr_info *image, uintptr_t owner, uintptr_t pc) {
    if (pc - owner > 260) return 0;
    if (pc - owner >= 4 && !memcmp((const void *)owner, "\xf3\x0f\x1e\xfa", 4))
        owner += 4;
    if (pc - owner > 256) return 0;
    for (; owner < pc; ++owner) {
        if (!executable(image, owner) || *(const unsigned char *)owner != 0x90)
            return 0;
    }
    return 1;
}

static int activate(struct dl_phdr_info *image, size_t size, void *arg) {
    (void)size;
    (void)arg;
    static const unsigned char flags[15] = {1, 2};
    static const unsigned char exit_sled[11] = {0xc3, 0x90, 0x90, 0x90, 0x90, 0x90,
                                               0x90, 0x90, 0x90, 0x90, 0x90};
    static const unsigned char sled[11] = {0xeb, 9, 0x90, 0x90, 0x90, 0x90,
                                          0x90, 0x90, 0x90, 0x90, 0x90};
    uintptr_t start = (uintptr_t)__start_xray_instr_map;
    uintptr_t end = (uintptr_t)__stop_xray_instr_map;
    if (*image->dlpi_name || !start || end <= start || (end - start) % sizeof(struct entry))
        unavailable();
    bias = image->dlpi_addr;
    for (uintptr_t pos = start; pos < end; pos += sizeof(struct entry)) {
        struct entry e;
        memcpy(&e, (const void *)pos, sizeof(e));
        uintptr_t pc = pos + e.sled;
        uintptr_t page = pc & ~(uintptr_t)4095;
        size_t len = pc - page + sizeof(sled) > 4096 ? 8192 : 4096;
        unsigned int kind = e.flags[0];
        int returning = kind == 1;
        intptr_t disp = (uintptr_t)rustle_entry_event - (pc + sizeof(sled) - returning);
        /* With skip-entry the first sled can be a RET at offset zero.
         * Every record independently identifies its enclosing function. */
        uintptr_t owner = pos + 8 + e.function;
        if (((pc | owner) & 1) || kind > 2 || owner > pc
            || !executable(image, owner) || memcmp(e.flags + 1, flags, sizeof(flags))
            || (!kind && !valid_entry_gap(image, owner, pc))
            || !executable(image, pc)
            || memcmp((const void *)pc, returning ? exit_sled : sled, sizeof(sled))
            || disp < INT32_MIN || disp > INT32_MAX
            || (uintptr_t)rustle_arm_entry - page < len
            || rustle_arm_entry(page, len, pc, (int32_t)disp, returning))
            unavailable();
    }
    return 1; /* Only the main executable. */
}

/* glibc invokes preinit before DSO constructors and before the executable's
 * init array. Use envp directly because environ need not be initialized. */
static void startup(int argc, char **argv, char **envp) {
    (void)argc;
    (void)argv;
    static const char key[] = "RUSTLE_XRAY_FILE=";
    static const char option[] = "RUSTLE_XRAY_TIMED=";
    const char *path = NULL, *mode = "0";
    for (; *envp; ++envp) {
        if (!strncmp(*envp, key, sizeof(key) - 1))
            path = *envp + sizeof(key) - 1;
        if (!strncmp(*envp, option, sizeof(option) - 1))
            mode = *envp + sizeof(option) - 1;
    }
    if (!path || !*path)
        return;
    if (strcmp(mode, "0") && strcmp(mode, "1"))
        unavailable();
    timed = *mode == '1';
    sigset_t all, saved;
    sigfillset(&all);
    if (getauxval(AT_SECURE) || getpagesize() != 4096 || sigprocmask(SIG_BLOCK, &all, &saved))
        unavailable();
    DIR *tasks = opendir("/proc/self/task");
    if (!tasks)
        unavailable();
    int count = 0;
    errno = 0;
    for (struct dirent *d; (d = readdir(tasks)); )
        count += d->d_name[0] != '.';
    if (errno || closedir(tasks) || count != 1 || dl_iterate_phdr(activate, NULL) != 1)
        unavailable();
    trace_fd = open(path,
                    O_CREAT | O_EXCL | O_WRONLY | O_APPEND | O_CLOEXEC | O_NOFOLLOW, 0600);
    if (trace_fd < 0 || (timed && write(trace_fd, "RXTIME01", 8) != 8) ||
        sigprocmask(SIG_SETMASK, &saved, NULL))
        unavailable();
}

__attribute__((section(".preinit_array"), used))
static void (*const preinit)(int, char **, char **) = startup;
