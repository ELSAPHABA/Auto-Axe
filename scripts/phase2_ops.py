"""Phase 2 operational entry point. Never initialize or seed real DBs."""

import argparse
import hashlib
import json
import re
import ssl
import subprocess
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from urllib.parse import parse_qsl, urlsplit
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "infra/compose/phase2-operational.yaml"
SECURITY = ROOT / "infra/compose/security"
BROWSER_PROFILE = "seccomp:./security/chromium-seccomp.json"
BROWSER_PROFILE_SHA256 = "77b352bf6d10708bea372c0067ad4ba9b45b082746bebc93274648735399f850"
SCRAPER_EGRESS = {
    "cnn-worker": "cnn-egress",
    "dram-worker": "dram-egress",
    "toss-worker": "toss-egress",
    "fedwatch-worker": "fedwatch-egress",
    "fedwatch-archive-worker": "fedwatch-archive-egress",
}
BROWSER_SERVICES = set(SCRAPER_EGRESS)
PROFILES = (
    "official", "mexc", "binance-qqq", "ratios", "yahoo-treasury", "treasury-fallback",
    "treasury-official",
    "binance-spot", "binance-metals", "oil", "vix", "equity-volume",
    "equity-daily", "pizzint", "cnn", "dram", "toss", "fedwatch", "fedwatch-archive",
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


def mounted_file(service, container_path):
    """Resolve only an exact file or directory bind already checked read-only."""
    # Container paths use POSIX semantics, including on Windows hosts.
    target = PurePosixPath(container_path)
    for mount in service.get("volumes", []):
        if mount.get("type") != "bind" or not mount.get("read_only"):
            continue
        try:
            relative = target.relative_to(PurePosixPath(mount["target"]))
        except ValueError:
            continue
        path = Path(mount["source"]).joinpath(*relative.parts)
        if not path.is_file():
            raise ValueError("required evidence/TLS file missing: " + target.name)
        return path
    raise ValueError("required read-only file mount missing: " + target.name)


def validate_fedwatch_files(services):
    """Verify actual bytes, not merely a hex-shaped digest or directory path."""
    for name in ("fedwatch-worker", "fedwatch-archive-worker"):
        if name not in services:
            continue
        worker = services[name]
        broker = services["scrape-broker"]
        worker_env, broker_env = worker["environment"], broker["environment"]
        for svc, env, keys in (
            (worker, worker_env, ("AUTOAXE_SCRAPE_BROKER_CA", "AUTOAXE_SCRAPER_CERT",
                                  "AUTOAXE_SCRAPER_KEY")),
            (broker, broker_env, ("AUTOAXE_SCRAPE_BROKER_CERT", "AUTOAXE_SCRAPE_BROKER_KEY",
                                  "AUTOAXE_SCRAPE_BROKER_CLIENT_CA")),
        ):
            for key in keys:
                path = mounted_file(svc, env[key])
                if not 0 < path.stat().st_size <= 1024 * 1024:
                    raise ValueError("invalid evidence/TLS file size: " + key)
        cert = mounted_file(worker, worker_env["AUTOAXE_SCRAPER_CERT"])
        try:
            leaf = re.search(rb"-----BEGIN CERTIFICATE-----[\s\S]+?-----END CERTIFICATE-----",
                             cert.read_bytes())
            if not leaf:
                raise ValueError("missing leaf")
            der = ssl.PEM_cert_to_DER_cert(leaf.group().decode("ascii"))
        except (ValueError, UnicodeError):
            raise ValueError("invalid FedWatch worker certificate") from None
        if hashlib.sha256(der).hexdigest() != broker_env["AUTOAXE_SCRAPER_CERT_SHA256"].lower():
            raise ValueError("FedWatch worker certificate fingerprint mismatch")
        if name == "fedwatch-worker":
            path = mounted_file(worker, worker_env["AUTOAXE_SCRAPE_DOM_CONTRACT"])
            with path.open("rb") as stream:
                raw = stream.read(16385)
            if (not 0 < len(raw) <= 16384 or
                    hashlib.sha256(raw).hexdigest() !=
                    worker_env["AUTOAXE_SCRAPE_DOM_CONTRACT_SHA256"]):
                raise ValueError("FedWatch DOM contract digest mismatch")
            validate_fedwatch_manifest_preflight(raw)
            if worker_env.get("AUTOAXE_FEDWATCH_CN_EGRESS_VERIFIED") != "1":
                raise ValueError("FedWatch China requires independently verified egress")


def validate_fedwatch_manifest_preflight(raw):
    """Reject incomplete/expired examples; the worker performs full validation."""
    try:
        manifest = json.loads(raw)
        expires = datetime.fromisoformat(manifest["expires_at"])
        frame = urlsplit(manifest["frame_url"])
        if (
            manifest["source_id"] != "cme_fedwatch"
            or manifest["source_url"] != "https://www.cmegroup.cn/fed-watch/"
            or type(manifest["permission_version"]) is not int
            or manifest["permission_version"] < 1
            or not isinstance(manifest["evidence_ref"], str)
            or not manifest["evidence_ref"].strip()
            or expires.utcoffset() is None
            or expires <= datetime.now(UTC)
            or (frame.scheme, frame.netloc, frame.path)
            != ("https", "cmegroup-tools.quikstrike.net", "/User/QuikStrikeTools.aspx")
            or frame.fragment
            or not frame.query
            or any(k.casefold() in {"insid", "qsid"} for k, _ in
                   parse_qsl(frame.query, keep_blank_values=True))
        ):
            raise ValueError("incomplete or expired")
    except (KeyError, TypeError, ValueError, AttributeError):
        raise ValueError("FedWatch DOM contract incomplete, expired or unreviewed entry") from None


def validate(config, *, operational=False):
    services = config["services"]
    networks = config["networks"]
    # A worker has precisely one provider zone plus the private broker control
    # network. A broker/scheduler must not gain provider-facing connectivity.
    zones = {
        name: {"control", egress} for name, egress in SCRAPER_EGRESS.items()
    }
    zones["scrape-broker"] = {"market", "control"}
    zones.update({name.removesuffix("-worker") + "-scheduler": {"market"}
                  for name in SCRAPER_EGRESS})
    for name, expected in zones.items():
        if name not in services:
            continue
        if set(services[name].get("networks", {})) != expected:
            raise ValueError("unexpected scraper zone membership: " + name)
        for zone in expected:
            network = networks.get(zone, {})
            if zone == "control":
                if network.get("internal") is not True or network.get("external"):
                    raise ValueError("scraper control network must be private and internal")
            elif network.get("external") is not True:
                raise ValueError("scraper requires an existing external zone: " + zone)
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
        if name in BROWSER_SERVICES:
            if (
                set(svc.get("security_opt", [])) != {"no-new-privileges:true", BROWSER_PROFILE}
                or set(svc.get("cap_drop", [])) != {"ALL"}
                or svc.get("cap_add")
                or not svc.get("read_only")
                or svc.get("pid")
                or svc.get("ipc") == "host"
            ):
                raise ValueError("browser sandbox boundary changed")
            verify_browser_profile()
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
        if name == "fedwatch-archive-worker" and env.get("AUTOAXE_FEDWATCH_ARCHIVE_EGRESS_VERIFIED") != "1":
            raise ValueError("FedWatch archive requires independently verified restricted egress")
        for mount in svc.get("volumes", []):
            if mount.get("type") == "bind" and not Path(mount["source"]).exists():
                raise ValueError(f"missing read-only evidence/TLS mount for {name}")
    validate_fedwatch_files(services)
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


def verify_browser_profile():
    if hashlib.sha256((SECURITY / "chromium-seccomp.json").read_bytes()).hexdigest() != BROWSER_PROFILE_SHA256:
        raise ValueError("browser seccomp profile digest mismatch")


def browser_check():
    """Build and attest the browser image without DB, provider or TLS secrets."""
    verify_browser_profile()
    image = "autoaxe-browser-preflight:local"
    subprocess.run(
        ["docker", "build", "--target", "toss-browser", "-f", "apps/scraper/Dockerfile",
         "-t", image, "."], cwd=ROOT, check=True,
    )
    name = "autoaxe-browser-check-" + uuid4().hex
    try:
        subprocess.run(
        ["docker", "run", "--rm", "--name", name, "--network", "none", "--read-only",
         "--tmpfs", "/tmp", "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true",
         "--security-opt", f"seccomp={SECURITY / 'chromium-seccomp.json'}",
         "--init", "--pids-limit", "128", "--memory", "1g", "--cpus", "0.5",
         "--shm-size", "128m", "--user", "10003:10003",
         "--mount", f"type=bind,source={SECURITY / 'browser_smoke.py'},target=/run/browser_smoke.py,readonly",
         "--entrypoint", "/app/.venv/bin/python", image, "/run/browser_smoke.py"],
            cwd=ROOT, check=True, timeout=60,
        )
    except subprocess.TimeoutExpired:
        subprocess.run(["docker", "rm", "-f", name], cwd=ROOT, capture_output=True, timeout=10, check=False)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, default=ROOT / ".env.phase2")
    parser.add_argument("--profile", action="append", choices=PROFILES, default=[])
    parser.add_argument("action", choices=("config", "preflight", "up", "ps", "logs", "down", "browser-check", "fedwatch-status"))
    parser.add_argument("--confirm-existing-infra", action="store_true")
    parser.add_argument("--confirm-egress", action="store_true")
    args = parser.parse_args()
    base = ["docker", "compose", "--env-file", str(args.env_file.resolve()), "-f", str(COMPOSE)]
    for profile in sorted(set(args.profile)):
        base += ["--profile", profile]
    try:
        if args.action == "browser-check":
            browser_check()
        elif args.action in {"config", "preflight", "up", "fedwatch-status"}:
            if not args.env_file.is_file():
                raise ValueError("operational environment file missing")
            config = json.loads(captured(base + ["config", "--format", "json"]))
            validate(config, operational=args.action != "config")
            if args.action == "config":
                print("Phase 2 configuration validated (no service started)")
                return
            if args.action == "preflight":
                print("Phase 2 operational configuration/networks validated (no service or provider/DB call)")
                return
            if args.action == "fedwatch-status":
                if not args.confirm_existing_infra:
                    raise ValueError("explicit existing-infrastructure confirmation required")
                selected = set(args.profile) & {"fedwatch", "fedwatch-archive"}
                if not selected:
                    raise ValueError("select a FedWatch profile for read-only status")
                service = sorted(selected)[0] + "-scheduler"
                subprocess.run(base + ["build", service], cwd=ROOT, check=True)
                subprocess.run(base + ["run", "--rm", "--no-deps", "-T", service,
                                "/app/.venv/bin/python", "-m",
                                "autoaxe.entrypoints.fedwatch_status"], cwd=ROOT, check=True)
                return
            if not args.confirm_existing_infra or args.profile and not args.confirm_egress:
                raise ValueError("explicit existing-infrastructure and selected egress confirmation required")
            if BROWSER_SERVICES & config["services"].keys():
                browser_check()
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
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        # Do not stringify process errors; the command can contain secrets.
        parser.exit(1, f"Phase 2 operation refused: {exc if isinstance(exc, ValueError) else 'command failed'}\n")


if __name__ == "__main__":
    main()
