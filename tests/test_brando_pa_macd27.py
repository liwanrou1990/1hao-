import numpy as np
import pandas as pd

from brando_pa.pa26 import ab26 as M
from brando_pa.pa27 import macd27 as X


def test_signals_no_lookahead():
    d = M.load()["BTCUSDT"]; full = X.signals(d)
    for k in (400, 1200, 2000, len(d) - 30):
        part = X.signals(d.iloc[:k].reset_index(drop=True))
        assert (part["n_div"].to_numpy() == full["n_div"].to_numpy()[:k]).all()
        assert (part["key"].to_numpy() == full["key"].to_numpy()[:k]).all()


def test_synthetic_double_divergence(monkeypatch):
    # 手造柱子：零下区段内三个谷，深度 -3、-2、-1.5（依次变浅 ≥20%），价格低点依次更低 → 第二谷双背离、第三谷三背离
    h = np.r_[np.full(120, 0.5), [-1, -2, -3, -2.5, -2, -2.2, -2.0, -1.5, -1.6, -1.7, -1.5, -1.2, 0.3]]
    n = len(h); low = np.r_[np.full(120, 100.0), [99, 98, 97, 98, 98.5, 96.5, 97, 97.5, 97, 96, 96.5, 97, 98]]
    d = pd.DataFrame({"ts": pd.date_range("2020-01-01", periods=n, tz="UTC"), "open": low + 1, "high": low + 2, "low": low, "close": low + 1, "volume": 1.0})
    monkeypatch.setattr(X, "indicators", lambda _d: pd.DataFrame({"h": h, "atr": np.ones(n)}))
    s = X.signals(d); k = s[s.key]
    assert k.index.tolist() == [123, 126, 130]
    assert k.n_div.tolist() == [0, 1, 2]


def test_backtest_trades_on_signals():
    b = M.load(); r = X.backtest(b, ("BTCUSDT",), "2018-07-30", M.DATA_END)
    assert r["row"]["n_round_trips"] + r["row"]["open_positions_at_end"] > 0
    t = r["trades"]; assert (t.entry_ts > t.signal_ts).all() and (t.exit_ts >= t.entry_ts).all()
