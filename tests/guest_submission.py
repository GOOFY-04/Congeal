"""Compare host CPU cycles from ARM64 Objective-C messages to packed commands.

Use a trusted local engine directory. No guest application, shader or GPU is
required. The control runs the Python bridge with the same guest instructions.
"""
import argparse
import gc
import hashlib
import json
import os
from pathlib import Path
import statistics
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from guest_dispatch import counter, pin_thread, WARMUPS  # noqa: E402


def equivalent_commands(records, packed, dense):
    """Compare actual native ABI bytes, expanding the run format independently."""
    from metal_abi import Record
    if dense is None:
        return bytes(packed)
    heads, lengths = dense
    if sum(lengths) != len(records) or len(heads) != len(lengths):
        raise AssertionError('bad compact record count')
    result = bytearray()
    for head, count in zip(heads, lengths):
        if not count or (count > 1 and head.op not in (45, 46)):
            raise AssertionError('bad compact record opcode')
        field, stride = (2, 20) if head.op == 46 else (0, 16)
        for index in range(count):
            item = Record.from_buffer_copy(head)
            if index:
                item.args[field] += index*stride
            result.extend(bytes(item))
    return bytes(result)


def trial(name, fixture, calls, loops, step, native, read):
    import guest_render as g
    from metal_abi import pack_records, pack_runs
    from unicorn.arm64_const import UC_ARM64_REG_PC, UC_CPU_ARM64_MAX

    vm, state = fixture(native, cpu_model=UC_CPU_ARM64_MAX)
    if vm.uc.ctl_get_cpu_model() != UC_CPU_ARM64_MAX:
        raise AssertionError('unexpected CPU model')
    for token in (g.BUF_A, g.BUF_B):
        if token in vm.objects:
            vm.objects[token][1]['length'] = 1 << 18
    # Deliberately exclude VM setup, reference expansion and hashing.
    start = read()
    if name == 'attachments':
        result = g.send_attachments(vm, calls, loops) - loops*(4*g.Z+3*g.S)
    else:
        result = g.invoke(vm, calls, loops, step=step)
    sent = read()
    records = state['records']
    dense = pack_runs(records)
    packed = pack_records(records) if dense is None else None
    end = read()
    count = loops*len(calls)
    if (result or vm.uc.reg_read(UC_ARM64_REG_PC) != g.RETURN or vm.uc.reg_read(g.X0+23)
            or vm.events['objc_msgSend'] != count or not start < sent < end):
        raise AssertionError('wrong PC, call result, send count or cycle count')
    # The Python import hook records a register tuple before each dispatch.
    # Native calls only keep the message. Validate each history at its own
    # capacity against the call stream generated above.
    entries = calls if name == 'attachments' else tuple((g.RECEIVER, *call) for call in calls)
    messages = ['msg '+vm.objc._selector_names[entry[1]]+' '+hex(entry[0]) for entry in entries]
    tail = [item for item in vm.recent if isinstance(item, str)]
    limit = vm.recent.maxlen if native else (vm.recent.maxlen+1)//2
    if tail != (messages*loops)[-limit:]:
        raise AssertionError('unexpected recent message order')
    if native:
        gate = vm.native_gate
        fast = dict(attachments=gate.attachment_calls, compute=gate.binding_calls,
                    raster=gate.render_states, stages=gate.render_bindings, indirect=gate.render_calls)
        if gate.objc_calls != count or not fast[name] or (name == 'indirect' and dense is None):
            raise AssertionError('expected batched ARM64 messages')
    raw = equivalent_commands(records, packed, dense)
    if raw != bytes(pack_records(records)):
        raise AssertionError('wire format changed the command sequence')
    # All synthetic handles are fixed integers, with no host pointers here.
    attachments = [tuple(vm.objects[p]) for p in (g.RP, g.Z, g.S, g.C)] if name == 'attachments' else []
    signature = (raw, len(records), list(state['draws']), state['pipeline'], state['buffers'],
                 state['uniforms'], state.get('textures'), state.get('samplers'), state.get('extraStages'),
                 {k: bytes(r) for k, r in state.get('computeBindings', {}).items()}, attachments,
                 vm.encoder.active[g.COMMAND], {p: obj[2] for p, obj in vm.objects.items()},
                 dict(vm.events), list(vm.last_selectors))
    return ((sent-start)/count, (end-sent)/count), signature, len(dense[0]) if dense else len(records)


def paired(case, read, pairs):
    times = []
    for index in range(pairs+WARMUPS):
        observations, results, heads = {}, {}, {}
        first = (False, True, True, False, True, False, False, True)[index % 8]
        for native in (first, not first):
            observations[native], results[native], heads[native] = trial(*case, native, read)
            gc.collect()
        if case[0] == 'indirect' and not (0 < heads[True] < heads[False] == results[False][1]):
            raise AssertionError('expected compact native draw records')
        if results[False] != results[True]:
            raise AssertionError(case[0]+' changed packed commands, encoder state or diagnostics')
        if index >= WARMUPS:
            times.append([observations[False], observations[True]])
    control, native = (statistics.median(sum(pair[i]) for pair in times) for i in (0, 1))
    change = 100*(statistics.median(sum(b)/sum(a) for a, b in times)-1)
    return dict(sends=len(case[2])*case[3], records=results[True][1], nativeHeads=heads[True],
                commandSha256=hashlib.sha256(results[True][0]).hexdigest(),
                control=control, native=native, changePercent=change, pairs=times)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('engine', type=Path)
    parser.add_argument('--pairs', type=int, default=12)
    parser.add_argument('--core', type=int)
    parser.add_argument('--json', action='store_true')
    opts = parser.parse_args()
    if opts.pairs not in range(4, 101, 4):
        parser.error('expected 4..100 pairs in multiples of four')
    if sys.platform != 'win32' or sys.maxsize < 2**32:
        parser.error('requires 64-bit Windows')
    if opts.core is not None and not 0 <= opts.core < 64:
        parser.error('expected a processor index in 0..63')
    dll = opts.engine.resolve()/'unicorn.dll'
    if not dll.is_file():
        parser.error('expected a trusted engine directory containing unicorn.dll')
    os.environ['LIBUNICORN_PATH'] = str(dll.parent)
    import guest_render as g
    from guest_compares import u
    from host_cpu import WindowsCPU, high_qos
    from host_tools import helper_path
    import native_gate
    from unicorn.unicorn_py3.unicorn import uclib
    if u.__version__ != '2.1.4' or not dll.samefile(uclib._name):
        raise RuntimeError('unexpected Unicorn build')
    cases = (
        ('attachments', g.attachment_fixture, g.ATTACHMENT_CALLS, 64, 0),
        ('raster', g.raster_fixture, g.RASTER, 144, 0),
        ('stages', g.stage_fixture, g.RENDER_BINDS, 144, 4),
        ('compute', g.mixed_fixture, g.MIXED, 96, 4),
        ('indirect', g.fixture, (g.DRAW,), 4175, 20),
    )
    api = WindowsCPU()
    report = {}
    with high_qos(True) as qos, pin_thread(api, opts.core) as processor:
        read = counter(api.thread())
        for case in cases:
            result = report[case[0]] = paired(case, read, opts.pairs)
            if not opts.json:
                print(f'PASS {case[0]:12} {result["sends"]} messages, {result["records"]} records, '
                      f'{result["control"]:.1f} to {result["native"]:.1f} cycles/send '
                      f'({result["changePercent"]:+.2f}%)', flush=True)
    if opts.json:
        helper = helper_path(Path(native_gate.__file__).with_name('guest_gate.c'))
        print(json.dumps(dict(engineSha256=hashlib.sha256(dll.read_bytes()).hexdigest(),
                              nativeImportsSha256=hashlib.sha256(helper.read_bytes()).hexdigest(),
                              processor=processor, highQoS=qos, warmups=WARMUPS, cyclesPerSend=report),
                         indent=2))


if __name__ == '__main__':
    main()
