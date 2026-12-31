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


def paired_gpr(base, opc, tcg, template, x86):
    """Use one full-span TLB check for an A64 pair of plain GPR accesses."""
    optfile = base/'tcg/optimize.c'
    optimize = read(optfile, '3f65a03776efb29d6a744b414ba3a02de4a0c4266447a47ccc585364f52e2d0d')
    flags = 'TCG_OPF_CALL_CLOBBER | TCG_OPF_SIDE_EFFECTS | TCG_OPF_64BIT'
    opc = opc.replace('DEF(qemu_ld_i32,', f'''DEF(congeal_ldp, 2, 1, 2, {flags})
DEF(congeal_stp, 0, 3, 2, {flags})
DEF(qemu_ld_i32,''')
    for_arms = '''case INDEX_op_congeal_ldp:
{indent}case INDEX_op_congeal_stp:
{indent}case INDEX_op_qemu_ld_i32:'''
    tcg = tcg.replace('case INDEX_op_qemu_ld_i32:', for_arms.format(indent='    '), 1)
    optimize = optimize.replace('case INDEX_op_qemu_ld_i32:', for_arms.format(indent='            '))
    if optimize.count('congeal_ldp') != 1:
        raise SystemExit('unexpected memory barrier optimizer')
    optfile.write_text(optimize, encoding='utf-8', newline='\n')

    template = template.replace('    tcg_insn_unit *congeal_exit;', '''    tcg_insn_unit *congeal_exit;
    tcg_insn_unit *congeal_pair;''')
    template = template.replace('    l->congeal_exit = NULL;', '    l->congeal_exit = l->congeal_pair = NULL;')
    template = template.replace('static int tcg_out_ldst_finalize(', '''static void congeal_pair_miss(TCGContext *, TCGLabelQemuLdst *);

static int tcg_out_ldst_finalize(''')
    template = template.replace('        if (lb->congeal_exit) {', '''        if (lb->congeal_pair) {
            congeal_pair_miss(s, lb);
        } else if (lb->congeal_exit) {''')

    # The TLB tag comes from the start page. Form the comparison tag
    # with the LAST byte of the second element. A page crossing, MMIO,
    # write tracking, watchpoint or any flagged entry must take the miss.
    x86 = x86.replace('tcg_insn_unit **label_ptr, int which)',
                      'tcg_insn_unit **label_ptr, int which, unsigned pair)')
    x86 = x86.replace('unsigned s_bits = opc & MO_SIZE;', 'unsigned s_bits = (opc & MO_SIZE) + pair;')
    for field in ('addr_read', 'addr_write'):
        old = 'label_ptr, offsetof(CPUTLBEntry, ' + field + '));'
        x86 = x86.replace(old, old[:-2] + ', 0);')

    # The slow path has a 24-byte workspace above the ABI shadow area
    # inside the existing 128-byte TCG call area. Save the input values
    # before populating argument registers. Publish neither result early.
    x86 = x86.replace('static inline void tcg_out_op(', '''static void congeal_pair_miss(TCGContext *s, TCGLabelQemuLdst *l)
{
    const int slot = TCG_TARGET_CALL_STACK_OFFSET;
    QEMU_BUILD_BUG_ON(TCG_STATIC_CALL_ARGS_SIZE < TCG_TARGET_CALL_STACK_OFFSET + 24);
    tcg_patch32(l->label_ptr[0], s->code_ptr - l->label_ptr[0] - 4);
    if (!l->is_ld) {
        tcg_out_st(s, TCG_TYPE_I64, l->datalo_reg, TCG_REG_ESP, slot);
        tcg_out_st(s, TCG_TYPE_I64, l->datahi_reg, TCG_REG_ESP, slot + 8);
    }
    tcg_out_mov(s, TCG_TYPE_I64, TCG_REG_L1, l->addrlo_reg);
    tcg_out_movi(s, TCG_TYPE_PTR, TCG_REG_L0, (uintptr_t)l->raddr);
    tcg_out_st(s, TCG_TYPE_PTR, TCG_REG_L0, TCG_REG_ESP, slot + 16);
    tcg_out_mov(s, TCG_TYPE_PTR, TCG_REG_L0, TCG_AREG0);
    tcg_out_modrm_offset(s, OPC_LEA + P_REXW, tcg_target_call_iarg_regs[2],
                         TCG_REG_ESP, slot);
    tcg_out_movi(s, TCG_TYPE_I32, tcg_target_call_iarg_regs[3], l->oi);
    tcg_out_call(s, l->congeal_pair);
    if (l->is_ld) {
        tcg_out_ld(s, TCG_TYPE_I64, l->datalo_reg, TCG_REG_ESP, slot);
        tcg_out_ld(s, TCG_TYPE_I64, l->datahi_reg, TCG_REG_ESP, slot + 8);
    }
    tcg_out_jmp(s, l->raddr);
}

static void congeal_pair_hit(TCGContext *s, const TCGArg *args, bool load)
{
    const TCGReg a = args[0], b = args[1], addr = args[2];
    unsigned info = args[3];
    MemOp op = info & MO_SIZE;
    int offset = 1 << op;
    TCGLabelQemuLdst *l = new_ldst_label(s);
    l->is_ld = load;
    l->oi = info;
    l->datalo_reg = a;
    l->datahi_reg = b;
    l->addrlo_reg = addr;
    l->congeal_pair = (tcg_insn_unit *)args[4];
    tcg_out_tlb_load(s, addr, 0, info >> 4, op, l->label_ptr,
                     load ? offsetof(CPUTLBEntry, addr_read) : offsetof(CPUTLBEntry, addr_write), 1);
    if (load) {
        tcg_out_qemu_ld_direct(s, a, 0, TCG_REG_L1, addr, 0, 0, true, op);
        tcg_out_qemu_ld_direct(s, b, 0, TCG_REG_L1, addr, offset, 0, true, op);
    } else {
        tcg_out_qemu_st_direct(s, a, 0, TCG_REG_L1, addr, 0, 0, op);
        tcg_out_qemu_st_direct(s, b, 0, TCG_REG_L1, addr, offset, 0, op);
    }
    l->raddr = s->code_ptr;
}

static inline void tcg_out_op(''')
    x86 = x86.replace('    case INDEX_op_qemu_ld_i32:\n        tcg_out_qemu_ld', '''    case INDEX_op_congeal_ldp:
    case INDEX_op_congeal_stp:
        congeal_pair_hit(s, args, opc == INDEX_op_congeal_ldp);
        break;
    case INDEX_op_qemu_ld_i32:
        tcg_out_qemu_ld''')
    # L excludes both TLB scratch registers. An early-clobber constraint
    # on the first result keeps addr alive until the second load.
    x86 = x86.replace('    case INDEX_op_qemu_ld_i32:\n        return', '''    case INDEX_op_congeal_ldp: {
        static const TCGTargetOpDef pair = { .args_ct_str = { "&L", "r", "L" } };
        return &pair;
    }
    case INDEX_op_congeal_stp:
        return &L_L_L;
    case INDEX_op_qemu_ld_i32:
        return''')
    if (x86.count('INDEX_op_congeal_ldp') != 3 or x86.count('INDEX_op_congeal_stp') != 2 or
            x86.count('s_bits = (opc & MO_SIZE) + pair') != 1 or
            x86.count('label_ptr, offsetof(CPUTLBEntry, addr_') != 2 or
            x86.count('int which, unsigned pair') != 1):
        raise SystemExit('unexpected host pair lookup layout')
    return opc, tcg, template, x86


def byte_dot_ops(opc, tcg, x86):
    """Widen before multiplying so extreme signed and unsigned pairs cannot saturate."""
    opc = opc.replace('DEF(ld_vec, 1, 1, 1, IMPLVEC)', '''DEF(congeal_b2w_vec, 1, 1, 1, IMPLVEC)
DEF(congeal_dot_vec, 1, 2, 0, IMPLVEC)
DEF(ld_vec, 1, 1, 1, IMPLVEC)''')
    tcg = tcg.replace('    case INDEX_op_mov_vec:', '''    case INDEX_op_congeal_b2w_vec:
    case INDEX_op_congeal_dot_vec:
        return TCG_TARGET_HAS_v256;
    case INDEX_op_mov_vec:''', 1)
    x86 = x86.replace('    case INDEX_op_ld_vec:', '''    case INDEX_op_congeal_b2w_vec:
        /* VPMOVSXBW or VPMOVZXBW from XMM to YMM. */
        tcg_out_vex_modrm(s, (a2 ? 0x30 : 0x20) | P_EXT38 | P_DATA16 | P_VEXL, a0, 0, a1);
        break;
    case INDEX_op_congeal_dot_vec:
        /* VPMADDWD sums pairs, VPHADDD adds adjacent sums within each
         * 128-bit half. VPERMQ 0xd8 puts qwords 0 and 2 in the low XMM.
         * Only the low half is live after this operation. */
        tcg_out_vex_modrm(s, 0xf5 | P_EXT | P_DATA16 | P_VEXL, a0, a1, a2);
        tcg_out_vex_modrm(s, 0x02 | P_EXT38 | P_DATA16 | P_VEXL, a0, a0, a0);
        tcg_out_vex_modrm(s, 0x00 | P_EXT3A | P_DATA16 | P_VEXL | P_REXW, a0, 0, a0);
        tcg_out8(s, 0xd8);
        break;
    case INDEX_op_ld_vec:''', 1)
    # Keep the tick and goto_ptr cases together. They both take one GPR.
    x86 = x86.replace('    case INDEX_op_congeal_tick:\n    case INDEX_op_goto_ptr:\n        return &r;',
                      '''    case INDEX_op_congeal_b2w_vec:
        return &x_x;
    case INDEX_op_congeal_dot_vec:
        return &x_x_x;
    case INDEX_op_congeal_tick:
    case INDEX_op_goto_ptr:
        return &r;''')
    for name in ('congeal_b2w_vec', 'congeal_dot_vec'):
        if [s.count(name) for s in (opc, tcg, x86)] != [1, 1, 2]:
            raise SystemExit('unexpected byte dot product operation layout')
    return opc, tcg, x86


def byte_dot_translation(text):
    anchor = 'static void gen_gvec_op3_ool('
    code = '''static bool congeal_byte_dot(DisasContext *s, bool is_q, bool uns,
                             int rd, int rn, int rm, int index)
{
    if (!tcg_op_supported(INDEX_op_congeal_dot_vec)) {
        return false;
    }
    TCGContext *tcg_ctx = s->uc->tcg_ctx;
    TCGv_vec a = tcg_temp_new_vec(tcg_ctx, TCG_TYPE_V128);
    TCGv_vec b = tcg_temp_new_vec(tcg_ctx, TCG_TYPE_V128);
    TCGv_vec acc = tcg_temp_new_vec(tcg_ctx, TCG_TYPE_V128);
    TCGv_vec x = tcg_temp_new_vec(tcg_ctx, TCG_TYPE_V256);
    TCGv_vec y = tcg_temp_new_vec(tcg_ctx, TCG_TYPE_V256);
    TCGv_vec dot = tcg_temp_new_vec(tcg_ctx, TCG_TYPE_V128);
    tcg_gen_ld_vec(tcg_ctx, a, tcg_ctx->cpu_env, vec_full_reg_offset(s, rn));
    if (index < 0) {
        tcg_gen_ld_vec(tcg_ctx, b, tcg_ctx->cpu_env, vec_full_reg_offset(s, rm));
    } else {
        tcg_gen_dup_mem_vec(tcg_ctx, MO_32, b, tcg_ctx->cpu_env,
                            vec_reg_offset(s, rm, index, MO_32));
    }
    tcg_gen_ld_vec(tcg_ctx, acc, tcg_ctx->cpu_env, vec_full_reg_offset(s, rd));
    vec_gen_3(tcg_ctx, INDEX_op_congeal_b2w_vec, TCG_TYPE_V256, MO_16,
              tcgv_vec_arg(tcg_ctx, x), tcgv_vec_arg(tcg_ctx, a), uns);
    vec_gen_3(tcg_ctx, INDEX_op_congeal_b2w_vec, TCG_TYPE_V256, MO_16,
              tcgv_vec_arg(tcg_ctx, y), tcgv_vec_arg(tcg_ctx, b), uns);
    vec_gen_3(tcg_ctx, INDEX_op_congeal_dot_vec, TCG_TYPE_V128, MO_32,
              tcgv_vec_arg(tcg_ctx, dot), tcgv_vec_arg(tcg_ctx, x), tcgv_vec_arg(tcg_ctx, y));
    tcg_gen_add_vec(tcg_ctx, MO_32, acc, acc, dot);
    tcg_gen_stl_vec(tcg_ctx, acc, tcg_ctx->cpu_env, vec_full_reg_offset(s, rd),
                    is_q ? TCG_TYPE_V128 : TCG_TYPE_V64);
    clear_vec_high(s, is_q, rd);
    tcg_temp_free_vec(tcg_ctx, a);
    tcg_temp_free_vec(tcg_ctx, b);
    tcg_temp_free_vec(tcg_ctx, acc);
    tcg_temp_free_vec(tcg_ctx, x);
    tcg_temp_free_vec(tcg_ctx, y);
    tcg_temp_free_vec(tcg_ctx, dot);
    return true;
}

'''
    start = text.rindex('/*', 0, text.index(anchor))
    text = text[:start] + code + text[start:]
    for first, index in [('    case 0x2: /* SDOT / UDOT */', '-1'), ('    case 0x1e: /* UDOT */', 'index')]:
        guard = first + '\n        gen_gvec_op3_ool(s, is_q, rd, rn, rm, '
        if text.count(guard) != 1:
            raise SystemExit('unexpected ARM64 dot product layout')
        text = text.replace(guard, first + '''
        if (congeal_byte_dot(s, is_q, u, rd, rn, rm, ''' + index + ''')) {
            return;
        }
        gen_gvec_op3_ool(s, is_q, rd, rn, rm, ''')
    return text


def memory_exits(root):
    """Check the asynchronous exit bit without an unconditional C call on every load/store."""
    base = root/'qemu'
    files = {
        'include/tcg/tcg-opc.h': 'bb279765fac47c5bec4910aa7b4f0e5d4487e2dcbddc3a45ffa59bb1402917a1',
        'tcg/tcg.c': 'a268c608c33d7f6072f5f1720e55fdaea83cc1111baee3a680894bcd51bd1f18',
        'tcg/tcg-op.c': 'a1d19d5fc49e91a5e3dc8ca4c35542d2d208ebb7616b165fcf9c7eacd1501c15',
        'tcg/i386/tcg-target.inc.c': '0da49fcaf7390b7843477987f603153851b94264fdf4b17c7b8cb2286854edd0',
        'accel/tcg/tcg-runtime.c': '3e51962119f5b419e0b7de7c6f25e1a4dbda5bb4ad384084dab0f9df566d9f35',
        'accel/tcg/tcg-runtime.h': '1146e6914c8be893d90876f27bfccc6d66b912f4432255cbff3f9ee736c2d4a1',
    }
    opc, tcg, ops, x86, impl, header = [read(base/name, digest) for name, digest in files.items()]
    # Zero the upper vector lanes and convert a known 0..65535 input to
    # single precision exactly. Both registers are allocated by TCG.
    opc = opc.replace('DEF(dup_vec, 1, 1, 0, IMPLVEC)',
                      'DEF(congeal_widen_vec, 1, 1, 0, IMPLVEC)\nDEF(dup_vec, 1, 1, 0, IMPLVEC)')
    tcg = tcg.replace('    case INDEX_op_mov_vec:', '''    case INDEX_op_congeal_widen_vec:
        return TCG_TARGET_HAS_v128;
    case INDEX_op_mov_vec:''', 1)
    x86 = x86.replace('    case INDEX_op_ld_vec:', '''    case INDEX_op_congeal_widen_vec:
        tcg_debug_assert(type == TCG_TYPE_V128 && vece == MO_32);
        tcg_out_vex_modrm(s, OPC_PXOR, a0, a0, a0);
        tcg_out_vex_modrm(s, 0x2a | P_EXT | P_SIMDF3, a0, a0, a1); /* VCVTSI2SS */
        break;
    case INDEX_op_ld_vec:''', 1)
    x86 = x86.replace('    case INDEX_op_goto_ptr:\n        return &r;', '''    case INDEX_op_congeal_widen_vec:
        return &x_r;
    case INDEX_op_goto_ptr:
        return &r;''')
    if [s.count('congeal_widen_vec') for s in (opc, tcg, x86)] != [1, 1, 2]:
        raise SystemExit('unexpected vector opcode layout')
    # Keep the access at its original program point. A side effect forces
    # global CPU state into memory in case the slow path needs to unwind.
    opc = opc.replace('DEF(mb, 0, 0, 1, 0)', '''DEF(mb, 0, 0, 1, 0)
DEF(congeal_exit, 0, 0, 1, TCG_OPF_SIDE_EFFECTS)
DEF(congeal_tick, 0, 1, 1, TCG_OPF_SIDE_EFFECTS | TCG_OPF_BB_END)''')
    tcg = tcg.replace('    case INDEX_op_mb:', '''    case INDEX_op_congeal_exit:
    case INDEX_op_congeal_tick:
    case INDEX_op_mb:''', 1)
    # A private single-threaded block hook owns the counter address. Keep
    # its label reference and TCG basic block boundary like an ordinary
    # conditional branch, including removal of unreachable operations.
    tcg = tcg.replace('            case INDEX_op_br:\n            case INDEX_op_brcond_i32:',
                      '''            case INDEX_op_br:
            case INDEX_op_congeal_tick:
            case INDEX_op_brcond_i32:''')
    tcg = tcg.replace('    case INDEX_op_br:\n        label = arg_label(op->args[0]);',
                      '''    case INDEX_op_congeal_tick:
        label = arg_label(op->args[1]);
        label->refs--;
        break;
    case INDEX_op_br:
        label = arg_label(op->args[0]);''')
    x86 = x86.replace('    case INDEX_op_goto_ptr:\n        return &r;', '''    case INDEX_op_congeal_tick:
    case INDEX_op_goto_ptr:
        return &r;''')
    x86 = x86.replace('    case INDEX_op_brcond_i32:\n        tcg_out_brcond32(', '''    case INDEX_op_congeal_tick:
        tcg_out_modrm_offset(s, OPC_ARITH_EvIb, ARITH_SUB, a0, 0);
        tcg_out8(s, 1);
        tcg_out_jxx(s, JCC_JE, arg_label(a1), 0);
        break;
    case INDEX_op_brcond_i32:
        tcg_out_brcond32(''')
    if [s.count('congeal_tick') for s in (opc, tcg, x86)] != [1, 3, 2]:
        raise SystemExit('unexpected host slice operation layout')
    anchor = '    TCGv_ptr puc = tcg_const_ptr(tcg_ctx, tcg_ctx->uc);'
    pos = ops.index(anchor, ops.index('void check_exit_request('))
    ops = ops[:pos] + '''    if (!tcg_ctx->delay_slot_flag) {
        tcg_gen_op1(tcg_ctx, INDEX_op_congeal_exit, (uintptr_t)HELPER(congeal_exit_request));
        return;
    }
''' + ops[pos:]
    # Place asynchronous exits after the block, as TCG does for MMU
    # misses. The signed check still runs at the original guest PC. Pass
    # the address just after that check, not the out-of-line call site,
    # for precise fault and context restoration. Keep registers intact
    # unless the exit is actually taken.
    ldst = base/'tcg/tcg-ldst.inc.c'
    template = read(ldst, '06f233911ebea8c7122928d3a3b972f112947ab1d33208f5bbd327c0666498d5')
    template = template.replace('    bool is_ld;', '''    tcg_insn_unit *congeal_exit;
    bool is_ld;''')
    template = template.replace('        if (lb->is_ld', '''        if (lb->congeal_exit) {
            tcg_patch32(lb->label_ptr[0], s->code_ptr - lb->label_ptr[0] - 4);
            tcg_out_movi(s, TCG_TYPE_PTR, tcg_target_call_iarg_regs[0], (uintptr_t)s->uc);
            tcg_out_movi(s, TCG_TYPE_PTR, tcg_target_call_iarg_regs[1], (uintptr_t)lb->raddr);
            tcg_out_call(s, lb->congeal_exit);
        } else if (lb->is_ld''')
    template = template.replace('    QSIMPLEQ_INSERT_TAIL(&s->ldst_labels, l, next);',
                                '''    l->congeal_exit = NULL;
    QSIMPLEQ_INSERT_TAIL(&s->ldst_labels, l, next);''')
    if template.count('congeal_exit') != 4:
        raise SystemExit('unexpected TCG slow-path layout')
    x86 = x86.replace('    case INDEX_op_mb:', '''    case INDEX_op_congeal_exit: {
        ptrdiff_t off = (ptrdiff_t)offsetof(ArchCPU, neg.icount_decr.u32)
                      - (ptrdiff_t)offsetof(ArchCPU, env);
        TCGLabelQemuLdst *lb = new_ldst_label(s);
        tcg_out_modrm_offset(s, OPC_ARITH_EvIb, ARITH_CMP, TCG_AREG0, off);
        tcg_out8(s, 0);
        tcg_out_opc(s, OPC_JCC_long + JCC_JS, 0, 0, 0);
        lb->label_ptr[0] = s->code_ptr;
        tcg_out32(s, 0);
        lb->raddr = s->code_ptr;
        lb->congeal_exit = (tcg_insn_unit *)a0;
        break;
    }
    case INDEX_op_mb:''')
    # The x86-64 L constraint excludes both call argument scratch
    # registers from the address and store value. Compare the whole tag
    # directly before the miss branch. Load the live addend on hits and
    # use base+index addressing, with the unmodified guest address as
    # the index. On misses marshal that address only in the slow path.
    x86 = x86.replace('    /* Prepare for both the fast path add of the tlb addend, and the slow',
                      '''#if TCG_TARGET_REG_BITS != 64 || TARGET_LONG_BITS != 64
    /* Prepare for both the fast path add of the tlb addend, and the slow''')
    x86 = x86.replace('    // Unicorn: fast path if hookmem is not enable',
                      '''#endif
    // Unicorn: fast path if hookmem is not enable''')
    x86 = x86.replace('    /* add addend(r0), r1 */', '''#if TCG_TARGET_REG_BITS == 64 && TARGET_LONG_BITS == 64
    tcg_out_ld(s, TCG_TYPE_PTR, r1, r0, offsetof(CPUTLBEntry, addend));
#else
    /* add addend(r0), r1 */''')
    x86 = x86.replace('                         offsetof(CPUTLBEntry, addend));',
                      '''                         offsetof(CPUTLBEntry, addend));
#endif''')
    x86 = x86.replace('        /* The second argument is already loaded with addrlo.  */',
                      '''#if TCG_TARGET_REG_BITS == 64 && TARGET_LONG_BITS == 64
        tcg_out_mov(s, TCG_TYPE_I64, TCG_REG_L1, l->addrlo_reg);
#endif''')
    for op in ('ld', 'st'):
        prefix = '    tcg_out_qemu_' + op + '_direct(s, datalo, datahi, TCG_REG_L1, '
        x86 = x86.replace(prefix + '-1, 0, 0,', prefix.rstrip() + '''
                           TCG_TARGET_REG_BITS == 64 && TARGET_LONG_BITS == 64 ? (int)addrlo : -1,
                           0, 0,''')
    if (x86.count('TCG_REG_L1, l->addrlo_reg') != 2 or x86.count('? (int)addrlo : -1') != 2
            or x86.count('TCG_TYPE_PTR, r1, r0, offsetof(CPUTLBEntry, addend)') != 1):
        raise SystemExit('unexpected host TLB addressing layout')
    opc, tcg, template, x86 = paired_gpr(base, opc, tcg, template, x86)
    opc, tcg, x86 = byte_dot_ops(opc, tcg, x86)
    ldst.write_text(template, encoding='utf-8', newline='\n')

    # Share the pinned implementation of nested execution, PC restore
    # and JIT unlock with the standard entry point.
    pos = impl.index('void HELPER(check_exit_request)(')
    start = impl.index('        if (uc->nested_level == 1)', pos)
    end = impl.index('\n    }\n}', start)
    body = '\n'.join(line[4:] for line in impl[start:end].splitlines())
    impl = impl[:pos] + '''static void QEMU_NORETURN congeal_unwind(uc_engine *uc, uintptr_t pc)
{
''' + body.replace('GETPC()', 'pc') + '''
}

void HELPER(congeal_exit_request)(void *p, void *pc)
{
    congeal_unwind(p, (uintptr_t)pc);
}

''' + impl[pos:start] + '        congeal_unwind(uc, GETPC());' + impl[end:]
    header += '\nDEF_HELPER_2(congeal_exit_request, noreturn, ptr, ptr)\n'
    for name, text in zip(files, (opc, tcg, ops, x86, impl, header), strict=True):
        if 'congeal_' not in text:
            raise SystemExit('missing exit guard in ' + name)
        (base/name).write_text(text, encoding='utf-8', newline='\n')


def ram_index(root, execution, memory):
    """Maintain live RAM offsets separately from QEMU's size-ordered list."""
    header = root/'include/qemu.h'
    h = read(header, '797e3c64f9bf75b3eaa07adcb3a2d6e23fce1a2060f232426df66d50d01cebb7')
    h = h.replace('    QLIST_ENTRY(RAMBlock) next;', '''    QLIST_ENTRY(RAMBlock) next;
    QLIST_ENTRY(RAMBlock) congeal_offset;''')
    h = h.replace('    QLIST_HEAD(, RAMBlock) blocks;', '''    QLIST_HEAD(, RAMBlock) blocks;
    QLIST_HEAD(, RAMBlock) congeal_offsets;''')
    header.write_text(h, encoding='utf-8', newline='\n')

    # The size-sorted list is not an offset index. After the first free,
    # the original allocator visits every pair of RAM blocks for each new
    # mapping. Walk the live offsets once and keep bitmap alignment when
    # recycling a gap. Offsets are private to the emulator's RAM tracking.
    start = execution.index('static ram_addr_t find_ram_offset_last(')
    end = execution.index('void *qemu_ram_get_host_addr(', start)
    execution = execution[:start] + '''
static ram_addr_t congeal_ram_offset(struct uc_struct *uc, ram_addr_t size,
                                    RAMBlock **previous)
{
    RAMBlock *block;
    ram_addr_t cursor = 0;
    ram_addr_t mask = uc->ram_list.freed ?
        (((ram_addr_t)BITS_PER_LONG << TARGET_PAGE_BITS) - 1) : 0;

    *previous = NULL;
    QLIST_FOREACH(block, &uc->ram_list.congeal_offsets, congeal_offset) {
        if (cursor <= block->offset && size <= block->offset - cursor)
            return cursor;
        if (block->offset > RAM_ADDR_MAX - block->max_length)
            return RAM_ADDR_MAX;
        ram_addr_t end = block->offset + block->max_length;
        if (end > RAM_ADDR_MAX - mask)
            return RAM_ADDR_MAX;
        cursor = (end + mask) & ~mask;
        *previous = block;
    }
    return size <= RAM_ADDR_MAX - cursor ? cursor : RAM_ADDR_MAX;
}

''' + execution[end:]
    execution = execution.replace(
        '    new_block->offset = find_ram_offset(uc, new_block->max_length);',
        '''    RAMBlock *previous;
    new_block->offset = congeal_ram_offset(uc, new_block->max_length, &previous);
    if (new_block->offset == RAM_ADDR_MAX) {
        uc->invalid_error = UC_ERR_NOMEM;
        return;
    }''')
    execution = execution.replace('    /* Keep the list sorted from biggest', '''    if (previous) {
        QLIST_INSERT_AFTER(previous, new_block, congeal_offset);
    } else {
        QLIST_INSERT_HEAD(&uc->ram_list.congeal_offsets, new_block, congeal_offset);
    }

    /* Keep the list sorted from biggest''')
    execution = execution.replace('    QLIST_REMOVE_RCU(block, next);',
                                  '''    QLIST_REMOVE(block, congeal_offset);
    QLIST_REMOVE_RCU(block, next);''')
    # render_memory_region maintains sorted, disjoint half-open ranges.
    # Start at the first range that can intersect this region. Retain the
    # upstream clipping and overlay logic for all priorities and subregions.
    memory = memory.replace(
        '    for (i = 0; i < view->nr && int128_nz(remain); ++i) {',
        '''    unsigned lo = 0, hi = view->nr;
    while (lo < hi) {
        unsigned mid = lo + (hi - lo) / 2;
        if (int128_ge(base, addrrange_end(view->ranges[mid].addr)))
            lo = mid + 1;
        else
            hi = mid;
    }
    for (i = lo; i < view->nr && int128_nz(remain); ++i) {''')
    return execution, memory


def incremental_ram(execution, memory):
    """Edit only page-aligned RAM views whose tree has never been compacted."""
    execution = execution.replace(
        'struct AddressSpaceDispatch {', '''struct AddressSpaceDispatch {
    bool congeal_editable;
    unsigned congeal_limit;''')
    # A full intermediate slot was unmapped, then a smaller range was
    # inserted. Recreate the missing subtree. The ordinary construction
    # path starts with the same NIL entry at that level.
    execution = execution.replace(
        '    if (lp->skip && lp->ptr == PHYS_MAP_NODE_NIL) {',
        '''    if (!lp->skip && lp->ptr == PHYS_SECTION_UNASSIGNED) {
        lp->skip = 1;
        lp->ptr = PHYS_MAP_NODE_NIL;
    }
    if (lp->skip && lp->ptr == PHYS_MAP_NODE_NIL) {''')
    execution = execution.replace(
        'void address_space_dispatch_compact(AddressSpaceDispatch *d)\n{',
        '''static bool congeal_editable(AddressSpaceDispatch *d);

void address_space_dispatch_compact(AddressSpaceDispatch *d)
{
    d->congeal_editable = congeal_editable(d);
    if (d->congeal_editable) {
        d->congeal_limit = d->map.nodes_nb + 512;
        return;
    }''')
    execution += '\n' + Path(__file__).with_name('guest-radix.inc').read_text(encoding='utf-8')
    helpers = Path(__file__).with_name('guest-flat.inc').read_text(encoding='utf-8')
    # The pointer-backed mapper sets perms but normally leaves readonly
    # clear. Mirror the parent's R/RX distinction before a worker publishes
    # the region to the flat view and the address-space dispatch.
    anchor = '    memory_region_init_ram_ptr(uc, ram, size, ptr);'
    if memory.count(anchor) != 1:
        raise SystemExit('unexpected pointer-backed RAM mapper')
    memory = memory.replace(anchor, anchor + '''
    if (uc->congeal_shared_cpu && !(perms & UC_PROT_WRITE))
        ram->readonly = true;''')
    marker = 'static bool flatview_update(FlatView *fv, MemoryRegion *mr)'
    memory = memory.replace(marker, helpers + '\n' + marker)
    memory = memory.replace('''        mr->readonly = readonly;
        mr->uc->memory_region_update_pending |= mr->enabled;''',
                            '''        mr->readonly = readonly;
        if (congeal_ram_edit(mr->container, mr, 0))
            return;
        mr->uc->memory_region_update_pending |= mr->enabled;''')
    memory = memory.replace('''done:
    mr->uc->memory_region_update_pending = true;
    memory_region_transaction_commit(subregion);''', '''done:
    if (congeal_ram_edit(mr, subregion, 1))
        return;
    mr->uc->memory_region_update_pending = true;
    memory_region_transaction_commit(subregion);''')
    memory = memory.replace('''    QTAILQ_REMOVE(&mr->subregions, subregion, subregions_link);
    mr->uc->memory_region_update_pending = true;
    memory_region_transaction_commit(mr);''', '''    QTAILQ_REMOVE(&mr->subregions, subregion, subregions_link);
    if (congeal_ram_edit(mr, subregion, -1))
        return;
    mr->uc->memory_region_update_pending = true;
    memory_region_transaction_commit(mr);''')
    if memory.count('if (congeal_ram_edit(') != 3:
        raise SystemExit('missing memory edit sites')
    return execution, memory


def permission_updates(root):
    """Change guest JIT permissions with a single memory listener transaction."""
    execution = root/'qemu/exec.c'
    memory = root/'qemu/softmmu/memory.c'
    e = read(execution, 'cd1217667dec694f6a2f4466ee7d5415475b38744f3b389167eb9c4bd1afb215')
    m = read(memory, '7515f142c56d8cea782f6259933b5eb3e390270c74e78d4f4f655982264e24cc')
    e, m = ram_index(root, e, m)
    e, m = incremental_ram(e, m)
    # Import transfers only accept ordinary, directly mapped RW RAM.
    # Ask the *current* address-space dispatch for its live section on
    # every call. Do not copy a whole MemoryRegionSection across the ABI.
    e += '''
MemoryRegion *congeal_direct_region_aarch64(struct uc_struct *uc, hwaddr addr, hwaddr bytes,
                                               bool allow_readonly)
{
    FlatView *fv = address_space_to_flatview(&uc->address_space_memory);
    AddressSpaceDispatch *d = flatview_to_dispatch(fv);
    if (!d || d->uc != uc || !bytes || addr > UINT64_MAX - bytes)
        return NULL;
    MemoryRegionSection *s = address_space_lookup_region(d, addr, false);
    if (!s || !s->mr || s->fv != fv || (s->readonly && !allow_readonly) || int128_gethi(s->size) ||
        addr < s->offset_within_address_space || s->offset_within_region ||
        s->offset_within_address_space != s->mr->addr)
        return NULL;
    hwaddr n = int128_getlo(s->size);
    if (bytes > n || addr - s->offset_within_address_space > n - bytes)
        return NULL;
    return s->mr;
}
'''
    declare = 'MemoryRegionSection *congeal_jit_section_aarch64(FlatView *fv, MemoryRegion *mr)'
    # A page-aligned RAM range is registered as a single multipage
    # section. Never infer section numbers from flat range indices.
    e += '\n' + declare + '''
{
    struct uc_struct *uc = mr->uc;
    AddressSpaceDispatch *d = flatview_to_dispatch(fv);
    if (!d || d->uc != uc || (mr->addr & ~TARGET_PAGE_MASK) ||
        int128_gethi(mr->size) || !int128_getlo(mr->size) ||
        (int128_getlo(mr->size) & ~TARGET_PAGE_MASK))
        return NULL;
    MemoryRegionSection *s = phys_page_find(d, mr->addr);
    if (s->mr != mr || s->fv != fv || s->offset_within_region ||
        s->offset_within_address_space != mr->addr ||
        !int128_eq(s->size, mr->size) || s->readonly != mr->readonly)
        return NULL;
    return s;
}
'''
    m += '\n' + declare + ';\n' + '''
/* One host call on the cooperative emulator thread. The ranges come
 * exclusively from the launcher's MAP_JIT registry. Nothing is kept
 * across calls. Preflight all ranges, then notify listeners once. */
UNICORN_EXPORT
int congeal_jit_ranges_v1(struct uc_struct *uc, const uint64_t *pairs,
                           uint32_t count, int writable)
{
    FlatRange *ranges[256];
    MemoryRegionSection *sections[256];
    if (!uc || uc->arch != UC_ARCH_ARM64 || !uc->init_done || !uc->cpu ||
        !pairs || !count || count > 256 || (unsigned)writable > 1 ||
        uc->snapshot_level || uc->nested_level > 1 ||
        uc->memory_region_update_pending || !uc->system_memory ||
        uc->system_memory->readonly)
        return 0;
    AddressSpace *as = memory_region_to_address_space(uc->system_memory);
    FlatView *fv = as ? address_space_to_flatview(as) : NULL;
    if (!fv || fv->root != uc->system_memory)
        return 0;
    uint64_t pc = uc->get_pc(uc), end = 0;
    uint32_t old = UC_PROT_READ | (writable ? UC_PROT_EXEC : UC_PROT_WRITE);
    uint32_t mode = UC_PROT_READ | (writable ? UC_PROT_WRITE : UC_PROT_EXEC);
    size_t pos = 0;
    for (uint32_t i = 0; i < count; i++) {
        uint64_t base = pairs[2*i], size = pairs[2*i+1];
        if (!size || base < end || base > UINT64_MAX - size)
            return 0;
        end = base + size;
        if (writable && base <= pc && pc < end)
            return 0;
        while (pos < fv->nr &&
               int128_lt(fv->ranges[pos].addr.start, int128_make64(base)))
            pos++;
        if (pos == fv->nr)
            return 0;
        FlatRange *range = &fv->ranges[pos++];
        MemoryRegion *mr = range->mr;
        if (!mr || mr->uc != uc || !mr->enabled || !mr->ram || mr->subpage ||
            !mr->ram_block || (mr->ram_block->flags & RAM_PREALLOC) ||
            mr->container != uc->system_memory || !QTAILQ_EMPTY(&mr->subregions) ||
            mr->addr != base || mr->perms != old || mr->readonly != writable ||
            range->offset_in_region || range->readonly != mr->readonly ||
            !int128_eq(range->addr.start, int128_make64(base)) ||
            !int128_eq(range->addr.size, int128_make64(size)) ||
            !int128_eq(mr->size, range->addr.size))
            return 0;
        ranges[i] = range;
        sections[i] = congeal_jit_section_aarch64(fv, mr);
        if (!sections[i])
            return 0;
    }
    /* No topology change. Keep listener notifications and the TCG
     * commit that clears cached translations of access permissions.
     * The caller handles instruction cache invalidation separately. */
    uc->congeal_map_generation++;
    uc->congeal_text_generation++;
    MEMORY_LISTENER_CALL_GLOBAL(uc, begin, Forward);
    for (uint32_t i = 0; i < count; i++) {
        MemoryRegion *mr = ranges[i]->mr;
        mr->perms = mode;
        mr->readonly = ranges[i]->readonly = sections[i]->readonly = !writable;
    }
    MEMORY_LISTENER_CALL_GLOBAL(uc, commit, Forward);
    return 1;
}
'''
    execution.write_text(e, encoding='utf-8', newline='\n')
    memory.write_text(m, encoding='utf-8', newline='\n')


def data_pages(root):
    """Let the existing JIT cache plain writable, non-executable RAM."""
    source = root/'qemu/accel/tcg/cputlb.c'
    t = read(source, '902fe74afe0a88d33353cebcd73c98e739835eab37d8df76b096a8aeb2a9cb0e')
    anchor = '            } else if (cpu_physical_memory_is_clean(iotlb)) {'
    if t.count(anchor) != 1:
        raise SystemExit('unexpected Unicorn RAM lookup')
    # cpu_physical_memory_is_clean() always returns true here. The bare
    # ARM MMU also marks data as executable. Use the *actual* mapped
    # region for owned identity-mapped RW pages. Any other page retains
    # Unicorn's write tracking, including executable pages and snapshots.
    t = t.replace(anchor, '''            } else if (section->mr->perms == (UC_PROT_READ | UC_PROT_WRITE) &&
                       !section->mr->readonly && !uc->snapshot_level &&
                       address == vaddr_page && paddr_page == vaddr_page &&
                       paddr_page >= section->mr->addr &&
                       paddr_page - section->mr->addr == xlat &&
                       !(xlat & (TARGET_PAGE_SIZE - 1)) && sz >= TARGET_PAGE_SIZE &&
                       section->mr->ram_block &&
                       !(section->mr->ram_block->flags & RAM_PREALLOC) &&
                       xlat < section->mr->ram_block->used_length &&
                       section->mr->ram_block->used_length - xlat >= TARGET_PAGE_SIZE &&
                       !tcg_uc_has_hookmem(uc->tcg_ctx) &&
                       !HOOK_EXISTS(uc, UC_HOOK_TLB_FILL)) {
                /* Leave write_address unchanged. Remaining TLB flags,
                 * watchpoints and cross-page checks still apply. */
''' + anchor)
    # Keep valid MMU flags on a protected mapping. A forced miss on a
    # write-only guest region must go through the data read permission test
    # even if an earlier store populated the TLB. The recursive second
    # half of an unaligned read suppresses duplicate observers only.
    t = t.replace('        tn.addr_read = address;', '''        tn.addr_read = address;
        if (is_ram && !(section->mr->perms & UC_PROT_READ)) {
            tn.addr_read |= TLB_INVALID_MASK;
        }''')
    t = t.replace('        // callback on non-readable memory', '''    }
    if (!code_read) {
        // callback on non-readable memory''')
    # A callback may have replaced a mapping or triggered a TLB resize.
    # Reload even when the old cached tag used to be a hit. Re-check the
    # effective permissions before using the newly translated address.
    for load in (True, False):
        kind = 'READ' if load else 'WRITE'
        start = t.index('if (handled) {', t.index(
            'HOOK_FOREACH(uc, hook, UC_HOOK_MEM_' + kind + '_PROT)'))
        start = t.rindex('\n', 0, start) + 1
        finish = t.index('uc->invalid_addr = paddr;', start)
        finish = t.rindex('} else {', start, finish)
        indent = ' ' * (12 if load else 8)
        field = 'addr_read' if load else 'addr_write'
        access = 'MMU_DATA_LOAD' if load else 'MMU_DATA_STORE'
        retry = f'''if (handled) {{
    tlb_fill(env_cpu(env), addr, size, {access}, mmu_idx, retaddr);
    index = tlb_index(env, mmu_idx, addr);
    entry = tlb_entry(env, mmu_idx, addr);
    tlb_addr = entry->{field} & ~TLB_INVALID_MASK;
    paddr = entry->paddr | (addr & ~TARGET_PAGE_MASK);
    mr = uc->memory_mapping(uc, paddr);
    handled = mr && (mr->perms & UC_PROT_{kind}) && tlb_hit(uc, tlb_addr, addr);
}}
if (handled) {{
    uc->invalid_error = UC_ERR_OK;
'''
        t = t[:start] + indent + retry.replace('\n', '\n' + indent) + t[finish:]
    # The shared engine has only parent-owned, identity-mapped RW views.
    # A normal TLB entry does not authorize atomic read-modify-write.
    # Cache only a physically validated RW span, for this emulation and
    # this worker's current mapping generation. Keep all host atomics.
    anchor = '    retaddr -= GETPC_ADJ;'
    if t.count(anchor) != 1:
        raise SystemExit('unexpected ARM64 atomic helper layout')
    t = t.replace(anchor, '''    if (uc->congeal_shared_cpu) {
        hwaddr n = (hwaddr)1 << s_bits;
        unsigned key = ((addr >> 12) ^ (addr >> 19)) & 7;
        struct congeal_rmw_span *hit = &uc->congeal_rmw[key];
        bool aligned = n <= 16 && !(addr & (n - 1)) &&
                       (a_bits <= 0 || !(addr & (((hwaddr)1 << a_bits) - 1)));
        if (likely(aligned && hit->generation == uc->congeal_map_generation &&
                   addr >= hit->base && n <= hit->bytes && addr - hit->base <= hit->bytes - n))
            return hit->host + (addr - hit->base);
        MemoryRegion *mr = uc->memory_mapping(uc, addr);
        RAMBlock *rb = mr ? mr->ram_block : NULL;
        if (unlikely(!mr || !rb || !mr->ram || !mr->enabled || mr->readonly ||
                     mr->perms != (UC_PROT_READ | UC_PROT_WRITE) ||
                     mr->container != uc->system_memory || mr->is_iommu || mr->subpage ||
                     !rb->host || rb->mr != mr || !(rb->flags & RAM_PREALLOC) ||
                     addr < mr->addr || addr >= mr->end || n > mr->end - addr ||
                     addr - mr->addr >= rb->used_length ||
                     n > rb->used_length - (addr - mr->addr) ||
                     !aligned)) {
            uc->invalid_addr = addr;
            uc->invalid_error = !mr ? UC_ERR_WRITE_UNMAPPED :
                ((addr & (n - 1)) ? UC_ERR_WRITE_UNALIGNED : UC_ERR_WRITE_PROT);
            cpu_exit(env_cpu(env));
            cpu_loop_exit_restore(env_cpu(env), retaddr);
        }
        congeal_wait_external(uc, addr);
        hit->generation = uc->congeal_map_generation;
        hit->base = mr->addr;
        hit->bytes = MIN(mr->end - mr->addr, rb->used_length);
        hit->host = rb->host;
        return rb->host + (addr - mr->addr);
    }
    retaddr -= GETPC_ADJ;''')
    t = t.replace('!(section->mr->ram_block->flags & RAM_PREALLOC) &&',
                  '(uc->congeal_shared_cpu || !(section->mr->ram_block->flags & RAM_PREALLOC)) &&')
    # A worker cannot invoke any memory service. Restore the precise
    # instruction PC on a first access to absent data, including writes
    # where stock Unicorn would let the rest of the block execute.
    for mode, anchor, kind in ((1, '    // memory might be still unmapped while reading or fetching', 'READ'),
                               (2, '    if (!uc->size_recur_mem) { // disabling write callback if in recursive call', 'WRITE')):
        if t.count(anchor) != 1:
            raise SystemExit('unexpected sparse data access path')
        cond = '!code_read && ' if mode == 1 else ''
        t = t.replace(anchor, f'''    if (unlikely(!mr && {cond}uc->congeal_shared_cpu && retaddr &&
                       !uc->size_recur_mem && paddr == addr && uc->invalid_error == UC_ERR_OK)) {{
        uc->invalid_addr = paddr;
        uc->invalid_error = UC_ERR_{kind}_UNMAPPED;
        uc->congeal_touch = (size << 8) | {mode};
        cpu_exit(uc->cpu);
        cpu_loop_exit_restore(uc->cpu, retaddr);
    }}
''' + anchor)
    anchor = '    address = vaddr_page;'
    if t.count(anchor) != 1:
        raise SystemExit('unexpected TLB fill path')
    t = t.replace(anchor, '    congeal_wait_external(uc, paddr_page);\n' + anchor)
    if t.count('handled = mr && (mr->perms & UC_PROT_') != 2:
        raise SystemExit('missing memory permission retry')
    source.write_text(t, encoding='utf-8', newline='\n')


def sparse_jump_reset(root, header):
    """Track populated groups without changing the TB lookup or its key."""
    # Each Unicorn engine owns one CPU and one private jump table. Mark on
    # all four publication paths in the pinned sources. Invalidating a single
    # entry or page may leave harmless extra bits set until the next reset.
    run = root/'qemu/accel/tcg/cpu-exec.c'
    loop = read(run, '03650a375bcc0dbe3d525dc2e276e4051b2f66fcf818af34cae0b45f3b1c1867')
    assignment = 'cpu->tb_jmp_cache[tb_jmp_cache_hash_func(cpu->uc, pc)] = tb;'
    if loop.count(assignment) != 1:
        raise SystemExit('unexpected CPU jump cache insertion')
    loop = loop.replace(assignment, 'congeal_jump_publish(cpu, tb_jmp_cache_hash_func(cpu->uc, pc), tb);')
    run.write_text(loop, encoding='utf-8', newline='\n')
    array = '    struct TranslationBlock *tb_jmp_cache[TB_JMP_CACHE_SIZE];'
    header = header.replace(array, array + '\n    uint64_t congeal_jump_used[TB_JMP_CACHE_SIZE / 1024];')
    first = header.index('static inline void cpu_tb_jmp_cache_clear(CPUState *cpu)')
    after = header.index('\n}', first) + 2
    return header[:first] + '''static inline void congeal_jump_publish(CPUState *cpu, unsigned hash,
                                         struct TranslationBlock *tb)
{
    unsigned group = hash >> 4;
    cpu->congeal_jump_used[group >> 6] |= UINT64_C(1) << (group & 63);
    cpu->tb_jmp_cache[hash] = tb;
}

static inline void cpu_tb_jmp_cache_clear(CPUState *cpu)
{
    for (unsigned i = 0; i < TB_JMP_CACHE_SIZE / 1024; i++) {
        uint64_t used = cpu->congeal_jump_used[i];
        if (!used)
            continue;
        cpu->congeal_jump_used[i] = 0;
        if (used == UINT64_MAX) {
            memset(cpu->tb_jmp_cache + i * 1024, 0,
                   sizeof(cpu->tb_jmp_cache[0]) * 1024);
            continue;
        }
        while (used) {
            unsigned group = i * 64 + ctz64(used);
            used &= used - 1;
            memset(cpu->tb_jmp_cache + group * 16, 0,
                   sizeof(cpu->tb_jmp_cache[0]) * 16);
        }
    }
}''' + header[after:]


def mark_jump_publication(source, count):
    anchor = 'cpu->tb_jmp_cache[hash] = tb;'
    if source.count(anchor) != count:
        raise SystemExit('unexpected number of jump cache publications')
    return source.replace(anchor, 'congeal_jump_publish(cpu, hash, tb);')


def jump_cache(root):
    """Give aligned ARM64 branch targets distinct slots on a 1 KiB page."""
    cpu = root/'qemu/include/hw/core/cpu.h'
    index = root/'qemu/include/exec/tb-hash.h'
    c = read(cpu, '3499636bbdab6a1519e23e14fe33502ce56e257f6465a83953aed066e70bc182')
    t = read(index, 'ac06737f19b01ca5d213da50ad49afe6506bf0259a6c72d91befd36627a26917')
    c = c.replace('#define TB_JMP_CACHE_BITS 12', '#define TB_JMP_CACHE_BITS 16')
    # The upper byte identifies the entire invalidation bucket. The lower
    # byte indexes instruction words instead of the two fixed zero bits
    # in byte addresses. Keep the full TB key, flags, invalidation, lookup
    # fallback and page checks in the original code.
    start = t.index('    target_ulong tmp;', t.index('tb_jmp_cache_hash_page('))
    stop = t.index('static inline\nuint32_t tb_hash_func', start)
    t = t[:start] + '''    target_ulong page = pc >> TARGET_PAGE_BITS;
    return ((page ^ (page >> TB_JMP_PAGE_BITS)) << TB_JMP_PAGE_BITS) & TB_JMP_PAGE_MASK;
}

static inline unsigned int congeal_word_bucket(target_ulong pc)
{
    target_ulong word = pc >> 2;
    return (word ^ (word >> TB_JMP_PAGE_BITS)) & (TB_JMP_CACHE_SIZE - 1);
}

static inline unsigned int tb_jmp_cache_hash_func(struct uc_struct *uc, target_ulong pc)
{
    /* For AArch64's default 1 KiB page, the high byte of the
     * folded word index is already the folded page index. */
#if TB_JMP_CACHE_BITS == 16
    if (likely(TARGET_PAGE_BITS == 10)) {
        return congeal_word_bucket(pc);
    }
#endif
    return tb_jmp_cache_hash_page(uc, pc) |
           (congeal_word_bucket(pc) & TB_JMP_ADDR_MASK);
}

''' + t[stop:]
    if c.count('#define TB_JMP_CACHE_BITS 16') != 1 or t.count('word = pc >> 2') != 1:
        raise SystemExit('unexpected jump cache layout')
    c = sparse_jump_reset(root, c)
    cpu.write_text(c, encoding='utf-8', newline='\n')
    index.write_text(t, encoding='utf-8', newline='\n')
    # Recreate the ordinary AArch64 key including BTI's dynamic BTYPE.
    # Keep the upstream state builder for stepping, debugging and AArch32.
    # Keep the original hash and all flags, trace and invalidation checks.
    lookup = root/'qemu/include/exec/tb-lookup.h'
    read(root/'qemu/target/arm/helper.c', '32a143847f3ced51dbe88533910b3fcddbcbd5919a5a28e26a323d30e4f339c0')
    tb = read(lookup, 'd42dbaf58b0a6e7618e5889a0819f1222914f1888143e7d91215569e8f8832e8')
    anchor = '    cpu_get_tb_cpu_state(env, pc, cs_base, flags);'
    if tb.count(anchor) != 1:
        raise SystemExit('unexpected target key layout')
    tb = tb.replace(anchor, '''#if defined(TARGET_AARCH64) && !defined(CONFIG_DEBUG_TCG)
    if (likely(FIELD_EX32(env->hflags, TBFLAG_ANY, AARCH64_STATE) &&
               !FIELD_EX32(env->hflags, TBFLAG_ANY, SS_ACTIVE))) {
        *pc = env->pc;
        *cs_base = 0;
        *flags = env->hflags;
        if (unlikely(env->btype || FIELD_EX32(*flags, TBFLAG_A64, BTYPE)) &&
            cpu_isar_feature(aa64_bti, env_archcpu(env))) {
            FIELD_DP32(*flags, TBFLAG_A64, BTYPE, env->btype, *flags);
        }
    } else
#endif
    {
        cpu_get_tb_cpu_state(env, pc, cs_base, flags);
    }''')
    tb = mark_jump_publication(tb, 1)
    lookup.write_text(tb, encoding='utf-8', newline='\n')


def slice_clock(root):
    """Lower the launcher's private block countdown inside translated code."""
    header = root/'include/uc_priv.h'
    api = root/'uc.c'
    loop = root/'qemu/accel/tcg/translator.c'
    h = read(header, '622e9eda4160f8f1c9d1b02730f11d8bcf352d3df0fc8b5732e353b31f43ab78')
    c = read(api, 'af8d8281594036b2d3e7d65940999b444761e4410d3b5801c998667f59331364')
    t = read(loop, '04dcdbb2877f29c97d05395f6d4896e3c996dbb12101634126d5421fb4458e4d')
    # The cache API takes a guest address range. Adjacent guest mappings
    # can have separate RAM blocks even if both are executable. A single
    # physical invalidation starting in the first block can miss the next.
    # Split the explicit request only, keeping Unicorn's existing translation
    # and invalidation for each span. Do not iterate over unmapped pages.
    invalidate = '                uc->uc_invalidate_tb(uc, addr, end - addr);'
    if c.count(invalidate) != 1:
        raise SystemExit('unexpected Unicorn cache control')
    c = c.replace(invalidate, '''                while (addr < end) {
                    MemoryRegion *mr = uc->memory_mapping(uc, addr);
                    uint64_t len = mr ? memory_region_len(uc, mr, addr, end - addr) : 0;
                    if (!len) {
                        /* A gap or a virtual mapping needs the normal address resolver. */
                        uc->uc_invalidate_tb(uc, addr, end - addr);
                        break;
                    }
                    uc->uc_invalidate_tb(uc, addr, len);
                    addr += len;
                }''')
    # Updating a whole mapped region need not change its readonly bit.
    # Invalidate cached permissions even for RW -> RWX or RW -> W.
    c = c.replace('    // Now we know entire region is mapped, so change permissions',
                  '    uc->tcg_flush_tlb(uc);\n    // Now we know entire region is mapped, so change permissions')
    # Access instrumentation is selected at translation time. Rebuild
    # cached blocks before the next top-level emulation, never while a
    # callback is returning to generated code.
    h = h.replace('    uc_tb_flush_t tb_flush;', '''    uc_tb_flush_t tb_flush;
    bool congeal_refresh_memory_hooks;''')
    c = c.replace('    struct hook *hook = calloc(1, sizeof(struct hook));',
                  '''    if (type & (UC_HOOK_MEM_WRITE | UC_HOOK_MEM_READ | UC_HOOK_MEM_READ_AFTER)) {
        uc->congeal_refresh_memory_hooks = true;
    }
    struct hook *hook = calloc(1, sizeof(struct hook));''')
    c = c.replace('    uc->emu_count = count;', '''    if (uc->congeal_refresh_memory_hooks && uc->nested_level == 1) {
        uc->congeal_refresh_memory_hooks = false;
        uc->tcg_flush_tlb(uc);
        uc->tb_flush(uc);
    }
    uc->emu_count = count;''')
    h = h.replace('struct hook {\n', 'struct hook {\n    uint32_t *congeal_blocks;\n')
    # A launcher can register immutable, identity-mapped user text. Restrict
    # direct edges to one contiguous RX region. No pointers to host code or
    # to MemoryRegions escape the translation and mapping operations.
    h = h.replace('    bool congeal_refresh_memory_hooks;', '''    bool congeal_refresh_memory_hooks;
    uint32_t congeal_rx_count;
    struct {
        uint64_t begin, end;
    } congeal_rx[256];''')
    insertion = c.index('uc_err uc_mem_write(')
    insertion = c.rindex('UNICORN_EXPORT', 0, insertion)
    c = c[:insertion] + '''
UNICORN_EXPORT
int congeal_link_text_v1(uc_engine *uc, uint64_t base, uint64_t size)
{
    if (!uc || uc->arch != UC_ARCH_ARM64 || !uc->init_done || !uc->cpu ||
        uc->nested_level || uc->snapshot_level || uc->congeal_rx_count >= 256 ||
        !size || ((base | size) & uc->target_page_align) || base > UINT64_MAX - size)
        return 0;
    MemoryRegion *mr = uc->memory_mapping(uc, base);
    if (!mr || !mr->ram || !mr->ram_block || (mr->ram_block->flags & 1) ||
        mr->container != uc->system_memory || mr->addr != base || mr->end != base + size ||
        !mr->readonly || mr->perms != (UC_PROT_READ | UC_PROT_EXEC))
        return 0;
    for (unsigned i = 0; i < uc->congeal_rx_count; ++i) {
        if (uc->congeal_rx[i].begin == base)
            return 0;
    }
    unsigned i = uc->congeal_rx_count++;
    uc->congeal_rx[i].begin = base;
    uc->congeal_rx[i].end = base + size;
    return 1;
}

/* Revoke before altering the old backing or permissions. Invalidate
 * the whole range while it still resolves. The ordinary TB unlinker
 * resets incoming direct jumps as well as outgoing ones. */
static void congeal_revoke_text(uc_engine *uc, uint64_t base, uint64_t size)
{
    if (!size || !uc->congeal_rx_count)
        return;
    for (unsigned i = uc->congeal_rx_count; i-- > 0;) {
        uint64_t start = uc->congeal_rx[i].begin, end = uc->congeal_rx[i].end;
        if (base < end && (base >= start || size > start - base)) {
            uc->congeal_rx[i] = uc->congeal_rx[--uc->congeal_rx_count];
            uc->uc_invalidate_tb(uc, start, end - start);
        }
    }
}

''' + c[insertion:]
    # Loader fixups precede registration. A write to a read-only region
    # is rare. Avoid scanning the registration table on hot RW writes.
    anchor = '            if (!(operms & UC_PROT_WRITE)) { // write protected'
    if c.count(anchor) != 2:
        raise SystemExit('unexpected ARM64 host write check')
    c = c.replace(anchor, anchor + '''
                if (operms & UC_PROT_EXEC)
                    congeal_revoke_text(uc, address, size - count);''', 1)
    for name, anchor in [('uc_mem_protect', '    uc->tcg_flush_tlb(uc);'),
                         ('uc_mem_unmap', '    addr = address;')]:
        idx = c.index('uc_err ' + name + '(')
        end = c.index('\n}', idx)
        if c.count(anchor, idx, end) != 1:
            raise SystemExit('unexpected text revocation ' + name)
        at = c.index(anchor, idx, end)
        c = c[:at] + '    congeal_revoke_text(uc, address, size);\n' + c[at:]
    # This registration is private to the host. Hook allocation uses calloc.
    # A cached ordinary hook will continue to run the full callback correctly.
    c += '''
UNICORN_EXPORT
int congeal_slice_v1(uc_engine *uc, uc_hook hh, uint32_t *blocks)
{
    struct list_item *item = uc->hook[UC_HOOK_BLOCK_IDX].head;
    if (uc->arch != UC_ARCH_ARM64 || uc->nested_level || !item || item->next ||
        !blocks || (uc_hook)item->data != hh) {
        return 0;
    }
    struct hook *hk = item->data;
    if (hk->type != UC_HOOK_BLOCK || hk->to_delete || hk->begin <= hk->end ||
        hk->congeal_blocks) {
        return 0;
    }
    hk->congeal_blocks = blocks;
    return 1;
}

// Optional, scoped to one timed engine. A zero quota disables shortcuts.
// The scheduler owns both words for the lifetime of its block hook.
UNICORN_EXPORT
int congeal_yield_v1(uc_engine *uc, uc_hook hh, uint32_t *quota)
{
    struct list_item *item = uc->hook[UC_HOOK_BLOCK_IDX].head;
    if (uc->arch != UC_ARCH_ARM64 || uc->nested_level || !item || item->next ||
        !quota || (uc_hook)item->data != hh) {
        return 0;
    }
    struct hook *hk = item->data;
    if (!hk->congeal_blocks || hk->to_delete || hk->congeal_yield) {
        return 0;
    }
    hk->congeal_yield = quota;
    return 1;
}
'''
    # Register one host-only predicate on a single interrupt hook. Store
    # it on the hook so removal, replacement and multiple observers always
    # recover the ordinary path, including already translated code.
    h = h.replace('    uint32_t *congeal_blocks;', '''    uint32_t *congeal_blocks;
    uint32_t *congeal_yield;
    int (*congeal_import)(void *, uint32_t, uint64_t *);
    int (*congeal_fp)(void *, uint32_t, uint64_t, uint64_t *, uint64_t *);
    int (*congeal_data)(void *, uint32_t, uint64_t *, void *,
                         int (*)(void *, uint64_t, uint64_t *, uint32_t, int));
    const uint8_t *congeal_routes;
    uint64_t congeal_base;
    uint32_t congeal_count;''')
    c += '''
UNICORN_EXPORT
int congeal_imports_v1(uc_engine *uc, uc_hook hh, uint64_t base, uint32_t count,
                       int (*attempt)(void *, uint32_t, uint64_t *))
{
    struct list_item *item = uc->hook[UC_HOOK_INTR_IDX].head;
    if (uc->arch != UC_ARCH_ARM64 || uc->nested_level || !item || item->next ||
        (uc_hook)item->data != hh || !attempt || !count || count > 4096 ||
        (base & 7) || base > UINT64_MAX - 8 * count) {
        return 0;
    }
    struct hook *hk = item->data;
    if (hk->type != UC_HOOK_INTR || hk->to_delete || hk->begin <= hk->end ||
        hk->congeal_import || !hk->user_data) {
        return 0;
    }
    hk->congeal_base = base;
    hk->congeal_count = count;
    hk->congeal_import = attempt;
    return 1;
}

// Optional scalar math callback. Supply only the ABI input x0 and the low
// 64-bit lanes of v0 and v1, never a guest address or the CPU environment.
UNICORN_EXPORT
int congeal_import_fp_v1(uc_engine *uc, uc_hook hh,
    int (*attempt)(void *, uint32_t, uint64_t, uint64_t *, uint64_t *))
{
    struct list_item *item = uc->hook[UC_HOOK_INTR_IDX].head;
    if (uc->arch != UC_ARCH_ARM64 || uc->nested_level || !item || item->next ||
        (uc_hook)item->data != hh || !attempt) {
        return 0;
    }
    struct hook *hk = item->data;
    if (!hk->congeal_import || hk->to_delete || hk->congeal_fp) {
        return 0;
    }
    hk->congeal_fp = attempt;
    return 1;
}

/* An explicit capability keeps buffered input off older data hooks. */
UNICORN_EXPORT
unsigned congeal_import_short_write_v1(void)
{
    return 128;
}

/* A readable, owned, NUL-terminated string of at most 127 bytes.
 * This operation never copies bytes following the terminator. */
UNICORN_EXPORT
unsigned congeal_import_cstring_v1(void)
{
    return 128;
}

/* Checked vector copies into and out of a host-owned scratch buffer. */
UNICORN_EXPORT
unsigned congeal_import_vector_v1(void)
{
    return 16384;
}

UNICORN_EXPORT
unsigned congeal_import_vector_ro_v1(void)
{
    return 1;
}

/* Fixed-size constant input and atomic guest lock-word ownership.
 * Both use distinct tags that an earlier bridge rejects. */
UNICORN_EXPORT
unsigned congeal_import_pattern_v1(void)
{
    return 16;
}

UNICORN_EXPORT
unsigned congeal_import_lock_v1(void)
{
    return 4;
}

UNICORN_EXPORT
int congeal_import_data_v1(uc_engine *uc, uc_hook hh,
    int (*attempt)(void *, uint32_t, uint64_t *, void *,
                   int (*)(void *, uint64_t, uint64_t *, uint32_t, int)))
{
    struct list_item *item = uc->hook[UC_HOOK_INTR_IDX].head;
    if (uc->arch != UC_ARCH_ARM64 || uc->nested_level || !item || item->next ||
        (uc_hook)item->data != hh || !attempt) {
        return 0;
    }
    struct hook *hk = item->data;
    if (!hk->congeal_import || hk->to_delete || hk->congeal_data) {
        return 0;
    }
    hk->congeal_data = attempt;
    return 1;
}

/* One host-owned byte per registered stub. Bits 0..2 select the normal,
 * checked-copy and FP predicates. Each predicate still validates the entry
 * type, register state and runtime guards on every call. */
UNICORN_EXPORT
int congeal_import_routes_v1(uc_engine *uc, uc_hook hh,
                             const uint8_t *routes, uint32_t count)
{
    struct list_item *item = uc->hook[UC_HOOK_INTR_IDX].head;
    if (uc->arch != UC_ARCH_ARM64 || uc->nested_level || !item || item->next ||
        (uc_hook)item->data != hh || !routes) {
        return 0;
    }
    struct hook *hk = item->data;
    if (!hk->congeal_import || hk->to_delete || hk->congeal_routes ||
        !count || count != hk->congeal_count) {
        return 0;
    }
    for (uint32_t i = 0; i < count; ++i) {
        if (routes[i] > 7 || ((routes[i] & 2) && !hk->congeal_data) ||
            ((routes[i] & 4) && !hk->congeal_fp)) {
            return 0;
        }
    }
    hk->congeal_routes = routes;
    return 1;
}
'''
    # Fall through on a normal block. Move the periodic block callback
    # after the unconditional guest exits and return to the same entry
    # guard. Keep the original PC synchronization, size, count and exit
    # test. Calls to emu_stop from inside the callback must still stop
    # before the first guest instruction in the block.
    t = t.replace('    bool block_hook = false;', '''    bool block_hook = false;
    TCGLabel *congeal_poll = NULL, *congeal_resume = NULL;''')
    trace = '''        prev_op = tcg_last_op(tcg_ctx);
        block_hook = true;
        gen_uc_tracecode(tcg_ctx, 0xf8f8f8f8, UC_HOOK_BLOCK_IDX, uc, db->pc_first);'''
    if t.count(trace) != 1:
        raise SystemExit('unexpected block callback layout')
    t = t.replace(trace, '''        struct list_item *item = uc->hook[UC_HOOK_BLOCK_IDX].head;
        struct hook *hk = item && !item->next ? item->data : NULL;
        if (hk && hk->congeal_blocks && !hk->to_delete) {
            TCGv_ptr counter = tcg_const_ptr(tcg_ctx, hk->congeal_blocks);
            congeal_resume = gen_new_label(tcg_ctx);
            congeal_poll = gen_new_label(tcg_ctx);
            congeal_poll->refs++;
            tcg_gen_op2(tcg_ctx, INDEX_op_congeal_tick, tcgv_ptr_arg(tcg_ctx, counter),
                        label_arg(congeal_poll));
            tcg_temp_free_ptr(tcg_ctx, counter);
        } else {
            prev_op = tcg_last_op(tcg_ctx);
            block_hook = true;
            gen_uc_tracecode(tcg_ctx, 0xf8f8f8f8, UC_HOOK_BLOCK_IDX, uc, db->pc_first);
        }''')
    anchor = '\n    gen_tb_start(tcg_ctx, db->tb);\n'
    tail = '    gen_tb_end(tcg_ctx, db->tb, db->num_insns - bp_insn);'
    if t.count(anchor) != 1 or t.count(tail) != 1:
        raise SystemExit('unexpected block translation layout')
    t = t.replace(anchor, '''
    if (congeal_resume) {
        gen_set_label(tcg_ctx, congeal_resume);
        tcg_gen_op1(tcg_ctx, INDEX_op_congeal_exit, (uintptr_t)HELPER(congeal_exit_request));
    } else {
        gen_tb_start(tcg_ctx, db->tb);
    }
''')
    t = t.replace(tail, tail + '''
    if (congeal_poll) {
        gen_set_label(tcg_ctx, congeal_poll);
        gen_uc_tracecode(tcg_ctx, db->pc_next - db->pc_first, UC_HOOK_BLOCK_IDX, uc, db->pc_first);
        tcg_gen_br(tcg_ctx, congeal_resume);
    }''')
    # A shared CPU is private to one host thread and can never switch back
    # to the serial code generator. A guest never receives a host address.
    h = h.replace('    uint32_t congeal_rx_count;', '''    uint32_t congeal_rx_count;
    bool congeal_shared_cpu, congeal_started, congeal_parallel_caller;
    void (*congeal_drain)(void *);
    void *congeal_window;
    uint64_t congeal_external_lo, congeal_external_hi;
    void (*congeal_before_external)(void *);
    void *congeal_external_cookie;
    uint32_t congeal_touch;
    struct congeal_rmw_span {
        uint64_t generation, base, bytes;
        uint8_t *host;
    } congeal_rmw[8];
    /* A validated read-only access path to a live, plain RW guest word.
     * Store its address only. The word is loaded again on every hit. */
    struct congeal_read_word {
        uint64_t generation, guest;
        uint8_t *host;
    } congeal_words[16];
    uint32_t *congeal_group_end;
    struct uc_struct *congeal_parent;
    uint64_t congeal_map_generation, congeal_stack_cell;
    bool (*congeal_cell_translated)(struct uc_struct *, uint64_t);
    uint64_t congeal_text_generation, congeal_parent_text_generation, congeal_expected;''')
    c = c.replace('    uc->nested_level++;', '''    if (uc->congeal_drain && uc->nested_level)
        uc->congeal_drain(uc->congeal_window);
    if (uc->congeal_shared_cpu && !uc->congeal_window &&
        (!uc->congeal_parent || uc->congeal_parent->nested_level ||
         uc->congeal_expected != uc->congeal_parent->congeal_map_generation + 1)) {
        restore_jit_state(uc);
        return UC_ERR_ARG;
    }
    uc->congeal_started = true;
    uc->congeal_touch = 0;
    memset(uc->congeal_words, 0, sizeof(uc->congeal_words));
    if (uc->congeal_shared_cpu)
        memset(uc->congeal_rmw, 0, sizeof(uc->congeal_rmw));
    uc->nested_level++;''', 1)
    c = c.replace('    uc->vm_start(uc);', '''    uc->vm_start(uc);
    if (uc->congeal_group_end)
        __atomic_store_n(uc->congeal_group_end, 1, __ATOMIC_RELEASE);
    memset(uc->congeal_words, 0, sizeof(uc->congeal_words));
    if (uc->congeal_shared_cpu)
        memset(uc->congeal_rmw, 0, sizeof(uc->congeal_rmw));''')
    c = c.replace('    uc->mapped_block_count++;', '''    uc->mapped_block_count++;
    uc->congeal_map_generation++;
    if (block->perms & UC_PROT_EXEC)
        uc->congeal_text_generation++;''')
    c = c.replace('    congeal_revoke_text(uc, address, size);',
                  '    uc->congeal_map_generation++;\n    congeal_revoke_text(uc, address, size);')
    c = c.replace('    congeal_revoke_text(uc, address, size);', '''    {
        MemoryRegion *changed = uc->memory_mapping(uc, address);
        if (changed && ((changed->perms & UC_PROT_EXEC) || changed->end - address < size))
            uc->congeal_text_generation++;
    }
    congeal_revoke_text(uc, address, size);''')
    c = c.replace('                    congeal_revoke_text(uc, address, size - count);',
                  '''                {
                    /* A borrowed RX mapping is immutable on every worker.
                     * Only a write through the parent can retire all views. */
                    if (uc->congeal_shared_cpu && mr->ram_block &&
                        (mr->ram_block->flags & 1)) {
                        restore_jit_state(uc);
                        return UC_ERR_WRITE_PROT;
                    }
                    /* The scheduler owns one private copy of the 16-byte
                     * stack bounds cell in every worker. Only this exact
                     * update can skip whole-view invalidation. */
                    if (!uc->congeal_stack_cell || address != uc->congeal_stack_cell ||
                        size != 16 || count) {
                        uc->congeal_map_generation++;
                        uc->congeal_text_generation++;
                    }
                    congeal_revoke_text(uc, address, size - count);
                }''')
    c += '''
/* Same inclusive endpoints and permissions as uc_mem_regions. Read the
 * ordered mapping table only during a synchronous host call. This can
 * run from an interrupt callback, unlike the parked worker-generation
 * query. No guest pointer, host pointer or iterator escapes the call.
 * Return the required row count without writing an undersized result. */
UNICORN_EXPORT
int congeal_regions_v1(uc_engine *uc, uint64_t start, uint64_t limit,
                       uint64_t *rows, unsigned capacity)
{
    if (!uc || !uc->init_done || uc->arch != UC_ARCH_ARM64 || !rows ||
        limit <= start || uc->snapshot_level || uc->memory_region_update_pending ||
        uc->mapped_block_count > INT_MAX || capacity > 4096)
        return -1;
    unsigned first = bsearch_mapped_blocks(uc, start);
    unsigned stop = bsearch_mapped_blocks(uc, limit - 1);
    if (stop < uc->mapped_block_count && uc->mapped_blocks[stop]->addr < limit)
        stop++;
    if (first > stop || stop > uc->mapped_block_count)
        return -1;
    unsigned count = stop - first;
    if (count > capacity)
        return count;
    for (unsigned i = 0; i < count; i++) {
        MemoryRegion *mr = uc->mapped_blocks[first + i];
        rows[3*i] = mr->addr;
        rows[3*i + 1] = mr->end - 1;
        rows[3*i + 2] = mr->perms;
    }
    return count;
}

// Shared views are only used by a trusted scheduler with the parent parked.
// Reject mixed permissions and partial regions. The host identifies any
// idle buffer allocations explicitly. No backing pointer is returned.
UNICORN_EXPORT
uint64_t congeal_generation_v1(uc_engine *uc)
{
    if (!uc || !uc->init_done || uc->arch != UC_ARCH_ARM64 ||
        uc->nested_level || uc->snapshot_level || uc->memory_region_update_pending)
        return 0;
    return uc->congeal_map_generation + 1;
}

/* A scheduler can predict whether its private views are warm while the
 * parent is still in a synchronous import. This is a hint only. Never use
 * it for synchronization, entering a worker or authorizing guest memory.
 * congeal_generation_v1 and uc_emu_start still require a parked parent. */
UNICORN_EXPORT
uint64_t congeal_generation_hint_v1(uc_engine *uc)
{
    if (!uc || !uc->init_done || uc->arch != UC_ARCH_ARM64 ||
        uc->nested_level > 1 || uc->congeal_shared_cpu ||
        uc->snapshot_level || uc->memory_region_update_pending)
        return 0;
    return uc->congeal_map_generation + 1;
}

/* Only transfer the access descriptor after a precise data abort. A
 * worker cannot allocate, alter the shared view or resume its own PC. */
UNICORN_EXPORT
unsigned congeal_touch_v1(uc_engine *uc, uint64_t *address)
{
    if (!uc || !address || !uc->congeal_shared_cpu || uc->nested_level ||
        !uc->congeal_touch)
        return 0;
    *address = uc->invalid_addr;
    return uc->congeal_touch;
}

UNICORN_EXPORT
int congeal_stack_cell_v1(uc_engine *uc, uint64_t address)
{
    if (!congeal_generation_v1(uc) || uc->congeal_shared_cpu ||
        address != UINT64_C(0x40000b000))
        return 0;
    MemoryRegion *mr = uc->memory_mapping(uc, address);
    if (!mr || mr->addr != UINT64_C(0x400000000) ||
        mr->end != UINT64_C(0x400010000) ||
        mr->perms != (UC_PROT_READ | UC_PROT_EXEC))
        return 0;
    uc->congeal_stack_cell = address;
    return 1;
}

/* Bounds data live on their own page in the private helper mapping.
 * Update only a stopped CPU. Never grant the guest write access to its
 * executable helper region or share this write between worker CPUs. */
UNICORN_EXPORT
int congeal_publish_bounds_v1(uc_engine *uc, uint64_t low, uint64_t high)
{
    const uint64_t gate = UINT64_C(0x400000000), cell = gate + 0xb000;
    if (!congeal_generation_v1(uc) || low >= high || (low | high) & 15 ||
        (uc->mode & UC_MODE_BIG_ENDIAN))
        return 0;
    MemoryRegion *mr = uc->memory_mapping(uc, cell);
    if (!mr || !mr->ram || !mr->enabled || !mr->readonly || mr->subpage ||
        mr->is_iommu || mr->uc != uc || mr->container != uc->system_memory ||
        mr->addr != gate || mr->end != gate + 65536 ||
        mr->perms != (UC_PROT_READ | UC_PROT_EXEC))
        return 0;
    RAMBlock *rb = mr->ram_block;
    if (!rb || rb->mr != mr || !rb->host || rb->used_length < 65536 ||
        (rb->flags & 1))
        return 0;
    for (unsigned i = 0; i < uc->congeal_rx_count; ++i)
        if (uc->congeal_rx[i].begin < cell + 16 && cell < uc->congeal_rx[i].end)
            return 0;
    /* Published dozens of times per frame. Only this stopped CPU owns
     * the backing. Use its physical page table to rule out cached code
     * before doing an address translation and full invalidation. */
    if (!uc->congeal_cell_translated ||
        uc->congeal_cell_translated(uc, rb->offset + 0xb000))
        uc->uc_invalidate_tb(uc, cell, 16);
    memcpy(rb->host + 0xb000, &low, 8);
    memcpy(rb->host + 0xb008, &high, 8);
    return 1;
}

UNICORN_EXPORT
int congeal_worker_v1(uc_engine *uc)
{
    if (!congeal_generation_v1(uc) || uc->mapped_block_count ||
        uc->congeal_started || uc->congeal_shared_cpu || !uc->cpu)
        return 0;
    uc->congeal_shared_cpu = true;
    return 1;
}


/* The canonical CPU may opt in before its first translation. This is
 * permanent: a private cache never mixes serial and MTTCG translations.
 * It does not by itself give other CPUs permission to start. */
UNICORN_EXPORT
int congeal_caller_v1(uc_engine *uc)
{
    if (!congeal_generation_v1(uc) || uc->congeal_shared_cpu ||
        uc->congeal_started || !uc->cpu)
        return 0;
    uc->congeal_parallel_caller = true;
    return 1;
}

/* A synchronous, scheduler-owned execution window. Assign the permission
 * only to the specific, already-synchronized private CPUs. All start before
 * the caller can edit the map. The owner joins them before any map edit,
 * nested emulation or host write to a protected range. No worker reads the
 * caller's mutable nested_level, mappings or hook state inside this window. */
UNICORN_EXPORT
int congeal_window_v1(uc_engine *parent, uc_engine **views, unsigned count,
                       void (*drain)(void *), void *cookie)
{
    if (!parent || !parent->congeal_parallel_caller || !views ||
        !count || count > 7 || !cookie)
        return 0;
    if (drain) {
        uint64_t generation = congeal_generation_v1(parent);
        if (!generation || parent->congeal_drain || parent->congeal_window)
            return 0;
        for (unsigned i = 0; i < count; ++i) {
            uc_engine *dst = views[i];
            if (!congeal_generation_v1(dst) || !dst->congeal_shared_cpu ||
                dst->congeal_parent != parent || dst->congeal_expected != generation ||
                dst->congeal_before_external || dst->congeal_window)
                return 0;
            for (unsigned j = 0; j < i; ++j)
                if (views[j] == dst)
                    return 0;
        }
        parent->congeal_drain = drain;
        parent->congeal_window = cookie;
        for (unsigned i = 0; i < count; ++i)
            views[i]->congeal_window = cookie;
    } else {
        if (parent->congeal_window != cookie || !parent->congeal_drain)
            return 0;
        for (unsigned i = 0; i < count; ++i)
            if (!views[i] || views[i]->congeal_parent != parent ||
                views[i]->congeal_window != cookie || views[i]->nested_level)
                return 0;
        parent->congeal_drain = NULL;
        parent->congeal_window = NULL;
        for (unsigned i = 0; i < count; ++i)
            views[i]->congeal_window = NULL;
    }
    return 1;
}

// All CPUs share a scheduler-owned word. Only the scheduler clears it
// between rounds, after joining every lane. While peers are running a
// spin hint is cheap. A stop or service trap wakes the other spinners.
UNICORN_EXPORT
int congeal_group_v1(uc_engine *uc, uint32_t *stop)
{
    if (!uc || !uc->congeal_shared_cpu || uc->nested_level || !stop)
        return 0;
    uc->congeal_group_end = stop;
    return 1;
}

// Return 1 on success. Return 0 for an ineligible parent or a change
// to any executable region. A failed refresh is never used for execution.
// Both CPUs are stopped throughout this operation.
static int congeal_owned_region(uc_engine *uc, MemoryRegion *mr,
                                const uint64_t *buffers, unsigned n, unsigned *used)
{
    if (!mr || !mr->ram || !mr->enabled || mr->subpage || mr->is_iommu ||
        mr->uc != uc || mr->container != uc->system_memory || mr->end <= mr->addr ||
        (mr->perms != UC_PROT_READ && mr->perms != (UC_PROT_READ | UC_PROT_EXEC) &&
         mr->perms != (UC_PROT_READ | UC_PROT_WRITE)) ||
        mr->readonly != !(mr->perms & UC_PROT_WRITE))
        return 0;
    RAMBlock *rb = mr->ram_block;
    if (!rb || rb->mr != mr || !rb->host ||
        rb->used_length < mr->end - mr->addr || ((uintptr_t)rb->host & 15))
        return 0;
    if (!(rb->flags & 1))
        return 1;
    // The only allowed preallocated ranges are complete, non-executable,
    // explicitly identified host buffers in increasing guest VA order.
    if (*used >= n || mr->perms != (UC_PROT_READ | UC_PROT_WRITE) ||
        rb->used_length != mr->end - mr->addr)
        return 0;
    const uint64_t *item = buffers + 3 * (*used)++;
    return item[0] == mr->addr && item[1] == rb->used_length &&
           item[2] == (uintptr_t)rb->host;
}

UNICORN_EXPORT
int congeal_sync_v2(uc_engine *dst, uc_engine *src, uint64_t generation,
                    uint64_t gate, const uint64_t *buffers, unsigned n)
{
    if (!generation || !congeal_generation_v1(dst) || n > 4096 || (n && !buffers) ||
        generation != congeal_generation_v1(src) ||
        !dst->congeal_shared_cpu || src->congeal_shared_cpu ||
        src->mapped_block_count > 4096 || !gate ||
        (dst->congeal_parent && (dst->congeal_parent != src ||
         dst->congeal_parent_text_generation != src->congeal_text_generation)))
        return 0;
    // No address-space translations on the parent. Even a lookup can
    // modify the dispatch MRU entry. Its sorted map and all RAM owners
    // stay frozen until the last private refresh has joined.
    MemoryRegion *stubs = NULL;
    MemoryRegion *private_stubs = dst->memory_mapping(dst, gate);
    if (!private_stubs || private_stubs->addr != gate || private_stubs->end - gate != 65536 ||
        private_stubs->perms != (UC_PROT_READ | UC_PROT_EXEC))
        return 0;
    unsigned mapped = 0, used = 0;
    for (unsigned i = 0; i < src->mapped_block_count; ++i) {
        MemoryRegion *mr = src->mapped_blocks[i];
        // Reserved tails and guard pages must stay inaccessible. Do
        // not put their backing addresses in any worker's RAM view.
        if (mr && !mr->perms)
            continue;
        if (!congeal_owned_region(src, mr, buffers, n, &used))
            return 0;
        if (mr->addr == gate)
            stubs = mr;
        ++mapped;
    }
    if (used != n || !stubs || stubs->end != private_stubs->end ||
        stubs->perms != private_stubs->perms)
        return 0;
    /* Both arrays are sorted by guest address. Unmap in descending
     * order so removing a row cannot shift any unvisited row. A guard
     * still participates in the merge but never contributes a mapping.
     * Every accessible source range has already passed the checks above. */
    unsigned cursor = src->mapped_block_count;
    for (unsigned i = dst->mapped_block_count; i-- > 0;) {
        MemoryRegion *old = dst->mapped_blocks[i];
        if (old == private_stubs)
            continue;
        while (cursor && src->mapped_blocks[cursor - 1]->addr > old->addr)
            --cursor;
        MemoryRegion *mr = cursor ? src->mapped_blocks[cursor - 1] : NULL;
        if (mr && old->addr == mr->addr && old->end == mr->end &&
            old->perms == mr->perms && old->ram_block &&
            (old->ram_block->flags & 1) && old->ram_block->host == mr->ram_block->host)
            continue;
        if ((old->perms & UC_PROT_EXEC) ||
            uc_mem_unmap(dst, old->addr, old->end - old->addr) != UC_ERR_OK)
            return 0;
    }
    /* Remaining rows are an exact subset. Insert in ascending order.
     * uc_mem_map_ptr may replace mapped_blocks, so retain no iterator
     * or pointer into that array across a call. */
    cursor = 0;
    for (unsigned i = 0; i < src->mapped_block_count; ++i) {
        MemoryRegion *mr = src->mapped_blocks[i];
        if (!mr->perms)
            continue;
        if (cursor < dst->mapped_block_count &&
            dst->mapped_blocks[cursor]->addr == mr->addr) {
            ++cursor;
            continue;
        }
        if (uc_mem_map_ptr(dst, mr->addr, mr->end - mr->addr,
                           mr->perms, mr->ram_block->host) != UC_ERR_OK)
            return 0;
        ++cursor;
    }
    dst->congeal_parent = src;
    dst->congeal_parent_text_generation = src->congeal_text_generation;
    /* Only the parent has the authoritative RAM ownership tags. Keep a
     * conservative envelope of the validated external rows, including any
     * holes. A stale view cannot execute after a parent mapping edit. */
    dst->congeal_external_lo = n ? buffers[0] : UINT64_MAX;
    dst->congeal_external_hi = n ? buffers[3*n-3] + buffers[3*n-2] : 0;
    dst->congeal_expected = generation;
    return dst->mapped_block_count == mapped;
}

/* Only this entry point promises read-only access to a parked parent.
 * Older engines may mutate a parent dispatch cache in congeal_sync_v2.
 * Never parallelize first registration or a foreign worker. */
UNICORN_EXPORT
int congeal_refresh_v1(uc_engine *dst, uc_engine *src, uint64_t generation,
                        uint64_t gate, const uint64_t *buffers, unsigned n)
{
    if (!dst || !src || dst->congeal_parent != src || dst->congeal_before_external)
        return 0;
    return congeal_sync_v2(dst, src, generation, gate, buffers, n);
}

/* Install a one-shot barrier on a parked worker only. The scheduler owns
 * the cookie until all lanes have joined. Drop any previously authorized
 * TLB entries, including vector pair fast paths, before execution. */
UNICORN_EXPORT
int congeal_wait_guard_v1(uc_engine *uc, void (*before)(void *), void *cookie)
{
    if (!congeal_generation_v1(uc) || !uc->congeal_shared_cpu ||
        !uc->congeal_parent || (!!before != !!cookie))
        return 0;
    if (before && (uc->congeal_before_external ||
                   uc->congeal_expected != congeal_generation_v1(uc->congeal_parent)))
        return 0;
    if (before && uc->congeal_external_hi)
        uc->tcg_flush_tlb(uc);
    uc->congeal_before_external = before;
    uc->congeal_external_cookie = cookie;
    return 1;
}

/* A fresh private CPU can use the same tracked direct edges as its
 * parent. Register guest ranges only. Never copy a TB or host code
 * pointer. Any subsequent edit to executable memory changes the parent's
 * generation and forces the scheduler to discard the entire view. */
UNICORN_EXPORT
unsigned congeal_worker_text_v1(uc_engine *dst)
{
    if (!congeal_generation_v1(dst) || !dst->congeal_shared_cpu ||
        dst->congeal_started || dst->congeal_rx_count)
        return 0;
    uc_engine *src = dst->congeal_parent;
    if (!src || !dst->congeal_expected ||
        dst->congeal_expected != congeal_generation_v1(src) ||
        dst->congeal_parent_text_generation != src->congeal_text_generation ||
        dst->target_page_align != src->target_page_align)
        return 0;
    for (unsigned i = 0; i < src->congeal_rx_count; ++i) {
        uint64_t base = src->congeal_rx[i].begin, end = src->congeal_rx[i].end;
        MemoryRegion *mr = src->memory_mapping(src, base);
        MemoryRegion *view = dst->memory_mapping(dst, base);
        if (!mr || !view || mr->addr != base || mr->end != end ||
            view->addr != base || view->end != end || !mr->readonly || !view->readonly ||
            mr->perms != (UC_PROT_READ | UC_PROT_EXEC) || view->perms != mr->perms ||
            !mr->ram_block || !view->ram_block || (mr->ram_block->flags & 1) ||
            !(view->ram_block->flags & 1) || mr->ram_block->host != view->ram_block->host)
            continue;
        dst->congeal_rx[dst->congeal_rx_count++] = src->congeal_rx[i];
    }
    return dst->congeal_rx_count;
}

UNICORN_EXPORT
int congeal_sync_v1(uc_engine *dst, uc_engine *src,
                    uint64_t generation, uint64_t gate)
{
    return congeal_sync_v2(dst, src, generation, gate, NULL, 0);
}
'''
    # Never lend backing storage across changes to map membership,
    # protection, or code. Ordinary RAM stores remain concurrent.
    for name in ('uc_mem_map', 'uc_mem_map_ptr', 'uc_mmio_map', 'uc_mem_unmap', 'uc_mem_protect'):
        pos = c.index('{', c.index('uc_err ' + name + '(')) + 1
        c = c[:pos] + '''
    if (uc->congeal_drain)
        uc->congeal_drain(uc->congeal_window);''' + c[pos:]
    pos = c.index('            uint32_t operms = mr->perms;', c.index('uc_err uc_mem_write('))
    c = c[:pos] + '''            if (uc->congeal_drain && !(mr->perms & UC_PROT_WRITE))
                uc->congeal_drain(uc->congeal_window);
''' + c[pos:]
    # Every block on this fresh engine uses MTTCG atomics and barriers.
    # The translation cache key remains private to that engine. Preserve
    # standard flags on entry to lookup and publication.
    code = root/'qemu/accel/tcg/translate-all.c'
    src = read(code, 'd9e5abf75d9305ff96f50f8626f956893aba6c1c1b6b9a1bc365481a0015c19a')
    anchor = '    gen_intermediate_code(cpu, tb, max_insns);'
    if src.count(anchor) != 1:
        raise SystemExit('unexpected shared CPU translation entry')
    src = src.replace(anchor, '''    if (cpu->uc->congeal_shared_cpu || cpu->uc->congeal_parallel_caller) {
        tcg_ctx->tb_cflags |= CF_PARALLEL;
    }
    gen_intermediate_code(cpu, tb, max_insns);''')
    # The cell is guest-readable data on an RX page. A guest can also
    # branch into that page. Consult the live page descriptor, including
    # second-page links, on each switch instead of caching a negative hit.
    anchor = '    uc->uc_invalidate_tb = uc_invalidate_tb;'
    entry = 'static void uc_invalidate_tb(struct uc_struct *uc, uint64_t start_addr, size_t len)'
    if src.count(anchor) != 1 or src.count(entry) != 1:
        raise SystemExit('unexpected private stack cache hook')
    src = src.replace(anchor, anchor + '\n    uc->congeal_cell_translated = congeal_cell_translated;')
    src = src.replace(entry, '''static bool congeal_cell_translated(struct uc_struct *uc, uint64_t address)
{
    if ((address & ~TARGET_PAGE_MASK) > TARGET_PAGE_SIZE - 16)
        return true;
    PageDesc *page = page_find(uc, address >> TARGET_PAGE_BITS);
    return page && page->first_tb != (uintptr_t)NULL;
}

''' + entry)
    src = mark_jump_publication(src, 2)
    code.write_text(src, encoding='utf-8', newline='\n')
    h += '''
#ifndef CONGEAL_EXTERNAL_BARRIER
#define CONGEAL_EXTERNAL_BARRIER
/* Called before caching a physical page, an atomic span, or borrowing
 * RAM in the native import bridge. Host callback only, no guest code. */
static inline void congeal_wait_external(struct uc_struct *uc, uint64_t address)
{
    if (uc->congeal_before_external && address >= uc->congeal_external_lo &&
        address < uc->congeal_external_hi) {
        uc->congeal_before_external(uc->congeal_external_cookie);
        uc->congeal_before_external = NULL;
    }
}
#endif
'''
    for path, content in ((header, h), (api, c), (loop, t)):
        path.write_text(content, encoding='utf-8', newline='\n')


def patch(root):
    translator, helpers = root/'translate-a64.c', root/'vec_helper.c'
    t = read(translator, '17d80312d69481116ba0137364037f7167e17f58104f6a7ed42799f63a4fb7b5')
    v = read(helpers, '5e9b7f836e5c660aad2d24a13ec49bc72bac130af5c115eb7be99766b2c8d9d4')
    header = root/'helper.h'
    h = read(header, '2b467d81360e4041c5094d604206bebfd648d9888eb2faa74b33391a818f8c03')
    scalar = root/'vfp_helper.c'
    f = read(scalar, 'c390e7792a43b88191c63f6bbd82411f098a2657c54680ef9c9b4d23070500ae')
    compare = root/'helper-a64.c'
    c = read(compare, '735a5ae9825c7f3a4afe6c5af06398c3c51a7438a80795d9cb7bb9e3f7322d39')
    a64 = root/'helper-a64.h'
    a = read(a64, '69a30c88ab02eb583f95ef9dd849e64f9b6629083890dda3e453eb79843c3837')
    context = root/'translate.h'
    ctx = read(context, 'c5ebcd1fb7c4749047ee9f327c9badf1190beddf8c1bcaa87c3c6801dd55ec18')
    ctx = ctx.replace('    TCGOp *insn_start;', '''    TCGOp *insn_start;
    TCGOp *congeal_data, *congeal_end, *congeal_sum_call;
    TCGOp *congeal_pair, *congeal_pair_end, *congeal_pair_call;
    TCGOp *congeal_quad, *congeal_quad_end, *congeal_quad_call;
    TCGOp *congeal_reduce_data, *congeal_reduce_tail;
    TCGOp *congeal_half_call;
    TCGOp *congeal_mul_start, *congeal_mul_end;
    uint32_t congeal_mul_code;
    target_ulong congeal_mul_pc;
    target_ulong congeal_widen_pc;
    int congeal_widen_reg;
    uint32_t congeal_half_code;
    uint32_t congeal_sum_code;''')
    t = insert(t, 'aarch64_tr_init_disas_context', '    dc->aarch64 = 1;', '''
    dc->congeal_data = dc->congeal_end = NULL;
    dc->congeal_pair = dc->congeal_pair_end = dc->congeal_pair_call = NULL;
    dc->congeal_quad = dc->congeal_quad_end = dc->congeal_quad_call = NULL;
    dc->congeal_sum_call = NULL;
    dc->congeal_half_call = NULL;
    dc->congeal_mul_start = dc->congeal_mul_end = NULL;
    dc->congeal_widen_reg = -1;
    dc->congeal_reduce_data = dc->congeal_reduce_tail = NULL;''')
    if ctx.count('congeal_end') != 1:
        raise SystemExit('unexpected translation context layout')

    # A canonical timed import can fuse SVC with RET. On a miss the
    # original exception machinery observes the same next PC and syndrome.
    op_helper = root/'op_helper.c'
    op = read(op_helper, '7034de6c7f50181b33604e91dbbb42b07a5de3169c70bc585c3250a34dc3219c')
    # Use QEMU's tracked, patchable direct edges only for a registered
    # flat Mach-O segment in the launcher's ordinary ARM64 user mode.
    anchor = '    /* Only link tbs from inside the same guest page */'
    if t.count(anchor) != 1:
        raise SystemExit('unexpected ARM64 direct-link decision')
    t = t.replace(anchor, '''    if (uc->congeal_rx_count && !uc->snapshot_level && !uc->emu_count &&
        !uc->use_exits && uc->nested_level == 1 && !HOOK_EXISTS(uc, UC_HOOK_CODE) &&
        !HOOK_EXISTS(uc, UC_HOOK_EDGE_GENERATED) && !HOOK_EXISTS(uc, UC_HOOK_TLB_FILL) &&
        (s->base.tb->pc & TARGET_PAGE_MASK) != (dest & TARGET_PAGE_MASK)) {
        uint64_t source = s->base.tb->pc;
        for (unsigned i = 0; i < uc->congeal_rx_count; ++i) {
            uint64_t start = uc->congeal_rx[i].begin, end = uc->congeal_rx[i].end;
            if (source >= start && source < end)
                return dest >= start && dest < end;
        }
    }

''' + anchor)
    # A direct cross-page branch has a constant destination. Cache only its
    # bucket number. The table entry itself must be reloaded after every
    # branch since a write, remap or eviction may have invalidated the TB.
    t = t.replace('#include "exec/gen-icount.h"', '''#include "exec/gen-icount.h"
#include "exec/tb-hash.h"''')
    anchor = '            tcg_gen_lookup_and_goto_ptr(tcg_ctx);'
    start = t.index('static inline void gen_goto_tb(')
    stop = t.index('void unallocated_encoding', start)
    if t.count(anchor, start, stop) != 1:
        raise SystemExit('unexpected fixed branch fallback')
    at = t.index(anchor, start, stop)
    t = t[:at] + '''#if TCG_TARGET_HAS_goto_ptr && !defined(CONFIG_DEBUG_TCG)
            TCGv_ptr target = tcg_temp_new_ptr(tcg_ctx);
            TCGv_i32 bucket = tcg_const_i32(tcg_ctx, tb_jmp_cache_hash_func(s->uc, dest));
            gen_helper_congeal_fixed_target(tcg_ctx, target, tcg_ctx->cpu_env, bucket);
            tcg_gen_op1i(tcg_ctx, INDEX_op_goto_ptr, tcgv_ptr_arg(tcg_ctx, target));
            tcg_temp_free_i32(tcg_ctx, bucket);
            tcg_temp_free_ptr(tcg_ctx, target);
#else
            tcg_gen_lookup_and_goto_ptr(tcg_ctx);
#endif''' + t[at+len(anchor):]
    h += '\nDEF_HELPER_FLAGS_2(congeal_fixed_target, TCG_CALL_NO_WG_SE, ptr, env, i32)\n'
    # For a fixed 1 KiB page configuration, the word hash needs only the
    # live target PC. Decide that configuration once when translating the
    # branch. A key mismatch or uncommon CPU state uses the full lookup.
    anchor = '        case DISAS_JUMP:\n            tcg_gen_lookup_and_goto_ptr(tcg_ctx);'
    if t.count(anchor) != 1:
        raise SystemExit('unexpected dynamic branch fallback')
    t = t.replace(anchor, '''        case DISAS_JUMP:
#if TCG_TARGET_HAS_goto_ptr && !defined(CONFIG_DEBUG_TCG) && TB_JMP_CACHE_BITS == 16
            if (dc->uc->init_target_page->bits == 10) {
                TCGv_ptr target = tcg_temp_new_ptr(tcg_ctx);
                gen_helper_congeal_dynamic_target(tcg_ctx, target, tcg_ctx->cpu_env);
                tcg_gen_op1i(tcg_ctx, INDEX_op_goto_ptr, tcgv_ptr_arg(tcg_ctx, target));
                tcg_temp_free_ptr(tcg_ctx, target);
                break;
            }
#endif
            tcg_gen_lookup_and_goto_ptr(tcg_ctx);''')
    h += 'DEF_HELPER_FLAGS_1(congeal_dynamic_target, TCG_CALL_NO_WG_SE, ptr, env)\n'
    op += '''
#include <uc_priv.h>
#include "exec/tb-lookup.h"

static inline void *congeal_cached_target(CPUARMState *env, uint32_t bucket, uint32_t flags)
{
    CPUState *cpu = env_cpu(env);
    TranslationBlock *tb = cpu->tb_jmp_cache[bucket];
    const uint32_t state = R_TBFLAG_ANY_AARCH64_STATE_MASK | R_TBFLAG_ANY_SS_ACTIVE_MASK;
    if (likely(tb && tb->pc == env->pc && tb->cs_base == 0 &&
               (flags & state) == R_TBFLAG_ANY_AARCH64_STATE_MASK && tb->flags == flags &&
               tb->trace_vcpu_dstate == *cpu->trace_dstate &&
               (tb_cflags(tb) & (CF_HASH_MASK | CF_INVALID)) ==
                 ((curr_cflags() & ~CF_CLUSTER_MASK) |
                  ((uint32_t)cpu->cluster_index << CF_CLUSTER_SHIFT)))) {
        return tb->tc.ptr;
    }
    return HELPER(lookup_tb_ptr)(env);
}

/* Keep hot jump lookups aligned independently of the other helpers. */
__attribute__((aligned(64)))
void *HELPER(congeal_fixed_target)(CPUARMState *env, uint32_t bucket)
{
    uint32_t flags = env->hflags;
    if (unlikely(env->btype || FIELD_EX32(flags, TBFLAG_A64, BTYPE))) {
        return HELPER(lookup_tb_ptr)(env);
    }
    return congeal_cached_target(env, bucket, flags);
}

__attribute__((aligned(64)))
void *HELPER(congeal_dynamic_target)(CPUARMState *env)
{
    uint32_t flags = env->hflags;
    if (unlikely(env->btype || FIELD_EX32(flags, TBFLAG_A64, BTYPE)) &&
        cpu_isar_feature(aa64_bti, env_archcpu(env))) {
        FIELD_DP32(flags, TBFLAG_A64, BTYPE, env->btype, flags);
    }
    return congeal_cached_target(env, congeal_word_bucket(env->pc), flags);
}

/* The synchronous import uses physical uc_mem_read/write. Resolve that
 * same address space anew for every transfer. Do not fill a guest TLB,
 * trigger an I/O callback, or expose a pointer to the mapped RAM. */
MemoryRegion *congeal_direct_region_aarch64(struct uc_struct *, hwaddr, hwaddr, bool);

static inline uint8_t *congeal_ram_span(struct uc_struct *uc, uint64_t addr,
                                         hwaddr bytes, bool vector_read, bool literal)
{
    MemoryRegion *mr = congeal_direct_region_aarch64(uc, addr, bytes, vector_read);
    if (!mr || !mr->ram || !mr->enabled || mr->subpage ||
        mr->is_iommu || mr->container != uc->system_memory || addr < mr->addr ||
        (mr->readonly ? (!vector_read || (mr->perms != UC_PROT_READ &&
                       !(literal && mr->perms == (UC_PROT_READ | UC_PROT_EXEC))))
                      : mr->perms != (UC_PROT_READ | UC_PROT_WRITE))) {
        return NULL;
    }
    hwaddr offset = addr - mr->addr;
    RAMBlock *ram = mr->ram_block;
    if (!ram || !ram->host || ram->mr != mr ||
        ((ram->flags & RAM_PREALLOC) && !uc->congeal_shared_cpu) ||
        offset >= ram->used_length || bytes > ram->used_length - offset) {
        return NULL;
    }
    congeal_wait_external(uc, addr);
    return (uint8_t *)ram->host + offset;
}

static inline uint8_t *congeal_ram(struct uc_struct *uc, uint64_t addr, hwaddr bytes)
{
    return congeal_ram_span(uc, addr, bytes, false, false);
}

static int congeal_access(void *opaque, uint64_t addr, uint64_t *words,
                          uint32_t count, int write)
{
    struct uc_struct *uc = opaque;
    if (uc->snapshot_level || uc->no_exit_request ||
        HOOK_EXISTS(uc, UC_HOOK_TLB_FILL) || HOOK_EXISTS(uc, UC_HOOK_MEM_READ) ||
        HOOK_EXISTS(uc, UC_HOOK_MEM_WRITE) || HOOK_EXISTS(uc, UC_HOOK_MEM_READ_AFTER)) {
        return 0;
    }
    /* The public memory API can change mappings from an interrupt hook.
     * Check the current generation on every hit. Cache only exact, aligned
     * 8-byte reads of ordinary memory, never a guest-supplied host pointer.
     * Retain all original permission and hook checks on the slow path. */
    if (!write && count == 1 && !(addr & 7) && addr && !uc->memory_region_update_pending &&
        !uc->congeal_shared_cpu && !(uc->context_content & UC_CTL_CONTEXT_MEMORY) &&
        (addr & uc->target_page_align) + 8 <= uc->target_page_size) {
        unsigned key = ((addr >> 3) ^ (addr >> 11)) & 15;
        struct congeal_read_word *word = &uc->congeal_words[key];
        if (likely(word->guest == addr && word->generation == uc->congeal_map_generation)) {
            memcpy(words, word->host, 8);
            return 1;
        }
        uint8_t *value = congeal_ram(uc, addr, 8);
        if (!value)
            return 0;
        word->generation = uc->congeal_map_generation;
        word->guest = addr;
        word->host = value;
        memcpy(words, value, 8);
        return 1;
    }
    /* A pattern may reside in a Mach-O text segment. Never treat this
     * as a vector operation or allow an executable destination. */
    if (!write && count == 0x60010u) {
        uint8_t *src = congeal_ram_span(uc, addr, 16, true, true);
        if (!src)
            return 0;
        memcpy(words, src, 16);
        return 1;
    }
    /* One transition of the aligned Darwin lock word. The scheduler
     * holds the parent parked. A stale value cannot change guest RAM. */
    if (write && count == 0x70004u) {
        if (!uc->congeal_shared_cpu || !addr || (addr & 3) || *words > 1)
            return 0;
        uint8_t *p = congeal_ram(uc, addr, 4);
        if (!p || ((uintptr_t)p & 3))
            return 0;
        uint32_t expected = (uint32_t)*words;
        return __atomic_compare_exchange_n((uint32_t *)p, &expected, expected ^ 1u,
                                            false, __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST);
    }
    /* Read only from an ordinary, live guest mapping. Immutable text and
     * constants can hold format strings, but never accept borrowed RAM,
     * an incomplete section, MMIO or a cross-region scan. Each read is
     * bounded by the region, the allocation and the host scratch size. */
    if (!write && count == 0x50080u) {
        uint64_t n = MIN(128u, uc->target_page_size - (addr & uc->target_page_align));
        MemoryRegion *mr = congeal_direct_region_aarch64(uc, addr, n, true);
        if (uc->congeal_shared_cpu || !mr || !mr->ram || !mr->enabled ||
            mr->subpage || mr->is_iommu || mr->container != uc->system_memory ||
            !(mr->perms & UC_PROT_READ) || addr < mr->addr || addr >= mr->end)
            return 0;
        RAMBlock *ram = mr->ram_block;
        uint64_t offset = addr - mr->addr;
        if (!ram || !ram->host || ram->mr != mr || (ram->flags & RAM_PREALLOC) ||
            offset >= ram->used_length || n > ram->used_length - offset || n > mr->end - addr)
            return 0;
        const uint8_t *p = (const uint8_t *)ram->host + offset;
        const uint8_t *end = memchr(p, 0, n);
        if (!end)
            return 0;
        memcpy(words, p, end - p + 1);
        return 1;
    }
    /* Older engines reject both extensions before touching memory. For
     * an arena move, validate BOTH complete spans in owned RW RAM before
     * writing. Neither mapping nor a host pointer escapes this helper. */
    if (write && count == UINT32_MAX - 1) {
        uint64_t src = words[0], n = words[1];
        if (!n || n > (1u << 20)) {
            return 0;
        }
        uint8_t *out = congeal_ram(uc, addr, n);
        uint8_t *in = src ? congeal_ram(uc, src, n) : NULL;
        if (!out || (src && !in)) {
            return 0;
        }
        if (in) {
            memmove(out, in, n);
        } else {
            memset(out, 0, n);
        }
        return 1;
    }
    /* Short byte strings never widen or align either end. Keep distinct
     * tags so an older engine rejects byte writes before touching memory.
     * The destination must be a single ordinary, non-executable RW span. */
    unsigned tag = write ? 0x20000u : 0x10000u;
    bool raw = count > tag && count <= tag + 128;
    /* The ordinary byte API stays limited to 128 bytes. This separate
     * tag is emitted only by a vector handler with 16 KiB of scratch
     * storage per operand. No write is split into smaller transfers. */
    unsigned vector_tag = write ? 0x40000u : 0x30000u;
    if (count > vector_tag && count <= vector_tag + 16384 &&
        !(count & 3u) && !(addr & 3u)) {
        tag = vector_tag;
        raw = true;
    }
    bool narrow = count == UINT32_MAX;
    hwaddr bytes = raw ? count - tag : narrow ? 4u : 8u * count;
    if ((!narrow && !raw && (!count || count > 32 || (write && count != 1))) ||
        (!raw && ((addr & (narrow ? 3 : 7)) ||
                  (addr & uc->target_page_align) + bytes > uc->target_page_size))) {
        return 0;
    }
    /* Read-only weights are legal vector inputs. Keep the short string,
     * scalar and write paths restricted to read/write mappings. */
    uint8_t *p = congeal_ram_span(uc, addr, bytes, !write && raw && tag == 0x30000u, false);
    if (!p) {
        return 0;
    }
    /* Single-word reads dominate thread-local and ARC accesses. Let the
     * compiler use a scalar copy for these, even across unaligned raw data. */
    if (bytes == 8) {
        if (write) {
            memcpy(p, words, 8);
        } else {
            memcpy(words, p, 8);
        }
    } else if (bytes == 4) {
        if (write) {
            memcpy(p, words, 4);
        } else {
            memcpy(words, p, 4);
        }
    } else if (write) {
        memcpy(p, words, bytes);
    } else {
        memcpy(words, p, bytes);
    }
    return 1;
}

void HELPER(congeal_import)(CPUARMState *env, uint32_t syndrome, uint32_t target_el)
{
    struct uc_struct *uc = env->uc;
    struct list_item *item = uc->hook[UC_HOOK_INTR_IDX].head;
    struct hook *hk = item && !item->next ? item->data : NULL;
    CPUState *cpu = env_cpu(env);
    if (hk && hk->congeal_import && !hk->to_delete && uc->nested_level == 1 &&
        !uc->emu_count && !uc->stop_request && !cpu_loop_exit_requested(cpu) &&
        !HOOK_EXISTS(uc, UC_HOOK_CODE) && !HOOK_EXISTS(uc, UC_HOOK_EDGE_GENERATED) &&
        !HOOK_EXISTS(uc, UC_HOOK_TCG_OPCODE)) {
        uint64_t offset = env->pc - 4 - hk->congeal_base;
        if (!(offset & 7) && (offset >> 3) < hk->congeal_count) {
            uint32_t index = offset >> 3;
            unsigned mask = hk->congeal_routes ? hk->congeal_routes[index] : 7;
            if (((mask & 1) && hk->congeal_import(hk->user_data, index, env->xregs)) ||
                ((mask & 2) && hk->congeal_data &&
                 hk->congeal_data(hk->user_data, index, env->xregs, uc, congeal_access)) ||
                ((mask & 4) && hk->congeal_fp &&
                 hk->congeal_fp(hk->user_data, index, env->xregs[0],
                                &env->vfp.zregs[0].d[0], &env->vfp.zregs[1].d[0]))) {
                /* A cached two-instruction stub can outlive the original
                 * until address. Stop at the RET without replaying the SVC. */
                if (unlikely(uc_addr_is_exit(uc, env->pc))) {
                    uc_emu_stop(uc);
                    cpu_loop_exit(cpu);
                }
                return;
            }
        }
    }
    /* Only a miss needs the architectural syndrome and exception routing. */
    cpu_loop_exit(do_raise_exception(env, EXCP_SWI, syndrome, target_el));
}
'''
    h += '\nDEF_HELPER_3(congeal_import, void, env, i32, i32)\n'
    h += 'DEF_HELPER_2(congeal_yield, void, env, i32)\n'
    # Only the scheduling hint YIELD. WFE, WFI, barriers and exclusive
    # operations retain their existing translations. The PC is already at
    # the next instruction when returning to the guest thread scheduler.
    op += '''
void HELPER(congeal_yield)(CPUARMState *env, uint32_t parallel)
{
    struct uc_struct *uc = env->uc;
    struct list_item *item = uc->hook[UC_HOOK_BLOCK_IDX].head;
    struct hook *hk = item && !item->next ? item->data : NULL;
    if (hk && hk->congeal_yield && !hk->to_delete && uc->nested_level == 1 &&
        !uc->emu_count && !uc->stop_request && !HOOK_EXISTS(uc, UC_HOOK_CODE) &&
        !HOOK_EXISTS(uc, UC_HOOK_EDGE_GENERATED) && !HOOK_EXISTS(uc, UC_HOOK_TCG_OPCODE) &&
        hk->congeal_yield[0]) {
        if (uc->congeal_group_end &&
            !__atomic_load_n(uc->congeal_group_end, __ATOMIC_ACQUIRE))
            return;
        if (!--hk->congeal_yield[0]) {
            hk->congeal_yield[1]++;
            uc_emu_stop(uc);
            cpu_loop_exit(env_cpu(env));
        }
        return;
    }
    if (!parallel) {
        HELPER(yield)(env);
    }
}
'''
    anchor = '    case 1: // 0b00001: /* YIELD */'
    if t.count(anchor) != 1:
        raise SystemExit('unexpected AArch64 YIELD layout')
    t = t.replace(anchor, anchor + '''
        if (!s->base.singlestep_enabled && !s->ss_active) {
            struct list_item *item = s->uc->hook[UC_HOOK_BLOCK_IDX].head;
            struct hook *hk = item && !item->next ? item->data : NULL;
            if (hk && hk->congeal_yield && !hk->to_delete) {
                TCGv_i32 parallel = tcg_const_i32(tcg_ctx, !!(tb_cflags(s->base.tb) & CF_PARALLEL));
                gen_a64_set_pc_im(tcg_ctx, s->base.pc_next);
                gen_helper_congeal_yield(tcg_ctx, tcg_ctx->cpu_env, parallel);
                tcg_temp_free_i32(tcg_ctx, parallel);
                gen_goto_tb(s, 0, s->base.pc_next);
                break;
            }
        }''')
    # Only the timed engine can join a standard import and its return.
    # Decode the RET normally so the TB covers both instructions for
    # invalidation. Single stepping, debug hooks and nonstandard stubs keep
    # the original block boundary. A failed import never reaches the RET.
    anchor = 'static void disas_exc(DisasContext *s, uint32_t insn)'
    if t.count(anchor) != 1:
        raise SystemExit('unexpected AArch64 exception decoder')
    t = t.replace(anchor, '''static bool congeal_import_return(DisasContext *s)
{
    struct uc_struct *uc = s->uc;
    struct list_item *item = uc->hook[UC_HOOK_BLOCK_IDX].head;
    struct hook *clock = item && !item->next ? item->data : NULL;
    uint64_t pc = s->base.pc_next;
    if (!clock || !clock->congeal_blocks || clock->to_delete ||
        s->base.num_insns >= s->base.max_insns || s->pc_curr != s->base.pc_first ||
        (pc & TARGET_PAGE_MASK) != (s->pc_curr & TARGET_PAGE_MASK) ||
        uc->nested_level != 1 || uc->emu_count || uc->use_exits || uc->snapshot_level ||
        uc_addr_is_exit(uc, pc) || HOOK_EXISTS(uc, UC_HOOK_CODE) ||
        HOOK_EXISTS(uc, UC_HOOK_EDGE_GENERATED) || HOOK_EXISTS(uc, UC_HOOK_TCG_OPCODE) ||
        HOOK_EXISTS(uc, UC_HOOK_TLB_FILL) || tcg_uc_has_hookmem(uc->tcg_ctx))
        return false;
    MemoryRegion *mr = uc->memory_mapping(uc, s->pc_curr);
    return mr && mr->ram && mr->readonly && mr->container == uc->system_memory &&
           mr->perms == (UC_PROT_READ | UC_PROT_EXEC) && mr->end >= pc + 4 &&
           arm_ldl_code(uc->cpu->env_ptr, pc, s->sctlr_b) == 0xd65f03c0;
}

''' + anchor)
    anchor = '            gen_exception_insn(s, s->base.pc_next, EXCP_SWI,'
    if t.count(anchor) != 1:
        raise SystemExit('unexpected AArch64 SVC layout')
    t = t.replace(anchor, '''            if (imm16 == 0x81 && !s->base.singlestep_enabled && !s->ss_active) {
                struct list_item *item = s->uc->hook[UC_HOOK_INTR_IDX].head;
                struct hook *hk = item && !item->next ? item->data : NULL;
                if (hk && hk->congeal_import && !hk->to_delete &&
                    s->pc_curr - hk->congeal_base < 8 * hk->congeal_count &&
                    !((s->pc_curr - hk->congeal_base) & 7)) {
                    gen_a64_set_pc_im(tcg_ctx, s->base.pc_next);
                    TCGv_i32 syn = tcg_const_i32(tcg_ctx, syn_aa64_svc(imm16));
                    TCGv_i32 el = tcg_const_i32(tcg_ctx, default_exception_el(s));
                    gen_helper_congeal_import(tcg_ctx, tcg_ctx->cpu_env, syn, el);
                    tcg_temp_free_i32(tcg_ctx, syn);
                    tcg_temp_free_i32(tcg_ctx, el);
                    if (!congeal_import_return(s))
                        gen_goto_tb(s, 0, s->base.pc_next);
                    break;
                }
            }
''' + anchor)
    t = t.replace('} else if (tb_cflags(s->base.tb) & CF_PARALLEL) {',
                  '} else if ((tb_cflags(s->base.tb) & CF_PARALLEL) || s->uc->congeal_shared_cpu || s->uc->congeal_parallel_caller) {')
    op_helper.write_text(op, encoding='utf-8', newline='\n')

    # LDR B/H writes a zero-extended value. Keep the memory operation,
    # permission checks, writeback and instruction boundary intact.
    t = insert(t, 'do_fp_ld', '    clear_vec_high(s, true, destidx);', '''
    if (size <= MO_16 && s->be_data == MO_LE && !s->base.singlestep_enabled &&
        !s->ss_active && !HOOK_EXISTS(s->uc, UC_HOOK_CODE) &&
        !HOOK_EXISTS(s->uc, UC_HOOK_TCG_OPCODE) && !tcg_uc_has_hookmem(tcg_ctx) &&
        !HOOK_EXISTS(s->uc, UC_HOOK_TLB_FILL)) {
        s->congeal_widen_pc = s->pc_curr;
        s->congeal_widen_reg = destidx;
    }''')
    t = insert(t, 'handle_simd_intfp_conv', '    TCGv_ptr tcg_fpst = get_fpstatus_ptr(tcg_ctx, size == MO_16);',
               '''    if (elements == 1 && size == MO_32 && !fracbits &&
        rn == s->congeal_widen_reg && s->pc_curr == s->congeal_widen_pc + 4 &&
        tcg_last_op(tcg_ctx) == s->insn_start && tcg_op_supported(INDEX_op_congeal_widen_vec)) {
        TCGv_i32 input = read_fp_sreg(s, rn);
        TCGv_vec output = tcg_temp_new_vec(tcg_ctx, TCG_TYPE_V128);
        vec_gen_2(tcg_ctx, INDEX_op_congeal_widen_vec, TCG_TYPE_V128, MO_32,
                  tcgv_vec_arg(tcg_ctx, output), tcgv_i32_arg(tcg_ctx, input));
        tcg_gen_st_vec(tcg_ctx, output, tcg_ctx->cpu_env, fp_reg_offset(s, rd, MO_64));
        tcg_temp_free_vec(tcg_ctx, output);
        tcg_temp_free_i32(tcg_ctx, input);
        clear_vec_high(s, true, rd);
        return;
    }''')

    # Add the fast paths after the original feature, decode and FP access checks.
    t = insert(t, 'disas_simd_three_reg_same_fp16', '    switch (fpopcode)', '''    if (is_q && (fpopcode == 2 || fpopcode == 0x13)) {
        /* Record only the actual helper tail. A load, status read or code
         * hook between the operations must keep the two operations separate. */
        bool pair = !s->base.singlestep_enabled && !s->ss_active &&
                    !HOOK_EXISTS(s->uc, UC_HOOK_CODE) && !HOOK_EXISTS(s->uc, UC_HOOK_TCG_OPCODE) &&
                    tcg_last_op(tcg_ctx) == s->insn_start;
        if (pair && fpopcode == 2 && rn != rm && s->congeal_half_call &&
            QTAILQ_PREV(s->insn_start, link) == s->congeal_half_call) {
            uint64_t prior = s->congeal_half_code;
            if ((prior & 31) == rn || (prior & 31) == rm) {
                tcg_op_remove(tcg_ctx, s->congeal_half_call);
                s->congeal_half_call = NULL;
                uint64_t code = prior | (rd << 19) | (rn << 24) | ((uint64_t)rm << 29)
                                | ((uint64_t)vec_full_reg_size(s) << 34);
                TCGv_i64 info = tcg_const_i64(tcg_ctx, code);
                gen_helper_congeal_half_pair(tcg_ctx, tcg_ctx->cpu_env, info);
                tcg_temp_free_i64(tcg_ctx, info);
                return;
            }
        }
        gen_gvec_op3_fpst(s, true, rd, rn, rm, true, 0,
                          fpopcode == 2 ? gen_helper_gvec_fadd_h : gen_helper_gvec_fmul_h);
        if (pair && fpopcode == 0x13) {
            TCGOp *call = tcg_last_op(tcg_ctx);
            s->congeal_half_call = call->opc == INDEX_op_call ? call : NULL;
            s->congeal_half_code = rd | (rn << 5) | (rm << 10);
        }
        return;
    }''')
    h += '\nDEF_HELPER_FLAGS_2(congeal_half_pair, TCG_CALL_NO_RWG, void, env, i64)\n'
    # The non-indexed multiply-add reads the old destination and each
    # corresponding lane of rm. Define an explicit four-register helper.
    h += '\nDEF_HELPER_FLAGS_6(congeal_fmla_s, TCG_CALL_NO_RWG, void, ptr, ptr, ptr, ptr, ptr, i32)\n'
    h += 'DEF_HELPER_FLAGS_5(congeal_order_s, TCG_CALL_NO_RWG, void, ptr, ptr, ptr, ptr, i32)\n'
    h += 'DEF_HELPER_FLAGS_2(congeal_index_s, TCG_CALL_NO_RWG, void, env, i64)\n'
    h += 'DEF_HELPER_FLAGS_3(congeal_rows_s, TCG_CALL_NO_RWG, void, env, i64, i64)\n'
    h += 'DEF_HELPER_FLAGS_2(congeal_sum_s, TCG_CALL_NO_RWG, void, env, i64)\n'
    h += 'DEF_HELPER_FLAGS_2(congeal_length_s, TCG_CALL_NO_RWG, void, env, i64)\n'
    h += 'DEF_HELPER_FLAGS_2(congeal_madd_pair_s, TCG_CALL_NO_RWG, void, env, i64)\n'
    h += 'DEF_HELPER_FLAGS_3(congeal_frint_s, TCG_CALL_NO_RWG, f32, f32, ptr, i32)\n'
    h += 'DEF_HELPER_FLAGS_4(congeal_cvt_w_s, TCG_CALL_NO_RWG, i32, f32, ptr, i32, i32)\n'
    # FCVT with an explicit mode need not write the shared FPCR state.
    # Scaled inputs, X destinations, other widths and SIMD keep their paths.
    t = insert(t, 'handle_fpfpcvt', '        gen_helper_set_rmode(', '''        if (type == 0 && !sf && scale == 64) {
            TCGv_i32 sign = tcg_const_i32(tcg_ctx, is_signed);
            TCGv_i32 dest = tcg_temp_new_i32(tcg_ctx);
            tcg_single = read_fp_sreg(s, rn);
            gen_helper_congeal_cvt_w_s(tcg_ctx, dest, tcg_single, tcg_fpstatus, tcg_rmode, sign);
            tcg_gen_extu_i32_i64(tcg_ctx, tcg_int, dest);
            tcg_temp_free_i32(tcg_ctx, dest);
            tcg_temp_free_i32(tcg_ctx, sign);
            tcg_temp_free_i32(tcg_ctx, tcg_single);
            tcg_temp_free_i32(tcg_ctx, tcg_rmode);
            tcg_temp_free_i32(tcg_ctx, tcg_shift);
            tcg_temp_free_ptr(tcg_ctx, tcg_fpstatus);
            return;
        }''')
    # Pass the explicit rounding mode to one call. Current-mode FRINTI
    # and exact FRINTX keep their original control and exception behavior.
    t = insert(t, 'handle_fp_1src_single', '    if (rmode >= 0) {', '''    if (rmode >= 0 && gen_fpst == gen_helper_rints) {
        TCGv_i32 mode = tcg_const_i32(tcg_ctx, rmode);
        gen_helper_congeal_frint_s(tcg_ctx, tcg_res, tcg_op, fpst, mode);
        tcg_temp_free_i32(tcg_ctx, mode);
        tcg_temp_free_ptr(tcg_ctx, fpst);
        goto done;
    }''')
    t = insert(t, 'disas_simd_3same_float', '        handle_3same_float(s, size, elements,', '''        if (size == 0) {
            switch (fpopcode) {
            case 0x1c: case 0x5c: case 0x7c: /* FCMEQ, FCMGE, FCMGT */
            case 0x5d: case 0x7d:            /* FACGE, FACGT */
            case 0x1e: case 0x3e:            /* FMAX, FMIN */
            case 0x18: case 0x38:            /* FMAXNM, FMINNM */
                gen_gvec_op3_fpst(s, is_q, rd, rn, rm, false, fpopcode, gen_helper_congeal_order_s);
                return;
            }
            if (fpopcode == 0x19 || fpopcode == 0x39) {
                TCGv_ptr st = get_fpstatus_ptr(tcg_ctx, false);
                int dest = vec_full_reg_offset(s, rd);
                tcg_gen_gvec_4_ptr(tcg_ctx, dest, vec_full_reg_offset(s, rn),
                                   vec_full_reg_offset(s, rm), dest, st, is_q ? 16 : 8,
                                   vec_full_reg_size(s), fpopcode == 0x39, gen_helper_congeal_fmla_s);
                tcg_temp_free_ptr(tcg_ctx, st);
                return;
            }
            if (fpopcode == 0x1a || fpopcode == 0x3a || fpopcode == 0x5b) {
                /* Combine a sum or difference and its square only when both
                 * instructions were decoded in sequence, with the same VL. */
                if (!s->base.singlestep_enabled && !s->ss_active &&
                    !HOOK_EXISTS(s->uc, UC_HOOK_CODE) && !HOOK_EXISTS(s->uc, UC_HOOK_TCG_OPCODE) &&
                    tcg_last_op(tcg_ctx) == s->insn_start) {
                    if (fpopcode == 0x5b) {
                        if (s->congeal_sum_call && rn == rm &&
                            QTAILQ_PREV(s->insn_start, link) == s->congeal_sum_call) {
                            uint64_t prior = s->congeal_sum_code;
                            if ((prior & 31) == rn && ((prior >> 15) & 1) == is_q) {
                                /* Only replace the previous helper once a
                                 * square has been decoded. Its pointer and
                                 * descriptor temps are now dead. */
                                tcg_op_remove(tcg_ctx, s->congeal_sum_call);
                                s->congeal_sum_call = NULL;
                                TCGv_i64 info = tcg_const_i64(tcg_ctx, prior | (rd << 17) |
                                                   ((uint64_t)vec_full_reg_size(s) << 22));
                                TCGOp *literal = tcg_last_op(tcg_ctx);
                                gen_helper_congeal_sum_s(tcg_ctx, tcg_ctx->cpu_env, info);
                                tcg_temp_free_i64(tcg_ctx, info);
                                /* Retain both architected values. An immediately
                                 * following scalar extract may consume lane 1. */
                                if (!is_q && rd != rn && literal->opc == INDEX_op_movi_i64) {
                                    s->congeal_reduce_data = literal;
                                    s->congeal_reduce_tail = tcg_last_op(tcg_ctx);
                                }
                                return;
                            }
                        }
                    } else {
                        gen_gvec_op3_fpst(s, is_q, rd, rn, rm, false, 0,
                                          fpopcode == 0x1a ? gen_helper_gvec_fadd_s : gen_helper_gvec_fsub_s);
                        TCGOp *call = tcg_last_op(tcg_ctx);
                        s->congeal_sum_call = call->opc == INDEX_op_call ? call : NULL;
                        s->congeal_sum_code = rd | (rn << 5) | (rm << 10) | (is_q << 15) |
                                              ((fpopcode == 0x3a) << 16);
                        return;
                    }
                }
                gen_gvec_op3_fpst(s, is_q, rd, rn, rm, false, 0,
                                  fpopcode == 0x1a ? gen_helper_gvec_fadd_s :
                                  fpopcode == 0x3a ? gen_helper_gvec_fsub_s : gen_helper_gvec_fmul_s);
                return;
            }
        }''')
    marker = 'static void disas_simd_indexed('
    if t.count(marker) != 1:
        raise SystemExit('unexpected indexed vector decoder')
    t = t.replace(marker, '''/* Two consecutive quartets can share all four signed indexed values.
 * Check adjacency in the translated stream, not just the source PCs.
 * Reject both read-after-write and write-after-write across the two rows. */
static bool congeal_join_rows(DisasContext *s, TCGContext *tcg_ctx, uint64_t row)
{
    TCGOp *first_start = QTAILQ_PREV(s->congeal_pair, link);
    if (!s->congeal_quad || !first_start || first_start->opc != INDEX_op_insn_start ||
        QTAILQ_PREV(first_start, link) != s->congeal_quad_end) {
        return false;
    }
    uint64_t prev = s->congeal_quad->args[1];
    uint32_t written = 0;
    if ((prev >> 57) != (row >> 57)) {
        return false;
    }
    for (unsigned i = 0; i < 4; ++i) {
        uint32_t a = prev >> (13 * i), b = row >> (13 * i);
        if ((a ^ b) & 0x1fe0) {
            return false;
        }
        written |= 1u << (a & 31);
    }
    if (written & (1u << ((row >> 52) & 31))) {
        return false;
    }
    for (unsigned i = 0; i < 4; ++i) {
        uint32_t slot = row >> (13 * i);
        if (written & ((1u << (slot & 31)) | (1u << ((slot >> 5) & 31)))) {
            return false;
        }
    }
    tcg_op_remove(tcg_ctx, s->congeal_quad_call);
    tcg_op_remove(tcg_ctx, s->congeal_pair_call);
    TCGv_i64 left = tcg_const_i64(tcg_ctx, prev);
    TCGv_i64 right = tcg_const_i64(tcg_ctx, row);
    gen_helper_congeal_rows_s(tcg_ctx, tcg_ctx->cpu_env, left, right);
    tcg_temp_free_i64(tcg_ctx, right);
    tcg_temp_free_i64(tcg_ctx, left);
    return true;
}

/* A quartet retains four independent destinations and uses one common
 * vector. Each field holds rd, rm, lane and the FMLS sign. The first
 * call and its constant stay in the block. Only remove the second call
 * after all four instructions have passed their normal access checks. */
static bool congeal_join_index(DisasContext *s, TCGContext *tcg_ctx)
{
    uint64_t first = s->congeal_pair->args[1], second = s->congeal_data->args[1];
    unsigned source = (first >> 5) & 31, maxsz = first >> 37;
    uint32_t written = 0;
    if (!maxsz || maxsz > 256 || (maxsz & 15) || maxsz != (second >> 37)) {
        return false;
    }
    uint64_t packed = (UINT64_C(1) << 63) | ((uint64_t)source << 52)
                      | ((uint64_t)(maxsz >> 4) << 57);
    for (int i = 0; i < 4; i++) {
        uint32_t item = ((i < 2 ? first : second) >> ((i & 1) * 18)) & 0x3ffff;
        unsigned dest = item & 31, scalar = (item >> 10) & 31;
        if (((item >> 5) & 31) != source ||
            (written & ((1u << dest) | (1u << source) | (1u << scalar)))) {
            return false;
        }
        written |= 1u << dest;
        packed |= (uint64_t)(dest | ((item >> 10) << 5)) << (13 * i);
    }
    tcg_op_remove(tcg_ctx, s->congeal_end);
    if (congeal_join_rows(s, tcg_ctx, packed)) {
        s->congeal_quad = NULL;
    } else {
        s->congeal_pair->args[1] = packed;
        s->congeal_quad = s->congeal_pair;
        s->congeal_quad_call = s->congeal_pair_call;
        s->congeal_quad_end = s->insn_start;
    }
    return true;
}

''' + marker)
    t = insert(t, 'disas_simd_indexed', '    if (is_fp) {\n        fpst = get_fpstatus_ptr', '''    if (!is_scalar && is_fp == 1 && size == MO_32 && !u && (opcode == 1 || opcode == 5)) {
        /* Two independent 4S indexed operations share a helper. Both have
         * already passed decode and FP access checks. Preserve both
         * insn_start records and let the translator decide block boundaries.
         * Do not read ahead, span another operation or skip a code hook. */
        if (is_q && !s->base.singlestep_enabled && !s->ss_active &&
            !HOOK_EXISTS(s->uc, UC_HOOK_CODE) && !HOOK_EXISTS(s->uc, UC_HOOK_TCG_OPCODE) &&
            tcg_last_op(tcg_ctx) == s->insn_start) {
            uint64_t slot = rd | (rn << 5) | (rm << 10) | (index << 15) | ((opcode == 5) << 17);
            if (s->congeal_data && QTAILQ_PREV(s->insn_start, link) == s->congeal_end) {
                uint32_t prior = s->congeal_data->args[1] & 31;
                if (prior != rd && prior != rn && prior != rm) {
                    s->congeal_data->args[1] |= (slot << 18) | (UINT64_C(1) << 36);
                    if (s->congeal_pair && congeal_join_index(s, tcg_ctx)) {
                        s->congeal_pair = NULL;
                    } else {
                        s->congeal_pair = s->congeal_data;
                        s->congeal_pair_call = s->congeal_end;
                        s->congeal_pair_end = s->insn_start;
                    }
                    s->congeal_data = NULL;
                    return;
                }
            }
            if (QTAILQ_PREV(s->insn_start, link) != s->congeal_pair_end) {
                s->congeal_pair = NULL;
            }
            uint64_t code = slot | ((uint64_t)vec_full_reg_size(s) << 37);
            TCGv_i64 info = tcg_const_i64(tcg_ctx, code);
            TCGOp *constant = tcg_last_op(tcg_ctx);
            gen_helper_congeal_index_s(tcg_ctx, tcg_ctx->cpu_env, info);
            tcg_temp_free_i64(tcg_ctx, info);
            s->congeal_end = tcg_last_op(tcg_ctx);
            s->congeal_data = constant->opc == INDEX_op_movi_i64 &&
                              s->congeal_end->opc == INDEX_op_call ? constant : NULL;
            return;
        }
        TCGv_ptr st = get_fpstatus_ptr(tcg_ctx, false);
        int dest = vec_full_reg_offset(s, rd);
        tcg_gen_gvec_4_ptr(tcg_ctx, dest, vec_full_reg_offset(s, rn),
                           vec_full_reg_offset(s, rm), dest, st, is_q ? 16 : 8,
                           vec_full_reg_size(s), (index << 1) | (opcode == 5), gen_helper_gvec_fmla_idx_s);
        tcg_temp_free_ptr(tcg_ctx, st);
        return;
    }
    if (!is_scalar && is_fp == 1 && !u && opcode == 9 && ((is_q && is_fp16) || size == MO_32)) {
        bool pair = is_q && is_fp16 && !s->base.singlestep_enabled && !s->ss_active &&
                    !HOOK_EXISTS(s->uc, UC_HOOK_CODE) && !HOOK_EXISTS(s->uc, UC_HOOK_TCG_OPCODE) &&
                    tcg_last_op(tcg_ctx) == s->insn_start;
        gen_gvec_op3_fpst(s, is_q, rd, rn, rm, is_fp16, index,
                          is_fp16 ? gen_helper_gvec_fmul_idx_h : gen_helper_gvec_fmul_idx_s);
        if (pair) {
            TCGOp *call = tcg_last_op(tcg_ctx);
            s->congeal_half_call = call->opc == INDEX_op_call ? call : NULL;
            s->congeal_half_code = rd | (rn << 5) | (rm << 10) | (index << 15) | (1 << 18);
        }
        return;
    }''')

    # A two-lane squared sum can end in a scalar lane extract followed
    # by a fused multiply-add. Extend the prior helper only after each
    # instruction passes its own decode checks. Leave all TB exits intact.
    t = insert(t, 'handle_simd_dupes', '    index = imm5 >> (size + 1);', '''    if (imm5 == 12 && rn == rd && s->congeal_reduce_data &&
        tcg_last_op(tcg_ctx) == s->insn_start &&
        QTAILQ_PREV(s->insn_start, link) == s->congeal_reduce_tail) {
        uint64_t code = s->congeal_reduce_data->args[1];
        if (!(code >> 40) && ((code >> 17) & 31) == rd &&
            s->congeal_reduce_tail->opc == INDEX_op_call) {
            /* Use a separate helper to leave the sum-and-square path alone. */
            tcg_op_remove(tcg_ctx, s->congeal_reduce_tail);
            TCGv_i64 info = tcg_const_i64(tcg_ctx, code | (UINT64_C(1) << 40));
            TCGOp *literal = tcg_last_op(tcg_ctx);
            gen_helper_congeal_length_s(tcg_ctx, tcg_ctx->cpu_env, info);
            tcg_temp_free_i64(tcg_ctx, info);
            s->congeal_reduce_data = literal->opc == INDEX_op_movi_i64 ? literal : NULL;
            s->congeal_reduce_tail = tcg_last_op(tcg_ctx);
            return;
        }
    }''')
    # Keep the ordinary scalar multiply unless the next decoded instruction
    # consumes it. No speculative instruction fetch, no hook or memory access
    # between the retained instruction markers, no change to block lengths.
    t = insert(t, 'disas_fp_2src', '        handle_fp_2src_single(s, opcode, rd, rn, rm);',
               '''        TCGContext *tcg_ctx = s->uc->tcg_ctx;
        if (!opcode && !s->base.singlestep_enabled && !s->ss_active &&
            !HOOK_EXISTS(s->uc, UC_HOOK_CODE) && !HOOK_EXISTS(s->uc, UC_HOOK_TCG_OPCODE) &&
            tcg_last_op(tcg_ctx) == s->insn_start) {
            s->congeal_mul_start = s->insn_start;
            s->congeal_mul_pc = s->pc_curr;
            s->congeal_mul_code = rd | rn << 5 | rm << 10;
            handle_fp_2src_single(s, opcode, rd, rn, rm);
            s->congeal_mul_end = tcg_last_op(tcg_ctx);
            return;
        }''')
    t = insert(t, 'disas_fp_3src', '        handle_fp_3src_single(s, o0, o1, rd, rn, rm, ra);',
               '''        TCGContext *tcg_ctx = s->uc->tcg_ctx;
        if (!o0 && !o1 && rn != ra && rm != ra && s->congeal_mul_start &&
            s->pc_curr == s->congeal_mul_pc + 4 && (s->congeal_mul_code & 31) == ra &&
            tcg_last_op(tcg_ctx) == s->insn_start &&
            QTAILQ_PREV(s->insn_start, link) == s->congeal_mul_end) {
            /* Only operations from the non-faulting scalar FMUL are here.
             * Its instruction-local temporaries have already been freed. */
            TCGOp *last;
            while ((last = QTAILQ_PREV(s->insn_start, link)) != s->congeal_mul_start) {
                tcg_op_remove(tcg_ctx, last);
            }
            s->congeal_mul_start = NULL;
            uint64_t code = s->congeal_mul_code | (rd << 15) | (rn << 20) | (rm << 25) |
                            ((uint64_t)vec_full_reg_size(s) << 30);
            TCGv_i64 info = tcg_const_i64(tcg_ctx, code);
            gen_helper_congeal_madd_pair_s(tcg_ctx, tcg_ctx->cpu_env, info);
            tcg_temp_free_i64(tcg_ctx, info);
            return;
        }
        if (!o0 && !o1 && rd == ra && rn == rm && s->congeal_reduce_data &&
            tcg_last_op(tcg_ctx) == s->insn_start &&
            QTAILQ_PREV(s->insn_start, link) == s->congeal_reduce_tail) {
            uint64_t code = s->congeal_reduce_data->args[1];
            if ((code >> 40) == 1 && (code & 31) == rn && ((code >> 17) & 31) == rd) {
                s->congeal_reduce_data->args[1] |= UINT64_C(1) << 41;
                s->congeal_reduce_data = NULL;
                return;
            }
        }''')

    v = v.replace('#include "fpu/softfloat.h"', '#include "fpu/softfloat.h"\n#include <immintrin.h>')
    for name in ('gvec_fadd_h', 'gvec_fmul_h', 'gvec_fmul_idx_h', 'gvec_fmla_idx_s',
                 'gvec_fadd_s', 'gvec_fsub_s', 'gvec_fmul_s', 'gvec_fmul_idx_s'):
        if v.count('(' + name + ',') != 1:
            raise SystemExit('missing vector helper')
        v = v.replace('(' + name + ',', '(' + name + '_ref,')
    v += '\n' + Path(__file__).with_name('guest-vectors.inc').read_text(encoding='utf-8')
    v += '\n' + Path(__file__).with_name('guest-index.inc').read_text(encoding='utf-8')
    v += '\n' + Path(__file__).with_name('guest-half.inc').read_text(encoding='utf-8')
    v += '\n' + Path(__file__).with_name('guest-sum.inc').read_text(encoding='utf-8')
    v += '\n' + Path(__file__).with_name('guest-madd.inc').read_text(encoding='utf-8')
    # Only replace the selected helpers. The original FP32-to-integer
    # function for an explicitly specified rounding mode is still needed.
    for name in ('min', 'max', 'minnum', 'maxnum'):
        f = f.replace('VFP_BINOP(' + name + ')\n', '')
    for name, ctype in (('sq', 'int64'), ('uq', 'uint64')):
        f = f.replace(f'VFP_CONV_FIX_A64({name}, s, 32, 64, {ctype})',
                      f'VFP_CONV_FLOAT_FIX_ROUND({name}, s, 32, 64, {ctype}, get_float_rounding_mode(fpst), )')
    f = f.replace('VFP_CONV_FIX(sl, s, 32, 32, int32)',
                  'VFP_CONV_FIX_FLOAT(sl, s, 32, 32, int32)\n'
                  'VFP_CONV_FLOAT_FIX_ROUND(sl, s, 32, 32, int32, float_round_to_zero, _round_to_zero)')
    # Both W and X sources are extended to 64 bits before these calls.
    # Half precision can represent every integer from -2048 to 2048.
    f = f.replace('#include "fpu/softfloat.h"', '#include "fpu/softfloat.h"\n#include <immintrin.h>')
    for name, exact in (('sq', 'x + UINT64_C(2048) <= 4096'), ('uq', 'x <= 2048')):
        head = f'uint32_t HELPER(vfp_{name}toh)(uint64_t x, uint32_t shift, void *fpst)\n{{'
        if f.count(head) != 1:
            raise SystemExit('missing integer to FP16 conversion')
        f = f.replace(head, head + f'''
    if (!shift && {exact}) {{
        return _cvtss_sh((float)(int32_t)x, _MM_FROUND_TO_NEAREST_INT);
    }}''')
    # AdvSIMD has separate unscaled integer inputs. Keep both reverse
    # conversions generated by the same macro and all fixed-point forms.
    for name, sign in (('si', ''), ('ui', 'u')):
        before = f'FLOAT_CONVS({name}, s, float32, 32, {sign})'
        if f.count(before) != 1:
            raise SystemExit('missing integer to FP32 conversion')
        f = f.replace(before,
                      f'CONV_FTOI(vfp_to{name}s, float32, 32, {sign}, )\n'
                      f'CONV_FTOI(vfp_to{name}zs, float32, 32, {sign}, _round_to_zero)')
    f = f.replace('#undef VFP_BINOP', '#undef VFP_BINOP\n' +
                  Path(__file__).with_name('guest-scalar.inc').read_text(encoding='utf-8'))

    # These helpers access only their operands and the explicitly passed
    # float_status pointer. FPSR side effects are still required. No TCG
    # globals (e.g. integer registers) need to be spilled for such calls.
    def explicit_status(text, name, argc=3):
        before = f'DEF_HELPER_{argc}({name}, '
        if text.count(before) != 1 or not text.split(before)[1].splitlines()[0].endswith(', ptr)'):
            raise SystemExit('missing FP status operand')
        return text.replace(before, f'DEF_HELPER_FLAGS_{argc}({name}, TCG_CALL_NO_RWG, ')

    for op in ('add', 'sub', 'mul', 'div', 'min', 'max', 'minnum', 'maxnum'):
        h = explicit_status(h, f'vfp_{op}s')
    for op in ('sqtos', 'uqtos', 'sqtoh', 'uqtoh', 'tosls'):
        h = explicit_status(h, f'vfp_{op}')
    for op in ('sitos', 'uitos'):
        h = explicit_status(h, f'vfp_{op}', 2)
    h = explicit_status(h, 'vfp_muladds', 4)
    for name in ('vfp_cmps_a64', 'vfp_cmpes_a64'):
        a = explicit_status(a, name)
        signature = 'uint64_t HELPER(' + name + ')(float32 x, float32 y, void *fp_status)\n{'
        if c.count(signature) != 1:
            raise SystemExit('missing ARM64 comparison')
        c = c.replace(signature, signature + '''
    /* Normal values or zeros only. Both forms of FCMP compare the two
     * signs of zero equal. Leave NaNs, infinities and flushing to SoftFloat. */
    uint32_t ax = x & 0x7fffffffu, ay = y & 0x7fffffffu;
    if ((!ax || (ax >= 0x800000 && ax < 0x7f800000)) &&
        (!ay || (ay >= 0x800000 && ay < 0x7f800000))) {
        if (x == y || !(ax | ay)) {
            return PSTATE_Z | PSTATE_C;
        }
        uint32_t lx = x >> 31 ? ~x : x ^ 0x80000000u;
        uint32_t ly = y >> 31 ? ~y : y ^ 0x80000000u;
        return lx < ly ? PSTATE_N : PSTATE_C;
    }''')
    c += '\n' + Path(__file__).with_name('guest-pair.inc').read_text(encoding='utf-8')
    a += '\nDEF_HELPER_3(congeal_pair_q, void, env, i64, i32)\n'
    t = insert(t, 'disas_ldst_pair', '    if (is_vector) {\n        if (is_load) {', '''    if (is_vector && size == 4 && s->be_data == MO_LE &&
        !tcg_uc_has_hookmem(tcg_ctx) && !s->uc->no_exit_request &&
        get_mem_index(s) < 16) {
        uint32_t info = rt | rt2 << 5 | (int)is_load << 10 |
                        get_mem_index(s) << 11 | vec_full_reg_size(s) << 15;
        TCGv_i32 value = tcg_const_i32(tcg_ctx, info);
        gen_helper_congeal_pair_q(tcg_ctx, tcg_ctx->cpu_env, clean_addr, value);
        tcg_temp_free_i32(tcg_ctx, value);
        check_exit_request(tcg_ctx);
    } else''')
    # A miss uses the original helpers in guest order. A load commits
    # neither register until both accesses complete. A store can commit
    # only its first word on a second-word fault. Never hold a TLB pointer
    # across a helper or use its out-of-line return PC for a guest fault.
    c += '''
void HELPER(congeal_pair_gpr)(CPUARMState *env, uint64_t addr, void *p, uint32_t info)
{
    uint64_t *slot = p;
    uintptr_t pc = slot[2];
    unsigned mmu = info >> 4, size = info & MO_SIZE;
    for (int i = 0; i < 2; ++i, addr += 1u << size) {
        if (info & 4) {
            slot[i] = size == MO_64 ? cpu_ldq_mmuidx_ra(env, addr, mmu, pc)
                                     : cpu_ldl_mmuidx_ra(env, addr, mmu, pc);
        } else if (size == MO_64) {
            cpu_stq_mmuidx_ra(env, addr, slot[i], mmu, pc);
        } else {
            cpu_stl_mmuidx_ra(env, addr, slot[i], mmu, pc);
        }
        if (cpu_loop_exit_requested(env->uc->cpu))
            HELPER(congeal_exit_request)(env->uc, (void *)pc);
    }
}
'''
    a += '\nDEF_HELPER_4(congeal_pair_gpr, void, env, i64, ptr, i32)\n'
    t = insert(t, 'disas_ldst_pair', '    if (is_vector && size == 4 && s->be_data == MO_LE &&', '''    if (!is_vector && !is_signed && s->be_data == MO_LE &&
        (!is_load || rt != rt2) && !s->base.singlestep_enabled && !s->ss_active &&
        !tcg_uc_has_hookmem(tcg_ctx) && !s->uc->no_exit_request &&
        !HOOK_EXISTS(s->uc, UC_HOOK_TCG_OPCODE) && !HOOK_EXISTS(s->uc, UC_HOOK_TLB_FILL) &&
        !HOOK_EXISTS(s->uc, UC_HOOK_CODE) && get_mem_index(s) < 16) {
        TCGv_i64 first = cpu_reg(s, rt);
        TCGv_i64 second = cpu_reg(s, rt2);
        unsigned info = size | ((unsigned)is_load << 2) | (get_mem_index(s) << 4);
        tcg_gen_op5(tcg_ctx, is_load ? INDEX_op_congeal_ldp : INDEX_op_congeal_stp,
                    tcgv_i64_arg(tcg_ctx, first), tcgv_i64_arg(tcg_ctx, second),
                    tcgv_i64_arg(tcg_ctx, clean_addr), info, (uintptr_t)HELPER(congeal_pair_gpr));
        check_exit_request(tcg_ctx);
    } else''')
    compare.write_text(c, encoding='utf-8', newline='\n')
    context.write_text(ctx, encoding='utf-8', newline='\n')
    a64.write_text(a, encoding='utf-8', newline='\n')
    scalar.write_text(f, encoding='utf-8', newline='\n')
    t = byte_dot_translation(t)
    translator.write_text(t, encoding='utf-8', newline='\n')
    helpers.write_text(v, encoding='utf-8', newline='\n')
    header.write_text(h, encoding='utf-8', newline='\n')


if __name__ == '__main__':
    memory_exits(Path(sys.argv[1]))
    permission_updates(Path(sys.argv[1]))
    data_pages(Path(sys.argv[1]))
    jump_cache(Path(sys.argv[1]))
    slice_clock(Path(sys.argv[1]))
    patch(Path(sys.argv[1])/'qemu/target/arm')
