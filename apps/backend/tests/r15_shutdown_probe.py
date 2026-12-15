"""Test-only strict Uvicorn shutdown evidence; usable without pytest."""

import asyncio
import json

import uvicorn


class DiagnosticServer(uvicorn.Server):
    """Capture shutdown evidence without altering Uvicorn's shutdown algorithm."""

    shutdown_wait = "not_started"

    def shutdown_counts(self):
        return (
            len(self.server_state.connections),
            len(self.server_state.tasks),
            [getattr(server, "_active_count", None) for server in getattr(self, "servers", ())],
        )

    async def _wait_tasks_to_complete(self):
        self.shutdown_wait = "waiting"
        print("R15 shutdown enter (connections, tasks, asyncio active):", self.shutdown_counts())
        try:
            await super()._wait_tasks_to_complete()
        except asyncio.CancelledError:
            self.shutdown_wait = "cancelled"
            print(
                "R15 shutdown timeout (connections, tasks, asyncio active):", self.shutdown_counts()
            )
            raise
        except BaseException:
            self.shutdown_wait = "failed"
            raise
        else:
            self.shutdown_wait = "completed"
            print(
                "R15 shutdown complete (connections, tasks, asyncio active):",
                self.shutdown_counts(),
            )

    def shutdown_evidence(self, task, *, strict):
        task_ok = task.done() and not task.cancelled() and task.exception() is None
        report = self.shutdown_report(completed=task_ok, strict=strict)
        if strict and not report["clean_shutdown"]:
            raise AssertionError("R15 strict graceful shutdown failed")
        return report

    def shutdown_report(self, *, completed, strict):
        """Also support the soak runner's joined server thread."""
        connections, tasks, active = self.shutdown_counts()
        servers = getattr(self, "servers", ())
        clean = (
            self.shutdown_wait == "completed"
            and completed is True
            and not self.force_exit
            and bool(servers)
            and connections == tasks == 0
            and all(n is None or n == 0 for n in active)
            and all(not server.is_serving() for server in servers)
        )
        report = {
            "schema_version": 1,
            "strict": strict,
            "wait_status": self.shutdown_wait,
            "serve_task_completed": completed is True,
            "force_exit": self.force_exit,
            "connections": connections,
            "tasks": tasks,
            "asyncio_active": active,
            "clean_shutdown": clean,
        }
        print("R15_SHUTDOWN_RESULT " + json.dumps(report), flush=True)
        return report
