#!/usr/bin/env python3
"""Kill a local workflow worker after a mock rail commits and before acknowledgment.

Run DBOS and Temporal using these pinned dependencies.

    uv run --no-project --with dbos==3.7.0 python benchmarks/agentropy_gate/durability.py dbos
    uv run --no-project --with temporalio==1.37.0 python benchmarks/agentropy_gate/durability.py temporal

Restate also requires its local server binary. Run this command on Linux.

    uv run --no-project --with restate-sdk==1.5.5 --with hypercorn==0.18.0 \
      python benchmarks/agentropy_gate/durability.py restate /path/to/restate-server

Temporal may download its test server on the first run. All workflow and rail
traffic is local. The fixture owns its database files and subprocesses.
"""

import asyncio
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import timedelta
from importlib.metadata import version
from pathlib import Path
from urllib.request import Request, urlopen

CRASH_EXIT = 42
FIXTURE_ID = "mock-rail-permit-1"
SCRIPT = Path(__file__).resolve()


def dispatch(database: str, deduplicate: bool) -> str:
    """Commit before the worker returns a result to its workflow engine."""
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.execute("CREATE TABLE IF NOT EXISTS attempts (attempt INTEGER PRIMARY KEY)")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS effects (receipt INTEGER PRIMARY KEY, intent_key TEXT UNIQUE)"
        )
        attempt = int(conn.execute("INSERT INTO attempts DEFAULT VALUES").lastrowid)
        intent_key = FIXTURE_ID if deduplicate else f"{FIXTURE_ID}-{attempt}"
        conn.execute("INSERT OR IGNORE INTO effects(intent_key) VALUES (?)", (intent_key,))
        (receipt,) = conn.execute(
            "SELECT receipt FROM effects WHERE intent_key = ?", (intent_key,)
        ).fetchone()
    if attempt == 1:
        os._exit(CRASH_EXIT)
    return f"mock-receipt-{receipt}"


def observation(database: Path, deduplicate: bool, receipt: str) -> dict[str, object]:
    with closing(sqlite3.connect(database)) as conn:
        (attempts,) = conn.execute("SELECT count(*) FROM attempts").fetchone()
        (effects,) = conn.execute("SELECT count(*) FROM effects").fetchone()
    expected_effects = 1 if deduplicate else 2
    assert (attempts, effects, receipt) == (
        2,
        expected_effects,
        f"mock-receipt-{expected_effects}",
    ), (attempts, effects, receipt)
    return {"attempts": attempts, "effects": effects, "receipt": receipt}


@contextmanager
def process(argv: list[str], log: Path):
    with (
        log.open("wb") as output,
        subprocess.Popen(
            argv,
            stdout=output,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ) as child,
    ):
        try:
            yield child
        finally:
            if child.poll() is None:
                child.kill()


def child_process(log: Path, *args: str):
    return process([sys.executable, str(SCRIPT), *args], log)


def check_crash(child: subprocess.Popen[bytes], log: Path) -> None:
    exit_code = child.wait(timeout=30)
    if exit_code != CRASH_EXIT:
        raise RuntimeError(
            f"Expected crash exit {CRASH_EXIT}, got {exit_code}. {log.read_text(errors='replace')}"
        )


def dbos_worker(root: str, deduplicate: bool, recovering: bool) -> None:
    from dbos import DBOS, SetWorkflowID

    @DBOS.step()
    def external_effect(database: str, keyed: bool) -> str:
        return dispatch(database, keyed)

    @DBOS.workflow()
    def payment(database: str, keyed: bool) -> str:
        return external_effect(database, keyed)

    directory = Path(root)
    DBOS(
        config={
            "name": "agentropy-crash-fixture",
            "system_database_url": f"sqlite:///{(directory / 'workflow.db').as_posix()}",
            "application_version": "crash-fixture-1",
        }
    )
    DBOS.launch()
    try:
        if recovering:
            receipt = DBOS.retrieve_workflow(FIXTURE_ID).get_result()
        else:
            with SetWorkflowID(FIXTURE_ID):
                receipt = payment(str(directory / "rail.db"), deduplicate)
        (directory / "receipt.json").write_text(json.dumps(receipt), encoding="utf-8")
    finally:
        DBOS.destroy()


def dbos_case(root: Path, deduplicate: bool) -> dict[str, object]:
    log = root / "worker.log"
    args = ("dbos-worker", str(root), str(int(deduplicate)))
    with child_process(log, *args, "first") as first:
        check_crash(first, log)
    with child_process(log, *args, "recover") as second:
        exit_code = second.wait(timeout=30)
        if exit_code:
            raise RuntimeError(log.read_text(errors="replace"))
    receipt = json.loads((root / "receipt.json").read_text(encoding="utf-8"))
    return observation(root / "rail.db", deduplicate, receipt)


class TemporalPayment:
    async def run(self, database: str, keyed: bool) -> str:
        from temporalio import workflow
        from temporalio.common import RetryPolicy

        return await workflow.execute_activity(
            "external_effect",
            args=[database, keyed],
            start_to_close_timeout=timedelta(seconds=3),
            schedule_to_close_timeout=timedelta(seconds=25),
            retry_policy=RetryPolicy(
                initial_interval=timedelta(milliseconds=100), maximum_attempts=2
            ),
        )


async def temporal_worker(target: str) -> None:
    from temporalio import activity, workflow
    from temporalio.client import Client
    from temporalio.worker import Worker

    @activity.defn
    async def external_effect(database: str, keyed: bool) -> str:
        return dispatch(database, keyed)

    workflow.run(TemporalPayment.run)
    payment = workflow.defn(name="CrashAfterCommit", sandboxed=False)(TemporalPayment)

    client = await Client.connect(target)
    await Worker(
        client, task_queue="crash-fixture", workflows=[payment], activities=[external_effect]
    ).run()


async def temporal_cases(root: Path) -> dict[str, object]:
    from temporalio.testing import WorkflowEnvironment

    results = {}
    async with await WorkflowEnvironment.start_local() as env:
        target = env.client.service_client.config.target_host
        for deduplicate, label, directory in cases(root):
            rail = directory / "rail.db"
            args = ("temporal-worker", target)
            log = directory / "first.log"
            with child_process(log, *args) as first:
                workflow = await env.client.start_workflow(
                    "CrashAfterCommit",
                    args=[str(rail), deduplicate],
                    id=f"{FIXTURE_ID}-{label}",
                    task_queue="crash-fixture",
                )
                await asyncio.to_thread(check_crash, first, log)
            recovery_log = directory / "recovery.log"
            with child_process(recovery_log, *args):
                try:
                    receipt = await asyncio.wait_for(workflow.result(), timeout=30)
                except Exception as exc:
                    raise RuntimeError(recovery_log.read_text(errors="replace")) from exc
            results[label] = observation(rail, deduplicate, receipt)
    return results


def restate_worker(port: str) -> None:
    import restate
    from hypercorn.asyncio import serve
    from hypercorn.config import Config

    service = restate.Service("CrashAfterCommit")

    @service.handler()
    async def payment(ctx: restate.Context, fixture: dict) -> str:
        return await ctx.run_typed(
            "commit mock rail",
            dispatch,
            database=fixture["database"],
            deduplicate=fixture["deduplicate"],
        )

    config = Config()
    config.bind = [f"127.0.0.1:{port}"]
    asyncio.run(serve(restate.app(services=[service]), config))


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def wait_for_port(port: int) -> None:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.1)
    raise TimeoutError(f"Local fixture could not reach port {port}")


def request(url: str, payload: dict) -> object:
    command = Request(
        url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"}
    )
    with urlopen(command, timeout=40) as response:
        return json.load(response)


def restate_cases(root: Path, server: str) -> dict[str, object]:
    admin, ingress, endpoint, internal = (free_port() for _ in range(4))
    config = root / "restate.toml"
    config.write_text(
        f'[admin]\nbind-address = "127.0.0.1:{admin}"\n'
        f'[ingress]\nbind-address = "127.0.0.1:{ingress}"\n',
        encoding="utf-8",
    )
    args = [
        server,
        "--config-file",
        str(config),
        "--base-dir",
        str(root / "engine"),
        "--bind-address",
        f"127.0.0.1:{internal}",
        "--advertised-host",
        "127.0.0.1",
    ]
    results = {}
    with process(args, root / "restate.log"), ThreadPoolExecutor(max_workers=1) as pool:
        wait_for_port(admin)
        wait_for_port(ingress)
        for deduplicate, label, directory in cases(root):
            rail = directory / "rail.db"
            args = ("restate-worker", str(endpoint))
            log = directory / "first.log"
            with child_process(log, *args) as first:
                wait_for_port(endpoint)
                if not deduplicate:
                    request(
                        f"http://127.0.0.1:{admin}/deployments",
                        {"uri": f"http://127.0.0.1:{endpoint}"},
                    )
                outcome = pool.submit(
                    request,
                    f"http://127.0.0.1:{ingress}/CrashAfterCommit/payment",
                    {"database": str(rail), "deduplicate": deduplicate},
                )
                check_crash(first, log)
            with child_process(directory / "recovery.log", *args):
                receipt = outcome.result(timeout=45)
            assert isinstance(receipt, str), receipt
            results[label] = observation(rail, deduplicate, receipt)
    return results


def cases(root: Path):
    for deduplicate, label in [(False, "unkeyed"), (True, "idempotent")]:
        directory = root / label
        directory.mkdir()
        yield deduplicate, label, directory


def main(args: list[str]) -> None:
    engine, *params = args
    if engine == "dbos-worker":
        dbos_worker(params[0], params[1] == "1", params[2] == "recover")
    elif engine == "temporal-worker":
        asyncio.run(temporal_worker(params[0]))
    elif engine == "restate-worker":
        restate_worker(params[0])
    else:
        with tempfile.TemporaryDirectory(prefix="agentropy-crash-fixture-") as temporary:
            root = Path(temporary)
            if engine == "dbos":
                version_id = version("dbos")
                results = {
                    label: dbos_case(directory, keyed) for keyed, label, directory in cases(root)
                }
            elif engine == "temporal":
                version_id = version("temporalio")
                results = asyncio.run(temporal_cases(root))
            elif engine == "restate":
                version_id = subprocess.check_output([params[0], "--version"], text=True).strip()
                try:
                    results = restate_cases(root, params[0])
                except Exception:
                    log = root / "restate.log"
                    if log.exists():
                        print(
                            "\n".join(log.read_text(errors="replace").splitlines()[-20:]),
                            file=sys.stderr,
                        )
                    raise
            else:
                raise SystemExit("Choose dbos, temporal, or restate with the local server path.")
            print(json.dumps({"engine": engine, "version": version_id, **results}, sort_keys=True))


if __name__ == "__main__":
    main(sys.argv[1:])
