"""Check the texture selected across multiple control-flow paths on the GPU."""

from pathlib import Path

from handle_gpu import run


if __name__ == '__main__':
    # Expected binding for every thread in one group, sampled with both filters.
    run(
        Path(__file__).with_suffix('.metal'),
        {
            'nested': [5] * 4 + [4] * 4 + [5] * 4 + [0, 1, 2, 3],
            'two_arrays': [slot for other in range(4, 8) for slot in [other] * 4 + [0, 1, 2, 3]],
            'local_table': [1] * 4 + [2, 0, 3, 1] + [0] * 4 + [2, 0, 3, 1],
        },
        sampler_count=1,
    )
