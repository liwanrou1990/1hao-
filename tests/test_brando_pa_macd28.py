import numpy as np
import pandas as pd

from brando_pa.pa28 import data28 as D
from brando_pa.pa28 import macd28 as X

PAD = 210


def _run(trough_hs, gaps=None, lows=None):
    """拼出若干个 V 形零下波谷：每个波谷 = 左侧 6 根下降 + 谷底 + 2 根上升。gaps[i] = 第 i 个波谷之后插入的正柱数。"""
    h = [0.5] * PAD; lo = [100.0] * PAD
    for i, d in enumerate(trough_hs):
        seg = list(np.linspace(-0.2, d * 0.9, 6)) + [d, d * 0.7, d * 0.4]
        h += seg; lo += [lows[i] + 1] * 6 + [lows[i], lows[i] + 0.5, lows[i] + 1]
        g = (gaps or [0] * len(trough_hs))[i]; h += [0.3] * g; lo += [lows[i] + 2] * g
    h += [0.5]; lo += [110.0]
    return X._chain(np.array(h), np.array(lo), np.ones(len(h)))


def test_double_and_triple():
    out = _run([-3.0, -2.0, -1.5], lows=[90, 88, 86]); v = out[out >= 0].tolist()
    assert v == [0, 1, 2]


def test_ratio_below_1_2_resets():
    out = _run([-3.0, -2.6], lows=[90, 88]); assert out[out >= 0].tolist() == [0, 0]


def test_price_not_lower_resets():
    out = _run([-3.0, -2.0], lows=[90, 91]); assert out[out >= 0].tolist() == [0, 0]


def test_zero_cross_allowance():
    assert _run([-3.0, -2.0], gaps=[3, 0], lows=[90, 88])[PAD:].max() == 1
    assert _run([-3.0, -2.0], gaps=[4, 0], lows=[90, 88])[PAD:].max() == 0


def test_top_mirror():
    h = -np.r_[[0.5] * PAD, np.linspace(-0.2, -2.7, 6), -3, -2.1, -1.2, np.linspace(-0.2, -1.8, 6), -2, -1.4, -0.8, 0.5]
    hi = np.r_[[100.0] * PAD, [109] * 6, 110, 109.5, 109, [111] * 6, 112, 111.5, 111, 100]
    out = X._chain(-h, -hi, np.ones(len(h))); assert out[out >= 0].tolist() == [0, 1]


def _bars4h():
    d = pd.read_csv(D.DATA_DIR.parent.parent / "phase27_banmuxia_macd" / "data" / "okx_BTCUSDT_4h.csv"); d["ts"] = pd.to_datetime(d["ts"], utc=True); return d


def test_signals_no_lookahead():
    d = _bars4h(); full = X.signals(d)
    for k in (3000, 9000, len(d) - 50):
        part = X.signals(d.iloc[:k].reset_index(drop=True))
        for c in ("long", "short"):
            assert (part[c].to_numpy() == full[c].to_numpy()[:k]).all()


def test_htf_trend_uses_closed_bars_only():
    d = _bars4h(); day = D.resample(d, "1D"); sig = d["ts"]
    full = X.htf_trend(sig, "4H", {"1D": day}, ("1D",))
    cut = pd.Timestamp("2022-06-15", tz="UTC"); m = (sig + X.TF_LEN["4H"] <= cut).to_numpy()
    part = X.htf_trend(sig, "4H", {"1D": day[day.ts + X.TF_LEN["1D"] <= cut]}, ("1D",))
    assert (part[m] == full[m]).all()
    # 当天 20:00 的 4H 收盘 = 次日 00:00，正好可以用到当天日线
    i = int(np.flatnonzero((sig == pd.Timestamp("2022-06-14 20:00", tz="UTC")).to_numpy())[0]); di = day.index[day.ts == pd.Timestamp("2022-06-14", tz="UTC")][0]
    assert full[i] == np.sign(X.indicators(day)["dif"].iat[di])


def test_weekly_resample_starts_monday():
    from brando_pa.pa26 import ab26 as M
    dd = M.load()["BTCUSDT"]; wk = dd.set_index("ts").resample("W-MON", label="left", closed="left").agg({"open": "first", "close": "last"}).dropna().reset_index()
    assert (wk.ts.dt.dayofweek == 0).all()
    r = wk.iloc[10]; s = dd[(dd.ts >= r.ts) & (dd.ts < r.ts + pd.Timedelta(days=7))]
    assert r.open == s.open.iloc[0] and r.close == s.close.iloc[-1]


def _sim(highs, lows, opens, closes, sig_at=1, stop=95.0):
    n = len(opens); d = pd.DataFrame({"ts": pd.date_range("2024-01-01", periods=n, freq="15min", tz="UTC"), "open": opens, "high": highs, "low": lows, "close": closes})
    L = np.full(n, -1); L[sig_at] = 1
    sg = pd.DataFrame({"long": L, "short": np.full(n, -1), "stop_long": stop, "stop_short": 999.0, "atr": 1.0})
    return X.simulate(d, sg, 0, n - 1, "long", None)


def test_partial_then_trailing_exit():
    t = _sim(highs=[100, 100, 101, 108, 106, 106], lows=[99, 99, 99, 100.5, 103.5, 103], opens=[100, 100, 100, 101, 106, 105], closes=[100, 100, 100.5, 107, 105, 104])
    assert len(t) == 1 and t[0]["legs"] == [(0.5, 107.5), (0.5, 104.0)]
    assert abs(X.r_mult(t[0], 0.0) - 1.15) < 1e-9


def test_same_bar_stop_and_target_counts_stop():
    t = _sim(highs=[100, 100, 101, 110, 100], lows=[99, 99, 99, 94, 99], opens=[100, 100, 100, 100, 100], closes=[100, 100, 100, 100, 100])
    assert t[0]["legs"] == [(1.0, 95.0)] and abs(X.r_mult(t[0], 0.0) + 1) < 1e-9
