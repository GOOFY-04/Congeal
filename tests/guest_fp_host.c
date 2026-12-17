/* Check MXCSR immediately around the generated code. Calling code
 * such as Python or its FFI may have raised precision flags on its own. */
#include <stdint.h>
#include <immintrin.h>

typedef int (*start_fn)(void *, uint64_t, uint64_t, uint64_t, size_t);

__declspec(dllexport)
int host_fp_state(start_fn start, void *engine, uint64_t pc, uint64_t end, unsigned flags)
{
    unsigned old = _mm_getcsr();
    _mm_setcsr(0x1f80u | (flags & 63u));
    int error = start(engine, pc, end, 0, 0);
    unsigned result = _mm_getcsr();
    _mm_setcsr(old);
    return error ? -error : (int)result;
}
