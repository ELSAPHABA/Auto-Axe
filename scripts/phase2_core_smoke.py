"""Disposable Phase 2 core HTTP/SSE smoke; never uses an existing database."""

import argparse
import base64
import hashlib
import os
import queue
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from uuid import uuid4

from phase2_ops import ROOT

IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
BACKEND = "autoaxe-phase2-core-smoke:local"
ISSUER = "https://idp.example.test/realms/phase2"
OWNER = ISSUER + "|fixture-owner"
NODE = r"""
const sid = require('node:fs').readFileSync(0, 'utf8').trim();
const base = 'http://127.0.0.1:4173/api/v1/';
const headers = {Cookie: '__Host-autoaxe-sid=' + sid};
const prefix = 'dashboard/authorized/';
const get = (path, auth=true) => fetch(base+path, {headers: auth ? headers : {},
  signal: AbortSignal.timeout(10000)});
async function status(path, expected, auth=true) {
  const r = await get(path, auth);
  await r.body?.cancel();
  if (r.status !== expected) throw Error('HTTP status mismatch: '+path+' '+r.status);
}
async function stream() {
  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(), 20000);
  const response = await fetch(base+prefix+'stream', {headers, signal: abort.signal});
  if (response.status !== 200 || !response.headers.get('content-type')?.includes('text/event-stream'))
    throw Error('SSE handshake failed');
  const reader = response.body.getReader();
  let buffer = '';
  const decoder = new TextDecoder();
  return {
    async next() {
      while (!buffer.includes('\n\n')) {
        const {done,value}=await reader.read();
        if (done) throw Error('SSE ended unexpectedly');
        buffer += decoder.decode(value,{stream:true});
        if (buffer.length>65536) throw Error('SSE frame too large');
      }
      const end=buffer.indexOf('\n\n');
      const frame=buffer.slice(0,end); buffer=buffer.slice(end+2);
      return frame;
    },
    async close() { clearTimeout(timer); abort.abort(); try {await reader.cancel()} catch {} },
  };
}
async function expectEvent(s, name) {
  for(let i=0;i<8;i++) {
    const frame = await s.next();
    if(frame.startsWith('event: '+name+'\n')) return frame;
    if(frame.startsWith('event: resync\n')) throw Error('unexpected SSE resync');
  }
  throw Error('missing SSE event: '+name);
}
async function main() {
  await status('system/health',200,false);
  await status(prefix+'snapshot',401,false);
  await status(prefix+'stream',401,false);
  await status(prefix+'snapshot',200);
  await status(prefix+'market/US_FED_RATE_PROBABILITY',403);
  await status(prefix+'market/US_FED_RATE_PROBABILITY_ARCHIVE',403);
  let s = await stream();
  try {await expectEvent(s,'ready'); await expectEvent(s,'heartbeat');}
  finally {await s.close();}
  s = await stream();
  try {
    await expectEvent(s,'ready'); await expectEvent(s,'heartbeat');
    console.log('SSE_READY_FOR_REVOKE');
    const frame=await expectEvent(s,'resync');
    if(!frame.includes('"reason":"authority_unavailable"')) throw Error('wrong resync reason');
  } finally {await s.close();}
  await status(prefix+'snapshot',401);
  await status(prefix+'stream',401);
  console.log('HTTP/SSE ready, heartbeat, reconnect and revoked session verified');
}
main().catch(e=>{console.error(e.message);process.exitCode=1});
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--fedwatch",
        action="store_true",
        help="include both operational FedWatch profiles in offline integration",
    )
    parser.add_argument(
        "--oidc",
        action="store_true",
        help="include real disposable Keycloak and Caddy over HTTPS",
    )
    args = parser.parse_args()
    project = "autoaxe-core-smoke-" + uuid4().hex[:12]
    pg = project + "-pg"
    networks = {k: project + "-" + k for k in ("app", "market", "identity", "edge")}
    if args.fedwatch:
        from phase2_fedwatch_compose import exercise, prepare

        networks.update(
            {
                k: project + "-" + k
                for k in ("fedwatch-egress", "fedwatch-archive-egress")
            }
        )
    created = []
    # No inherited operational settings, credentials, Compose project or profiles.
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.upper().startswith(("AUTOAXE_", "COMPOSE_"))
    }
    env["COMPOSE_PROJECT_NAME"] = project
    admin, read, write, app = [secrets.token_urlsafe(32) for _ in range(4)]
    sid = secrets.token_urlsafe(48)
    digest = hashlib.sha256(sid.encode()).hexdigest()
    csrf = hashlib.sha256(secrets.token_bytes(32)).hexdigest()

    def run(args, *, data=None, timeout=180, check=True, label="Docker step"):
        result = subprocess.run(
            args,
            check=False,
            cwd=ROOT,
            env=env,
            input=data,
            capture_output=True,
            encoding="utf-8",
            timeout=timeout,
        )
        if check and result.returncode:
            print(f"{label} failed (exit {result.returncode})", flush=True)
            # Docker mount/network errors are useful, but never print complete
            # expanded configurations, child logs, SQL, or credentials.
            for line in result.stderr.splitlines():
                if "Error response from daemon:" in line:
                    detail = line.lower()
                    if "access is denied" in detail or "permission denied" in detail:
                        print("Docker daemon: host mount access denied", flush=True)
                    elif "mount" in detail:
                        print("Docker daemon: mount unavailable", flush=True)
                    else:
                        print("Docker daemon: resource creation refused", flush=True)
                    break
            raise RuntimeError(f"{label} failed (exit {result.returncode})")
        return result

    with tempfile.TemporaryDirectory(prefix="autoaxe-core-smoke-") as folder:
        root = Path(folder)
        # Python 3.12 on Windows creates a user-only TemporaryDirectory ACL
        # which Docker Desktop's Compose service may not traverse. Only the
        # short-lived synthetic TLS mount files need the inherited host ACL.
        # Real database credentials and session state stay in the private temp
        # directory; no production secrets or mount ACL are altered.
        mount_root = None
        pg_env, bootstrap, config = [
            root / name for name in ("pg.env", "bootstrap.env", "core.env")
        ]
        pg_env.write_text(
            f"POSTGRES_USER=fixture_admin\nPOSTGRES_DB=postgres\nPOSTGRES_PASSWORD={admin}\n",
            encoding="utf-8",
        )
        bootstrap.write_text(
            "AUTOAXE_DISPOSABLE_DB=true\nAUTOAXE_ENVIRONMENT=fixture\n"
            f"AUTOAXE_FIXTURE_ADMIN_DSN=host=postgres dbname=postgres user=fixture_admin password={admin}\n"
            f"AUTOAXE_FIXTURE_MARKET_READ_PASSWORD={read}\nAUTOAXE_FIXTURE_MARKET_WRITE_PASSWORD={write}\n",
            encoding="utf-8",
        )
        values = {
            "AUTOAXE_APP_RUNTIME_DSN": f"host=postgres dbname=autoaxe_app user=autoaxe_app_runtime password={app}",
            "AUTOAXE_MARKET_READ_DSN": f"host=postgres dbname=autoaxe_market user=autoaxe_market_read password={read}",
            "AUTOAXE_OWNER_SUBJECT_REF": OWNER,
            "AUTOAXE_PUBLIC_ORIGIN": "https://autoaxe.example.test",
            "AUTOAXE_OIDC_ISSUER": ISSUER,
            "AUTOAXE_OIDC_CLIENT_ID": "fixture-only",
            "AUTOAXE_OIDC_REDIRECT_URI": "https://autoaxe.example.test/api/v1/auth/callback",
            "AUTOAXE_SESSION_KEY": base64.urlsafe_b64encode(
                secrets.token_bytes(32)
            ).decode(),
            "AUTOAXE_BFF_APP_NETWORK": networks["app"],
            "AUTOAXE_MARKET_NETWORK": networks["market"],
            "AUTOAXE_IDENTITY_NETWORK": networks["identity"],
            "AUTOAXE_BFF_EDGE_NETWORK": networks["edge"],
        }
        if args.fedwatch or args.oidc:
            mount_root = ROOT / ".phase0-cache" / (project + "-mounts")
            mount_root.parent.mkdir(exist_ok=True)
            mount_root.mkdir()
        if args.fedwatch:
            values["AUTOAXE_SCRAPE_BROKER_MARKET_DSN"] = (
                f"host=postgres dbname=autoaxe_market user=autoaxe_market_runtime password={write}"
            )
            try:
                prepare(mount_root, values, networks)
            except BaseException:
                shutil.rmtree(mount_root)
                raise
        if args.oidc:
            from phase2_identity_smoke import (
                prepare as prepare_identity,
            )
            from phase2_identity_smoke import (
                start as start_identity,
            )

            try:
                identity_password, identity_override = prepare_identity(
                    mount_root, values
                )
            except BaseException:
                shutil.rmtree(mount_root)
                raise
        owner = values["AUTOAXE_OWNER_SUBJECT_REF"]
        config.write_text(
            "\n".join(f"{k}={v}" for k, v in values.items()) + "\n", encoding="utf-8"
        )
        ops = [sys.executable, "scripts/phase2_ops.py", "--env-file", str(config)]
        compose = [
            "docker",
            "compose",
            "--env-file",
            str(config),
            "-f",
            "infra/compose/phase2-operational.yaml",
        ]
        if args.fedwatch:
            compose += ["--profile", "fedwatch", "--profile", "fedwatch-archive"]
        pg_created = False
        child = None

        def sql(statement):
            run(
                [
                    "docker",
                    "exec",
                    "-i",
                    pg,
                    "psql",
                    "-U",
                    "fixture_admin",
                    "-d",
                    "autoaxe_app",
                    "-v",
                    "ON_ERROR_STOP=1",
                ],
                data=statement,
                label="fixture identity",
            )

        try:
            run(
                [
                    "docker",
                    "build",
                    "--target",
                    "backend",
                    "-f",
                    "apps/backend/Dockerfile",
                    "-t",
                    BACKEND,
                    ".",
                ],
                timeout=600,
                label="backend build",
            )
            for name in networks.values():
                run(
                    ["docker", "network", "create", "--internal", name],
                    label="isolated network",
                )
                created.append(name)
            run(
                [
                    "docker",
                    "run",
                    "--rm",
                    "-d",
                    "--name",
                    pg,
                    "--network",
                    networks["market"],
                    "--network-alias",
                    "postgres",
                    "--env-file",
                    str(pg_env),
                    IMAGE,
                ],
                label="disposable PG17",
            )
            pg_created = True
            for _ in range(60):
                if (
                    run(
                        [
                            "docker",
                            "exec",
                            pg,
                            "pg_isready",
                            "-h",
                            "127.0.0.1",
                            "-U",
                            "fixture_admin",
                            "-d",
                            "postgres",
                        ],
                        check=False,
                        timeout=5,
                    ).returncode
                    == 0
                ):
                    break
                time.sleep(1)
            else:
                raise RuntimeError("fixture PostgreSQL not ready")
            run(
                [
                    "docker",
                    "run",
                    "--rm",
                    "--network",
                    networks["market"],
                    "--env-file",
                    str(bootstrap),
                    BACKEND,
                    "/app/.venv/bin/python",
                    "-m",
                    "autoaxe.infrastructure.db_bootstrap",
                ],
                label="disposable migration",
            )
            sql(
                f"ALTER ROLE autoaxe_app_runtime PASSWORD '{app}';"
                f"INSERT INTO identity.user_grants(subject_ref,role,scopes) VALUES ('{owner}','viewer','[\"indicators:read\"]'::jsonb);"
            )
            if not args.oidc:
                sql(
                    "INSERT INTO identity.web_sessions(session_hash,subject_ref,csrf_hash,auth_version,idle_expires_at,absolute_expires_at,issuer) "
                    f"VALUES ('{digest}','{owner}','{csrf}',1,clock_timestamp()+interval '30 minutes',clock_timestamp()+interval '1 hour','{ISSUER}');"
                )
            revision = run(
                [
                    "docker",
                    "exec",
                    pg,
                    "psql",
                    "-U",
                    "fixture_admin",
                    "-d",
                    "autoaxe_market",
                    "-Atc",
                    "SELECT version_num FROM ops.alembic_version",
                ]
            ).stdout.strip()
            if revision != "0054_ingress_refresh_generations":
                raise RuntimeError("unexpected migration head")
            run(
                [
                    "docker",
                    "network",
                    "connect",
                    "--alias",
                    "postgres",
                    networks["identity"],
                    pg,
                ]
            )
            run(
                ops + ["up", "--confirm-existing-infra"],
                timeout=600,
                label="operational core start",
            )
            print("Disposable PostgreSQL and operational core ready", flush=True)
            if args.oidc:
                compose += ["-f", str(identity_override)]
                sid = start_identity(
                    run,
                    project,
                    mount_root,
                    networks,
                    compose,
                    BACKEND,
                    identity_password,
                )
            node = NODE
            if args.fedwatch:
                exercise(
                    run,
                    compose,
                    networks,
                    pg,
                    BACKEND,
                    bootstrap,
                    sid,
                    https_edge=args.oidc,
                )
                node = NODE.replace(
                    "US_FED_RATE_PROBABILITY',403", "US_FED_RATE_PROBABILITY',200"
                )
                node = node.replace(
                    "US_FED_RATE_PROBABILITY_ARCHIVE',403",
                    "US_FED_RATE_PROBABILITY_ARCHIVE',200",
                )
            if args.oidc:
                node = node.replace(
                    "http://127.0.0.1:4173/", "https://autoaxe.example.test/"
                )
            child = subprocess.Popen(
                compose + ["exec", "-T", "web", "node", "-e", node],
                cwd=ROOT,
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                encoding="utf-8",
            )
            child.stdin.write(sid)
            child.stdin.close()
            lines = queue.Queue()

            def collect():
                for line in child.stdout:
                    lines.put(line.strip())
                lines.put(None)

            thread = threading.Thread(target=collect, daemon=True)
            thread.start()
            if lines.get(timeout=30) != "SSE_READY_FOR_REVOKE":
                raise RuntimeError("SSE initial handshake/reconnect failed")
            sql(
                f"UPDATE identity.user_grants SET revoked_at=clock_timestamp() WHERE subject_ref='{owner}';"
            )
            if (
                lines.get(timeout=25)
                != "HTTP/SSE ready, heartbeat, reconnect and revoked session verified"
            ):
                raise RuntimeError("SSE authorization revocation failed")
            if child.wait(timeout=10) != 0:
                raise RuntimeError("SSE client failed")
            print(
                "HTTP/SSE ready, heartbeat, reconnect and revoked session verified",
                flush=True,
            )
        finally:
            if child is not None and child.poll() is None:
                child.kill()
                child.wait(timeout=10)
            run(compose + ["down", "--remove-orphans"], check=False, timeout=60)
            if args.oidc:
                for service in ("caddy", "keycloak"):
                    run(
                        ["docker", "rm", "-f", "-v", project + "-" + service],
                        check=False,
                        timeout=30,
                    )
            if pg_created:
                run(["docker", "rm", "-f", "-v", pg], check=False, timeout=30)
            for name in reversed(created):
                run(["docker", "network", "rm", name], check=False, timeout=30)
            if mount_root is not None:
                shutil.rmtree(mount_root)
            print("Disposable core cleanup attempted", flush=True)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, subprocess.SubprocessError, OSError, queue.Empty):
        # Never print expanded Compose configuration, temporary DSNs or session IDs.
        sys.exit("Phase 2 disposable core smoke failed")
