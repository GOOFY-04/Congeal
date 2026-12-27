"""Compare host CPU cycles from ARM64 Objective-C messages to packed commands.

Use a trusted local engine directory. No guest application, shader or GPU is
required. The control uses the Python bridge or a second trusted checkout's
native bridge with identical guest instructions.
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
from guest_dispatch import child, counter, pin_thread, receive, WARMUPS  # noqa: E402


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
        fast['bindings-draws'] = fast['stages'] and fast['indirect']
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


def cases():
    import guest_render as g
    return (
        ('attachments', g.attachment_fixture, g.ATTACHMENT_CALLS, 64, 0),
        ('raster', g.raster_fixture, g.RASTER, 144, 0),
        ('stages', g.stage_fixture, g.RENDER_BINDS, 144, 4),
        ('compute', g.mixed_fixture, g.MIXED, 96, 4),
        # Interrupt each group of 24 bindings with four indexed draws.
        ('bindings-draws', g.stage_fixture, g.RENDER_BINDS * 3 + (g.DRAW,) * 4, 40, 20),
        ('indirect', g.fixture, (g.DRAW,), 4175, 20),
    )


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def case_info(case):
    return case[0], len(case[2])*case[3]


def bridge_worker(channel, dll, core, root):
    """Load one trusted runtime with the same synthetic ARM64 fixtures in both processes."""
    os.environ['LIBUNICORN_PATH'] = str(dll.parent)
    # guest_compares adds its checkout's runtime to sys.path. Require an
    # identical bootstrap, then use this test suite for all other fixtures.
    bootstrap = root/'tests'/'guest_compares.py'
    if digest(bootstrap) != digest(Path(__file__).with_name(bootstrap.name)):
        raise RuntimeError('incompatible reference test bootstrap')
    sys.path.insert(0, str(bootstrap.parent))
    from guest_compares import u
    sys.path.remove(str(bootstrap.parent))
    import native_gate
    import encoder_abi
    from host_cpu import WindowsCPU, high_qos
    from host_tools import helper_path
    from unicorn.unicorn_py3.unicorn import uclib
    runtime = root/'pebble-lab/darwin'
    if (u.__version__ != '2.1.4' or not dll.samefile(uclib._name)
            or any(not Path(mod.__file__).parent.samefile(runtime) for mod in (native_gate, encoder_abi))):
        raise RuntimeError('unexpected engine or bridge build')
    selected = cases()
    helper = helper_path(runtime/'guest_gate.c')
    api = WindowsCPU()
    with channel, high_qos(True) as qos, pin_thread(api, core) as processor:
        read = counter(api.thread())
        # The helper may be built on the first send. Warm up both processes
        # before identifying the actual DLL and timing any pairs.
        trial(*selected[0], True, read)
        gc.collect()
        channel.send((digest(dll), processor, qos, tuple(map(case_info, selected)), digest(helper),
                      digest(runtime/'native_gate.py'), digest(runtime/'encoder_abi.py')))
        while (index := channel.recv()) is not None:
            result = trial(*selected[index], True, read)
            gc.collect()
            channel.send(result)


def native_comparison(opts, dll):
    current = Path(__file__).resolve().parents[1]
    with (child(dll, opts.core, target=bridge_worker, args=(opts.reference.resolve(),)) as before,
          child(dll, opts.core, target=bridge_worker, args=(current,)) as after):
        builds = [receive(c) for c in (before, after)]
        if builds[0][:4] != builds[1][:4] or builds[0][4:] == builds[1][4:]:
            raise RuntimeError('expected distinct bridges with a common engine and CPU policy')

        # Only send a case index, never a function from the parent checkout.
        def invoke(index, candidate):
            pipe = after if candidate else before
            pipe.send(index)
            return receive(pipe)

        engine, processor, qos, tests = builds[0][:4]
        results = {}
        for i, test in enumerate(tests):
            results[test[0]] = paired(*test, lambda candidate, index=i: invoke(index, candidate),
                                      opts.pairs, reference=True)
        return dict(engineSha256=engine, processor=processor, highQoS=qos, warmups=WARMUPS,
                    bridges=[dict(nativeImportsSha256=helper, nativeGateSha256=gate, encoderSha256=enc)
                             for _, _, _, _, helper, gate, enc in builds], cyclesPerSend=results)


def paired(name, sends, run, pairs, *, reference=False):
    times = []
    for index in range(pairs+WARMUPS):
        observations, results, heads = {}, {}, {}
        first = (False, True, True, False, True, False, False, True)[index % 8]
        for candidate in (first, not first):
            observations[candidate], results[candidate], heads[candidate] = run(candidate)
            gc.collect()
        if name == 'indirect':
            if reference and heads[False] != heads[True]:
                raise AssertionError('changed compact draw count')
            if not (0 < heads[True] < results[False][1]) or (not reference and heads[False] != results[False][1]):
                raise AssertionError('expected compact native draw records')
        if results[False] != results[True]:
            raise AssertionError(name+' changed packed commands, encoder state or diagnostics')
        if index >= WARMUPS:
            times.append([observations[False], observations[True]])
    control, native = (statistics.median(sum(pair[i]) for pair in times) for i in (0, 1))
    change = 100*(statistics.median(sum(b)/sum(a) for a, b in times)-1)
    return dict(sends=sends, records=results[True][1], nativeHeads=heads[True],
                commandSha256=hashlib.sha256(results[True][0]).hexdigest(),
                control=control, native=native, changePercent=change, pairs=times)


def python_comparison(opts, dll):
    os.environ['LIBUNICORN_PATH'] = str(dll.parent)
    from guest_compares import u
    from host_cpu import WindowsCPU, high_qos
    from host_tools import helper_path
    import native_gate
    from unicorn.unicorn_py3.unicorn import uclib
    if u.__version__ != '2.1.4' or not dll.samefile(uclib._name):
        raise RuntimeError('unexpected Unicorn build')
    api = WindowsCPU()
    report = {}
    with high_qos(True) as qos, pin_thread(api, opts.core) as processor:
        read = counter(api.thread())
        for case in cases():
            report[case[0]] = paired(*case_info(case), lambda native, test=case: trial(*test, native, read),
                                     opts.pairs)
    helper = helper_path(Path(native_gate.__file__).with_name('guest_gate.c'))
    return dict(engineSha256=digest(dll), nativeImportsSha256=digest(helper),
                processor=processor, highQoS=qos, warmups=WARMUPS, cyclesPerSend=report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('engine', type=Path)
    parser.add_argument('--reference', type=Path, help='trusted reference checkout with a compatible bridge')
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
    if opts.reference:
        if (not (opts.reference/'tests/guest_compares.py').is_file()
                or not (opts.reference/'pebble-lab/darwin/guest_gate.c').is_file()
                or opts.reference.samefile(Path(__file__).resolve().parents[1])):
            parser.error('expected a different trusted Congeal checkout')
        report = native_comparison(opts, dll)
    else:
        report = python_comparison(opts, dll)
    if opts.json:
        print(json.dumps(report, indent=2))
    else:
        for name, result in report['cyclesPerSend'].items():
            print(f'PASS {name:12} {result["sends"]} messages, {result["records"]} records, '
                  f'{result["control"]:.1f} to {result["native"]:.1f} cycles/send '
                  f'({result["changePercent"]:+.2f}%)')


if __name__ == '__main__':
    main()
