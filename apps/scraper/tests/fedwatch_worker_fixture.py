"""Test-only entrypoint: actual worker to a local ephemeral mTLS broker."""

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from test_fedwatch_native import exercise_v6_fixture

from autoaxe_scraper.worker import TLSBroker, run_once


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("ok", "rate_limit"))
    parser.add_argument("port", type=int)
    parser.add_argument("cert_dir", type=Path)
    parser.add_argument("permission_version", type=int)
    args = parser.parse_args()
    # Never accept external broker URLs, provider endpoints or manifests.
    broker = TLSBroker(
        "127.0.0.1",
        args.port,
        str(args.cert_dir / "ca.pem"),
        str(args.cert_dir / "worker.pem"),
        str(args.cert_dir / "worker.key"),
    )
    with TemporaryDirectory(prefix="fedwatch-worker-fixture-") as tmp:
        with pytest.MonkeyPatch.context() as patch:
            exercise_v6_fixture(
                patch,
                Path(tmp),
                args.mode,
                capture=lambda c: run_once(broker, "cme_fedwatch", contract=c),
                permission_version=args.permission_version,
            )
    print("offline FedWatch worker fixture passed")


if __name__ == "__main__":
    main()
