"""Credential-free operational Compose and checked-in browser policy checks."""

import copy
import json
import unittest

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


if __name__ == "__main__":
    unittest.main()
