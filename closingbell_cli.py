#!/usr/bin/env python3
"""Convenience wrapper: ``python closingbell_cli.py input.json``."""

import sys
from pathlib import Path

# Make the sibling package importable even under ``python -I``.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from closingbell.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
