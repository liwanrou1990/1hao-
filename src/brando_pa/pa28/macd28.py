"""第二十八阶段：半神MACD 还原版 + 大周期过滤（探索，非验证）。规则见 docs/brando_pa_validation/phase28_banmuxia_faithful/preregistration.md。
不接任何交易 API。"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from ..pa11.engine11 import SYMS
from ..pa26 import ab26 as M
from . import data28 as D

OUT_DIR = D.DATA_DIR.parent
WINDOWS = {"主区间": ("2018-07-30", M.DATA_END), "样本内": ("2018-07-30", "2023-12-31"), "2024年以后": ("2024-01-01", M.DATA_END)}
FAST, SLOW, SIG, ATR_N = 13, 34, 9, 13
LEFT, MIN_SIGMA, SIGMA_N, RATIO, MAX_CROSS, WARMUP = 5, 0.1, 200, 1.2, 3, 200
TP1_R, TRAIL_ATR, RISK, CAP = 1.5, 3.0, 0.01, 0.35
COSTS = {"25bps": 0.0025, "10bps": 0.0010}
TF_LEN = {"15m": pd.Timedelta(minutes=15), "1H": pd.Timedelta(hours=1), "4H": pd.Timedelta(hours=4), "1D": pd.Timedelta(days=1), "1W": pd.Timedelta(days=7)}
FILTERS = {"15m": ("4H", "1D"), "1H": ("4H", "1D"), "4H": ("1D", "1W"), "1D": ("1W",)}


# ---------------- 指标 ----------------
def indicators(d: pd.DataFrame) -> pd.DataFrame:
    c = d["close"]; dif = c.ewm(span=FAST, adjust=False).mean() - c.ewm(span=SLOW, adjust=False).mean(); h = dif - dif.ewm(span=SIG, adjust=False).mean()
    tr = pd.concat([d["high"] - d["low"], (d["high"] - c.shift()).abs(), (d["low"] - c.shift()).abs()], axis=1).max(axis=1)
    return pd.DataFrame({"dif": dif.to_numpy(), "h": h.to_numpy(), "sigma": h.rolling(SIGMA_N).std().to_numpy(), "atr": tr.ewm(alpha=1 / ATR_N, adjust=False).mean().to_numpy()})


def _chain(h: np.ndarray, lo: np.ndarray, sigma: np.ndarray) -> np.ndarray:
    """底部背离链（顶部用 -h、-high 调用）。返回每根的链长：-1 = 该根未确认合格波谷；0 = 确认波谷但无背离；k = 连续 k 步背离。"""
    n = len(h); out = np.full(n, -1, dtype=int); nonneg = np.concatenate([[0], np.cumsum(h >= 0)])  # nonneg[i] = h[0..i-1] 中 ≥0 的根数
    P = None; chain = 0
    for t in range(LEFT + 2, n):
        j = t - 2
        if not (h[j] < 0 and h[j + 1] > h[j] and h[j + 2] > h[j + 1] and h[j] <= h[j - LEFT:j].min()):
            continue
        if np.isnan(sigma[t]) or -h[j] < MIN_SIGMA * sigma[t]:
            continue
        L = float(lo[(P["t"] + 1 if P is not None else j - LEFT):t + 1].min())
        if P is None or nonneg[j] - nonneg[P["j"] + 1] > MAX_CROSS:
            chain = 0
        elif -h[j] * RATIO <= -P["h"] and L < P["L"]:
            chain += 1
        else:
            chain = 0
        P = {"j": j, "t": t, "h": h[j], "L": L}
        if t >= WARMUP:
            out[t] = chain
    return out


def signals(d: pd.DataFrame) -> pd.DataFrame:
    ind = indicators(d); h, s = ind["h"].to_numpy(), ind["sigma"].to_numpy()
    lc = _chain(h, d["low"].to_numpy(), s); sc = _chain(-h, -d["high"].to_numpy(), s)
    k = np.arange(len(d)) - 1; k[0] = 0
    return pd.DataFrame({"ts": d["ts"].reset_index(drop=True), "long": lc, "short": sc,
                         "stop_long": d["low"].to_numpy()[k] - ind["atr"].to_numpy()[k], "stop_short": d["high"].to_numpy()[k] + ind["atr"].to_numpy()[k], "atr": ind["atr"].to_numpy(), "dif": ind["dif"].to_numpy()})


def htf_trend(sig_ts: pd.Series, tf: str, bars: dict, htfs: tuple) -> np.ndarray:
    """每根信号 K 线收盘时，所有大周期最近一根已收盘 K 线的 DIF 方向：+1 全多 / -1 全空 / 0 不一致。"""
    close_t = pd.DataFrame({"ct": (sig_ts + TF_LEN[tf]).astype("datetime64[ns, UTC]")}); acc = None
    for f in htfs:
        b = bars[f]; ind = indicators(b); x = pd.DataFrame({"ct": (b["ts"] + TF_LEN[f]).astype("datetime64[ns, UTC]"), "s": np.sign(ind["dif"].to_numpy())})
        m = pd.merge_asof(close_t, x.sort_values("ct"), on="ct", direction="backward")["s"].fillna(0).to_numpy()
        acc = m if acc is None else np.where(acc == m, acc, 0)
    return acc


# ---------------- 单标的逐笔模拟（与成本无关的价格腿） ----------------
def simulate(d: pd.DataFrame, sg: pd.DataFrame, i0: int, i1: int, direction: str, trend: np.ndarray | None, need: int = 1) -> list[dict]:
    o, hi, lo, cl = (d[c].to_numpy() for c in ("open", "high", "low", "close")); atr = sg["atr"].to_numpy(); ts = d["ts"].to_numpy()
    L, S = sg["long"].to_numpy(), sg["short"].to_numpy(); trades = []; pos = None; pend = None
    for i in range(i0, i1 + 1):
        if pend is not None and pos is None:
            side, stop, sig_i = pend; px = o[i]; pend = None
            if (side == 1 and px > stop) or (side == -1 and px < stop):
                R = abs(px - stop); pos = {"side": side, "entry": px, "stop": stop, "R": R, "t1": px + side * TP1_R * R, "hit": False, "rem": 1.0, "legs": [], "best": px, "i": i, "sig": sig_i}
        if pos is not None:
            sd = pos["side"]; done = False
            def leg(f, p):  # noqa: E306
                pos["legs"].append((f, p)); pos["rem"] -= f
            adv = (lambda p: p <= pos["stop"]) if sd == 1 else (lambda p: p >= pos["stop"])
            fav = (lambda p: p >= pos["t1"]) if sd == 1 else (lambda p: p <= pos["t1"])
            wick_adv, wick_fav = (lo[i], hi[i]) if sd == 1 else (hi[i], lo[i])
            if adv(o[i]) and i > pos["i"]:
                leg(pos["rem"], o[i]); done = True
            elif not pos["hit"] and fav(o[i]) and i > pos["i"]:
                leg(0.5, o[i]); pos["hit"] = True; pos["stop"] = pos["entry"]
                if adv(wick_adv):
                    leg(pos["rem"], pos["stop"]); done = True
            elif adv(wick_adv):
                leg(pos["rem"], pos["stop"]); done = True
            elif not pos["hit"] and fav(wick_fav):
                leg(0.5, pos["t1"]); pos["hit"] = True; pos["stop"] = pos["entry"]
                if adv(wick_adv):
                    leg(pos["rem"], pos["stop"]); done = True
            if not done and i == i1:
                leg(pos["rem"], cl[i]); done = True
            if done:
                trades.append({"side": sd, "entry_i": pos["i"], "exit_i": i, "entry_ts": ts[pos["i"]], "exit_ts": ts[i], "signal_ts": ts[pos["sig"]], "entry": pos["entry"], "R": pos["R"], "legs": pos["legs"]}); pos = None
            else:
                pos["best"] = max(pos["best"], cl[i]) if sd == 1 else min(pos["best"], cl[i])
                if pos["hit"]:
                    pos["stop"] = max(pos["stop"], pos["best"] - TRAIL_ATR * atr[i]) if sd == 1 else min(pos["stop"], pos["best"] + TRAIL_ATR * atr[i])
        if pos is None and pend is None and i < i1:
            if L[i] >= need and (trend is None or trend[i] == 1):
                pend = (1, sg["stop_long"].iat[i], i)
            elif direction == "both" and S[i] >= need and (trend is None or trend[i] == -1):
                pend = (-1, sg["stop_short"].iat[i], i)
    return trades


def r_mult(t: dict, c: float) -> float:
    e = t["entry"]
    pnl = sum(f * p * (1 - c) for f, p in t["legs"]) - e * (1 + c) if t["side"] == 1 else e * (1 - c) - sum(f * p * (1 + c) for f, p in t["legs"])
    return pnl / t["R"]


# ---------------- 组合 ----------------
def portfolio(tr: dict, c: float) -> dict:
    ev = [(t["entry_ts"], s, k, t) for s, ts_ in tr.items() for k, t in enumerate(ts_)]; ev.sort(key=lambda x: x[0])
    E = M.INITIAL; open_ = []; curve = [E]; rows = []
    def close_until(tt):  # noqa: E306
        nonlocal E
        open_.sort(key=lambda x: x[0]["exit_ts"])
        while open_ and (tt is None or open_[0][0]["exit_ts"] <= tt):
            t, q = open_.pop(0); pnl = q * t["R"] * r_mult(t, c); E += pnl; curve.append(E); rows.append(pnl)
    for ets, s, _, t in ev:
        close_until(ets)
        q = min(RISK * E / t["R"], CAP * E / t["entry"]); open_.append((t, q))
    close_until(None)
    cv = pd.Series(curve); win = sum(x for x in rows if x > 0); loss = -sum(x for x in rows if x <= 0)
    return {"net_usdt": float(E - M.INITIAL), "max_drawdown": float((cv / cv.cummax() - 1).min()), "profit_factor": float(win / loss) if loss > 0 else None}


def stats(tr: dict, c: float) -> dict:
    allt = [t for v in tr.values() for t in v]; rs = np.array([r_mult(t, c) for t in allt]) if allt else np.array([])
    p = portfolio(tr, c)
    return {**p, "n_trades": int(len(allt)), "n_short": int(sum(t["side"] == -1 for t in allt)), "win_rate": float((rs > 0).mean()) if len(rs) else None, "avg_r": float(rs.mean()) if len(rs) else None}


# ---------------- 主程序 ----------------
def prepare() -> dict:
    P = {}
    for s in SYMS:
        bars = D.load(s); P[s] = {"bars": bars, "sig": {}, "trend": {}}
        for tf in FILTERS:
            sg = signals(bars[tf]); P[s]["sig"][tf] = sg; P[s]["trend"][tf] = htf_trend(sg["ts"], tf, bars, FILTERS[tf])
    return P


def run_all(P: dict) -> tuple[list[dict], list[dict]]:
    rows, trades_out = [], []
    for tf in FILTERS:
        for filt in (False, True):
            for direction in ("long", "both"):
                for need, sigtype in ((1, "双背离"), (2, "三背离")):
                    for w, (a, b) in WINDOWS.items():
                        tr = {}
                        for s in SYMS:
                            d = P[s]["bars"][tf]; sa, sb = pd.Timestamp(a, tz="UTC"), pd.Timestamp(b, tz="UTC") + pd.Timedelta(days=1)
                            idx = np.flatnonzero(((d["ts"] >= sa) & (d["ts"] < sb)).to_numpy()); i0, i1 = int(idx[0]), int(idx[-1])
                            tr[s] = simulate(d, P[s]["sig"][tf], i0, i1, direction, P[s]["trend"][tf] if filt else None, need)
                        for cname, c in COSTS.items():
                            for scope, keys in (("BTC", ("BTCUSDT",)), ("ETH", ("ETHUSDT",)), ("BTC+ETH", tuple(SYMS))):
                                rows.append({"tf": tf, "filter": "大周期" if filt else "无", "direction": "只做多" if direction == "long" else "多空", "signal": sigtype, "window": w, "cost": cname, "scope": scope, **stats({k: tr[k] for k in keys}, c)})
                        if w == "主区间" and need == 1:
                            for s in SYMS:
                                for t in tr[s]:
                                    trades_out.append({"tf": tf, "filter": "大周期" if filt else "无", "direction": direction, "symbol": s, "side": t["side"], "signal_ts": t["signal_ts"], "entry_ts": t["entry_ts"], "exit_ts": t["exit_ts"], "entry": t["entry"], "R": t["R"], "r_25bps": r_mult(t, 0.0025), "legs": json.dumps([[f, round(p, 4)] for f, p in t["legs"]])})
    return rows, trades_out


def judge(rows: list[dict], arows: list[dict]) -> dict:
    g = {(r["tf"], r["filter"], r["direction"], r["signal"], r["window"], r["cost"], r["scope"]): r for r in rows}
    a_main = next(x for x in arows if x["window"] == "主区间" and x["scope"] == "BTC+ETH")["net_usdt"]; out = {"variants": [], "filter_useful": []}
    for tf in FILTERS:
        for f in ("无", "大周期"):
            for dr in ("只做多", "多空"):
                k = lambda w, sc="BTC+ETH": g[(tf, f, dr, "双背离", w, "25bps", sc)]  # noqa: E731
                m = k("主区间"); pf = m["profit_factor"] or 0
                c = {"c1": m["net_usdt"] > a_main and pf >= 1.2, "c2": m["n_trades"] >= 30, "c3": k("样本内")["net_usdt"] > 0 and k("2024年以后")["net_usdt"] > 0,
                     "c4": k("主区间", "BTC")["net_usdt"] > 0 and k("主区间", "ETH")["net_usdt"] > 0, "c5": m["max_drawdown"] >= -0.25}
                out["variants"].append({"tf": tf, "filter": f, "direction": dr, **c, "pass": all(c.values())})
        for dr in ("只做多", "多空"):
            u = [g[(tf, "大周期", dr, "双背离", w, "25bps", "BTC+ETH")]["avg_r"] or -9 for w in ("样本内", "2024年以后")]; n = [g[(tf, "无", dr, "双背离", w, "25bps", "BTC+ETH")]["avg_r"] or -9 for w in ("样本内", "2024年以后")]
            out["filter_useful"].append({"tf": tf, "direction": dr, "useful": bool(u[0] > n[0] and u[1] > n[1])})
    passed = [v for v in out["variants"] if v["pass"]]
    out["verdict"] = ("有变体过关（16 选 1 存在偶然性）：最多进入前瞻模拟观察候选，A 不变" if passed else "没有变体过关：不采用，A 不变")
    return out


def main() -> dict:
    from ..pa26 import handoff26 as H
    from ..pa27.macd27 import a_row
    P = prepare(); rows, trades = run_all(P)
    bars = M.load(); ctxA = H.contexts(bars)["A"]
    arows = [{"window": w, **a_row(bars, ctxA, al, a, b)} for w, (a, b) in WINDOWS.items() for al in (("BTCUSDT",), ("ETHUSDT",), tuple(SYMS))]
    R = {"category": "探索（非验证，数据已看过）", "real_trading": "disabled (no implementation)", "windows": WINDOWS,
         "params": {"macd": [FAST, SLOW, SIG], "atr": ATR_N, "left": LEFT, "min_sigma": MIN_SIGMA, "sigma_n": SIGMA_N, "ratio": RATIO, "max_cross": MAX_CROSS, "tp1_r": TP1_R, "trail_atr": TRAIL_ATR, "risk": RISK, "cap": CAP, "costs": COSTS, "filters": FILTERS},
         "data_manifest": json.loads((D.DATA_DIR / "manifest_15m.json").read_text()), "A": arows, "results": rows, "judgement": judge(rows, arows), "generated_at_utc": str(pd.Timestamp.now(tz="UTC"))}
    (OUT_DIR / "results.json").write_text(json.dumps(R, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    pd.DataFrame(rows).to_csv(OUT_DIR / "results.csv", index=False); pd.DataFrame(arows).to_csv(OUT_DIR / "results_A.csv", index=False); pd.DataFrame(trades).to_csv(OUT_DIR / "trades_main.csv.gz", index=False, compression="gzip")
    return R


if __name__ == "__main__":
    r = main(); print(json.dumps(r["judgement"], ensure_ascii=False, indent=0))
