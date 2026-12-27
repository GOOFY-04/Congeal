/* SPDX-License-Identifier: MIT
 * One, two, four or eight adjacent indexed FMLA/FMLS instructions, four FP32
 * lanes each. No instruction may read or overwrite an earlier destination.
 * Stage all inputs before storing results. Fall back in guest order.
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

static inline __m256i congeal_index_edges(__m256 a, __m256 b, __m256 result)
{
    __m256i bits = _mm256_and_si256(_mm256_castps_si256(result), _mm256_set1_epi32(0x7fffffff));
    __m256i tiny = _mm256_cmpgt_epi32(_mm256_set1_epi32(0x800001), bits);
    /* Zero from a zero product and a zero accumulator is exact.
     * Never accept a nonzero product rounded to zero. */
    __m256 zeros = _mm256_or_ps(_mm256_cmp_ps(a, _mm256_setzero_ps(), _CMP_EQ_OQ),
                                _mm256_cmp_ps(b, _mm256_setzero_ps(), _CMP_EQ_OQ));
    __m256i exact = _mm256_and_si256(_mm256_castps_si256(zeros),
                                     _mm256_cmpeq_epi32(bits, _mm256_setzero_si256()));
    tiny = _mm256_andnot_si256(exact, tiny);
    __m256i large = _mm256_cmpgt_epi32(bits, _mm256_set1_epi32(0x7f7fffff));
    return _mm256_or_si256(tiny, large);
}

static inline void congeal_put_regs(CPUARMState *env, uint32_t x, uint32_t y, __m256 r, unsigned maxsz)
{
    void *dx = congeal_reg(env, x), *dy = congeal_reg(env, y);
    _mm_storeu_si128((__m128i *)dx, _mm_castps_si128(_mm256_castps256_ps128(r)));
    _mm_storeu_si128((__m128i *)dy, _mm_castps_si128(_mm256_extractf128_ps(r, 1)));
    if (maxsz > 16) {
        clear_tail(dx, 16, maxsz);
        clear_tail(dy, 16, maxsz);
    }
}

static inline uint32_t congeal_index_expand(uint64_t packed, unsigned source)
{
    return (packed & 31) | (source << 5) | ((packed & 0x1fe0) << 5);
}

static __attribute__((noinline)) void congeal_index_four(CPUARMState *env, uint64_t code)
{
    unsigned source = (code >> 52) & 31, maxsz = ((code >> 57) & 31) << 4;
    uint32_t x = congeal_index_expand(code, source);
    uint32_t y = congeal_index_expand(code >> 13, source);
    uint32_t z = congeal_index_expand(code >> 26, source);
    uint32_t w = congeal_index_expand(code >> 39, source);
    float_status *fp = &env->vfp.fp_status;
    if (fp->float_rounding_mode == float_round_nearest_even &&
        (fp->float_exception_flags & float_flag_inexact)) {
        unsigned saved = _mm_getcsr();
        if ((saved & 0xffc0u) == 0x1f80u) {
            __m128 common = congeal_read32(congeal_reg(env, source), 16);
            __m256 a = _mm256_set_m128(common, common);
            __m256 b = _mm256_set_m128(congeal_lane(env, y), congeal_lane(env, x));
            __m256 d = _mm256_set_m128(congeal_lane(env, w), congeal_lane(env, z));
            __m256 c = congeal_regs(env, x, y), e = congeal_regs(env, z, w);
            __m256i bad = _mm256_or_si256(congeal_special8(b), congeal_special8(d));
            __m256i accum = _mm256_or_si256(congeal_special8(c), congeal_special8(e));
            bad = _mm256_or_si256(_mm256_or_si256(bad, accum), congeal_special8(a));
            if (!_mm256_movemask_epi8(bad)) {
                __m256 r = _mm256_fmadd_ps(a, b, c), s = _mm256_fmadd_ps(a, d, e);
                __m256i edges = _mm256_or_si256(congeal_index_edges(a, b, r), congeal_index_edges(a, d, s));
                int retry = _mm256_movemask_epi8(edges);
                __asm__ volatile ("" : "+r"(retry) : : "memory");
                congeal_restore32(saved, retry);
                if (!retry) {
                    congeal_put_regs(env, x, y, r, maxsz);
                    congeal_put_regs(env, z, w, s, maxsz);
                    return;
                }
            }
        }
    }
    congeal_index_one(env, x, maxsz);
    congeal_index_one(env, y, maxsz);
    congeal_index_one(env, z, maxsz);
    congeal_index_one(env, w, maxsz);
}

/* For every nonzero operand require 2^-60 <= abs(x) <= 2^60. A product
 * lies in [2^-120, 2^120]. To cancel against a nonzero addend the product
 * must reach 2^-61. It has at most 48 significant bits, so the smallest
 * possible nonzero difference in that case is at least 2^-108. Thus every
 * outcome is finite, normal or an exact zero. Only inexact may be raised.
 * This conservative window lets us check inputs once for both rows. */
static inline __m256i congeal_range8(__m256 v)
{
    __m256i bits = _mm256_and_si256(_mm256_castps_si256(v), _mm256_set1_epi32(0x7fffffff));
    __m256i low = _mm256_cmpgt_epi32(_mm256_set1_epi32(0x21800000), bits);
    low = _mm256_andnot_si256(_mm256_cmpeq_epi32(bits, _mm256_setzero_si256()), low);
    return _mm256_or_si256(low, _mm256_cmpgt_epi32(bits, _mm256_set1_epi32(0x5d800000)));
}

void HELPER(congeal_rows_s)(CPUARMState *env, uint64_t first, uint64_t second)
{
    float_status *fp = &env->vfp.fp_status;
    if (fp->float_rounding_mode == float_round_nearest_even &&
        (fp->float_exception_flags & float_flag_inexact)) {
        unsigned saved = _mm_getcsr();
        if ((saved & 0xffc0u) == 0x1f80u) {
            __m256 a = congeal_regs(env, first >> 52, second >> 52);
            __m256i bad = congeal_range8(a);
            __m256 b[4], c[4], r[4];
            for (unsigned i = 0; i < 4; ++i) {
                unsigned shift = i * 13;
                uint32_t x = first >> shift, y = second >> shift;
                b[i] = _mm256_broadcastss_ps(congeal_lane(env, congeal_index_expand(x, 0)));
                c[i] = congeal_regs(env, x, y);
                bad = _mm256_or_si256(bad, congeal_range8(c[i]));
            }
            /* Each multiplier is one signed FP32 value broadcast eight
             * times. Validate the four distinct inputs in a single vector.
             * The other half is a duplicate, including signed zeros. */
            __m256 left = _mm256_unpacklo_ps(b[0], b[1]);
            __m256 right = _mm256_unpacklo_ps(b[2], b[3]);
            __m256 packed = _mm256_shuffle_ps(left, right, _MM_SHUFFLE(1, 0, 1, 0));
            bad = _mm256_or_si256(bad, congeal_range8(packed));
            if (!_mm256_movemask_epi8(bad)) {
                for (unsigned i = 0; i < 4; ++i) {
                    r[i] = _mm256_fmadd_ps(a, b[i], c[i]);
                }
                __asm__ volatile ("" : "+x"(r[0]), "+x"(r[1]), "+x"(r[2]), "+x"(r[3]) : : "memory");
                congeal_restore32(saved, 0);
                unsigned maxsz = ((first >> 57) & 31) << 4;
                for (unsigned i = 0; i < 4; ++i) {
                    congeal_put_regs(env, first >> (13*i), second >> (13*i), r[i], maxsz);
                }
                return;
            }
        }
    }
    congeal_index_four(env, first);
    congeal_index_four(env, second);
}

void HELPER(congeal_index_s)(CPUARMState *env, uint64_t code)
{
    if (code >> 63) {
        congeal_index_four(env, code);
        return;
    }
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
                int retry = _mm256_movemask_epi8(congeal_index_edges(a, b, r));
                __asm__ volatile ("" : "+r"(retry) : : "memory");
                congeal_restore32(saved, retry);
                if (!retry) {
                    congeal_put_regs(env, x, y, r, maxsz);
                    return;
                }
            }
        }
    }
    congeal_index_one(env, x, maxsz);
    congeal_index_one(env, y, maxsz);
}
