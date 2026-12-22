"""Offline operator import/read of immutable, owner-scoped synthetic report aggregates."""

import sys
from collections.abc import Sequence
from pathlib import Path

from autoaxe.entrypoints.friday_research_report_cli import _Arguments
from autoaxe.infrastructure.friday_research_registry import (
    approve_friday_research_report,
    read_approved_friday_research_report,
)


def _once(values: list[str]) -> str:
    if len(values) != 1:
        raise ValueError("each registry option must be specified once")
    return values[0]


def main(argv: Sequence[str] | None = None) -> int:
    parser = _Arguments(allow_abbrev=False, description="Manage a local synthetic report binding.")
    sub = parser.add_subparsers(dest="command", required=True)
    write = sub.add_parser("import", allow_abbrev=False)
    read = sub.add_parser("read", allow_abbrev=False)
    for cmd in (write, read):
        for option in ("--registry-root", "--owner-subject-ref", "--report-id"):
            cmd.add_argument(option, action="append", required=True)
    write.add_argument("--source-root", action="append", required=True)
    write.add_argument("--manifest-sha256", action="append", required=True)
    write.add_argument("--approve", action="count", default=0)
    read.add_argument("--approval-sha256", action="append", required=True)
    try:
        args = parser.parse_args(argv)
        root = Path(_once(args.registry_root))
        owner = _once(args.owner_subject_ref)
        report_id = _once(args.report_id)
        if args.command == "import":
            if args.approve != 1:
                raise ValueError("one explicit approval is required")
            pin = approve_friday_research_report(
                source_root=Path(_once(args.source_root)),
                registry_root=root,
                owner_subject_ref=owner,
                report_id=report_id,
                manifest_sha256=_once(args.manifest_sha256),
                approved=True,
            )
            body = pin.encode("ascii")
        else:
            body = read_approved_friday_research_report(
                registry_root=root,
                owner_subject_ref=owner,
                report_id=report_id,
                approval_sha256=_once(args.approval_sha256),
            )
    except SystemExit as exc:  # argparse --help
        return 0 if exc.code == 0 else 2
    except (OSError, ValueError, OverflowError):
        print("Invalid synthetic report registry request.", file=sys.stderr)
        return 2
    sys.stdout.buffer.write(body + b"\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
