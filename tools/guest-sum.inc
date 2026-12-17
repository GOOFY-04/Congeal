/* SPDX-License-Identifier: MIT
 * A common distance calculation squares a difference. Keep both rounded
 * results and both destinations, even when the second overwrites an input.
 */
static inline void congeal_put_sum(void *dst, __m128 value, unsigned maxsz)
{
    _mm_storeu_si128((__m128i *)dst, _mm_castps_si128(value));
    if (maxsz > 16) {
        clear_tail(dst, 16, maxsz);
    }
}

static inline __attribute__((always_inline))
void congeal_sum(CPUARMState *env, uint64_t code, bool extract)
{
    void *sum = congeal_reg(env, code);
    void *left = congeal_reg(env, code >> 5), *right = congeal_reg(env, code >> 10);
    unsigned size = !extract && (code & (1u << 15)) ? 16 : 8;
    bool subtract = code & (1u << 16);
    void *product = congeal_reg(env, code >> 17);
    unsigned maxsz = extract ? (code >> 22) & 0x3ffff : code >> 22;
    bool reduce = code & (UINT64_C(1) << 41);
    float_status *fp = &env->vfp.fp_status;
    if (fp->float_rounding_mode == float_round_nearest_even &&
        (fp->float_exception_flags & float_flag_inexact)) {
        unsigned saved = _mm_getcsr();
        if ((saved & 0xffc0u) == 0x1f80u) {
            __m128 a = congeal_read32(left, size), b = congeal_read32(right, size);
            if (!_mm_movemask_epi8(_mm_or_si128(congeal_special32(a), congeal_special32(b)))) {
                __m128 x = subtract ? _mm_sub_ps(a, b) : _mm_add_ps(a, b);
                __m128 y = _mm_mul_ps(x, x);
                /* A finite square above the minimum normal excludes tiny
                 * and overflowing intermediates as well. Accept exact zero
                 * only if the sum itself was zero. Ignore inactive lanes. */
                __m128i mask = _mm_set1_epi32(0x7fffffff);
                __m128i absx = _mm_and_si128(_mm_castps_si128(x), mask);
                __m128i bits = _mm_castps_si128(y);
                __m128i zero = _mm_cmpeq_epi32(absx, _mm_setzero_si128());
                __m128i tiny = _mm_cmpgt_epi32(_mm_set1_epi32(0x800001), bits);
                __m128i big = _mm_cmpgt_epi32(bits, _mm_set1_epi32(0x7f7fffff));
                int retry = _mm_movemask_epi8(_mm_or_si128(_mm_andnot_si128(zero, tiny), big));
                if (extract) {
                    /* MOV Sd,Vd.S[1] zeroes all upper lanes. FMADD uses
                     * the rounded second square and fuses only lane zero.
                     * The first square still contributes its FP flags. */
                    y = _mm_castsi128_ps(_mm_srli_si128(_mm_castps_si128(y), 4));
                    if (reduce) {
                        y = _mm_fmadd_ss(x, x, y);
                        y = _mm_move_ss(_mm_setzero_ps(), y);
                        retry |= (unsigned)_mm_cvtsi128_si32(_mm_castps_si128(y)) >= 0x7f800000u;
                    }
                }
                __asm__ volatile ("" : "+r"(retry) : : "memory");
                congeal_restore32(saved, retry);
                if (!retry) {
                    /* Paired reads zero the two inactive lanes. At nearest
                     * even their sum, difference and square are +0. The
                     * scalar result also has a zero high half. Write the
                     * whole AdvSIMD register and clear any extra SVE bytes. */
                    congeal_put_sum(sum, x, maxsz);
                    congeal_put_sum(product, y, maxsz);
                    return;
                }
            }
        }
    }
    uint32_t desc = simd_desc(size, maxsz, 0);
    if (subtract) {
        HELPER(gvec_fsub_s)(sum, left, right, fp, desc);
    } else {
        HELPER(gvec_fadd_s)(sum, left, right, fp, desc);
    }
    HELPER(gvec_fmul_s)(product, sum, sum, fp, desc);
    if (extract) {
        float32 value;
        memcpy(&value, (const char *)product + 4, 4);
        if (reduce) {
            float32 low;
            memcpy(&low, sum, 4);
            value = float32_muladd(low, low, value, 0, fp);
        }
        memcpy(product, &value, 4);
        memset((char *)product + 4, 0, 4);
    }
}

void HELPER(congeal_sum_s)(CPUARMState *env, uint64_t code)
{
    congeal_sum(env, code, false);
}

void HELPER(congeal_length_s)(CPUARMState *env, uint64_t code)
{
    congeal_sum(env, code, true);
}
