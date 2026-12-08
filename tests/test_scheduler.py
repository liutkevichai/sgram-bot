import asyncio
from datetime import UTC, datetime
from unittest.mock import AsyncMock

from bot.services.scheduler import Scheduler

NOW = datetime(2026, 12, 8, 6, 0, tzinfo=UTC)


async def test_tick_runs_all_jobs_with_time():
    first, second = AsyncMock(), AsyncMock()
    await Scheduler([("a", first), ("b", second)]).tick(NOW)
    first.assert_awaited_once_with(NOW)
    second.assert_awaited_once_with(NOW)


async def test_error_in_one_job_does_not_stop_others(caplog):
    broken = AsyncMock(side_effect=RuntimeError("сломалось"))
    ok = AsyncMock()
    await Scheduler([("сломанное", broken), ("рабочее", ok)]).tick(NOW)
    ok.assert_awaited_once()
    assert "сломанное" in caplog.text


async def test_run_repeats_until_cancelled():
    job = AsyncMock()
    task = asyncio.create_task(Scheduler([("a", job)], interval=0.01).run())
    await asyncio.sleep(0.05)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    assert job.await_count >= 2
    assert task.cancelled()


async def test_run_survives_job_errors():
    job = AsyncMock(side_effect=RuntimeError("каждый раз"))
    task = asyncio.create_task(Scheduler([("a", job)], interval=0.01).run())
    await asyncio.sleep(0.05)
    assert not task.done()
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    assert job.await_count >= 2
