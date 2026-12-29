/* Direct RAM dispatch updates. See the original license in QEMU exec.c.
 * Included in QEMU exec.c after phys_page_find and phys_section_add.
 * Keep an editable, ordinary radix tree only for a direct RAM view.
 * A compacted tree may skip levels and cannot be updated in place.
 */
static bool congeal_editable(AddressSpaceDispatch *d)
{
    struct uc_struct *uc = d->uc;
    if (!uc || uc->arch != UC_ARCH_ARM64 || uc->snapshot_level ||
        d->map.sections_nb < 3 || !uc->system_memory)
        return false;

    FlatView *fv = d->map.sections[1].fv;
    if (!fv || fv->root != uc->system_memory || fv->nr + 1 != d->map.sections_nb)
        return false;

    unsigned count = 0;
    MemoryRegion *mr;
    QTAILQ_FOREACH(mr, &uc->system_memory->subregions, subregions_link) {
        if (!mr->enabled || !mr->ram || !mr->ram_block || mr->priority ||
            !mr->terminates || mr->subpage || !QTAILQ_EMPTY(&mr->subregions))
            return false;
        ++count;
    }
    if (count != fv->nr)
        return false;
    for (unsigned i = 1; i < d->map.sections_nb; i++) {
        MemoryRegionSection *s = &d->map.sections[i];
        if (s->fv != fv || s->offset_within_region ||
            s->mr->container != uc->system_memory ||
            s->offset_within_address_space != s->mr->addr ||
            s->readonly != s->mr->readonly || !int128_eq(s->size, s->mr->size) ||
            int128_gethi(s->size) || !int128_getlo(s->size) ||
            ((s->mr->addr | int128_getlo(s->size)) & ~TARGET_PAGE_MASK))
            return false;
    }
    return true;
}

/* Keep PhysPageMap dense. Only move the final multipage section into a
 * vacated slot. Section numbers are private to a dispatch generation.
 * The caller pairs every edit with a full TCG commit, flushing the TLB. */
bool congeal_ram_section_aarch64(FlatView *fv, MemoryRegionSection *s, int edit)
{
    AddressSpaceDispatch *d = flatview_to_dispatch(fv);
    struct uc_struct *uc = s->mr->uc;
    if (!d || !d->congeal_editable || d->uc != uc ||
        d->map.sections_nb != fv->nr + 1 ||
        (edit > 0 && (d->map.sections_nb >= TARGET_PAGE_SIZE ||
                      d->map.sections_nb >= UINT16_MAX)) ||
        ((s->offset_within_address_space | int128_getlo(s->size)) & ~TARGET_PAGE_MASK))
        return false;

    hwaddr first = s->offset_within_address_space;
    uint64_t pages = int128_getlo(s->size) >> TARGET_PAGE_BITS;
    MemoryRegionSection *old = phys_page_find(d, first);
    if (edit > 0) {
        if (old != &d->map.sections[PHYS_SECTION_UNASSIGNED])
            return false;
    } else if (old->mr != s->mr || old->fv != fv || old->offset_within_region ||
               old->offset_within_address_space != first || !int128_eq(old->size, s->size)) {
        return false;
    }

    d->mru_section = NULL;
    if (edit > 0) {
        uint16_t slot = phys_section_add(uc, &d->map, s);
        phys_page_set(d, first >> TARGET_PAGE_BITS, pages, slot);
    } else if (!edit) {
        old->readonly = s->readonly;
    } else {
        uint16_t slot = old - d->map.sections;
        phys_page_set(d, first >> TARGET_PAGE_BITS, pages, PHYS_SECTION_UNASSIGNED);
        if (slot != --d->map.sections_nb) {
            *old = d->map.sections[d->map.sections_nb];
            phys_page_set(d, old->offset_within_address_space >> TARGET_PAGE_BITS,
                          int128_getlo(old->size) >> TARGET_PAGE_BITS, slot);
        }
    }
    /* Large replacements and sparse churn can leave unreachable or empty
     * nodes. Periodically rebuild when the live tree grows excessively. */
    if (d->map.nodes_nb > d->congeal_limit)
        d->congeal_editable = false;
    return true;
}
