"""Optional periodic monitoring (A5.2): due-source selection, a pass that
yields to manual runs, a cancelable loop, and config bounds."""
import asyncio
import types

import pytest

from app.config import MonitorConfig, load_config
from app.jobs import TooManyJobs
from app.monitor import due_sources, monitor_loop, monitor_pass, status

NOW = 1_800_000_000.0
HOUR = 3600


@pytest.fixture()
def frozen(monkeypatch):
    monkeypatch.setattr("app.monitor.time.time", lambda: NOW)


def cfg(stale=24.0, cap=3, interval=360.0, sample=None, enabled=False):
    c = load_config()
    c.monitor = MonitorConfig(enabled=enabled, interval_minutes=interval, stale_hours=stale,
                              max_sources_per_pass=cap, sample_size=sample)
    return c


class FakeDB:
    """Only the two methods due_sources touches."""
    def __init__(self, last_at: dict):          # source id -> last run time, or None
        self._last = last_at

    def list_sources(self, archived=False):
        return [{"id": sid, "label": sid} for sid in self._last]

    def latest_run(self, sid, trusted=None):
        at = self._last.get(sid)
        return {"created_at": at} if at is not None else None


class FakeJobs:
    def __init__(self, busy=False, fail=(), too_many=()):
        self._busy = busy
        self.started: list[str] = []
        self.fail = set(fail)
        self.too_many = set(too_many)
        self._active = None

    def busy(self):
        return self._busy

    def active(self):
        return self._active

    def start(self, sid, sample_size, selection=None):
        if sid in self.too_many:
            raise TooManyJobs("busy")
        self.started.append(sid)

        async def run():
            if sid in self.fail:
                raise RuntimeError("boom")

        return types.SimpleNamespace(id=f"job-{sid}", task=run())


# ---------- due_sources ----------

def test_only_stale_and_never_run_are_due():
    db = FakeDB({"fresh": NOW - 1 * HOUR, "stale": NOW - 50 * HOUR, "never": None})
    assert set(due_sources(db, cfg(stale=24), NOW)) == {"stale", "never"}


def test_due_is_oldest_first_and_capped():
    db = FakeDB({"a": NOW - 30 * HOUR, "b": NOW - 90 * HOUR, "never": None, "c": NOW - 40 * HOUR})
    # never-run (0.0) first, then oldest timestamps; capped at 2
    assert due_sources(db, cfg(stale=24, cap=2), NOW) == ["never", "b"]


def test_nothing_due_when_all_fresh():
    db = FakeDB({"a": NOW - 1 * HOUR, "b": NOW - 2 * HOUR})
    assert due_sources(db, cfg(stale=24), NOW) == []


# ---------- monitor_pass ----------

def test_pass_does_nothing_while_a_manual_run_is_active():
    jobs = FakeJobs(busy=True)
    db = FakeDB({"never": None})
    assert asyncio.run(monitor_pass(db, cfg(), jobs)) == []
    assert jobs.started == []


def test_pass_tests_due_sources_one_at_a_time(frozen):
    jobs = FakeJobs()
    db = FakeDB({"a": NOW - 90 * HOUR, "b": NOW - 50 * HOUR})
    started = asyncio.run(monitor_pass(db, cfg(stale=24, cap=5), jobs))
    assert started == jobs.started and set(started) == {"a", "b"}


def test_pass_respects_the_per_pass_cap(frozen):
    jobs = FakeJobs()
    db = FakeDB({f"s{i}": NOW - (90 - i) * HOUR for i in range(5)})
    assert len(asyncio.run(monitor_pass(db, cfg(stale=24, cap=2), jobs))) == 2


def test_pass_stops_if_a_manual_run_slips_in(frozen):
    # "b" reports TooManyJobs mid-pass; the pass must stop, not skip ahead to "c".
    jobs = FakeJobs(too_many=["b"])
    db = FakeDB({"a": NOW - 90 * HOUR, "b": NOW - 80 * HOUR, "c": NOW - 70 * HOUR})
    assert asyncio.run(monitor_pass(db, cfg(stale=24, cap=5), jobs)) == ["a"]


def test_a_failed_benchmark_does_not_abort_the_pass(frozen):
    jobs = FakeJobs(fail=["a"])
    db = FakeDB({"a": NOW - 90 * HOUR, "b": NOW - 50 * HOUR})
    started = asyncio.run(monitor_pass(db, cfg(stale=24, cap=5), jobs))
    assert set(started) == {"a", "b"}           # both attempted despite a's failure


# ---------- monitor_loop ----------

def test_loop_runs_passes_then_stops(monkeypatch):
    calls = []
    stop = asyncio.Event()

    async def fake_pass(db, c, jobs):
        calls.append(1)
        if len(calls) >= 2:
            stop.set()                          # end after two passes
        return []

    monkeypatch.setattr("app.monitor.monitor_pass", fake_pass)

    async def go():
        await asyncio.wait_for(
            monitor_loop(None, cfg(interval=0.02), None, stop), timeout=2)

    asyncio.run(go())
    assert len(calls) == 2


def test_loop_exits_promptly_when_stopped_before_start():
    stop = asyncio.Event()
    stop.set()
    asyncio.run(asyncio.wait_for(monitor_loop(None, cfg(), None, stop), timeout=2))


# ---------- config bounds ----------

def test_monitor_is_off_by_default():
    assert load_config().monitor.enabled is False


@pytest.mark.parametrize("kw", [dict(interval_minutes=0), dict(stale_hours=-1),
                                dict(max_sources_per_pass=0), dict(sample_size=0)])
def test_bad_monitor_config_is_rejected(kw):
    with pytest.raises(ValueError):
        MonitorConfig(**kw).validate()


# ---------- status ----------

def test_status_hides_due_while_a_job_is_active():
    jobs = FakeJobs()
    jobs._active = types.SimpleNamespace(id="job-x")
    db = FakeDB({"never": None})
    s = status(db, cfg(enabled=True), jobs)
    assert s["enabled"] is True and s["active_job"] == "job-x" and s["due"] == []


def test_endpoint_reports_settings(client):
    r = client.get("/api/monitor")
    assert r.status_code == 200
    body = r.json()
    assert set(body) >= {"enabled", "interval_minutes", "due", "active_job"}
