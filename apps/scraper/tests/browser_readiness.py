"""Read the pinned Chromium path without an unfinished sync driver handshake."""

import asyncio
from pathlib import Path

import pytest


def require_chromium() -> None:
    # The sync API can return its Playwright object before the initialization
    # RPC completes. An immediate exit after reading executable_path then
    # destroys the pending init task. Await the public async lifecycle instead.
    async_playwright = pytest.importorskip("playwright.async_api").async_playwright

    async def installed() -> bool:
        async with async_playwright() as pw:
            return Path(pw.chromium.executable_path).is_file()

    if not asyncio.run(installed()):
        pytest.skip("pinned Chromium binary is not installed")
