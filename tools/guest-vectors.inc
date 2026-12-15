/* SPDX-License-Identifier: MIT
 * Optional x86-64-v3 accelerator for selected 128-bit AArch64 AdvSIMD instructions.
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

/* Inexact is already sticky, other status changes use the reference path.
 * Deal only with finite zero/normal inputs and a normal result. A single
 * FMA instruction rounds once, including when a source aliases vd. */
static inline __m128i congeal_special32(__m128 a)
{
    __m128i bits = _mm_and_si128(_mm_castps_si128(a), _mm_set1_epi32(0x7fffffff));
    __m128i tiny = _mm_cmpgt_epi32(_mm_set1_epi32(0x800000), bits);
    tiny = _mm_andnot_si128(_mm_cmpeq_epi32(bits, _mm_setzero_si128()), tiny);
    return _mm_or_si128(tiny, _mm_cmpgt_epi32(bits, _mm_set1_epi32(0x7f7fffff)));
}

void HELPER(gvec_fmla_idx_s)(void *vd, void *vn, void *vm, void *va, void *status, uint32_t desc)
{
    float_status *fp = status;
    unsigned index = simd_data(desc);
    if (simd_oprsz(desc) != 16 || index >= 8 || (index & 1)
        || fp->float_rounding_mode != float_round_nearest_even
        || !(fp->float_exception_flags & float_flag_inexact)) {
        goto reference;
    }
    unsigned saved = _mm_getcsr();
    if ((saved & 0xffc0u) != 0x1f80u) {
        goto reference;
    }
    __m128 a, b, c;
    float scalar;
    memcpy(&a, vn, 16);
    memcpy(&scalar, (const char *)vm + (index >> 1)*4, 4);
    b = _mm_set1_ps(scalar);
    memcpy(&c, va, 16);
    __m128i bad = _mm_or_si128(congeal_special32(a), congeal_special32(b));
    if (_mm_movemask_epi8(_mm_or_si128(bad, congeal_special32(c)))) {
        goto reference;
    }
    __m128 result = _mm_fmadd_ps(a, b, c);
    __m128i bits = _mm_and_si128(_mm_castps_si128(result), _mm_set1_epi32(0x7fffffff));
    __m128i tiny = _mm_cmpgt_epi32(_mm_set1_epi32(0x800001), bits);
    __m128i large = _mm_cmpgt_epi32(bits, _mm_set1_epi32(0x7f7fffff));
    /* Consume the result before restoring host FP state. */
    int retry = _mm_movemask_epi8(_mm_or_si128(tiny, large));
    __asm__ volatile ("" : "+r"(retry) : : "memory");
    _mm_setcsr(saved);
    if (!retry) {
        memcpy(vd, &result, 16);
        clear_tail(vd, 16, simd_maxsz(desc));
        return;
    }
reference:
    HELPER(gvec_fmla_idx_s_ref)(vd, vn, vm, va, status, desc);
}
