"""Pull PCM from Pebble.app's original captured ARM64 source block, offline."""
import math
import sys
from runtime import BASE, Darwin
from audio_abi import bits, D0, LIMIT, SELF


def check(condition, why):
    if not condition:
        raise AssertionError(why)


def run(path):
    vm = Darwin(path, frameworks=True, diagnostic=True)
    try:
        abi, audio = vm.abi, vm.audio
        name = '_$s6Pebble12AudioEngineMC'
        metadata = vm.image.symbols[name+'N']
        info = vm.objc.records[metadata]
        obj = abi.allocate(metadata, info.instance_size, abi.get(metadata+52, 'H'))
        vm.uc.reg_write(SELF, obj)
        check(vm.call(name+'ACycfc') == obj, 'AudioEngineM.init')
        vm.uc.reg_write(SELF, obj)
        vm.call(name+'04initC0yyF')

        def field(key, fmt='Q'):
            return abi.get(obj+info.ivars[key].offset, fmt)

        engine = field('engine')
        graph = vm.handle(engine, 'AVAudioEngine')
        check(graph['source'] == field('srcNode') and graph['source'] in graph['attached'],
              'source node missing')
        check(field('sampleRate', 'd') == 48000 and
              vm.handle(graph['format'], 'AVAudioFormat') == (48000, 2), 'render format')
        check(not graph['running'] and vm.events['msg.startAndReturnError:'] == 1
              and vm.events['swift_willThrow'] == 1, 'expected rejected realtime start')
        source = vm.handle(graph['source'], 'AVAudioSourceNode')
        check(vm.callbacks.copies[source] == 1, 'wrong captured block lifetime')
        print('PASS ARM64 AudioEngineM.initEngine, 48 kHz stereo, realtime start rejected')
        for frames in (0, LIMIT+1):
            try:
                audio.render_offline(engine, frames)
            except ValueError:
                pass
            else:
                raise AssertionError('accepted invalid frame count')
        check(audio.render_offline(engine, 64) == ((0.0,)*64,)*2, 'expected silence')

        # Calling the game's play method with x/y/z = 0, volume = pitch = 1
        # exercises its original recipe lookup, synth and Swift callback.
        vm.uc.reg_write(SELF, obj)
        for i, value in enumerate((0, 0, 0, 1, 1)):
            vm.uc.reg_write(D0+i, bits(value))
        vm.call(name+'4playyySS_S5dtF', *abi.string('ui.button.click'))
        check(abi.get(field('voiceInbox')+16) == 1, 'expected one queued voice')
        left, right = audio.render_offline(engine, 256)
        check(left == right, 'click at listener should be centered')
        # This recipe uses a 500 Hz square wave with a 10 ms attack and
        # peak amplitude 0.15. Verify its envelope and 48-frame half-period.
        for i, value in enumerate(left):
            check(math.isclose(abs(value), 0.15*i/480, abs_tol=1e-8), 'click envelope')
        crossings = [i for i in range(1, len(left)) if left[i]*left[i-1] < 0]
        check(len(crossings) == 5 and all(abs(i-48*n) <= 1
              for n, i in enumerate(crossings, 1)), 'click frequency')
        check(graph['frames'] == 320 and math.isclose(field('engineTime', 'd'), 320/48000),
              'sample clock drift')
        check(not audio.locks and not audio.yields and vm.events['lab_audio_resume'] == 4,
              'unbalanced guest audio call')
        print('PASS guest ui.button.click, 64 silent + 256 stereo frames, 500 Hz, peak %.7f' %
              max(map(abs, left)))
        audio.close()
        check(source not in vm.callbacks.copies, 'leaked source block')
    finally:
        vm.close()


if __name__ == '__main__':
    run(sys.argv[1] if len(sys.argv) > 1 else BASE/'input/actions-48993928041/Pebble.app')
