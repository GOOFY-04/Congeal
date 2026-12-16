/* SPDX-License-Identifier: MIT
 * Optional scalar shortcuts for the pinned ARM64 engine. Keep NaNs, infinities,
 * subnormals, saturation, fixed-point shifts and unusual rounding on SoftFloat.
 * Classify and order normal values using their integer representation. */
static inline bool congeal_ordered32(uint32_t mag)
{
    return mag == 0 || (mag >= 0x00800000u && mag < 0x7f800000u);
}

static inline float32 congeal_extreme(float32 a, float32 b, bool minimum, bool number,
                                      float_status *fp)
{
    uint32_t x = a & 0x7fffffffu, y = b & 0x7fffffffu;
    if (!congeal_ordered32(x) || !congeal_ordered32(y)) {
        if (minimum) {
            return number ? float32_minnum(a, b, fp) : float32_min(a, b, fp);
        }
        return number ? float32_maxnum(a, b, fp) : float32_max(a, b, fp);
    }
    /* Negative zero precedes positive zero. Magnitude order reverses
     * for two operands with their sign bit set. */
    uint32_t left = a >> 31 ? ~a : a ^ 0x80000000u;
    uint32_t right = b >> 31 ? ~b : b ^ 0x80000000u;
    return (left < right) == minimum ? a : b;
}

/* The wrappers delegate the double-precision forms without modification. */
#define CONGEAL_EXTREME(name, minimum, number) \
float32 VFP_HELPER(name, s)(float32 a, float32 b, void *fp) \
{ return congeal_extreme(a, b, minimum, number, fp); } \
float64 VFP_HELPER(name, d)(float64 a, float64 b, void *fp) \
{ return float64_##name(a, b, fp); }
CONGEAL_EXTREME(min, true, false)
CONGEAL_EXTREME(max, false, false)
CONGEAL_EXTREME(minnum, true, true)
CONGEAL_EXTREME(maxnum, false, true)
#undef CONGEAL_EXTREME

static inline float32 congeal_small_integer(int32_t value)
{
    /* Every integer up to 2^24 is exact in binary32, independent of
     * rounding, with no new status flags on the guest or host. */
    float result = (float)value;
    float32 bits;
    memcpy(&bits, &result, sizeof(bits));
    return bits;
}

float32 HELPER(vfp_sqtos)(uint64_t value, uint32_t shift, void *fp)
{
    if (!shift && value + 0x1000000u <= 0x2000000u) {
        return congeal_small_integer((int32_t)value);
    }
    return int64_to_float32_scalbn((int64_t)value, -shift, fp);
}

float32 HELPER(vfp_uqtos)(uint64_t value, uint32_t shift, void *fp)
{
    if (!shift && value <= 0x1000000u) {
        return congeal_small_integer((int32_t)value);
    }
    return uint64_to_float32_scalbn(value, -shift, fp);
}

uint32_t HELPER(vfp_tosls)(float32 value, uint32_t shift, void *status)
{
    float_status *fp = status;
    int mode = get_float_rounding_mode(fp);
    uint32_t mag = value & 0x7fffffffu;
    if (!shift && congeal_ordered32(mag) && mag < 0x4b800000u &&
        (mode == float_round_to_zero || mode == float_round_down)) {
        /* The range restriction keeps the integer part below 2^24. */
        unsigned exponent = mag >> 23;
        unsigned drop = exponent < 127 ? 24 : 150 - exponent;
        uint32_t bits = mag ? (mag & 0x7fffffu) | 0x800000u : 0;
        uint32_t integer = bits >> drop;
        bool fractional = bits != (integer << drop);
        if (!fractional || (fp->float_exception_flags & float_flag_inexact)) {
            if (value >> 31) {
                integer += fractional && mode == float_round_down;
                return 0u - integer;
            }
            return integer;
        }
    }
    if (float32_is_any_nan(value)) {
        float_raise(float_flag_invalid, fp);
        return 0;
    }
    return float32_to_int32_scalbn(value, mode, shift, fp);
}
