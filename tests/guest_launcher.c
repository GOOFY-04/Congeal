// Freestanding macOS ARM64 launcher for the synthetic integration bundle.
// The child must replace the guest process before making any other import.
extern int fork(void);
extern int execvp(const char *, char *const *);
extern int waitpid(int, int *, int);

int main(int argc, char **argv) {
    if (argc != 2) return 91;
    char *const child[] = {"./ComputeGuest", argv[1], 0};
    volatile int local = 7;
    int pid = fork();
    if (pid == 0) {
        local = 42;
        return execvp(child[0], child);
    }
    if (pid < 0 || local != 7) return 92;
    int status = -1;
    if (waitpid(pid, &status, 0) != pid || status & 255) return 93;
    return (status >> 8) & 255;
}
