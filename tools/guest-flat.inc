/* FlatView updates. See the original license in QEMU softmmu/memory.c.
 * Direct, page-aligned RAM only. In-place edits require an exclusive
 * system view owned by the address space and its flat_views table.
 */
bool congeal_ram_section_aarch64(FlatView *, MemoryRegionSection *, int);

static bool congeal_ram_edit(MemoryRegion *root, MemoryRegion *mr, int edit)
{
    struct uc_struct *uc = mr->uc;
    AddressSpace *as = &uc->address_space_memory;
    if (!root || root != uc->system_memory || as->root != root ||
        !uc->init_done || !uc->cpu || uc->snapshot_level || uc->nested_level > 1 ||
        uc->memory_region_update_pending || !root->enabled || root->readonly ||
        root->terminates || root->addr || !mr->enabled || !mr->ram || mr->priority ||
        !mr->ram_block || mr->subpage || !mr->terminates ||
        !QTAILQ_EMPTY(&mr->subregions) || int128_gethi(mr->size) ||
        !int128_getlo(mr->size) || mr->addr > UINT64_MAX - int128_getlo(mr->size) ||
        (edit < 0 ? mr->container != NULL : mr->container != root))
        return false;

    FlatView *fv = address_space_to_flatview(as);
    if (!fv || fv->ref != 2 || fv->root != root || !fv->dispatch ||
        fv->nr < 2 || (edit < 0 && fv->nr <= 2) ||
        g_hash_table_lookup(uc->flat_views, root) != fv)
        return false;

    MemoryListener *listener;
    QTAILQ_FOREACH(listener, &uc->memory_listeners, link) {
        if (listener->begin || listener->region_add || listener->region_del ||
            listener->region_nop)
            return false;
    }

    FlatRange next = { .mr = mr, .offset_in_region = 0, .readonly = mr->readonly,
                       .addr = addrrange_make(int128_make64(mr->addr), mr->size) };
    unsigned lo = 0, hi = fv->nr;
    while (lo < hi) {
        unsigned mid = lo + (hi - lo) / 2;
        if (int128_lt(fv->ranges[mid].addr.start, next.addr.start))
            lo = mid + 1;
        else
            hi = mid;
    }
    FlatRange *pos = fv->ranges + lo;
    if (edit > 0) {
        if ((lo && int128_gt(addrrange_end(pos[-1].addr), next.addr.start)) ||
            (lo < fv->nr && int128_gt(addrrange_end(next.addr), pos->addr.start)))
            return false;
    } else if (lo == fv->nr || pos->mr != mr || pos->offset_in_region ||
               !addrrange_equal(pos->addr, next.addr)) {
        return false;
    }

    /* All begin callbacks were ruled out. No region observer may hold an
     * old section across this change. TCG's normal commit is mandatory. */
    MemoryRegionSection section = section_from_flat_range(&next, fv);
    if (!congeal_ram_section_aarch64(fv, &section, edit))
        return false;
    if (edit > 0)
        flatview_insert(fv, lo, &next);
    else if (edit < 0) {
        --fv->nr;
        memmove(pos, pos + 1, (fv->nr - lo) * sizeof(*pos));
    } else
        pos->readonly = mr->readonly;
    MEMORY_LISTENER_CALL_GLOBAL(uc, commit, Forward);
    return true;
}
