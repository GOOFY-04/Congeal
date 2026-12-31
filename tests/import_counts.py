"""Verify disjoint native bridge counters across execution and public reports."""


def check_fast_imports(row, *, draws=None):
    """An inline call is counted once in its owning service category."""
    if draws is None:
        draws = row.get('batchedIndirectDraws', 0)
    direct = row.get('directAllocatorCalls', 0)
    jit = row.get('inlineAllocatorCalls', 0)
    native = row.get('nativeAllocatorCalls', 0)
    if (('directAllocatorCalls' in row) != ('inlineAllocatorCalls' in row)
            or not all(type(v) is int for v in (direct, jit, native))
            or not 0 <= jit <= direct <= native or (not row.get('nativeImports', True) and native)):
        raise ValueError('inconsistent allocator import totals')
    moves = ('inlineReallocCalls', 'inlineCallocCalls')
    if any(k in row for k in moves):
        if (not all(type(row.get(k)) is int and row[k] >= 0 for k in moves)
                or (not row.get('nativeImports', True) and any(row[k] for k in moves))):
            raise ValueError('inconsistent inline allocator transfer counters')
    if 'inlineLockCalls' in row or 'inlineUnfairLockCalls' in row:
        locks, unfair = row.get('inlineLockCalls'), row.get('inlineUnfairLockCalls')
        if not (type(locks) is int and type(unfair) is int and 0 <= unfair <= locks
                and (row.get('nativeImports', True) or not locks)):
            raise ValueError('inconsistent inline lock counters')
    scheduler = ('inlineRWLockCalls', 'inlineThreadIdentityCalls')
    if any(k in row for k in scheduler):
        if (not all(type(row.get(k)) is int and row[k] >= 0 for k in scheduler)
                or (not row.get('nativeImports', True) and any(row[k] for k in scheduler))):
            raise ValueError('inconsistent inline scheduler counters')
    if 'inlineClockCalls' in row:
        fast, total = row['inlineClockCalls'], row.get('clockCalls')
        if not (type(fast) is int and type(total) is int and 0 <= fast <= total
                and (row.get('nativeImports', True) or not fast)):
            raise ValueError('inconsistent inline clock counters')
    if 'inlineMathCalls' in row:
        fp, math = row['inlineMathCalls'], row.get('nativeMathCalls')
        if not (type(fp) is int and type(math) is int and 0 <= fp <= math
                and (row.get('nativeImports', True) or not fp)):
            raise ValueError('inconsistent inline scalar counters')
    bindings = row.get('batchedComputeBindings', 0)
    render = row.get('batchedRenderBindings', 0)
    states = row.get('batchedRenderStates', 0)
    indexed = row.get('batchedIndexedDraws', 0)
    details = ('batchedIndexedDraws', 'batchedInlineBytesCalls', 'batchedRenderRanges', 'batchedRangeRecords')
    if any(k in row for k in details):
        if (not all(type(row.get(k)) is int and row[k] >= 0 for k in details)
                or type(render) is not int
                or row['batchedInlineBytesCalls'] + row['batchedRenderRanges'] > render
                or not row['batchedRenderRanges'] <= row['batchedRangeRecords'] <= 16 * row['batchedRenderRanges']):
            raise ValueError('inconsistent render message totals')
    attachments = row.get('batchedAttachmentCalls', 0)
    queries = row.get('batchedTextureQueries', 0)
    reuse = row.get('reusedBindingChecks', 0)
    dispatches = row.get('batchedComputeDispatches', 0)
    barriers = row.get('batchedComputeBarriers', 0)
    nil = row.get('nativeNilArcCalls', 0)
    refs = row.get('nativeResourceCalls', 0)
    stores = row.get('nativeStrongStores', 0)
    data = ('inlineStrongStores', 'inlineComputeDispatches', 'inlineComputeBarriers')
    if any(key in row for key in data):
        for key, count in zip(data, (stores, dispatches, barriers)):
            if type(row.get(key)) is not int or type(count) is not int or not 0 <= row[key] <= count:
                raise ValueError('inconsistent inline data totals')
    inline = row.get('inlineImportCalls', 0)
    total = row.get('nativeObjCCalls', 0)
    messages = (nil, row.get('nativeNilMessages', 0), refs, draws, indexed, bindings,
                render, states, attachments, queries, row.get('batchedColorQueries', 0),
                row.get('batchedVertexCalls', 0), dispatches, barriers)
    if (('nativeResourceCalls' in row) != ('nativeStrongStores' in row)
            or ('batchedComputeDispatches' in row) != ('batchedComputeBarriers' in row)
            or not all(type(v) is int and v >= 0 for v in
                       (*messages, stores, inline, total, reuse))
            or reuse > (bindings + render + states + dispatches + indexed + 2 * draws
                        + row.get('batchedRangeRecords', 0) - row.get('batchedRenderRanges', 0))
            or stores > refs or sum(messages) > total
            or inline > (sum(messages) - stores - dispatches
                         - row.get('inlineComputeBarriers', 0))
            or (not row.get('nativeImports', True) and total)):
        raise ValueError('inconsistent native import totals')
