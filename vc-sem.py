#!/usr/bin/env python3

import sys
from pathlib import Path


if __package__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from voltcraft_sem_3600bt.cli import main


if __name__ == "__main__":
    raise SystemExit(main())
