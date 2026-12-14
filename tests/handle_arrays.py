"""Exercise array base selection and a constexpr sampler in the same library."""
from pathlib import Path

from handle_gpu import run


if __name__ == '__main__':
    run(
        Path(__file__).with_suffix('.metal'),
        {'shared_index': [4, 5, 6, 7, 0, 1, 2, 3], 'fallback_filter': [0] * 8},
        sampler_count=2,
        fixed_nearest={'fallback_filter': {0, 1, 4, 5}},
    )
