"""Offline acceptance helper for the actual operational Compose profiles.

Called only by phase2_core_smoke.py with a new disposable database and internal
networks. Never accepts a production DSN, manifest, or Compose project.
"""

import hashlib
import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from phase2_ops import ROOT, validate

PRIMARY = "cme_fedwatch"
ARCHIVE = "cme_fedwatch_archive"
SID = "US_FED_RATE_PROBABILITY"
ARCHIVE_SID = SID + "_ARCHIVE"
SERVICES = ("fedwatch-scheduler", "fedwatch-archive-scheduler")
WORKERS = ("fedwatch-worker", "fedwatch-archive-worker")

# This code runs in a dedicated admin container only, with the disposable
# bootstrap environment. No admin DSN enters a runtime service.
ADMIN = """
import json, os, sys, time
from datetime import UTC, datetime
import psycopg
from psycopg.types.json import Jsonb
from autoaxe.infrastructure.market_store import set_permission
assert os.environ.get("AUTOAXE_DISPOSABLE_DB") == "true"
source = sys.argv[2]
assert source in ("cme_fedwatch", "cme_fedwatch_archive")
sid = "US_FED_RATE_PROBABILITY" + ("_ARCHIVE" if source.endswith("_archive") else "")
with psycopg.connect(os.environ["AUTOAXE_FIXTURE_ADMIN_DSN"], dbname="autoaxe_market") as c:
    assert c.execute("SELECT current_user").fetchone() == ("fixture_admin",)
    if sys.argv[1] == "prepare":
        set_permission(c, source, approved=True, evidence="offline Compose synthetic fixture only",
                       fetch=True, storage=True, trading=False, redistribution=False)
        version = c.execute("SELECT permission_version FROM catalog.source_registry WHERE source_id=%s",
                            (source,)).fetchone()[0]
        c.execute('''INSERT INTO ops.scrape_adapter_grants
          (source_id,permission_version,adapter_version,schema_version,mapping_versions,interval_seconds,evidence_ref)
          VALUES (%s,%s,1,1,%s,%s,'offline Compose synthetic fixture only')''',
          (source,version,Jsonb({sid:1}),3600 if source.endswith("_archive") else 900))
        print(json.dumps(version))
    elif sys.argv[1] == "review":
        job, digest, submitted, payload = c.execute('''SELECT j.id,r.result_hash,r.submitted_at,r.payload
          FROM ops.scrape_jobs j JOIN ops.scrape_results r ON j.id=r.job_id
          WHERE j.source_id=%s AND j.status='quarantined' ''',(source,)).fetchone()
        candidate = payload["candidates"][0]
        assert candidate["series_id"] == sid and candidate["value"] == "7"
        assert candidate["source_event_at"] is None
        assert len(candidate["details"]["meetings"]) == 8
        assert candidate["automated_trading_allowed"] is False
        for _ in range(100):
            reviewed = min(c.execute("SELECT clock_timestamp()").fetchone()[0],datetime.now(UTC))
            if reviewed >= submitted:
                break
            time.sleep(.1)
        else:
            raise RuntimeError("fixture clock mismatch")
        c.execute('''INSERT INTO ops.scrape_reviews
          (job_id,result_hash,decision,reviewer_ref,evidence_ref,units,reviewed_at)
          VALUES (%s,%s,'checked','fixture reviewer','synthetic only',%s,%s)''',
          (job,digest,Jsonb({sid:"percent"}),reviewed))
        print(json.dumps(str(job)))
    else:
        raise ValueError("unknown fixture action")
"""

PROBE = """
import os
from autoaxe_scraper.worker import TLSBroker, BrokerError, BROKER_PATH
b = TLSBroker(os.environ["AUTOAXE_SCRAPE_BROKER_HOST"],8443,
    os.environ["AUTOAXE_SCRAPE_BROKER_CA"], os.environ["AUTOAXE_SCRAPER_CERT"],
    os.environ["AUTOAXE_SCRAPER_KEY"])
for source in ("cme_fedwatch","cme_fedwatch_archive"):
    try:
        b.post(BROKER_PATH+"/claim",{"source_id":source})
    except BrokerError as e:
        assert "(403)" in str(e)
    else:
        raise AssertionError("inactive source accepted")
print("mTLS rejected inactive sources")
"""

NODE = """
const sid = require('node:fs').readFileSync(0,'utf8').trim();
const status = Number(process.argv[1]);
async function main() {
  for(const suffix of ['', '_ARCHIVE']) {
    const url = 'http://127.0.0.1:4173/api/v1/dashboard/authorized/market/US_FED_RATE_PROBABILITY'+suffix;
    const r = await fetch(url, {headers:{Cookie:'__Host-autoaxe-sid='+sid},signal:AbortSignal.timeout(10000)});
    if(r.status!==status) throw Error('FedWatch HTTP status mismatch');
    if(status===200) {
      const j = await r.json(); const p = j.data[0];
      if(!p || p.source_event_at!==null || p.fedwatch.meetings.length!==8 ||
         Number(p.fedwatch.meetings[0].hike)!==7 ||
         Boolean(p.fedwatch.snapshot_date)!==Boolean(suffix))
        throw Error('FedWatch persisted distribution mismatch');
    }
  }
}
main().catch(e=>{console.error(e.message);process.exitCode=1});
"""


def prepare(root: Path, values: dict, networks: dict):
    # cryptography is already a locked dependency in the backend environment.
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    now = datetime.now(UTC)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "offline-compose-ca")])

    def builder(name, issuer, key):
        return (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(issuer)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(hours=2))
        )

    ca = (
        builder(ca_name, ca_name, ca_key)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .sign(ca_key, hashes.SHA256())
    )

    def issue(directory, name, server):
        directory.mkdir()
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
        leaf = builder(subject, ca_name, key).add_extension(
            x509.ExtendedKeyUsage(
                [
                    ExtendedKeyUsageOID.SERVER_AUTH
                    if server
                    else ExtendedKeyUsageOID.CLIENT_AUTH
                ]
            ),
            critical=False,
        )
        if server:
            leaf = leaf.add_extension(
                x509.SubjectAlternativeName([x509.DNSName("scrape-broker")]),
                critical=False,
            )
        cert = leaf.sign(ca_key, hashes.SHA256())
        (directory / (name + ".pem")).write_bytes(
            cert.public_bytes(serialization.Encoding.PEM)
        )
        (directory / (name + ".key")).write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        (directory / ("client-ca.pem" if server else "server-ca.pem")).write_bytes(
            ca.public_bytes(serialization.Encoding.PEM)
        )
        # Ephemeral synthetic certificate/key material only. The host mount
        # directory uses normal inherited ACLs for Docker Desktop; no production
        # credentials are written here and the smoke removes the directory.
        return cert.fingerprint(hashes.SHA256()).hex()

    broker, worker = root / "broker-tls", root / "worker-tls"
    issue(broker, "server", True)
    pin = issue(worker, "worker", False)
    disabled = root / "disabled-contract.json"
    disabled.write_bytes(
        (ROOT / "docs/examples/fedwatch-v6.contract.example.json").read_bytes()
    )
    values.update(
        {
            "AUTOAXE_SCRAPE_BROKER_TLS_DIR": broker.as_posix(),
            "AUTOAXE_SCRAPER_TLS_DIR": worker.as_posix(),
            "AUTOAXE_SCRAPER_CERT_SHA256": pin,
            "AUTOAXE_FEDWATCH_DOM_CONTRACT": disabled.as_posix(),
            "AUTOAXE_FEDWATCH_DOM_SHA256": hashlib.sha256(
                disabled.read_bytes()
            ).hexdigest(),
            "AUTOAXE_FEDWATCH_EGRESS_NETWORK": networks["fedwatch-egress"],
            "AUTOAXE_FEDWATCH_ARCHIVE_EGRESS_NETWORK": networks[
                "fedwatch-archive-egress"
            ],
            "AUTOAXE_FEDWATCH_EGRESS_VERIFIED": "0",
            "AUTOAXE_FEDWATCH_CN_EGRESS_VERIFIED": "0",
            "AUTOAXE_FEDWATCH_ARCHIVE_EGRESS_VERIFIED": "0",
        }
    )


def exercise(run, compose, networks, pg, backend, bootstrap, sid, *, https_edge=False):
    # The core startup already passed the normal production core preflight.
    # The additional profiles are deliberately disabled for external calls;
    # never mark the synthetic manifest or egress as production ready.
    model = json.loads(run(compose + ["config", "--format", "json"]).stdout)
    validate(model)
    for service in model["services"].values():
        for network in service.get("networks", {}):
            name = model["networks"][network]["name"]
            if name not in networks.values() and not name.endswith("_control"):
                raise RuntimeError("unexpected offline network")
    for name in networks.values():
        if not json.loads(run(["docker", "network", "inspect", name]).stdout)[0][
            "Internal"
        ]:
            raise RuntimeError("offline network must be internal")
    if not model["networks"]["control"]["internal"]:
        raise RuntimeError("broker control network must be internal")
    for worker in WORKERS:
        env = model["services"][worker]["environment"]
        if any(v != "0" for k, v in env.items() if k.endswith("EGRESS_VERIFIED")):
            raise RuntimeError("offline worker must not enable real provider access")
    print(
        "Operational FedWatch Compose structure and internal networks verified",
        flush=True,
    )
    run(
        compose + ["up", "-d", "--build", "--wait", "scrape-broker", *SERVICES],
        timeout=600,
        label="operational broker/schedulers",
    )
    run(compose + ["build", *WORKERS], timeout=600, label="operational worker images")
    print("Operational FedWatch broker, schedulers and worker images ready", flush=True)

    def worker(service, args, *, check=True, label="offline worker"):
        return run(
            compose
            + [
                "run",
                "--rm",
                "--no-deps",
                "-T",
                "--entrypoint",
                "/app/.venv/bin/python",
                service,
                *args,
            ],
            timeout=180,
            check=check,
            label=label,
        )

    def exec_service(service, args, *, label="operational service"):
        return run(
            compose + ["exec", "-T", service, "/app/.venv/bin/python", *args],
            timeout=30,
            label=label,
        )

    def status():
        return json.loads(
            exec_service(
                SERVICES[0], ["-m", "autoaxe.entrypoints.fedwatch_status"]
            ).stdout
        )

    def db(statement):
        return run(
            [
                "docker",
                "exec",
                "-i",
                pg,
                "psql",
                "-U",
                "fixture_admin",
                "-d",
                "autoaxe_market",
                "-At",
                "-v",
                "ON_ERROR_STOP=1",
            ],
            data=statement,
            label="disposable market DB",
        ).stdout.strip()

    def admin(action, source):
        return json.loads(
            run(
                [
                    "docker",
                    "run",
                    "--rm",
                    "--network",
                    networks["market"],
                    "--env-file",
                    str(bootstrap),
                    backend,
                    "/app/.venv/bin/python",
                    "-c",
                    ADMIN,
                    action,
                    source,
                ],
                label="disposable fixture administrator",
            ).stdout
        )

    def schedule(source, service):
        exec_service(
            service,
            [
                "-m",
                "autoaxe.entrypoints.scrape_scheduler_cli",
                "schedule",
                "--sources",
                source,
            ],
        )

    def dashboard(code):
        run(
            compose + ["exec", "-T", "web", "node", "-e", NODE, str(code)],
            data=sid,
            label="FedWatch web proxy",
        )
        if https_edge:
            node = NODE.replace(
                "http://127.0.0.1:4173/", "https://autoaxe.example.test/"
            )
            run(
                compose + ["exec", "-T", "web", "node", "-e", node, str(code)],
                data=sid,
                label="FedWatch HTTPS edge",
            )

    def capture(service, mode, version):
        # Explicit test-only entrypoint. The production daemon flags remain 0.
        run(
            compose
            + [
                "run",
                "--rm",
                "--no-deps",
                "-T",
                "-e",
                "AUTOAXE_TEST_LOOPBACK_HTTP=1",
                "--entrypoint",
                "/app/.venv/bin/python",
                service,
                "/app/tests/fedwatch_worker_fixture.py",
                mode,
                "8443",
                "/run/scrape-tls",
                str(version),
                "--compose-fixture",
            ],
            timeout=180,
            label="offline " + mode + " worker",
        )

    def promote(source, service):
        job = admin("review", source)
        result = exec_service(
            service, ["-m", "autoaxe.entrypoints.scrape_scheduler_cli", "promote", job]
        ).stdout.strip()
        if result != "promoted":
            raise RuntimeError("checked promotion failed")

    def verify_receipts():
        report = status()
        if report["fallback_needed_by_primary"] or not all(
            s["latest_checked_receipt"]
            and s["latest_checked_receipt"]["integrity_verified"]
            for s in report["sources"]
        ):
            raise RuntimeError("FedWatch receipt verification failed")
        dashboard(200)

    # Test both real entrypoints before configuring the synthetic fixture.
    for service, source in zip(WORKERS, (PRIMARY, ARCHIVE), strict=True):
        if (
            worker(
                service, ["-m", "autoaxe_scraper.worker", source], check=False
            ).returncode
            != 1
        ):
            raise RuntimeError("unconfigured worker did not refuse startup")
        worker(service, ["-c", PROBE], label="mTLS inactive-source probe")
    if any(s["scheduler_ready"] for s in status()["sources"]):
        raise RuntimeError("unexpected active source")
    dashboard(403)
    print("Both operational workers and BFF reject inactive sources", flush=True)
    primary_version = admin("prepare", PRIMARY)
    archive_version = admin("prepare", ARCHIVE)
    schedule(PRIMARY, SERVICES[0])
    capture(WORKERS[0], "rate_limit", primary_version)
    if (
        db("SELECT reason FROM ops.poll_circuits WHERE source_id='cme_fedwatch';")
        != "http_429"
    ):
        raise RuntimeError("primary failure not persisted")
    if (
        db(
            "SELECT retry_at>=clock_timestamp()+interval '29 minutes' FROM ops.poll_circuits "
            "WHERE source_id='cme_fedwatch';"
        )
        != "t"
    ):
        raise RuntimeError("Retry-After not retained")
    schedule(ARCHIVE, SERVICES[1])
    capture(WORKERS[1], "archive", archive_version)
    promote(ARCHIVE, SERVICES[1])
    print(
        "Operational archive image: checked fallback persisted after fixture 429",
        flush=True,
    )
    db(
        "UPDATE ops.poll_circuits SET retry_at=clock_timestamp()-interval '1 second' "
        "WHERE source_id='cme_fedwatch'; "
        "UPDATE ops.scrape_schedule SET next_due_at=clock_timestamp()-interval '1 second' "
        "WHERE source_id='cme_fedwatch';"
    )
    schedule(PRIMARY, SERVICES[0])
    capture(WORKERS[0], "ok", primary_version)
    if not status()["fallback_needed_by_primary"]:
        raise RuntimeError("fallback stopped before review")
    promote(PRIMARY, SERVICES[0])
    verify_receipts()
    print(
        "Operational Chromium image: eight meetings promoted, fallback ended",
        flush=True,
    )
    run(
        compose + ["restart", "scrape-broker", *SERVICES, "api", "web"],
        timeout=120,
        label="operational service restart",
    )
    for _ in range(60):
        if (
            run(
                compose
                + [
                    "exec",
                    "-T",
                    "web",
                    "node",
                    "-e",
                    "fetch('http://127.0.0.1:4173/api/v1/system/health').then(r=>{if(!r.ok)process.exit(1)}).catch(()=>process.exit(1))",
                ],
                timeout=8,
                check=False,
            ).returncode
            == 0
        ):
            break
        time.sleep(1)
    else:
        raise RuntimeError("operational web restart not ready")
    verify_receipts()
    print(
        "Operational service restart: both receipts and web reads retained", flush=True
    )
