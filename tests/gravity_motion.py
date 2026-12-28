"""Find comparable in-flight Vulkan and Metal views by spatial structure.

The native directory contains 1920x1080 PPMs written by the Vulkan SDK
screenshot layer. Frame numbers include application loading. Match the scene
before looking at the highlight statistics, and report weak matches too.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gravity_image import load_rgb, luma, stats  # noqa: E402


def features(rgb):
    """Average 24x24 tiles inside a fixed margin without corner overlays."""
    values = luma(rgb[72:1008, 96:1824])
    tiles = values.reshape(39, 24, 72, 24).mean(axis=(1, 3), dtype=np.float64)
    centered = tiles.ravel() - tiles.mean()
    norm = np.linalg.norm(centered)
    return centered / norm if norm > 0 else np.zeros_like(centered)


def pixels(path):
    with Image.open(path) as im:
        if im.format != 'PPM' or im.size != (1920, 1080) or im.mode != 'RGB':
            raise ValueError('expected 1920x1080 RGB PPM')
        return np.array(im, dtype=np.float32)


def report(path, rgb):
    region = rgb[72:1008, 96:1824]
    values = stats(luma(region))
    values['rgbMean'] = region.mean(axis=(0, 1), dtype=np.float64).tolist()
    values['sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
    return values


def match(native, translated):
    native_frames = sorted((int(p.stem), p) for p in native.glob('*.ppm') if p.stem.isdigit())
    if len(native_frames) < 2:
        raise ValueError('need multiple native frames')
    references = np.stack([features(pixels(p)) for _, p in native_frames])
    frames = sorted((int(p.stem[6:]), p) for p in translated.glob('scene-*.png')
                    if p.stem[6:].isdigit())
    if not frames:
        raise ValueError('no in-flight Metal frames')
    results = []
    for ordinal, path in frames:
        scene = load_rgb(path)
        scores = references @ features(scene)
        order = np.argsort(-scores, kind='stable')
        best, runner_up = order[:2]
        frame, ref = native_frames[best]
        results.append(dict(ordinal=ordinal, nativeFrame=frame,
                            correlation=float(scores[best]), secondBest=float(scores[runner_up]),
                            reference=report(ref, pixels(ref)), candidate=report(path, scene)))
    return dict(nativeFrames=len(native_frames), matches=results)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('native', type=Path)
    parser.add_argument('translated', type=Path)
    args = parser.parse_args()
    print(json.dumps(match(args.native, args.translated), indent=2, allow_nan=False))
