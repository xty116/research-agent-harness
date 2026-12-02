"""A bounded macOS assertion for a single live run; never changes system power settings."""
from __future__ import annotations

import asyncio
import contextlib
import math
import os
import sys


class RunPowerGuard:
    def __init__(self, enabled: bool, seconds: float):
        self.enabled = enabled
        self.seconds = max(1, math.ceil(seconds))
        self.process = None

    async def start(self) -> dict:
        if not self.enabled or sys.platform != "darwin":
            return {"status": "disabled", "scope": "this run only"}
        try:
            self.process = await asyncio.create_subprocess_exec(
                "/usr/bin/caffeinate", "-i", "-s", "-t", str(self.seconds), "-w", str(os.getpid()),
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            )
            return {"status": "active", "max_seconds": self.seconds,
                    "scope": "idle sleep; system sleep on AC; no display assertion or global setting"}
        except OSError as exc:
            return {"status": "unavailable", "error_type": type(exc).__name__}

    async def close(self):
        if self.process and self.process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self.process.terminate()
            try:
                await asyncio.wait_for(self.process.wait(), 2)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    self.process.kill()
                await self.process.wait()
