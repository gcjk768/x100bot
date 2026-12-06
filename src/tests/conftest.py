import random
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from x100bot import config, db
from x100bot.ratelimit import Limiter, rules_from_settings

FIX = Path(__file__).parent / "fixtures"
SGT = ZoneInfo("Asia/Singapore")


class FakeClock:
    """time.time and time.sleep in one object. Sleeping advances the clock instantly."""

    def __init__(self, start: datetime):
        self.t = start.timestamp()
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.sleeps.append(s)
        self.t += max(0.0, s)


@pytest.fixture
def settings(tmp_path):
    s = config.load(config.ROOT / "config.yaml", env=tmp_path / "none.env")
    s.data_root = tmp_path / "data"
    return s


@pytest.fixture
def clock():
    return FakeClock(datetime(2026, 10, 6, 9, 0, tzinfo=SGT))


@pytest.fixture
def conn(tmp_path):
    return db.connect(tmp_path / "t.db")


@pytest.fixture
def make_limiter(settings, conn, clock):
    def make(job="test", seed=1, conn_=None):
        return Limiter(conn_ or conn, rules_from_settings(settings), job, clock=clock, sleep=clock.sleep,
                       rng=random.Random(seed))
    return make

