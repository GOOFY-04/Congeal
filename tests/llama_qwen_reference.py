"""Independent Qwen2 forward pass for the two fixed KLD chunks.

Uses NumPy and the upstream gguf dequantizers. Only the diagnostic tool
imports gguf. Guest inference and the normal test harness do not use it.
"""
import json
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import llama_distribution as dist  # noqa: E402
from llama_release import QWEN15, check  # noqa: E402


def logits(model, tokens):
    """Compute in float32 with causal GQA and split-half rotary positions."""
    import gguf
    reader = gguf.GGUFReader(model)
    params = {key[6:]: field.contents() for key, field in reader.fields.items() if key.startswith('qwen2.')}
    weights = {tensor.name: tensor for tensor in reader.tensors}
    layers, width = params['block_count'], params['embedding_length']
    nq, nk = params['attention.head_count'], params['attention.head_count_kv']
    dim, eps = width//nq, params['attention.layer_norm_rms_epsilon']
    batch, steps = tokens.shape
    positions = np.arange(steps, dtype='f')
    theta = positions[:, None] * params['rope.freq_base']**(-np.arange(0, dim, 2, dtype='f') / dim)
    cos, sin = np.cos(theta), np.sin(theta)
    mask = np.triu(np.full((steps, steps), -np.inf, dtype='f'), 1)

    def tensor(name, rows=slice(None)):
        t = weights[name]
        return gguf.dequantize(t.data[rows], t.tensor_type)

    def rope(x):
        a, b = np.split(x, 2, axis=-1)
        return np.concatenate((a*cos-b*sin, a*sin+b*cos), axis=-1)

    def norm(x, layer):
        return x / np.sqrt((x*x).mean(axis=-1, keepdims=True)+eps) * tensor(layer+'.weight')

    x = tensor('token_embd.weight', tokens.ravel()).reshape(batch, steps, width)
    for i in range(layers):
        base = f'blk.{i}.'
        h = norm(x, base+'attn_norm')

        def attention_input(key, heads):
            name = base+'attn_'+key
            y = h @ tensor(name+'.weight').T + tensor(name+'.bias')
            return y.reshape(batch, steps, heads, dim).transpose(0, 2, 1, 3)

        q = rope(attention_input('q', nq))
        k = np.repeat(rope(attention_input('k', nk)), nq//nk, axis=1)
        v = np.repeat(attention_input('v', nk), nq//nk, axis=1)
        a = (q @ k.swapaxes(-1, -2)) * np.float32(dim**-0.5) + mask
        a = np.exp(a-a.max(axis=-1, keepdims=True))
        h = ((a/a.sum(axis=-1, keepdims=True)) @ v).transpose(0, 2, 1, 3)
        x = x + h.reshape(batch, steps, width) @ tensor(base+'attn_output.weight').T
        h = norm(x, base+'ffn_norm')
        gate = h @ tensor(base+'ffn_gate.weight').T
        up = h @ tensor(base+'ffn_up.weight').T
        h = (gate/(1+np.exp(-gate))) * up
        x = x + h @ tensor(base+'ffn_down.weight').T

    h = norm(x[:, steps//2:-1], 'output_norm').reshape(-1, width)
    output = 'output.weight' if 'output.weight' in weights else 'token_embd.weight'
    n = len(weights[output].data)
    return np.concatenate([h @ tensor(output, slice(j, j+2048)).T for j in range(0, n, 2048)], axis=-1)


def reference(model, ids):
    scores = logits(model, ids).astype('f8')
    check(scores.shape == (dist.ROWS, 151936) and np.isfinite(scores).all(), 'invalid logits')
    scores -= scores.max(axis=-1, keepdims=True)
    targets = ids[:, dist.CONTEXT//2+1:].ravel()
    normalizer = np.exp(scores).sum(axis=-1)
    ppl = np.exp((np.log(normalizer)-scores[np.arange(dist.ROWS), targets]).mean())
    # Use the same 16-log-unit clipping window as b13743's KLD writer.
    p = np.exp(np.maximum(scores, -16))
    return float(ppl), p/p.sum(axis=1, keepdims=True)


def main():
    args = dist.arguments(__doc__)
    check(args.model.name in (QWEN15, 'qwen2.5-0.5b-instruct-q4_k_m.gguf'), 'expected a pinned Qwen model')
    runs = dist.controls(args)
    with (args.out/'cpu.kld').open('rb') as src:
        ids = np.frombuffer(src.read(dist.HEADER), '<i4', offset=20).reshape(dist.CHUNKS, dist.CONTEXT)
    ref = reference(args.model, ids)
    modes = {k: dist.compare(ref, v) for k, v in runs.items()}
    print(json.dumps(dict(model=args.model.name, referencePpl=ref[0], modes=modes), indent=2, allow_nan=False))
    # A separate float32 guard for the SIMD32 implementation. Leave the
    # original translated CPU comparison and its thresholds unchanged.
    m = modes['simd']
    check(abs(m['relativePpl']) < 0.002 and m['top1Matches'] == dist.ROWS
          and m['meanTotalVariation'] < 0.002 and m['meanKL'] < 0.00001,
          'SIMD32 outside short-input float32 reference limits')


if __name__ == '__main__':
    main()
