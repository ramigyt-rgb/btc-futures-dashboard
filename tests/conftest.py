import os
import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("BTCDASH_PROVIDER", "synthetic")
os.environ.pop("DATABASE_URL", None)

from btcdash.data import SyntheticProvider, Store, closed_only, sync_candles  # noqa: E402
from btcdash.features import build_features  # noqa: E402

DAY = 86_400_000
# punto fijo en el tiempo para que los tests sean determinísticos
END_MS = int(pd.Timestamp("2026-06-01T12:00:00Z").value // 1_000_000)


@pytest.fixture
def store():
    s = Store(url="", sqlite_path=":memory:")
    yield s
    s.close()


@pytest.fixture
def provider():
    return SyntheticProvider(seed=7, page_limit=100, end_ms=END_MS)


def load_frames(provider, store, days=40):
    lookbacks = {"5m": days + 4, "15m": days + 12, "1h": days + 35, "4h": days + 140}
    return {tf: closed_only(sync_candles(provider, store, "BTC/USDT:USDT", tf, lb * DAY, end_ms=END_MS), tf, END_MS)
            for tf, lb in lookbacks.items()}


@pytest.fixture
def frames(provider, store):
    return load_frames(provider, store)


@pytest.fixture
def features(frames):
    return build_features(frames, "5m")
