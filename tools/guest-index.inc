/* SPDX-License-Identifier: MIT
 * One or two adjacent indexed FMLA/FMLS instructions, four FP32 lanes each.
 * Only the preceding destination must be independent of the next instruction.
 * The second destination may alias the first inputs. Stage all inputs before
 * storing results. Use the original per-instruction fallback in guest order.
 */
static inline void *congeal_reg(CPUARMState *env, unsigned reg)
{
    return env->vfp.zregs[reg & 31].d;
}

static inline void congeal_index_one(CPUARMState *env, uint32_t slot, unsigned maxsz)
{
    void *d = congeal_reg(env, slot);
    unsigned data = (((slot >> 15) & 3) << 1) | ((slot >> 17) & 1);
    uint32_t desc = simd_desc(16, maxsz, data);
    HELPER(gvec_fmla_idx_s)(d, congeal_reg(env, slot >> 5),
                            congeal_reg(env, slot >> 10), d, &env->vfp.fp_status, desc);
}

static inline __m256 congeal_regs(CPUARMState *env, uint32_t first, uint32_t second)
{
    return _mm256_set_m128(congeal_read32(congeal_reg(env, second), 16),
                           congeal_read32(congeal_reg(env, first), 16));
}

static inline __m128 congeal_lane(CPUARMState *env, uint32_t slot)
{
    uint32_t lane;
    memcpy(&lane, (const char *)congeal_reg(env, slot >> 10) + 4*((slot >> 15) & 3), 4);
    if (slot & (1u << 17)) {
        lane ^= 0x80000000u;
    }
    return _mm_castsi128_ps(_mm_set1_epi32(lane));
}

static inline __m256i congeal_special8(__m256 a)
{
    __m256i bits = _mm256_and_si256(_mm256_castps_si256(a), _mm256_set1_epi32(0x7fffffff));
    __m256i tiny = _mm256_cmpgt_epi32(_mm256_set1_epi32(0x800000), bits);
    tiny = _mm256_andnot_si256(_mm256_cmpeq_epi32(bits, _mm256_setzero_si256()), tiny);
    return _mm256_or_si256(tiny, _mm256_cmpgt_epi32(bits, _mm256_set1_epi32(0x7f7fffff)));
}

void HELPER(congeal_index_s)(CPUARMState *env, uint64_t code)
{
    unsigned maxsz = code >> 37;
    uint32_t x = code & 0x3ffff, y = (code >> 18) & 0x3ffff;
    if (!(code & (UINT64_C(1) << 36))) {
        congeal_index_one(env, x, maxsz);
        return;
    }
    float_status *fp = &env->vfp.fp_status;
    if (fp->float_rounding_mode == float_round_nearest_even &&
        (fp->float_exception_flags & float_flag_inexact)) {
        unsigned saved = _mm_getcsr();
        if ((saved & 0xffc0u) == 0x1f80u) {
            __m256 a = congeal_regs(env, x >> 5, y >> 5);
            __m256 b = _mm256_set_m128(congeal_lane(env, y), congeal_lane(env, x));
            __m256 c = congeal_regs(env, x, y);
            __m256i special = _mm256_or_si256(congeal_special8(a), congeal_special8(b));
            special = _mm256_or_si256(special, congeal_special8(c));
            if (!_mm256_movemask_epi8(special)) {
                __m256 r = _mm256_fmadd_ps(a, b, c);
                __m256i bits = _mm256_and_si256(_mm256_castps_si256(r), _mm256_set1_epi32(0x7fffffff));
                __m256i tiny = _mm256_cmpgt_epi32(_mm256_set1_epi32(0x800001), bits);
                /* Zero from a zero product and a zero accumulator is exact.
                 * Never accept a nonzero product rounded to zero. */
                __m256 zeros = _mm256_or_ps(_mm256_cmp_ps(a, _mm256_setzero_ps(), _CMP_EQ_OQ),
                                            _mm256_cmp_ps(b, _mm256_setzero_ps(), _CMP_EQ_OQ));
                __m256i exact = _mm256_and_si256(_mm256_castps_si256(zeros),
                                                 _mm256_cmpeq_epi32(bits, _mm256_setzero_si256()));
                tiny = _mm256_andnot_si256(exact, tiny);
                __m256i large = _mm256_cmpgt_epi32(bits, _mm256_set1_epi32(0x7f7fffff));
                int retry = _mm256_movemask_epi8(_mm256_or_si256(tiny, large));
                __asm__ volatile ("" : "+r"(retry) : : "memory");
                congeal_restore32(saved, retry);
                if (!retry) {
                    void *dx = congeal_reg(env, x), *dy = congeal_reg(env, y);
                    _mm_storeu_si128((__m128i *)dx, _mm_castps_si128(_mm256_castps256_ps128(r)));
                    _mm_storeu_si128((__m128i *)dy, _mm_castps_si128(_mm256_extractf128_ps(r, 1)));
                    clear_tail(dx, 16, maxsz);
                    clear_tail(dy, 16, maxsz);
                    return;
                }
            }
        }
    }
    congeal_index_one(env, x, maxsz);
    congeal_index_one(env, y, maxsz);
}
