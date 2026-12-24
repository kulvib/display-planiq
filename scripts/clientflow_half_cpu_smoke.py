"""Read-only concurrency and query budget check on the disposable single-node CI image."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import os
from threading import Barrier, local
from time import monotonic
from urllib.request import ProxyHandler, build_opener


def main():
    if (os.getenv("DISPLAY_HALF_CPU_CI") != "1" or os.getenv("DATABASE_URL") !=
            "postgresql:///display?host=/run/display-postgres"):
        raise RuntimeError("Disposable single-node CI fixture required")
    from sqlalchemy import event, text
    from sqlmodel import Session
    from service1.db import engine
    from service1.clientflow_managed_rollout import require_quiescent_release_authority

    counters = local()
    start = Barrier(3, timeout=15)

    @event.listens_for(engine, "before_cursor_execute")
    def count(*_):
        counters.calls = getattr(counters, "calls", 0) + 1

    def observe(batch):
        with Session(engine) as session:
            session.exec(text("SET TRANSACTION READ ONLY"))
            session.exec(text("SET LOCAL statement_timeout = '4s'"))
            counters.calls = 0
            require_quiescent_release_authority(session, now=datetime.now(timezone.utc), batch=batch)
            return counters.calls

    ordinary = observe(False)
    batched = observe(True)
    if ordinary - batched != 9:
        raise AssertionError("Expected ten guard queries in one statement")

    def lane():
        start.wait()
        worst = 0
        for _ in range(32):
            before = monotonic()
            if observe(True) != batched:
                raise AssertionError("Guard query budget changed")
            worst = max(worst, monotonic() - before)
        return worst

    def api():
        opener = build_opener(ProxyHandler({}))
        start.wait()
        for _ in range(8):
            with opener.open("http://127.0.0.1:10000/health/db", timeout=6) as response:
                if response.status != 200:
                    raise AssertionError("Health check failed")

    with ThreadPoolExecutor(max_workers=3) as pool:
        a, b, health = pool.submit(lane), pool.submit(lane), pool.submit(api)
        health.result()
        worst = max(a.result(), b.result())
    if worst >= 6:
        raise AssertionError("Guard check exhausted agent request timeout")
    print(f"HALF_CPU_GUARD_SMOKE=PASS samples=64 queries_before={ordinary} "
          f"queries_after={batched} worst_ms={round(worst*1000)} synthetic_only=true")


if __name__ == "__main__":
    main()
