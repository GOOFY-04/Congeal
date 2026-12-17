/* SPDX-License-Identifier: MIT
 * A vector multiply followed by a dependent add. Both instructions round
 * to half and both results remain observable. No fused multiply-add.
 */
static inline __m128i congeal_half_product(__m256 mul, __m256 mag, __m256 tiny,
                                            __m128i x, __m128i y)
{
    /* Below 2^-14 a half step is exactly 2^-24. Adding the magnitude
     * to 0.5 rounds to that spacing, including ties and the transition
     * to 0x0400. Keep signed zeros and restore the sign of rounded zeros.
     * Avoid sending inexact tiny products through the host F16C slow path. */
    __m256 rounded = _mm256_add_ps(_mm256_set1_ps(0.5f), _mm256_and_ps(tiny, mag));
    __m256i units = _mm256_sub_epi32(_mm256_castps_si256(rounded),
                                      _mm256_set1_epi32(0x3f000000));
    __m128i sub = _mm_packus_epi32(_mm256_castsi256_si128(units), _mm256_extracti128_si256(units, 1));
    __m128i sign = _mm_and_si128(_mm_xor_si128(x, y), _mm_set1_epi16((int16_t)0x8000));
    __m128i p = _mm256_cvtps_ph(_mm256_andnot_ps(tiny, mul), _MM_FROUND_TO_NEAREST_INT);
    return _mm_or_si128(_mm_or_si128(p, sub), sign);
}

void HELPER(congeal_half_pair)(CPUARMState *env, uint64_t code)
{
    unsigned product = code & 31, lane = (code >> 15) & 7;
    bool indexed = code & (1u << 18);
    unsigned rn = (code >> 24) & 31, rm = (code >> 29) & 31;
    unsigned maxsz = code >> 34;
    void *a = congeal_reg(env, code >> 5), *b = congeal_reg(env, code >> 10);
    void *intermediate = congeal_reg(env, product);
    void *out = congeal_reg(env, code >> 19);
    float_status *fp = &env->vfp.fp_status_f16;
    /* An FPSR write stores the flags in fp_status, while arithmetic may
     * have set them in fp_status_f16. Reads combine both sources. */
    unsigned sticky = fp->float_exception_flags | env->vfp.fp_status.float_exception_flags;
    if (fp->float_rounding_mode == float_round_nearest_even &&
        (sticky & float_flag_inexact) &&
        !fp->flush_inputs_to_zero && !fp->flush_to_zero) {
        unsigned saved = _mm_getcsr();
        if ((saved & 0xffc0u) == 0x1f80u) {
            __m128i x = _mm_loadu_si128((const __m128i *)a);
            __m128i y;
            if (indexed) {
                int16_t scalar;
                memcpy(&scalar, (const char *)b + 2*lane, 2);
                y = _mm_set1_epi16(scalar);
            } else {
                y = _mm_loadu_si128((const __m128i *)b);
            }
            void *bias = congeal_reg(env, rn == product ? rm : rn);
            __m128i z = _mm_loadu_si128((const __m128i *)bias);
            __m128i mask = _mm_set1_epi16(0x7fff);
            __m128i mag = _mm_max_epu16(_mm_and_si128(x, mask), _mm_and_si128(y, mask));
            mag = _mm_max_epu16(mag, _mm_and_si128(z, mask));
            if (!_mm_movemask_epi8(_mm_cmpgt_epi16(mag, _mm_set1_epi16(0x7bff)))) {
                __m256 mul = _mm256_mul_ps(_mm256_cvtph_ps(x), _mm256_cvtph_ps(y));
                __m256 u = _mm256_andnot_ps(_mm256_set1_ps(-0.f), mul);
                if (_mm256_movemask_ps(_mm256_cmp_ps(u, _mm256_set1_ps(65504.f), _CMP_GT_OQ))) {
                    /* A finite half product is exact in FP32. No host
                     * exception has occurred before this point. */
                    goto fallback;
                }
                __asm__ volatile ("" : "+x"(mul) : : "memory");
                __m256 tiny = _mm256_and_ps(_mm256_cmp_ps(u, _mm256_set1_ps(0x1p-14f), _CMP_LT_OQ),
                                            _mm256_cmp_ps(u, _mm256_setzero_ps(), _CMP_NEQ_OQ));
                __m128i p;
                if (_mm256_movemask_ps(tiny)) {
                    if (!(sticky & float_flag_underflow)) {
                        goto fallback;
                    }
                    p = congeal_half_product(mul, u, tiny, x, y);
                } else {
                    p = _mm256_cvtps_ph(mul, _MM_FROUND_TO_NEAREST_INT);
                }
                __m256 add = _mm256_add_ps(_mm256_cvtph_ps(p), _mm256_cvtph_ps(z));
                __m128i sum = _mm256_cvtps_ph(add, _MM_FROUND_TO_NEAREST_INT);
                __m256 v = _mm256_andnot_ps(_mm256_set1_ps(-0.f), add);
                int over = _mm256_movemask_ps(_mm256_cmp_ps(v, _mm256_set1_ps(65504.f), _CMP_GT_OQ));
                /* A tiny sum of half values is an exact multiple of the
                 * smallest half subnormal. Only a product can round tiny. */
                int retry = over;
                /* Finish both conversions before restoring MXCSR. */
                __asm__ volatile ("" : "+x"(p), "+x"(sum), "+r"(retry) : : "memory");
                if (retry || !(saved & _MM_EXCEPT_INEXACT)) {
                    _mm_setcsr(saved);
                }
                if (!retry) {
                    _mm_storeu_si128((__m128i *)intermediate, p);
                    _mm_storeu_si128((__m128i *)out, sum);
                    if (maxsz > 16) {
                        clear_tail(intermediate, 16, maxsz);
                        clear_tail(out, 16, maxsz);
                    }
                    return;
                }
            }
        }
    }
fallback:
    if (indexed) {
        HELPER(gvec_fmul_idx_h)(intermediate, a, b, fp, simd_desc(16, maxsz, lane));
    } else {
        HELPER(gvec_fmul_h)(intermediate, a, b, fp, simd_desc(16, maxsz, 0));
    }
    HELPER(gvec_fadd_h)(out, congeal_reg(env, rn), congeal_reg(env, rm), fp, simd_desc(16, maxsz, 0));
}
