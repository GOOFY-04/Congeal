"""Compare matching CAMetalLayer drawables and actual Vulkan swapchain images.

Feed a verified GravityMark -CaptureAt directory and the private Vulkan SDK
screenshot folder from the same run. The first scene after loading is frame
zero in the layer. No camera alignment or frame search is performed.
"""
import argparse
import hashlib
import json
import math
from pathlib import Path
import sys

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gravity_image import luma, stats  # noqa: E402
from gravitymark_result import check  # noqa: E402


def linear(sample):
    return np.where(sample <= .04045, sample/12.92, ((sample+.055)/1.055)**2.4)


def encode(color):
    return np.where(color <= .0031308, color*12.92, color**(1/2.4)*1.055-.055)


def axis(n, m):
    # Each destination pixel samples at its center. Clamp at both source edges.
    src = np.clip((np.arange(m, dtype=np.float64)+.5)*n/m-.5, 0, n-1)
    lo = src.astype(np.int32)
    return lo, np.minimum(n-1, lo+1), src-lo


def expected(rgb, size, srgb=False):
    """Reproduce Win32 fit, black bars and bilinear filtering in double precision."""
    h, w, c = rgb.shape
    width, height = size
    check(c == 3 and rgb.dtype == np.uint8 and min(w, h, width, height) > 0,
          'expected RGB source and positive dimensions')
    check(max(width, height) <= 8192 and width*height <= 16 << 20, 'oversized reference')
    if (w, h) == size:
        return rgb
    scale = min(width/w, height/h)
    cols = max(1, math.floor(w*scale+.5))
    rows = max(1, math.floor(h*scale+.5))
    left = (width-cols)//2
    top = (height-rows)//2
    x0, x1, dx = axis(w, cols)
    y0, y1, dy = axis(h, rows)
    out = np.zeros((height, width, 3), np.uint8)
    # BGRA8Unorm filters encoded values. Its sRGB variant linearizes before filtering.
    src = linear(rgb/255.) if srgb else rgb
    dx = dx[None, :, None]
    for start in range(0, rows, 64):
        stop = min(start+64, rows)
        a, b = y0[start:stop], y1[start:stop]
        v = dy[start:stop, None, None]
        line = src[a]*(1-v) + src[b]*v
        strip = line[:, x0]*(1-dx) + line[:, x1]*dx
        if srgb:
            strip = encode(strip)*255
        out[top+start:top+stop, left:left+cols] = np.rint(strip).clip(0, 255).astype(np.uint8)
    return out


def compare(src, image, srgb):
    """Report code errors over the whole image and luma away from the edge labels."""
    h, w, c = image.shape
    check(c == 3 and image.dtype == np.uint8 and min(w, h) >= 16, 'bad swapchain image')
    ref = expected(src, (w, h), srgb)
    delta = image.astype(np.int16)-ref
    error = np.abs(delta)
    # Keep a margin proportional to the one in gravity_motion.
    sy, sx = round(h/15), round(w/20)
    r, t = (stats(luma(v[sy:-sy, sx:-sx])) for v in (ref, image))
    return dict(width=w, height=h, samples=delta.size, maxDelta=int(error.max()),
                mae=float(error.mean()), signedMean=float(delta.mean()),
                overOne=int((error > 1).sum()), reference=r, measured=t)


def verify(folder, captures):
    s = json.loads((folder/'summary.json').read_bytes())
    frames, selected = s['scenePresentations'], s['capturedScenes']
    check(s['status'] == 'benchmark-finished' and s['inputUnchanged'] and s['exitCode'] == 0
          and len(frames) == s['windowFrames'] and 1 <= len(selected) <= 32
          and all(type(i) is int and 1 <= i <= len(frames) for i in selected)
          and selected == sorted(set(selected)), 'expected verified capture selection')
    check({f.name for f in captures.glob('*.ppm')} == {f'{i-1}.ppm' for i in selected},
          'screenshots do not correspond to requested scene numbers')
    rows = []
    for i in selected:
        entry = frames[i-1]
        swap = entry['swapchain']
        check(swap['frame'] == i and entry['readback'] and entry['pixelFormat'] in (80, 81),
              'missing or invalid presentation')
        path = captures/f'{i-1}.ppm'
        with Image.open(folder/'captures'/f'scene-{i}.png') as raw, Image.open(path) as visible:
            check(raw.format == 'PNG' and raw.size == (1920, 1080) and raw.mode == 'RGBA'
                  and hashlib.sha256(raw.tobytes('raw', 'BGRA')).hexdigest() == entry['bgraSha256'],
                  'drawable changed')
            check(visible.format == 'PPM' and visible.mode == 'RGB'
                  and visible.size == (swap['width'], swap['height'])
                  and max(visible.size) <= 8192 and visible.width*visible.height <= 16 << 20,
                  'wrong swapchain image')
            result = compare(np.asarray(raw)[:, :, :3], np.asarray(visible), entry['pixelFormat'] == 81)
        rows.append(dict(scene=i, pixelFormat=entry['pixelFormat'], drawableSha256=entry['bgraSha256'],
                         presentedSha256=hashlib.sha256(path.read_bytes()).hexdigest(), **result))
    return rows


def check_bgra8(rows):
    """Regression envelope for filtered BGRA8Unorm on the tested RTX path."""
    check(rows and all(r['pixelFormat'] == 80 for r in rows), 'expected BGRA8Unorm')
    for row in rows:
        white_delta = row['measured']['nearWhite'] - row['reference']['nearWhite']
        check(row['maxDelta'] <= 2 and row['mae'] <= .05 and abs(white_delta) <= .0001,
              f"scene {row['scene']} exceeds the BGRA8 presentation tolerance")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('folder', type=Path)
    p.add_argument('captures', type=Path)
    p.add_argument('--check-bgra8', action='store_true',
                   help='apply the measured RTX BGRA8Unorm regression envelope')
    args = p.parse_args()
    rows = verify(args.folder, args.captures)
    if args.check_bgra8:
        check_bgra8(rows)
    print(json.dumps(rows, indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
