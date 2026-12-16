"""Enable selected AdvSIMD vector operations in a private Unicorn 2.1.4 build.

The upstream ARM translator and helpers stay under their upstream licenses.
Only accept the exact files from the checksum-pinned sdist.
"""
import hashlib
from pathlib import Path
import sys


def read(path, expected):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise SystemExit('expected unmodified Unicorn 2.1.4 source')
    return raw.decode('utf-8')


def insert(text, function, token, snippet):
    pos = text.index(token, text.index('static void ' + function + '('))
    return text[:pos] + snippet + '\n' + text[pos:]


def patch(root):
    translator, helpers = root/'translate-a64.c', root/'vec_helper.c'
    t = read(translator, '17d80312d69481116ba0137364037f7167e17f58104f6a7ed42799f63a4fb7b5')
    v = read(helpers, '5e9b7f836e5c660aad2d24a13ec49bc72bac130af5c115eb7be99766b2c8d9d4')
    header = root/'helper.h'
    h = read(header, '2b467d81360e4041c5094d604206bebfd648d9888eb2faa74b33391a818f8c03')

    # After the existing CPU feature, decode and FP access checks, use the
    # same vector helpers already provided for 128-bit SVE segments.
    t = insert(t, 'disas_simd_three_reg_same_fp16', '    switch (fpopcode)', '''    if (is_q && (fpopcode == 2 || fpopcode == 0x13)) {
        gen_gvec_op3_fpst(s, true, rd, rn, rm, true, 0,
                          fpopcode == 2 ? gen_helper_gvec_fadd_h : gen_helper_gvec_fmul_h);
        return;
    }''')
    # The non-indexed multiply-add reads the old destination and each
    # corresponding lane of rm. Define an explicit four-register helper.
    h += '\nDEF_HELPER_FLAGS_6(congeal_fmla_s, TCG_CALL_NO_RWG, void, ptr, ptr, ptr, ptr, ptr, i32)\n'
    t = insert(t, 'disas_simd_3same_float', '        handle_3same_float(s, size, elements,', '''        if (is_q && size == 0) {
            if (fpopcode == 0x19 || fpopcode == 0x39) {
                TCGv_ptr st = get_fpstatus_ptr(tcg_ctx, false);
                int dest = vec_full_reg_offset(s, rd);
                tcg_gen_gvec_4_ptr(tcg_ctx, dest, vec_full_reg_offset(s, rn),
                                   vec_full_reg_offset(s, rm), dest, st, 16,
                                   vec_full_reg_size(s), fpopcode == 0x39, gen_helper_congeal_fmla_s);
                tcg_temp_free_ptr(tcg_ctx, st);
                return;
            }
            if (fpopcode == 0x1a || fpopcode == 0x3a || fpopcode == 0x5b) {
                gen_gvec_op3_fpst(s, true, rd, rn, rm, false, 0,
                                  fpopcode == 0x1a ? gen_helper_gvec_fadd_s :
                                  fpopcode == 0x3a ? gen_helper_gvec_fsub_s : gen_helper_gvec_fmul_s);
                return;
            }
        }''')
    t = insert(t, 'disas_simd_indexed', '    if (is_fp) {\n        fpst = get_fpstatus_ptr', '''    if (is_q && !is_scalar && is_fp == 1 && size == MO_32 && !u && (opcode == 1 || opcode == 5)) {
        TCGv_ptr st = get_fpstatus_ptr(tcg_ctx, false);
        int dest = vec_full_reg_offset(s, rd);
        tcg_gen_gvec_4_ptr(tcg_ctx, dest, vec_full_reg_offset(s, rn),
                           vec_full_reg_offset(s, rm), dest, st, 16,
                           vec_full_reg_size(s), (index << 1) | (opcode == 5), gen_helper_gvec_fmla_idx_s);
        tcg_temp_free_ptr(tcg_ctx, st);
        return;
    }
    if (is_q && !is_scalar && is_fp == 1 && !u && opcode == 9 && (is_fp16 || size == MO_32)) {
        gen_gvec_op3_fpst(s, true, rd, rn, rm, is_fp16, index,
                          is_fp16 ? gen_helper_gvec_fmul_idx_h : gen_helper_gvec_fmul_idx_s);
        return;
    }''')

    v = v.replace('#include "fpu/softfloat.h"', '#include "fpu/softfloat.h"\n#include <immintrin.h>')
    for name in ('gvec_fadd_h', 'gvec_fmul_h', 'gvec_fmul_idx_h', 'gvec_fmla_idx_s',
                 'gvec_fadd_s', 'gvec_fsub_s', 'gvec_fmul_s', 'gvec_fmul_idx_s'):
        if v.count('(' + name + ',') != 1:
            raise SystemExit('missing vector helper')
        v = v.replace('(' + name + ',', '(' + name + '_ref,')
    v += '\n' + Path(__file__).with_name('guest-vectors.inc').read_text(encoding='utf-8')
    translator.write_text(t, encoding='utf-8', newline='\n')
    helpers.write_text(v, encoding='utf-8', newline='\n')
    header.write_text(h, encoding='utf-8', newline='\n')


if __name__ == '__main__':
    patch(Path(sys.argv[1])/'qemu/target/arm')
