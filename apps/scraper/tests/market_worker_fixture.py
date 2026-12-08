"""Synthetic DRAM and Toss responses through the real loopback mTLS worker."""

import argparse
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from autoaxe_scraper import dram_fetcher, toss_browser
from autoaxe_scraper.reviewed_dom import DOMContract
from autoaxe_scraper.worker import TLSBroker, run_once


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", choices=("dramexchange", "toss"))
    parser.add_argument("port", type=int)
    parser.add_argument("cert_dir", type=Path)
    parser.add_argument("version", type=int)
    args = parser.parse_args()
    broker = TLSBroker(
        "127.0.0.1",
        args.port,
        str(args.cert_dir / "ca.pem"),
        str(args.cert_dir / "worker.pem"),
        str(args.cert_dir / "worker.key"),
    )
    with pytest.MonkeyPatch.context() as patch:
        if args.source == "dramexchange":
            contract = DOMContract(
                args.source,
                args.version,
                datetime.now(UTC) + timedelta(hours=1),
                {"root": "#module", "title": "h2", "table": "table", "timestamp": "p"},
            )

            def fetch(*, permit, **kwargs):
                permit()
                return (
                    '<div id="module"><h2>Module Spot Price</h2>'
                    "<p>Last Update:Aug.3 2026 14:40 (GMT+8)</p>"
                    "<table><tr><th>Item</th><th>Weekly High</th>"
                    "<th>Session Average</th></tr>"
                    "<tr><td>DDR5 UDIMM 16GB 4800/5600</td><td>15</td><td>12.5</td></tr>"
                    "<tr><td>DDR5 RDIMM 32GB 4800/5600</td><td>30</td><td>22.5</td></tr>"
                    "</table></div>"
                )

            patch.setattr(dram_fetcher, "fetch_dramexchange_html", fetch)
            assert run_once(broker, args.source, contract=contract) == "quarantined"
        else:
            patch.setenv("AUTOAXE_TOSS_EGRESS_VERIFIED", "1")
            patch.setattr(
                toss_browser,
                "fetch_static",
                lambda: toss_browser.parse_row("미국 국채 2년\n4.2\n+0.1%"),
            )
            assert run_once(broker, args.source) == "quarantined"


if __name__ == "__main__":
    main()
