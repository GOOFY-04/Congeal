// Synthetic ARM64 dylib graph. All symbols and constructors live in guest images.
// The left and right libraries deliberately export a symbol of the same name.
#if defined(BASE)
static volatile int calls;
__attribute__((constructor)) static void init(void) { ++calls; }
int base_value(void) { return calls == 1 ? 11 : -100; }
extern int guest_compute(int, const char **);
int base_compute(void) {
    const char *args[] = { "Library Demo", "TX", 0 };
    return guest_compute(2, args);
}

#elif defined(HELPER)
extern int base_value(void);
extern int base_compute(void);
int helper_compute(void) { return base_compute(); }
static int seed;
__attribute__((constructor)) static void init(void) { seed = base_value() + 2; }
int helper_value(void) { return seed; }

#elif defined(LEFT)
extern int helper_value(void);
extern int helper_compute(void);
int left_compute(void) { return helper_compute(); }
static int saved;
__attribute__((constructor)) static void init(void) { saved = helper_value() + 7; }
int left_value(void) { return saved; }
int duplicate(void) { return 43; }

#elif defined(RIGHT)
extern int base_value(void);
static int saved;
__attribute__((constructor)) static void init(void) { saved = base_value() + 19; }
int right_value(void) { return saved; }
int duplicate(void) { return 71; }

#else
extern int left_value(void);
extern int left_compute(void);
extern int right_value(void);
extern void *dlopen(const char *, int);
extern void *dlsym(void *, const char *);
extern int dlclose(void *);
static int sum;
__attribute__((constructor)) static void init(void) { sum = left_value() + right_value(); }

static int lookup(const char *path, const char *symbol, int expected) {
    void *handle = dlopen(path, 2);
    if (!handle) return 0;
    int (*fn)(void) = (int (*)(void))dlsym(handle, symbol);
    return fn && fn() == expected && dlclose(handle) == 0;
}

int main(void) {
    if (sum != 50 || left_value() != 20 || right_value() != 30) return 81;
    if (!lookup("@rpath/Plugin/left.dylib", "duplicate", 43)) return 82;
    if (!lookup("@rpath/Plugin/right.dylib", "duplicate", 71)) return 83;
    if (!lookup("@rpath/base.dylib", "base_value", 11)) return 84;
    if (!lookup("@loader_path/helper.dylib", "helper_value", 13)) return 85;
    int (*fn)(void) = (int (*)(void))dlsym((void *)-2L, "right_value");
    if (!fn || fn() != 30) return 86;
    return left_compute();
}
#endif
