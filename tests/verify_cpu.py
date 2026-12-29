"""Validate sanitized host CPU placement and guest execution samples."""


def check(condition, message):
    if not condition:
        raise ValueError(message)


def check_placement(runtime):
    if 'highQoS' in runtime:
        check(runtime['highQoS'] in ('selected', 'inherited', 'unavailable', 'unconfirmed'), 'invalid CPU QoS')
    policy = runtime.get('cpuPlacement')
    observed = [p['blockProfile'] for p in runtime['processes'] if 'blockProfile' in p]
    if 'cpuPlacement' not in runtime:
        check(not any('cpuSamples' in p for p in observed), 'CPU observations without placement information')
        return
    check(isinstance(policy, dict) and set(policy) == {'requested', 'selected', 'status'}
          and type(policy['requested']) is bool and type(policy['selected']) is int
          and 0 <= policy['selected'] <= 64 and policy['status'] in
          (('selected', 'uniform', 'restricted', 'inherited', 'unavailable')
           if policy['requested'] else ('observe', 'unavailable'))
          and (policy['status'] == 'selected') == bool(policy['selected'])
          and (policy['requested'] or observed)
          and all('cpuSamples' in p for p in observed), 'invalid CPU placement')


def check_profile(proc, images):
    ranges = [[(s.address-im.base, s.address-im.base+s.size) for s in im.segments if s.prot & 4]
              for im in images]
    previous = dict(samples=0, dropped=0, unmapped=0)
    cpu = dict(highest=0, other=0, unknown=0)
    keys = {'samples', 'unmapped', 'dropped', 'intervalMilliseconds', 'hotspots'}
    reusable = 'checkpointCapacity' in proc['blockProfile']
    if reusable:
        check(type(proc['blockProfile']['checkpointCapacity']) is int
              and proc['blockProfile']['checkpointCapacity'] == 524288, 'bad checkpoint sample capacity')
    if 'cpuSamples' in proc['blockProfile']:
        keys.add('cpuSamples')
    if 'jitSamples' in proc['blockProfile']:
        keys.add('jitSamples')
        previous['jitSamples'] = 0
    for mark in [*proc.get('checkpoints', []), proc]:
        profile = mark['blockProfile']
        final = mark is proc
        check(set(profile) == (keys | {'checkpointCapacity'} if reusable and final else keys)
              and profile['intervalMilliseconds'] == 10
              and all(type(profile[k]) is int and profile[k] >= 0 for k in previous)
              and isinstance(profile['hotspots'], list) and len(profile['hotspots']) <= (32 if final else 16),
              'bad profile shape')
        if 'jitSamples' in keys:
            check(profile['jitSamples'] <= profile['unmapped'] and
                  (not profile['jitSamples'] or proc.get('guestJitMaps', 0) > 0),
                  'invalid MAP_JIT sample total')
            if final:
                check(previous['unmapped']-previous['jitSamples'] <= profile['unmapped']-profile['jitSamples'],
                      'too many non-JIT samples at checkpoints')
        if 'cpuSamples' in keys:
            counts = profile['cpuSamples']
            check(isinstance(counts, dict) and counts.keys() == cpu.keys()
                  and all(type(v) is int and v >= 0 for v in counts.values())
                  and sum(counts.values()) == profile['samples'], 'invalid CPU sample counts')
            if final:
                check(all(cpu[k] <= counts[k] for k in cpu), 'CPU checkpoint samples exceed total')
            else:
                for k in cpu:
                    cpu[k] += counts[k]
        seen = set()
        hits, last = 0, profile['samples']
        for item in profile['hotspots']:
            check(set(item) == {'image', 'offset', 'samples'} and all(type(v) is int for v in item.values()),
                  'bad profile entry')
            i, off, n = item['image'], item['offset'], item['samples']
            check(0 <= i < len(ranges) and 0 <= off and off % 4 == 0
                  and any(lo <= off < hi for lo, hi in ranges[i]) and (i, off) not in seen
                  and 0 < n <= last, 'invalid executable image offset or frequency')
            seen.add((i, off))
            last = n
            hits += n
        check(hits + profile['unmapped'] <= profile['samples']
              and (len(seen) == (32 if final else 16) or hits + profile['unmapped'] == profile['samples']),
              'inconsistent hotspot counts')
        if reusable:
            size = profile['samples'] - (previous['samples'] if final else 0)
            lost = profile['dropped'] - (previous['dropped'] if final else 0)
            check(0 <= size <= 524288 and lost >= 0 and (not lost or size == 524288),
                  'invalid profile checkpoint occupancy')
        if final:
            check(all(previous[k] <= profile[k] for k in previous)
                  and previous['samples']-previous['unmapped'] <= profile['samples']-profile['unmapped'],
                  'checkpoint profiles exceed whole-process totals')
            previous = profile
        else:
            for k in previous:
                previous[k] += profile[k]
        if not reusable:
            check(previous['samples'] <= 524288 and (not previous['dropped'] or previous['samples'] == 524288),
                  'bad legacy sample total')
        check(previous['samples']+previous['dropped'] <= mark['guestBlockVisits']//4096, 'bad sample total')


def check_frame_profile(proc, rows, samples, times):
    """Check frame deltas against the final block totals of a closed window."""
    fields = ('samples', 'unmapped', 'jitSamples', 'dropped')
    counts = {k: 0 for k in fields}
    keys = {*fields, 'offset', 'elapsedSeconds', 'guestBlockVisits'}
    check(len(rows) == len(samples)+1 == len(times)+1, 'wrong number of profile intervals')
    blocks = elapsed = 0
    for row, n, limit in zip(rows, (0, *samples), (times[0], *times)):
        check(type(row) is dict and set(row) == keys
              and all(type(row[k]) is int and row[k] >= 0 for k in keys-{'elapsedSeconds'})
              and row['offset'] == n and type(row['elapsedSeconds']) in (int, float)
              and elapsed < row['elapsedSeconds'] <= limit
              and row['jitSamples'] <= row['unmapped'] <= row['samples'] <= 524288
              and row['dropped'] == 0, 'invalid frame sample interval')
        for k in fields:
            counts[k] += row[k]
        elapsed = row['elapsedSeconds']
        check(blocks <= row['guestBlockVisits'] <= proc['guestBlockVisits']
              and row['samples'] <= row['guestBlockVisits']//4096-blocks//4096, 'invalid frame block counter')
        blocks = row['guestBlockVisits']
    # WM_CLOSE is posted at the last sample. Allow a final partial slice
    # before the message is handled, in each of the three sample classes.
    rest = {k: proc['blockProfile'][k]-v for k, v in counts.items()}
    check(0 <= rest['jitSamples'] <= rest['unmapped'] <= rest['samples'] and not rest['dropped']
          and rest['samples'] <= proc['guestBlockVisits']//4096-blocks//4096,
          'frame samples exceed process profile')
