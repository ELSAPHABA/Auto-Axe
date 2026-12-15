"""Single-process API image entrypoint with an explicit dashboard drain fence."""

import asyncio
import socket

import uvicorn
from fastapi import FastAPI


class DashboardDrainServer(uvicorn.Server):
    """Signal streams before Uvicorn waits for connections, not in lifespan exit.

    Lifespan shutdown is too late: Uvicorn first waits for active HTTP streams.
    This fence is process/app local and does not replace the operational ingress
    fence, credential rotation, or bounded DB/transport failure handling.
    """

    def __init__(self, config: uvicorn.Config, *, app: FastAPI) -> None:
        state = app.state
        if config.app is not app:
            raise ValueError("dashboard drain must belong to the served app")
        super().__init__(config)
        self.dashboard_drain = asyncio.Event()
        state.dashboard_drain = self.dashboard_drain

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        self.dashboard_drain.set()
        await super().shutdown(sockets)


def main() -> None:
    from autoaxe.entrypoints.api import app

    DashboardDrainServer(uvicorn.Config(app, host="0.0.0.0", port=8000), app=app).run()


if __name__ == "__main__":
    main()
