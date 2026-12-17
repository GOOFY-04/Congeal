/* ARM64 little-endian LDP/STP Q. The address has already passed TBI.
 * Match the JIT's plain TLB hit test. A flag in the cached address (MMIO,
 * invalidation, write tracking, etc.) must force normal slow accesses.
 * Never keep a host pointer across an access that could replace the TLB.
 */
static void congeal_pair_slow(CPUARMState *env, uint64_t addr, uint32_t info,
                              uintptr_t ra)
{
    struct uc_struct *uc = env->uc;
    unsigned mmu = (info >> 11) & 15;
    unsigned size = info >> 15;

    for (int i = 0; i < 2; i++, addr += 16) {
        uint64_t *d = env->vfp.zregs[(info >> (i * 5)) & 31].d;
        if (info & 1024) {
            uint64_t lo = cpu_ldq_mmuidx_ra(env, addr, mmu, ra);
            if (cpu_loop_exit_requested(uc->cpu)) {
                return;
            }
            uint64_t hi = cpu_ldq_mmuidx_ra(env, addr + 8, mmu, ra);
            if (cpu_loop_exit_requested(uc->cpu)) {
                return;
            }
            d[0] = lo;
            d[1] = hi;
            if (size > 16) {
                memset(d + 2, 0, size - 16);
            }
        } else {
            cpu_stq_mmuidx_ra(env, addr, d[0], mmu, ra);
            if (cpu_loop_exit_requested(uc->cpu)) {
                return;
            }
            cpu_stq_mmuidx_ra(env, addr + 8, d[1], mmu, ra);
            if (cpu_loop_exit_requested(uc->cpu)) {
                return;
            }
        }
    }
}

void HELPER(congeal_pair_q)(CPUARMState *env, uint64_t addr, uint32_t info)
{
    struct uc_struct *uc = env->uc;
    unsigned mmu = (info >> 11) & 15;
    bool load = info & 1024;
    CPUTLBEntry *entry = tlb_entry(env, mmu, addr);
    uint64_t page = addr & TARGET_PAGE_MASK;
    if ((load ? entry->addr_read : tlb_addr_write(entry)) != page ||
        addr - page > TARGET_PAGE_SIZE - 32 ||
        cpu_loop_exit_requested(uc->cpu)) {
        congeal_pair_slow(env, addr, info, GETPC());
        return;
    }

    uint64_t *a = env->vfp.zregs[info & 31].d;
    uint64_t *b = env->vfp.zregs[(info >> 5) & 31].d;
    uint8_t *p = (uint8_t *)(uintptr_t)(addr + entry->addend);
    if (load) {
        unsigned size = info >> 15;
        memcpy(a, p, 16);
        memcpy(b, p + 16, 16);
        if (size > 16) {
            memset(a + 2, 0, size - 16);
            memset(b + 2, 0, size - 16);
        }
    } else {
        memcpy(p, a, 16);
        memcpy(p + 16, b, 16);
    }
}
