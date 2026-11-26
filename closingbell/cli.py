"""Command-line JSON interface for closingbell."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

try:  # Normal package execution: python -m closingbell
    from .engine import SCHEMA_VERSION, analyze_document
except ImportError:  # Direct execution: python closingbell/cli.py
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from engine import SCHEMA_VERSION, analyze_document


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="closingbell",
        description="Replay synthetic workstation logs under all legal partial orders.",
    )
    parser.add_argument("path", nargs="?", help="path to JSON input; '-' or omitted means stdin")
    parser.add_argument(
        "-i", "--input", "--input-file", dest="input_path", help="alternative JSON input path"
    )
    parser.add_argument("-o", "--output", help="write the JSON report to this path")
    parser.add_argument("--compact", action="store_true", help="emit compact JSON")
    parser.add_argument(
        "--check",
        action="store_true",
        help="exit 1 when analysis succeeds but no legal total order exists",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    input_path = args.input_path or args.path
    try:
        if input_path and input_path != "-":
            text = Path(input_path).read_text(encoding="utf-8-sig")
        else:
            text = sys.stdin.read()
        document = json.loads(text)
    except (OSError, json.JSONDecodeError) as exc:
        report = {
            "schema_version": SCHEMA_VERSION,
            "status": "input_error",
            "legal": False,
            "conflicts": [{"code": "unreadable_json", "message": str(exc)}],
            "accesses": [],
        }
        sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        return 2

    report = analyze_document(document)
    rendered = json.dumps(
        report,
        # Default ASCII escaping is the safest choice for Windows pipes and
        # older JSON consumers; Chinese descriptions are escaped, not lost.
        ensure_ascii=True,
        separators=(",", ":") if args.compact else None,
        indent=None if args.compact else 2,
    )

    if args.output:
        Path(args.output).write_text(rendered + "\n", encoding="utf-8")
    else:
        sys.stdout.write(rendered + "\n")

    if args.check and not report.get("legal"):
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
