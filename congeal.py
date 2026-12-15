"""Congeal CLI. Run with python -I -B congeal.py --help."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent / 'pebble-lab/darwin'))
from runner import main  # noqa: E402

if __name__ == '__main__':
    raise SystemExit(main())
