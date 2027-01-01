"""Export one explicitly pinned completed synthetic condition-replay aggregate."""

import sys
from collections.abc import Sequence

from autoaxe.application.synthetic_replay_report import export_completed_replay_report
from autoaxe.entrypoints.synthetic_replay_job_cli import _Arguments, _connect_factory, _once


def main(argv: Sequence[str] | None = None) -> int:
    parser = _Arguments(
        allow_abbrev=False,
        description="Export a read-only aggregate of one pinned completed synthetic replay.",
    )
    parser.add_argument("--owner", action="append", required=True)
    parser.add_argument("--job-id", action="append", required=True)
    parser.add_argument("--request-sha256", action="append", required=True)
    parser.add_argument("--checkpoint-sha256", action="append", required=True)
    try:
        args = parser.parse_args(argv)
        owner = _once(args.owner)
        job_id = _once(args.job_id)
        request_sha256 = _once(args.request_sha256)
        checkpoint_sha256 = _once(args.checkpoint_sha256)
        body = export_completed_replay_report(
            _connect_factory(),
            owner=owner,
            job_id=job_id,
            request_sha256=request_sha256,
            checkpoint_sha256=checkpoint_sha256,
        )
    except SystemExit as exc:
        return 0 if exc.code == 0 else 2
    except (Exception, KeyboardInterrupt):
        print(
            "Synthetic replay report request failed; check the fixture and exact completed target.",
            file=sys.stderr,
        )
        return 2
    sys.stdout.buffer.write(body + b"\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
