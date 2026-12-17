"""Check a general-launcher Pebble capture without running a game-specific entry point."""
import argparse
from hashlib import sha256
import json
from pathlib import Path

from PIL import Image, ImageChops

EXECUTABLE = 'cd5cc912b4674b5f8cbbffbed09fc11e81a7357e38f8776e73a44d780b2f72b7'
BUTTONS = ((425, 350, 1015, 400), (425, 422, 1015, 472),
           (425, 530, 685, 577), (755, 530, 1015, 577))


def check(ok, message):
    if not ok:
        raise ValueError(message)


def inspect_image(image, reference=None):
    """Check both UI and background. A moving panorama cannot be a fixed pixel reference."""
    check(image.mode == 'RGBA' and image.size == (1440, 810), 'unexpected view dimensions or channels')
    rgb = image.convert('RGB')
    logo = rgb.crop((410, 118, 1000, 210)).convert('L')
    dark, light = logo.getextrema()
    check(dark < 8 and light >= 205, 'missing logo detail')
    for box in BUTTONS:
        region = rgb.crop(box)
        gray = region.convert('L')
        tones = gray.histogram()
        check(sum(tones[96:125]) > region.width*region.height*.5 and sum(tones[225:]) > 40,
              'menu button background or text missing')
    background = rgb.crop((80, 225, 335, 595))
    check(background.getcolors(512) is None, 'uniform menu background')
    if reference:
        check(reference.size == image.size, 'different reference dimensions')
        truth = reference.convert('RGB')
        for box in BUTTONS:
            difference = ImageChops.difference(rgb.crop(box), truth.crop(box))
            check(difference.getbbox() is None, 'different RGB in the reference button interiors')


def verify(opts):
    executable = opts.app/'Contents/MacOS/Pebble'
    check(sha256(executable.read_bytes()).hexdigest() == EXECUTABLE, 'unexpected guest build')
    report = json.loads(opts.report.read_bytes())
    process, = report['processes']
    check(report['status'] == 'frame-limit' and 'exitCode' not in report and 'stop' not in report
          and 'exitCode' not in process and report['guestNetwork'] is False and report['backend'] == 'Vulkan'
          and process['enteredMain'] and process['architecture'] == 'arm64'
          and process['arm64Sha256'] == EXECUTABLE, 'wrong executable or launcher state')
    if opts.gpu:
        check(opts.gpu.casefold() in process['device'].casefold(), 'different adapter')
    view = process['viewCapture']
    count = view['frames']
    check(view['width'] == 1440 and view['height'] == 810 and view['pixelFormat'] in (80, 81)
          and view['sizeCallbacks'] == 1 and 1 <= count == process['presents']
          and process['draws'] >= count*3 and process['submissions'] >= count
          and process['mslRequests'] == process['acceptedLibraries'] == 1
          and process['pipelineFailures'] == process['versionFallbacks'] == process['activeCommandBuffers'] == 0,
          'incorrect view or GPU work')
    with Image.open(opts.frame) as frame:
        check(sha256(frame.tobytes('raw', 'BGRA')).hexdigest() == process['frameSha256'],
              'PNG differs from GPU readback')
        if opts.reference:
            with Image.open(opts.reference) as ref:
                inspect_image(frame, ref)
        else:
            inspect_image(frame)
    print('PASS', count, 'MTKView frames,', process['draws'], 'draws,', process['device'],
          'reference buttons match' if opts.reference else 'menu regions verified')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('app', type=Path)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--frame', type=Path, required=True)
    parser.add_argument('--reference', type=Path, help='optional matching 1440x810 title screen')
    parser.add_argument('--gpu', default='')
    verify(parser.parse_args())
