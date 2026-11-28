"""Phase 2 operational entry point. Never bootstrap, grant, or seed real DBs."""

import argparse
import json
import re
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "infra/compose/phase2-operational.yaml"
PROFILES = (
    "official", "mexc", "binance-qqq", "ratios", "yahoo-treasury", "treasury-fallback",
    "binance-spot", "binance-metals", "oil", "vix", "equity-volume",
    "equity-daily", "pizzint", "cnn", "dram", "toss", "fedwatch",
)
CORE_ENV = (
    "AUTOAXE_APP_RUNTIME_DSN", "AUTOAXE_MARKET_READ_DSN",
    "AUTOAXE_OWNER_SUBJECT_REF", "AUTOAXE_PUBLIC_ORIGIN", "AUTOAXE_OIDC_ISSUER",
    "AUTOAXE_OIDC_CLIENT_ID", "AUTOAXE_OIDC_REDIRECT_URI", "AUTOAXE_SESSION_KEY",
)
DEFERRED = {"AUTOAXE_BEA_API_KEY", "AUTOAXE_CENSUS_API_KEY", "AUTOAXE_FRED_API_KEY",
            "AUTOAXE_SEC_CONTACT"}


def captured(command):
    # Expanded Compose contains credentials. Never echo it or exception output.
    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    if result.returncode:
        raise ValueError("Docker configuration or infrastructure inspection failed")
    return result.stdout


def validate(config, *, operational=False):
    services = config["services"]
    for name, svc in services.items():
        env = svc.get("environment", {})
        if DEFERRED & set(env):
            raise ValueError("deferred API credentials must not enter operational services")
        if env.get("AUTOAXE_LIVE_ENABLED", "false") != "false" or env.get(
            "AUTOAXE_EXTERNAL_MCP_ENABLED", "false"
        ) != "false":
            raise ValueError("live/MCP execution must remain disabled")
        if svc.get("privileged") or svc.get("ports") or svc.get("network_mode"):
            raise ValueError("unexpected privilege, public port or network mode")
        for mount in svc.get("volumes", []):
            if not mount.get("read_only") or "docker.sock" in str(mount).lower():
                raise ValueError("unsafe operational bind mount")
        if name.endswith("-worker"):
            if set(svc["networks"]) & {"market", "identity", "app", "edge"}:
                raise ValueError("scraper cannot join database or API network")
            if any("DSN" in key or "API_KEY" in key for key in env):
                raise ValueError("scraper cannot have DB or provider credentials")
    official = services.get("official", {})
    if set(official.get("command", [])) & {
        "bea_calendar", "bea_gdp", "bea_pce", "census_calendar",
        "census_retail_calendar", "census_retail", "fred_lower", "fred_upper",
        "sec_filings", "sec_edgar",
    }:
        raise ValueError("deferred source accidentally enabled")
    if not operational:
        return
    api = services["api"]["environment"]
    required = set(CORE_ENV)
    for key in required:
        if not api.get(key):
            raise ValueError(f"missing core setting: {key}")
    for key in ("AUTOAXE_PUBLIC_ORIGIN", "AUTOAXE_OIDC_ISSUER", "AUTOAXE_OIDC_REDIRECT_URI"):
        u = urlsplit(api[key])
        if u.scheme != "https" or not u.hostname or u.username or u.password:
            raise ValueError(f"HTTPS setting required: {key}")
    if len(api["AUTOAXE_SESSION_KEY"]) < 40:
        raise ValueError("session key missing or invalid")
    for name, svc in services.items():
        env = svc.get("environment", {})
        for key, value in env.items():
            if key.endswith("_DSN") and not value:
                raise ValueError(f"missing runtime setting: {key}")
            if key.endswith("_SHA256") and not re.fullmatch(r"[a-fA-F0-9]{64}", value or ""):
                raise ValueError(f"missing digest: {key}")
        if name == "vix" and not svc["command"][-2].strip():
            raise ValueError("VIX requires an exact reviewed evidence reference")
        if name == "toss-worker" and env.get("AUTOAXE_TOSS_EGRESS_VERIFIED") != "1":
            raise ValueError("Toss requires independently verified restricted egress")
        if name == "fedwatch-worker" and env.get("AUTOAXE_FEDWATCH_EGRESS_VERIFIED") != "1":
            raise ValueError("FedWatch requires independently verified restricted egress")
        for mount in svc.get("volumes", []):
            if mount.get("type") == "bind" and not Path(mount["source"]).exists():
                raise ValueError(f"missing read-only evidence/TLS mount for {name}")
    active_networks = {name for svc in services.values() for name in svc.get("networks", {})}
    external = {}
    for name in active_networks:
        network = config["networks"][name]
        if network.get("external"):
            actual = network["name"]
            if not actual or actual.startswith("unconfigured-"):
                raise ValueError(f"missing external network: {name}")
            if actual in external.values():
                raise ValueError("private and egress network names must be distinct")
            external[name] = actual
    for name, actual in external.items():
        result = json.loads(captured(["docker", "network", "inspect", actual]))
        if len(result) != 1 or name in {"app", "market"} and not result[0]["Internal"]:
            raise ValueError(f"required isolated network unavailable: {name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, default=ROOT / ".env.phase2")
    parser.add_argument("--profile", action="append", choices=PROFILES, default=[])
    parser.add_argument("action", choices=("config", "up", "ps", "logs", "down"))
    parser.add_argument("--confirm-existing-infra", action="store_true")
    parser.add_argument("--confirm-egress", action="store_true")
    args = parser.parse_args()
    base = ["docker", "compose", "--env-file", str(args.env_file.resolve()), "-f", str(COMPOSE)]
    for profile in sorted(set(args.profile)):
        base += ["--profile", profile]
    try:
        if args.action in {"config", "up"}:
            config = json.loads(captured(base + ["config", "--format", "json"]))
            validate(config, operational=args.action == "up")
            if args.action == "config":
                print("Phase 2 configuration validated (no service started)")
                return
            if not args.confirm_existing_infra or args.profile and not args.confirm_egress:
                raise ValueError("explicit existing-infrastructure and selected egress confirmation required")
            # Preflight is inside the API image, using only read/app roles.
            # No credentials are printed and no DB initialization occurs.
            subprocess.run(base + ["build", "api"], cwd=ROOT, check=True)
            subprocess.run(base + ["run", "--rm", "--no-deps", "-T", "api",
                            "/app/.venv/bin/python", "-m",
                            "autoaxe.entrypoints.operational_preflight"], cwd=ROOT, check=True)
            subprocess.run(base + ["up", "-d", "--build", "--wait"], cwd=ROOT, check=True)
        else:
            command = {"ps": ["ps", "--all"], "logs": ["logs", "--tail", "100"],
                       "down": ["down"]}[args.action]
            subprocess.run(base + command, cwd=ROOT, check=True)
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        # Do not stringify process errors; the command can contain secrets.
        parser.exit(1, f"Phase 2 operation refused: {exc if isinstance(exc, ValueError) else 'command failed'}\n")


if __name__ == "__main__":
    main()
