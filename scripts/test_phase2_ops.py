"""Credential-free operational Compose and checked-in browser policy checks."""

import base64
import copy
import hashlib
import json
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

import phase2_ops as ops


class OperationalConfigurationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = json.loads(ops.captured([
            "docker", "compose", "--env-file", "docs/examples/phase2.env.example",
            "-f", str(ops.COMPOSE), "--profile", "*", "config", "--format", "json",
        ]))

    def test_pinned_profile(self):
        ops.verify_browser_profile()
        path = ops.SECURITY / "chromium-seccomp.json"
        self.assertNotIn(b"\r", path.read_bytes())
        policy = json.loads(path.read_bytes())
        self.assertEqual(policy["defaultAction"], "SCMP_ACT_ERRNO")

    def test_all_profiles(self):
        ops.validate(self.config)
        self.assertEqual(
            set(ops.PROFILES),
            {p for s in self.config["services"].values() for p in s.get("profiles", [])},
        )

    def test_example_cannot_pass_operational_preflight(self):
        with self.assertRaisesRegex(ValueError, "missing core setting"):
            ops.validate(self.config, operational=True)

    def test_reject_unsafe_browser_settings(self):
        for name in ops.BROWSER_SERVICES:
            for key, value in (
                ("security_opt", ["no-new-privileges:true", "seccomp:unconfined"]),
                ("cap_add", ["SYS_ADMIN"]),
                ("cap_drop", []),
                ("read_only", False),
                ("ipc", "host"),
            ):
                with self.subTest(service=name, key=key):
                    cfg = copy.deepcopy(self.config)
                    cfg["services"][name][key] = value
                    with self.assertRaises(ValueError):
                        ops.validate(cfg)

    def test_all_browser_workers_reject_sandbox_drift(self):
        # These are actual Chromium-image workers in the rendered Compose,
        # not a list derived from the validator under test.
        for name in ("cnn-worker", "dram-worker", "fedwatch-archive-worker"):
            with self.subTest(service=name):
                cfg = copy.deepcopy(self.config)
                cfg["services"][name]["security_opt"] = [
                    "no-new-privileges:true", "seccomp:unconfined"
                ]
                with self.assertRaises(ValueError):
                    ops.validate(cfg)

    def test_scraper_zone_and_control_network_fail_closed(self):
        for name, net in (
            ("cnn-worker", "dram-egress"),
            ("dram-worker", "collector-egress"),
            ("scrape-broker", "collector-egress"),
            ("cnn-scheduler", "control"),
        ):
            with self.subTest(service=name, network=net):
                cfg = copy.deepcopy(self.config)
                cfg["services"][name]["networks"][net] = None
                with self.assertRaises(ValueError):
                    ops.validate(cfg)
        cfg = copy.deepcopy(self.config)
        cfg["networks"]["control"]["internal"] = False
        with self.assertRaises(ValueError):
            ops.validate(cfg)

    def test_fedwatch_actual_file_digests(self):
        # Synthetic byte fixture: this tests digest checks, not TLS trust.
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            worker = root / "worker"
            broker = root / "broker"
            worker.mkdir()
            broker.mkdir()
            der = b"synthetic leaf bytes"
            (worker / "worker.pem").write_bytes(
                b"-----BEGIN CERTIFICATE-----\n" + base64.b64encode(der)
                + b"\n-----END CERTIFICATE-----\n"
            )
            for file in (
                worker / "worker.key", worker / "server-ca.pem",
                broker / "server.pem", broker / "server.key", broker / "client-ca.pem",
            ):
                file.write_bytes(b"synthetic nonempty file")
            manifest = root / "manifest.json"
            manifest.write_text(json.dumps({
                "version": 6, "source_id": "cme_fedwatch",
                "source_url": "https://www.cmegroup.cn/fed-watch/",
                "permission_version": 1,
                "expires_at": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
                "evidence_ref": "synthetic digest unit test",
                "frame_url": "https://cmegroup-tools.quikstrike.net/User/QuikStrikeTools.aspx?fixture=1",
            }), encoding="utf-8")
            config = copy.deepcopy(self.config)
            services = config["services"]
            subset = {name: services[name] for name in (
                "fedwatch-worker", "fedwatch-archive-worker", "scrape-broker",
            )}
            for name, service in subset.items():
                for mount in service["volumes"]:
                    mount["source"] = str(
                        manifest if mount["target"] == "/run/fedwatch/contract.json"
                        else broker if name == "scrape-broker" else worker
                    )
            subset["scrape-broker"]["environment"]["AUTOAXE_SCRAPER_CERT_SHA256"] = (
                hashlib.sha256(der).hexdigest()
            )
            subset["fedwatch-worker"]["environment"]["AUTOAXE_SCRAPE_DOM_CONTRACT_SHA256"] = (
                hashlib.sha256(manifest.read_bytes()).hexdigest()
            )
            with self.assertRaisesRegex(ValueError, "China requires independently verified egress"):
                ops.validate_fedwatch_files(subset)
            subset["fedwatch-worker"]["environment"]["AUTOAXE_FEDWATCH_CN_EGRESS_VERIFIED"] = "1"
            ops.validate_fedwatch_files(subset)
            cn_data = json.loads(manifest.read_text(encoding="utf-8"))
            rejected = dict(cn_data)
            rejected["source_url"] = (
                "https://www.cmegroup.com/ko/markets/interest-rates/cme-fedwatch-tool.html"
            )
            manifest.write_text(json.dumps(rejected), encoding="utf-8")
            subset["fedwatch-worker"]["environment"]["AUTOAXE_SCRAPE_DOM_CONTRACT_SHA256"] = (
                hashlib.sha256(manifest.read_bytes()).hexdigest()
            )
            with self.assertRaisesRegex(ValueError, "contract incomplete"):
                ops.validate_fedwatch_files(subset)
            manifest.write_text(json.dumps(cn_data), encoding="utf-8")
            subset["fedwatch-worker"]["environment"]["AUTOAXE_SCRAPE_DOM_CONTRACT_SHA256"] = (
                hashlib.sha256(manifest.read_bytes()).hexdigest()
            )
            ops.validate_fedwatch_files(subset)
            manifest.write_bytes(b'{"version":5}')
            with self.assertRaisesRegex(ValueError, "DOM contract digest mismatch"):
                ops.validate_fedwatch_files(subset)
            manifest.write_bytes(
                (ops.ROOT / "docs/examples/fedwatch-v6.contract.example.json").read_bytes()
            )
            subset["fedwatch-worker"]["environment"]["AUTOAXE_SCRAPE_DOM_CONTRACT_SHA256"] = (
                hashlib.sha256(manifest.read_bytes()).hexdigest()
            )
            with self.assertRaisesRegex(ValueError, "contract incomplete"):
                ops.validate_fedwatch_files(subset)
            archive_only = {k: v for k, v in subset.items() if k != "fedwatch-worker"}
            ops.validate_fedwatch_files(archive_only)
            subset["scrape-broker"]["environment"]["AUTOAXE_SCRAPER_CERT_SHA256"] = "0" * 64
            with self.assertRaisesRegex(ValueError, "fingerprint mismatch"):
                ops.validate_fedwatch_files(archive_only)
            (worker / "worker.key").unlink()
            with self.assertRaisesRegex(ValueError, "TLS file missing: worker.key"):
                ops.validate_fedwatch_files(archive_only)


if __name__ == "__main__":
    unittest.main()
