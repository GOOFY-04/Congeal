/* SPDX-License-Identifier: MIT
 * Optional scalar shortcuts for the pinned ARM64 engine. Keep NaNs, infinities,
 * subnormals, saturation, fixed-point shifts and unusual rounding on SoftFloat.
 * Classify and order normal values using their integer representation. */
static inline bool congeal_ordered32(uint32_t mag)
{
    return mag == 0 || (mag >= 0x00800000u && mag < 0x7f800000u);
}

/* FRINTN/P/M/Z/A suppress inexact. Work on the representation to avoid
 * changing the host rounding mode or flags. Fractional values below one
 * include a separate halfway case for +/-0.5 and preserve the sign of zero.
 * Only SoftFloat handles denormals, signaling NaNs and other exceptions. */
float32 HELPER(congeal_frint_s)(float32 x, void *status, uint32_t mode)
{
    float_status *fp = status;
    uint32_t mag = x & 0x7fffffffu, sign = x & 0x80000000u;
    if (!congeal_ordered32(mag)) {
        int saved = get_float_rounding_mode(fp);
        set_float_rounding_mode(mode, fp);
        float32 ret = HELPER(rints)(x, fp);
        set_float_rounding_mode(saved, fp);
        return ret;
    }
    if (!mag || mag >= 0x4b000000u) {
        return x;
    }
    bool away = sign ? mode == float_round_down : mode == float_round_up;
    if (mag < 0x3f800000u) {
        away |= (mode == float_round_nearest_even && mag > 0x3f000000u) ||
                (mode == float_round_ties_away && mag >= 0x3f000000u);
        return sign | (away ? 0x3f800000u : 0);
    }
    uint32_t unit = 1u << (150 - (mag >> 23));
    uint32_t tail = mag & (unit - 1u);
    if (!tail) {
        return x;
    }
    if (mode == float_round_nearest_even || mode == float_round_ties_away) {
        bool up_tie = mode == float_round_ties_away || (mag & unit);
        away = tail > unit/2 || (up_tie && tail == unit/2);
    }
    return sign | ((mag - tail) + (away ? unit : 0));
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

/* SCVTF and UCVTF with a scalar or vector source in the SIMD register
 * file. Larger magnitudes must honor FPCR and signal inexact in FPSR. */
float32 HELPER(vfp_sitos)(uint32_t value, void *fp)
{
    if (value + 0x1000000u <= 0x2000000u) {
        return congeal_small_integer((int32_t)value);
    }
    return int32_to_float32((int32_t)value, fp);
}

float32 HELPER(vfp_uitos)(uint32_t value, void *fp)
{
    if (value <= 0x1000000u) {
        return congeal_small_integer((int32_t)value);
    }
    return uint32_to_float32(value, fp);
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

/* Unscaled FCVT{N,P,M,Z,A}{S,U} Wd, Sn. Keep the rounding mode local.
 * Negative unsigned operands, saturation and exceptional values go through
 * the pinned helper so invalid still takes precedence over inexact. */
uint32_t HELPER(congeal_cvt_w_s)(float32 value, void *status, uint32_t mode,
                                 uint32_t is_signed)
{
    float_status *fp = status;
    uint32_t mag = value & 0x7fffffffu;
    bool negative = value >> 31;
    if (!mag) {
        return 0;
    }
    if (mag >= 0x00800000u && (is_signed ? mag < 0x4f000000u
                                           : value < 0x4f800000u)) {
        unsigned exponent = mag >> 23;
        uint32_t bits = (mag & 0x7fffffu) | 0x800000u;
        uint32_t integer;
        if (exponent >= 150) {
            integer = bits << (exponent - 150);
        } else {
            unsigned drop = exponent < 127 ? 24 : 150 - exponent;
            integer = bits >> drop;
            uint32_t tail = bits - (integer << drop);
            if (tail) {
                float_raise(float_flag_inexact, fp);
                bool up = negative ? mode == float_round_down : mode == float_round_up;
                if (exponent >= 126 &&
                    (mode == float_round_nearest_even || mode == float_round_ties_away)) {
                    uint32_t half = 1u << (drop - 1);
                    up = tail > half || (tail == half &&
                         (mode == float_round_ties_away || (integer & 1u)));
                }
                integer += up;
            }
        }
        return negative ? 0u - integer : integer;
    }
    if (float32_is_any_nan(value)) {
        float_raise(float_flag_invalid, fp);
        return 0;
    }
    return is_signed ? (uint32_t)float32_to_int32_scalbn(value, mode, 0, fp)
                     : float32_to_uint32_scalbn(value, mode, 0, fp);
}

uint32_t HELPER(vfp_tosls)(float32 value, uint32_t shift, void *status)
{
    float_status *fp = status;
    int mode = get_float_rounding_mode(fp);
    if (!shift && (mode == float_round_to_zero || mode == float_round_down)) {
        return HELPER(congeal_cvt_w_s)(value, fp, mode, true);
    }
    if (float32_is_any_nan(value)) {
        float_raise(float_flag_invalid, fp);
        return 0;
    }
    return float32_to_int32_scalbn(value, mode, shift, fp);
}
