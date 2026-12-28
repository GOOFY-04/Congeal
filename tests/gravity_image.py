"""Measure saved 1080p GravityMark RGB output without comparing score overlays."""
import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
from PIL import Image


def load_rgb(path):
    with Image.open(path) as image:
        if image.format != 'PNG' or image.size != (1920, 1080) or image.mode not in ('RGB', 'RGBA'):
            raise ValueError('expected a 1920x1080 RGB or RGBA PNG')
        return np.array(image.convert('RGB'), dtype=np.float32)


def regions():
    # Fix these rectangles before seeing the candidate. The central score
    # panel, outer controls, branding and platform labels never enter a sample.
    y, x = np.ogrid[:1080, :1920]
    valid = (y >= 80) & (y < 1000) & ((x < 700) | (x >= 1220) | (y < 280) | (y >= 790))
    return {
        'scene': valid,
        'sky': valid & (y < 220),
        'planet': valid & (x >= 404) & (x < 696) & (y >= 260) & (y < 490),
        'belt': valid & (x >= 1240) & (x < 1880) & (y >= 375) & (y < 930),
    }


def luma(image):
    # Encoded 8-bit code values, not physical luminance.
    return image[..., 0] * 0.299 + image[..., 1] * 0.587 + image[..., 2] * 0.114


def stats(values):
    return dict(mean=float(values.mean(dtype=np.float64)), p95=float(np.percentile(values, 95)),
                p99=float(np.percentile(values, 99)), nearWhite=float((values >= 249.5).mean()),
                white=float((values >= 254.5).mean()))


def compare(ref, candidate):
    if ref.shape != (1080, 1920, 3) or ref.shape != candidate.shape:
        raise ValueError('comparison requires two 1920x1080 RGB frames')
    ref = np.asarray(ref, dtype=np.float32)
    candidate = np.asarray(candidate, dtype=np.float32)
    ref_l, got_l = luma(ref), luma(candidate)
    result = {}
    for key, mask in regions().items():
        r, t = ref_l[mask], got_l[mask]
        delta = t-r
        original = ref[mask]
        rendered = candidate[mask]
        result[key] = dict(pixels=int(mask.sum()), reference=stats(r), candidate=stats(t),
                           meanDelta=float(delta.mean(dtype=np.float64)),
                           meanAbsoluteDelta=float(abs(delta).mean(dtype=np.float64)),
                           rgbMAE=float(abs(original-rendered).mean(dtype=np.float64)))
        # A single saturated color can be hidden in a weighted luma average.
        for name, rgb in (('reference', original), ('candidate', rendered)):
            result[key][name]['channelClipping'] = (rgb >= 254.5).mean(axis=0).tolist()
    # Compare block means only over blocks containing no overlay. Individual
    # asteroid positions and TAA history depend on each platform's timing.
    def blocks(a):
        return a.reshape(27, 40, 48, 40).mean(axis=(1, 3), dtype=np.float64)
    keep = blocks(regions()['scene'].astype(np.float32)) == 1
    a, b = blocks(ref_l)[keep], blocks(got_l)[keep]
    corr = np.corrcoef(a, b)[0, 1] if np.ptp(a) > 0 and np.ptp(b) > 0 else 0
    result['structure'] = dict(blocks=int(len(a)), correlation=float(corr),
                               meanAbsoluteDelta=float(abs(b-a).mean()))
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('reference', type=Path)
    parser.add_argument('candidate', type=Path)
    opts = parser.parse_args()
    result = compare(load_rgb(opts.reference), load_rgb(opts.candidate))
    for key in ('reference', 'candidate'):
        result[key + 'Sha256'] = hashlib.sha256(getattr(opts, key).read_bytes()).hexdigest()
    print(json.dumps(result, indent=2, allow_nan=False))
