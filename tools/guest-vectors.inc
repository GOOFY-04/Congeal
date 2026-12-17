/* SPDX-License-Identifier: MIT
 * Optional x86-64-v3 accelerator for selected AArch64 AdvSIMD instructions.
 *
 * A half product needs at most 22 significant bits. For addition the only
 * operands that can move a half result across a halfway point are close
 * enough in exponent for the binary32 sum to be exact. Wider exponent gaps
 * cannot change rounding to nearest half. Inexact must already be sticky.
 * Reject all special inputs and modes, including unmasked host exceptions.
 * Tiny results go back to SoftFloat unless both relevant flags are already
 * set and the guest retains subnormals. Never fuse the guest operations.
 */
static inline bool congeal_half(void *vd, void *vn, void *vm, float_status *fp,
                                uint32_t desc, bool multiply, bool indexed)
{
    if (simd_oprsz(desc) != 16 || (indexed && (unsigned)simd_data(desc) >= 8)
        || fp->float_rounding_mode != float_round_nearest_even
        || !(fp->float_exception_flags & float_flag_inexact)) {
        return false;
    }
    unsigned saved = _mm_getcsr();
    if ((saved & 0xffc0u) != 0x1f80u) {
        return false;
    }
    __m128i a = _mm_loadu_si128((const __m128i *)vn);
    __m128i b;
    if (indexed) {
        int16_t lane;
        memcpy(&lane, (const char *)vm + 2*simd_data(desc), 2);
        b = _mm_set1_epi16(lane);
    } else {
        b = _mm_loadu_si128((const __m128i *)vm);
    }
    __m128i mask = _mm_set1_epi16(0x7fff);
    __m128i aa = _mm_and_si128(a, mask), bb = _mm_and_si128(b, mask);
    if (_mm_movemask_epi8(_mm_cmpgt_epi16(_mm_max_epi16(aa, bb), _mm_set1_epi16(0x7bff)))) {
        return false;
    }
    if (fp->flush_inputs_to_zero) {
        __m128i lo = _mm_set1_epi16(0x400), zero = _mm_setzero_si128();
        __m128i sa = _mm_andnot_si128(_mm_cmpeq_epi16(aa, zero), _mm_cmplt_epi16(aa, lo));
        __m128i sb = _mm_andnot_si128(_mm_cmpeq_epi16(bb, zero), _mm_cmplt_epi16(bb, lo));
        if (_mm_movemask_epi8(_mm_or_si128(sa, sb))) {
            return false;
        }
    }
    __m256 left = _mm256_cvtph_ps(a), right = _mm256_cvtph_ps(b);
    __m256 r = multiply ? _mm256_mul_ps(left, right) : _mm256_add_ps(left, right);
    __m256 mag = _mm256_andnot_ps(_mm256_set1_ps(-0.0f), r);
    __m256 overflow = _mm256_cmp_ps(mag, _mm256_set1_ps(65504.0f), _CMP_GT_OQ);
    __m256 underflow = _mm256_and_ps(_mm256_cmp_ps(mag, _mm256_setzero_ps(), _CMP_NEQ_OQ),
                                      _mm256_cmp_ps(mag, _mm256_set1_ps(0x1p-14f), _CMP_LT_OQ));
    bool fallback = _mm256_movemask_ps(overflow) ||
        (_mm256_movemask_ps(underflow) && (fp->flush_to_zero ||
         !(fp->float_exception_flags & float_flag_underflow)));
    if (!fallback) {
        __m128i rounded = _mm256_cvtps_ph(r, _MM_FROUND_TO_NEAREST_INT | _MM_FROUND_NO_EXC);
        _mm_storeu_si128((__m128i *)vd, rounded);
        clear_tail(vd, 16, simd_maxsz(desc));
    }
    if ((saved & 0x3fu) != 0x3fu) {
        _mm_setcsr(saved);
    }
    return !fallback;
}

#define CONGEAL_HALF(name, mul, idx) \
void HELPER(name)(void *out, void *left, void *right, void *fp, uint32_t desc) \
{ \
    if (!congeal_half(out, left, right, fp, desc, mul, idx)) { \
        HELPER(name##_ref)(out, left, right, fp, desc); \
    } \
}
CONGEAL_HALF(gvec_fadd_h, false, false)
CONGEAL_HALF(gvec_fmul_h, true, false)
CONGEAL_HALF(gvec_fmul_idx_h, true, true)
#undef CONGEAL_HALF

/* Inexact must already be sticky. Only handle zero or normal operands.
 * Use a single FMA rounding and read all sources before writing vd. */
static inline __m128i congeal_special32(__m128 a)
{
    __m128i bits = _mm_and_si128(_mm_castps_si128(a), _mm_set1_epi32(0x7fffffff));
    __m128i tiny = _mm_cmpgt_epi32(_mm_set1_epi32(0x800000), bits);
    tiny = _mm_andnot_si128(_mm_cmpeq_epi32(bits, _mm_setzero_si128()), tiny);
    return _mm_or_si128(tiny, _mm_cmpgt_epi32(bits, _mm_set1_epi32(0x7f7fffff)));
}

enum congeal_op { CONGEAL_ADD, CONGEAL_SUB, CONGEAL_MUL, CONGEAL_FMA };

/* The accepted FP32 arithmetic paths have normal or zero operands and
 * either normal results above FLT_MIN or an exact zero. The only possible
 * new MXCSR flag is inexact. Avoid reloading an unchanged control word
 * when that host flag was already set. Always restore on a rejected result. */
static inline void congeal_restore32(unsigned saved, int retry)
{
    if (retry || !(saved & _MM_EXCEPT_INEXACT)) {
        _mm_setcsr(saved);
    }
}

static inline __m128 congeal_read32(void *src, unsigned size)
{
    if (size == 8) {
        return _mm_castsi128_ps(_mm_loadl_epi64((const __m128i *)src));
    }
    return _mm_castsi128_ps(_mm_loadu_si128((const __m128i *)src));
}

/* Signed integer keys order -0 just below +0 for the extrema. Comparisons
 * instead treat both zeros as equal. No dependence on the host FP mode. */
static inline __m128i congeal_order_key(__m128i x)
{
    return _mm_xor_si128(x, _mm_srli_epi32(_mm_srai_epi32(x, 31), 1));
}

void HELPER(congeal_order_s)(void *vd, void *vn, void *vm, void *fp, uint32_t desc)
{
    unsigned size = simd_oprsz(desc);
    unsigned op = simd_data(desc);
    __m128 a = congeal_read32(vn, size), b = congeal_read32(vm, size);
    if (_mm_movemask_epi8(_mm_or_si128(congeal_special32(a), congeal_special32(b)))) {
        /* SoftFloat handles NaN order, signaling exceptions and input
         * flushing. Only active lanes contribute to the guest FPSR. */
        float32 *out = vd, *left = vn, *right = vm;
        for (unsigned i = 0; i < size / 4; ++i) {
            float32 x = left[i], y = right[i];
            switch (op) {
            case 0x1c: out[i] = -float32_eq_quiet(x, y, fp); break;
            case 0x5c: out[i] = -float32_le(y, x, fp); break;
            case 0x7c: out[i] = -float32_lt(y, x, fp); break;
            case 0x5d: out[i] = -float32_le(float32_abs(y), float32_abs(x), fp); break;
            case 0x7d: out[i] = -float32_lt(float32_abs(y), float32_abs(x), fp); break;
            case 0x1e: out[i] = float32_max(x, y, fp); break;
            case 0x3e: out[i] = float32_min(x, y, fp); break;
            case 0x18: out[i] = float32_maxnum(x, y, fp); break;
            case 0x38: out[i] = float32_minnum(x, y, fp); break;
            default: g_assert_not_reached();
            }
        }
    } else {
        __m128i x = _mm_castps_si128(a), y = _mm_castps_si128(b);
        __m128i mag = _mm_set1_epi32(0x7fffffff);
        __m128i ax = _mm_and_si128(x, mag), ay = _mm_and_si128(y, mag);
        __m128i zeros = _mm_cmpeq_epi32(_mm_or_si128(ax, ay), _mm_setzero_si128());
        __m128i eq = _mm_or_si128(zeros, _mm_cmpeq_epi32(x, y));
        __m128i gt = _mm_cmpgt_epi32(congeal_order_key(x), congeal_order_key(y));
        __m128i result;
        switch (op) {
        case 0x1c: result = eq; break;
        case 0x5c: result = _mm_or_si128(gt, eq); break;
        case 0x7c: result = _mm_andnot_si128(zeros, gt); break;
        case 0x5d: result = _mm_cmpeq_epi32(_mm_max_epi32(ax, ay), ax); break;
        case 0x7d: result = _mm_cmpgt_epi32(ax, ay); break;
        case 0x1e: case 0x18: result = _mm_blendv_epi8(y, x, gt); break;
        case 0x3e: case 0x38: result = _mm_blendv_epi8(x, y, gt); break;
        default: g_assert_not_reached();
        }
        if (size == 8) {
            _mm_storel_epi64((__m128i *)vd, result);
        } else {
            _mm_storeu_si128((__m128i *)vd, result);
        }
    }
    clear_tail(vd, size, simd_maxsz(desc));
}

static inline bool congeal_single(void *vd, void *vn, void *vm, void *va,
                                   float_status *fp, uint32_t desc, enum congeal_op op,
                                   bool indexed)
{
    unsigned flags = simd_data(desc);
    unsigned index = op == CONGEAL_FMA ? flags >> 1 : flags;
    unsigned size = simd_oprsz(desc);
    if ((size != 8 && size != 16) || (indexed && index >= 4)
        || fp->float_rounding_mode != float_round_nearest_even
        || !(fp->float_exception_flags & float_flag_inexact)) {
        return false;
    }
    unsigned saved = _mm_getcsr();
    if ((saved & 0xffc0u) != 0x1f80u) {
        return false;
    }
    __m128 a = congeal_read32(vn, size), b, c = _mm_setzero_ps();
    if (indexed) {
        float scalar;
        memcpy(&scalar, (const char *)vm + index*4, 4);
        b = _mm_set1_ps(scalar);
    } else {
        b = congeal_read32(vm, size);
    }
    if (op == CONGEAL_FMA) {
        c = congeal_read32(va, size);
        if (flags & 1) {
            a = _mm_xor_ps(a, _mm_set1_ps(-0.0f));
        }
    }
    __m128i bad = _mm_or_si128(congeal_special32(a), congeal_special32(b));
    if (_mm_movemask_epi8(_mm_or_si128(bad, congeal_special32(c)))) {
        return false;
    }
    __m128 result;
    switch (op) {
    case CONGEAL_ADD: result = _mm_add_ps(a, b); break;
    case CONGEAL_SUB: result = _mm_sub_ps(a, b); break;
    case CONGEAL_MUL: result = _mm_mul_ps(a, b); break;
    default:          result = _mm_fmadd_ps(a, b, c); break;
    }
    __m128i bits = _mm_and_si128(_mm_castps_si128(result), _mm_set1_epi32(0x7fffffff));
    __m128i tiny = _mm_cmpgt_epi32(_mm_set1_epi32(0x800001), bits);
    __m128i large = _mm_cmpgt_epi32(bits, _mm_set1_epi32(0x7f7fffff));
    /* A zero sum or difference is exact. A product can underflow to zero
     * even when all inputs were normal. Accept only trivial zero products. */
    __m128i exact = _mm_cmpeq_epi32(bits, _mm_setzero_si128());
    if (op == CONGEAL_MUL || op == CONGEAL_FMA) {
        __m128 zeros = _mm_or_ps(_mm_cmpeq_ps(a, _mm_setzero_ps()),
                                 _mm_cmpeq_ps(b, _mm_setzero_ps()));
        exact = _mm_and_si128(exact, _mm_castps_si128(zeros));
    }
    tiny = _mm_andnot_si128(exact, tiny);
    /* Consume the result before restoring host FP state. */
    int retry = _mm_movemask_epi8(_mm_or_si128(tiny, large));
    __asm__ volatile ("" : "+r"(retry) : : "memory");
    congeal_restore32(saved, retry);
    if (!retry) {
        if (size == 8) {
            _mm_storel_epi64((__m128i *)vd, _mm_castps_si128(result));
        } else {
            _mm_storeu_si128((__m128i *)vd, _mm_castps_si128(result));
        }
        clear_tail(vd, size, simd_maxsz(desc));
    }
    return !retry;
}

/* The upstream indexed helper computes an entire SVE segment per step.
 * A 64-bit pair may still index the high lanes of the source, but its
 * inactive arithmetic lanes must never cause exceptions. Save the scalar
 * before writing a potentially aliased destination. */
static void congeal_pair_ref(void *vd, void *vn, void *vm, void *va, float_status *fp,
                             uint32_t desc, enum congeal_op op, bool indexed)
{
    float32 *d = vd, *n = vn, *m = vm, *a = va;
    unsigned flags = simd_data(desc);
    float32 scalar = indexed ? m[op == CONGEAL_FMA ? flags >> 1 : flags] : 0;
    for (unsigned i = 0; i < 2; i++) {
        float32 operand = indexed ? scalar : m[i];
        switch (op) {
        case CONGEAL_ADD: d[i] = float32_add(n[i], operand, fp); break;
        case CONGEAL_SUB: d[i] = float32_sub(n[i], operand, fp); break;
        case CONGEAL_MUL: d[i] = float32_mul(n[i], operand, fp); break;
        default:
            d[i] = float32_muladd(n[i] ^ ((flags & 1u) << 31), operand, a[i], 0, fp);
        }
    }
    clear_tail(vd, 8, simd_maxsz(desc));
}

#define CONGEAL_SINGLE(name, op, idx) \
void HELPER(name)(void *out, void *left, void *right, void *fp, uint32_t desc) \
{ \
    if (!congeal_single(out, left, right, NULL, fp, desc, op, idx)) { \
        if (simd_oprsz(desc) == 8) { \
            congeal_pair_ref(out, left, right, NULL, fp, desc, op, idx); \
            return; \
        } \
        HELPER(name##_ref)(out, left, right, fp, desc); \
    } \
}
CONGEAL_SINGLE(gvec_fadd_s, CONGEAL_ADD, false)
CONGEAL_SINGLE(gvec_fsub_s, CONGEAL_SUB, false)
CONGEAL_SINGLE(gvec_fmul_s, CONGEAL_MUL, false)
CONGEAL_SINGLE(gvec_fmul_idx_s, CONGEAL_MUL, true)
#undef CONGEAL_SINGLE

void HELPER(gvec_fmla_idx_s)(void *vd, void *vn, void *vm, void *va, void *fp, uint32_t desc)
{
    if (!congeal_single(vd, vn, vm, va, fp, desc, CONGEAL_FMA, true)) {
        if (simd_oprsz(desc) == 8) {
            congeal_pair_ref(vd, vn, vm, va, fp, desc, CONGEAL_FMA, true);
            return;
        }
        HELPER(gvec_fmla_idx_s_ref)(vd, vn, vm, va, fp, desc);
    }
}

void HELPER(congeal_fmla_s)(void *vd, void *vn, void *vm, void *va, void *fp, uint32_t desc)
{
    if (congeal_single(vd, vn, vm, va, fp, desc, CONGEAL_FMA, false)) {
        return;
    }
    if (simd_oprsz(desc) == 8) {
        congeal_pair_ref(vd, vn, vm, va, fp, desc, CONGEAL_FMA, false);
        return;
    }
    float32 *d = vd, *n = vn, *m = vm, *a = va;
    uint32_t sign = (simd_data(desc) & 1u) << 31;
    for (unsigned i = 0; i < 4; ++i) {
        d[i] = float32_muladd(n[i] ^ sign, m[i], a[i], 0, fp);
    }
    clear_tail(vd, 16, simd_maxsz(desc));
}
