/* SPDX-License-Identifier: MIT
 * Adjacent FMUL and FMADD with the rounded FMUL result as the addend.
 * Both destination registers are observable and both affect FPSR.
 */
static inline float32 congeal_scalar_read(CPUARMState *env, unsigned reg)
{
    float32 value;
    memcpy(&value, congeal_reg(env, reg), sizeof(value));
    return value;
}

static inline void congeal_scalar_write(CPUARMState *env, unsigned reg,
                                        float32 value, unsigned maxsz)
{
    __m128i bits = _mm_cvtsi32_si128(value);
    congeal_put_sum(congeal_reg(env, reg), _mm_castsi128_ps(bits), maxsz);
}

/* Each nonzero factor is in [2^-36, 2^60]. Both products are multiples
 * of 2^-118, even before rounding. Cancellation cannot produce a nonzero
 * subnormal. Their sum is bounded by 2^121. Only inexact can be raised. */
static inline bool congeal_factor(float32 value)
{
    uint32_t mag = value & 0x7fffffffu;
    return !mag || (mag >= 0x2d800000u && mag <= 0x5d800000u);
}

void HELPER(congeal_madd_pair_s)(CPUARMState *env, uint64_t code)
{
    float_status *fp = &env->vfp.fp_status;
    float32 a = congeal_scalar_read(env, code >> 5);
    float32 b = congeal_scalar_read(env, code >> 10);
    float32 c = congeal_scalar_read(env, code >> 20);
    float32 d = congeal_scalar_read(env, code >> 25);
    unsigned maxsz = code >> 30;
    float32 product, result;
    unsigned saved = _mm_getcsr();
    if (fp->float_rounding_mode == float_round_nearest_even &&
        (fp->float_exception_flags & float_flag_inexact) &&
        (saved & 0xffc0u) == 0x1f80u && congeal_factor(a) && congeal_factor(b) &&
        congeal_factor(c) && congeal_factor(d)) {
        __m128 x = _mm_castsi128_ps(_mm_cvtsi32_si128(a));
        __m128 y = _mm_castsi128_ps(_mm_cvtsi32_si128(b));
        __m128 z = _mm_castsi128_ps(_mm_cvtsi32_si128(c));
        __m128 w = _mm_castsi128_ps(_mm_cvtsi32_si128(d));
        __m128 p = _mm_mul_ss(x, y);
        __m128 v = _mm_fmadd_ss(z, w, p);
        __asm__ volatile ("" : "+x"(v), "+x"(p) : : "memory");
        congeal_restore32(saved, 0);
        product = _mm_cvtsi128_si32(_mm_castps_si128(p));
        result = _mm_cvtsi128_si32(_mm_castps_si128(v));
    } else {
        product = float32_mul(a, b, fp);
        result = float32_muladd(c, d, product, 0, fp);
        _mm_setcsr(saved);
    }
    congeal_scalar_write(env, code, product, maxsz);
    congeal_scalar_write(env, code >> 15, result, maxsz);
}
