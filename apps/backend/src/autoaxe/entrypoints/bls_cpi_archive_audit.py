"""Qualify a previously and lawfully retained BLS CPI archive; no network or DB."""

import argparse
import json
from datetime import datetime
from pathlib import Path

from autoaxe.domain.bls_cpi_archive import MAX_BYTES, qualify_cpi_archive


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive-file", type=Path, required=True)
    parser.add_argument("--source-url", required=True)
    parser.add_argument(
        "--received-at",
        required=True,
        help="Independently recorded original receipt, not a guessed publication timestamp",
    )
    args = parser.parse_args()
    try:
        with args.archive_file.open("rb") as file:
            raw = file.read(MAX_BYTES + 1)
        received = datetime.fromisoformat(args.received_at)
        result = qualify_cpi_archive(raw, args.source_url, received)
    except (OSError, ValueError, OverflowError):
        raise SystemExit("BLS archive qualification refused: invalid evidence") from None
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
