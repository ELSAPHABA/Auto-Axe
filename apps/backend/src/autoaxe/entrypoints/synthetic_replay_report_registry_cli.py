"""Offline operator verification and explicit approval of synthetic replay aggregates."""

import sys
from collections.abc import Sequence
from pathlib import Path

from autoaxe.domain.synthetic_replay_report import (
    MAX_REPORT_BYTES,
    validate_synthetic_replay_report,
)
from autoaxe.entrypoints.friday_research_report_cli import _Arguments, _read, _trusted_root
from autoaxe.infrastructure.synthetic_replay_report_registry import (
    approve_synthetic_replay_report,
    read_approved_synthetic_replay_report,
)


def _once(values: list[str]) -> str:
    if len(values) != 1:
        raise ValueError("each replay registry argument is required exactly once")
    return values[0]


def _source(path: Path) -> bytes:
    _trusted_root(path.parent)
    body = _read(path, MAX_REPORT_BYTES + 1)
    # S69 CLI adds exactly one LF on stdout; this is transport framing, not part
    # of the canonical envelope. Do NOT trim other whitespace or normalize CRLF.
    return body[:-1] if body.endswith(b"\n") else body


def main(argv: Sequence[str] | None = None) -> int:
    parser = _Arguments(
        allow_abbrev=False, description="Verify or explicitly approve a synthetic replay report."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    verify = sub.add_parser("verify", allow_abbrev=False)
    write = sub.add_parser("import", allow_abbrev=False)
    read = sub.add_parser("read", allow_abbrev=False)
    for cmd in (verify, write, read):
        cmd.add_argument("--report-sha256", action="append", required=True)
    for cmd in (verify, write):
        cmd.add_argument("--source-file", action="append", required=True)
    for cmd in (write, read):
        for option in ("--registry-root", "--owner-subject-ref", "--report-id"):
            cmd.add_argument(option, action="append", required=True)
    write.add_argument("--approve", action="count", default=0)
    read.add_argument("--approval-sha256", action="append", required=True)
    try:
        args = parser.parse_args(argv)
        report_pin = _once(args.report_sha256)
        if args.command == "verify":
            body = _source(Path(_once(args.source_file)))
            validate_synthetic_replay_report(body, report_pin)
        else:
            root = Path(_once(args.registry_root))
            owner = _once(args.owner_subject_ref)
            report_id = _once(args.report_id)
            if args.command == "import":
                if args.approve != 1:
                    raise ValueError("one explicit approval is required")
                path = Path(_once(args.source_file))
                _trusted_root(path.parent)
                _trusted_root(root)
                if path.parent.samefile(root):
                    raise ValueError("source and registry directories must differ")
                approval = approve_synthetic_replay_report(
                    body=_source(path),
                    registry_root=root,
                    owner_subject_ref=owner,
                    report_id=report_id,
                    report_sha256=report_pin,
                    approved=True,
                )
                body = approval.encode("ascii")
            else:
                body = read_approved_synthetic_replay_report(
                    registry_root=root,
                    owner_subject_ref=owner,
                    report_id=report_id,
                    report_sha256=report_pin,
                    approval_sha256=_once(args.approval_sha256),
                )
    except SystemExit as exc:  # argparse --help
        return 0 if exc.code == 0 else 2
    except (OSError, ValueError, OverflowError, RecursionError, KeyboardInterrupt):
        print("Invalid synthetic replay report registry request.", file=sys.stderr)
        return 2
    sys.stdout.buffer.write(body + b"\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
