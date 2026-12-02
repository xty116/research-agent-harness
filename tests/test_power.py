from unittest.mock import AsyncMock

from research_agent.power import RunPowerGuard


async def test_power_assertion_is_bounded_to_the_run_and_released(monkeypatch):
    import research_agent.power as power
    calls = []

    class Process:
        returncode = None
        terminated = False

        def terminate(self):
            self.terminated = True

        async def wait(self):
            self.returncode = 0

    process = Process()

    async def spawn(*args, **kwargs):
        calls.append(args)
        return process

    monkeypatch.setattr(power.sys, 'platform', 'darwin')
    monkeypatch.setattr(power.asyncio, 'create_subprocess_exec', spawn)
    guard = RunPowerGuard(True, 600)
    assert (await guard.start())['status'] == 'active'
    assert '-t' in calls[0] and '600' in calls[0] and '-w' in calls[0]
    assert '-d' not in calls[0] and '-u' not in calls[0]
    await guard.close()
    assert process.terminated and process.returncode == 0


async def test_demo_or_disabled_guard_never_starts_system_process(monkeypatch):
    import research_agent.power as power
    spawn = AsyncMock()
    monkeypatch.setattr(power.asyncio, 'create_subprocess_exec', spawn)
    guard = RunPowerGuard(False, 600)
    assert (await guard.start())['status'] == 'disabled'
    await guard.close()
    spawn.assert_not_called()
