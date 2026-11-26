#!/usr/bin/env python3
"""JSON CLI entry point: ``python closingbell.py input.json``."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from closingbell.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
