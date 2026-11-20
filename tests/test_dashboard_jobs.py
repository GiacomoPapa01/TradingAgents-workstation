"""Background jobs: progress, results, errors, cancellation, retention and the worker limit."""

from __future__ import annotations

import threading
import time

import pytest

from tradingagents.dashboard.jobs import JobCancelled, JobManager
from tradingagents.dataflows.errors import NoMarketDataError


def _wait(manager, job_id, statuses=("done", "error", "cancelled"), timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = manager.get(job_id)
        if job is not None and job["status"] in statuses:
            return job
        time.sleep(0.01)
    raise TimeoutError(job_id)


class FakeClock:
    def __init__(self):
        self.t = 1_800_000_000.0

    def __call__(self):
        return self.t


@pytest.fixture
def manager():
    m = JobManager(max_workers=2, keep_seconds=60)
    yield m
    m.shutdown(wait=True)


@pytest.mark.unit
def test_progress_and_result(manager):
    step = threading.Event()
    go = threading.Event()

    def work(progress):
        progress(1, 4, "Primo passo")
        step.set()
        go.wait(5)
        progress(3, 4, "Quasi finito")
        return {"answer": 42}

    job = manager.submit("demo", work, label="Prova")
    assert job["status"] in ("queued", "running") and job["kind"] == "demo"
    assert job["label"] == "Prova" and "result" not in job and job["created_at"]
    assert step.wait(5)
    running = manager.get(job["id"])
    assert running["status"] == "running" and running["done"] == 1 and running["total"] == 4
    assert running["message"] == "Primo passo" and running["started_at"]
    go.set()
    done = _wait(manager, job["id"])
    assert done["status"] == "done" and done["result"] == {"answer": 42}
    assert done["done"] == 4 and done["total"] == 4 and done["finished_at"]
    assert done["error"] == ""
    listed = manager.list()
    assert listed[0]["id"] == job["id"] and "result" not in listed[0]


@pytest.mark.unit
def test_errors_become_italian_text_without_traceback(manager):
    def bad_input(progress):
        raise ValueError("Il peso di NVDA deve essere positivo.")

    def no_data(progress):
        raise NoMarketDataError("ZZZZ", "ZZZZ", "Yahoo Finance non ha prezzi")

    def crash(progress):
        raise KeyError("column")

    first = _wait(manager, manager.submit("x", bad_input)["id"])
    assert first["status"] == "error" and first["error"] == "Il peso di NVDA deve essere positivo."
    assert "result" not in first
    second = _wait(manager, manager.submit("x", no_data)["id"])
    assert second["error"] == "Nessun dato di mercato per ZZZZ: Yahoo Finance non ha prezzi"
    third = _wait(manager, manager.submit("x", crash)["id"])
    assert third["error"].startswith("Il calcolo si è interrotto per un errore inatteso (KeyError")
    assert "Traceback" not in third["error"]


@pytest.mark.unit
def test_cancel_running_and_queued_jobs():
    manager = JobManager(max_workers=1)
    started = threading.Event()
    release = threading.Event()
    try:
        def slow(progress):
            started.set()
            for i in range(1000):
                progress(i, 1000, "lavoro")
                release.wait(0.01)
            return "never"

        running = manager.submit("slow", slow)
        queued = manager.submit("slow", lambda progress: "queued result")
        assert started.wait(5)
        assert manager.get(queued["id"])["status"] == "queued"
        assert manager.cancel(queued["id"]) is True
        assert manager.get(queued["id"])["status"] == "cancelled"
        assert manager.cancel(running["id"]) is True
        cancelled = _wait(manager, running["id"])
        assert cancelled["status"] == "cancelled" and "result" not in cancelled
        assert manager.cancel(running["id"]) is False       # already finished
        assert manager.cancel("nope") is False
        # The worker is free again after the cancellation.
        after = _wait(manager, manager.submit("next", lambda progress: 1)["id"])
        assert after["status"] == "done" and after["result"] == 1
        # The queued job never ran.
        assert manager.get(queued["id"])["status"] == "cancelled"
    finally:
        manager.shutdown(wait=True)


@pytest.mark.unit
def test_cancel_without_progress_calls_discards_the_result():
    manager = JobManager(max_workers=1)
    started, release = threading.Event(), threading.Event()
    try:
        def quiet(progress):
            started.set()
            release.wait(5)
            return "late"

        job = manager.submit("quiet", quiet)
        assert started.wait(5)
        assert manager.cancel(job["id"])
        release.set()
        assert _wait(manager, job["id"])["status"] == "cancelled"
    finally:
        manager.shutdown(wait=True)


@pytest.mark.unit
def test_progress_raises_job_cancelled_inside_the_worker():
    manager = JobManager(max_workers=1)
    seen = []
    started, release = threading.Event(), threading.Event()
    try:
        def work(progress):
            started.set()
            release.wait(5)
            try:
                progress(1, 2, "x")
            except JobCancelled:
                seen.append("cancelled")
                raise
            return "no"

        job = manager.submit("w", work)
        assert started.wait(5)
        manager.cancel(job["id"])
        release.set()
        _wait(manager, job["id"])
        assert seen == ["cancelled"]
    finally:
        manager.shutdown(wait=True)


@pytest.mark.unit
def test_finished_jobs_expire_after_keep_seconds():
    clock = FakeClock()
    manager = JobManager(max_workers=1, keep_seconds=100, clock=clock)
    try:
        job = manager.submit("x", lambda progress: 5)
        _wait(manager, job["id"])
        clock.t += 99
        assert manager.get(job["id"]) is not None
        clock.t += 2
        assert manager.get(job["id"]) is None and manager.list() == []
    finally:
        manager.shutdown(wait=True)


@pytest.mark.unit
def test_running_jobs_never_expire():
    clock = FakeClock()
    manager = JobManager(max_workers=1, keep_seconds=1, clock=clock)
    release = threading.Event()
    try:
        job = manager.submit("x", lambda progress: release.wait(5))
        clock.t += 1000
        assert manager.get(job["id"]) is not None
        release.set()
        _wait(manager, job["id"])
    finally:
        manager.shutdown(wait=True)


@pytest.mark.unit
def test_concurrency_is_limited_to_max_workers():
    manager = JobManager(max_workers=2)
    lock = threading.Lock()
    state = {"now": 0, "peak": 0}
    release = threading.Event()
    try:
        def work(progress):
            with lock:
                state["now"] += 1
                state["peak"] = max(state["peak"], state["now"])
            release.wait(5)
            with lock:
                state["now"] -= 1
            return True

        jobs = [manager.submit("w", work) for _ in range(5)]
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and state["now"] < 2:
            time.sleep(0.01)
        time.sleep(0.05)
        statuses = [manager.get(j["id"])["status"] for j in jobs]
        assert statuses.count("running") == 2 and statuses.count("queued") == 3
        release.set()
        for j in jobs:
            assert _wait(manager, j["id"])["status"] == "done"
        assert state["peak"] == 2
    finally:
        manager.shutdown(wait=True)


@pytest.mark.unit
def test_thread_safety_under_many_submitters():
    manager = JobManager(max_workers=4)
    ids: list[str] = []
    ids_lock = threading.Lock()
    try:
        def work(progress):
            for i in range(50):
                progress(i + 1, 50, f"passo {i}")
            return sum(range(50))

        def submitter():
            for _ in range(10):
                job = manager.submit("bulk", work)
                with ids_lock:
                    ids.append(job["id"])
                manager.list()

        threads = [threading.Thread(target=submitter) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        assert len(set(ids)) == 80
        for job_id in ids:
            job = _wait(manager, job_id, timeout=30)
            assert job["status"] == "done" and job["result"] == 1225 and job["done"] == 50
        listed = manager.list()
        assert len(listed) == 80
        created = [j["created_at"] for j in listed]
        assert created == sorted(created, reverse=True)
    finally:
        manager.shutdown(wait=True)


@pytest.mark.unit
def test_bad_arguments():
    with pytest.raises(ValueError):
        JobManager(max_workers=0)
    manager = JobManager()
    try:
        with pytest.raises(TypeError):
            manager.submit("x", "not callable")
        assert manager.get("unknown") is None
    finally:
        manager.shutdown(wait=True)
    with pytest.raises(RuntimeError):
        manager.submit("x", lambda progress: 1)


@pytest.mark.unit
def test_unexpected_errors_never_show_paths_or_keys(manager):
    def leaky(progress):
        raise FileNotFoundError(2, "No such file", "C:/Users/someone/.tradingagents/secret.csv")

    def keyed(progress):
        raise RuntimeError("bad header x-api-key: sk-ant-REALKEY123456")

    first = _wait(manager, manager.submit("demo", leaky)["id"])
    second = _wait(manager, manager.submit("demo", keyed)["id"])
    assert first["status"] == "error" and "FileNotFoundError" in first["error"]
    assert "Users" not in first["error"] and "secret" not in first["error"]
    assert "sk-ant" not in second["error"] and "REALKEY" not in second["error"]


@pytest.mark.unit
def test_progress_after_the_end_changes_nothing(manager):
    kept = {}

    def work(progress):
        kept["progress"] = progress
        progress(1, 2, "Metà")
        return "ok"

    job = _wait(manager, manager.submit("demo", work)["id"])
    assert job["status"] == "done" and job["done"] == 2
    kept["progress"](0, 99, "Un thread rimasto indietro")
    late = manager.get(job["id"])
    assert late["done"] == 2 and late["total"] == 2 and late["message"] == "Completato"


@pytest.mark.unit
def test_a_job_that_raises_base_exception_ends_in_error_and_the_worker_lives(manager):
    def exits(progress):
        raise SystemExit(3)

    bad = _wait(manager, manager.submit("demo", exits)["id"])
    assert bad["status"] == "error" and bad["finished_at"]
    for _ in range(4):           # more jobs than workers: every worker must still be alive
        assert _wait(manager, manager.submit("demo", lambda p: 7)["id"])["result"] == 7


@pytest.mark.unit
def test_shutdown_marks_queued_jobs_as_cancelled():
    m = JobManager(max_workers=1)
    gate = threading.Event()
    running = m.submit("demo", lambda p: gate.wait(5))
    queued = m.submit("demo", lambda p: 1)
    m.shutdown()
    job = m.get(queued["id"])
    assert job["status"] == "cancelled" and job["message"] == "Annullato" and job["finished_at"]
    gate.set()
    m.shutdown(wait=True)
    assert m.get(running["id"])["status"] in ("done", "cancelled")
