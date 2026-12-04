"""第二十七阶段：半神MACD（半木夏）底背离离线回测，对比冻结规则 A。规则见 docs/brando_pa_validation/phase27_banmuxia_macd/preregistration.md。
历史诊断，非盲测；不接任何交易 API。"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import numpy as np
import pandas as pd

from ..pa11.engine11 import SYMS
from ..pa26 import ab26 as M

OUT_DIR = Path(__file__).resolve().parents[3] / "docs" / "brando_pa_validation" / "phase27_banmuxia_macd"
DATA4H = OUT_DIR / "data"
WINDOWS = {"主区间": ("2018-07-30", M.DATA_END), "样本内": ("2018-07-30", "2023-12-31"), "2024年以后": ("2024-01-01", M.DATA_END)}
FAST, SLOW, SIG, ATR_N = 13, 34, 9, 13
SHRINK, TP_R, RISK, CAP, WARMUP = 0.8, 1.5, 0.01, 0.35, 100
COST = (M.FEE_BPS, M.SLIP_BPS)


# ---------------- 指标与信号 ----------------
def indicators(d: pd.DataFrame) -> pd.DataFrame:
    c = d["close"]; dif = c.ewm(span=FAST, adjust=False).mean() - c.ewm(span=SLOW, adjust=False).mean(); h = dif - dif.ewm(span=SIG, adjust=False).mean()
    tr = pd.concat([d["high"] - d["low"], (d["high"] - c.shift()).abs(), (d["low"] - c.shift()).abs()], axis=1).max(axis=1)
    return pd.DataFrame({"h": h, "atr": tr.ewm(alpha=1 / ATR_N, adjust=False).mean()}, index=d.index)


def signals(d: pd.DataFrame) -> pd.DataFrame:
    """逐根因果扫描；返回每根的 n_div（连续背离步数，0=无）与是否关键K线。"""
    ind = indicators(d); h = ind["h"].to_numpy(); lo = d["low"].to_numpy(); n = len(d)
    out = np.zeros(n, dtype=int); key = np.zeros(n, dtype=bool)
    troughs = []; seg_start = None; chain = 0
    for t in range(n):
        if h[t] >= 0 or np.isnan(h[t]):
            troughs = []; seg_start = None; chain = 0; continue
        if seg_start is None:
            seg_start = t
        if t >= 2 and t - 1 >= seg_start and h[t - 1] < h[t - 2] and h[t] > h[t - 1]:
            start = troughs[-1]["key"] + 1 if troughs else seg_start
            tr = {"key": t, "d": -h[t - 1], "L": float(lo[start:t + 1].min())}
            if troughs and tr["d"] <= SHRINK * troughs[-1]["d"] and tr["L"] < troughs[-1]["L"]:
                chain += 1
            else:
                chain = 0
            troughs.append(tr); key[t] = True
            if t >= WARMUP:
                out[t] = chain
    return pd.DataFrame({"ts": d["ts"].reset_index(drop=True), "key": key, "n_div": out, "h": h, "atr": ind["atr"].to_numpy()})


# ---------------- 回测 ----------------
def backtest(bars: dict, allowed: tuple, start: str, end: str, need: int = 1) -> dict:
    fee, slip = COST[0] / 1e4, COST[1] / 1e4
    s0, e0 = pd.Timestamp(start, tz="UTC"), pd.Timestamp(end, tz="UTC") + pd.Timedelta(days=1)
    sig = {s: signals(bars[s]) for s in allowed}
    idx = sorted(set().union(*[set(bars[s].loc[(bars[s].ts >= s0) & (bars[s].ts < e0), "ts"]) for s in allowed]))
    pos = {s: None for s in allowed}; pend = {s: None for s in allowed}; cash = M.INITIAL; trades = []; nav = []
    by = {s: bars[s].set_index("ts") for s in allowed}; sg = {s: sig[s].set_index("ts") for s in allowed}; last = {s: None for s in allowed}
    for ts in idx:
        for s in allowed:
            if ts not in by[s].index:
                continue
            b = by[s].loc[ts]; o, hi, lw, cl = b.open, b.high, b.low, b.close
            if pend[s] is not None and pos[s] is None:                     # t+1 开盘入场
                stop = pend[s]["stop"]; px = o * (1 + slip)
                eq = cash + sum(p["q"] * last[x] for x, p in pos.items() if p is not None)
                if px > stop:
                    R = px - stop; q = min(RISK * eq / R, CAP * eq / px, cash / (px * (1 + fee)))
                    if q > 0:
                        cash -= q * px * (1 + fee); pos[s] = {"q": q, "entry": px, "stop": stop, "tp": px + TP_R * R, "R": R, "ts": ts, "sig_ts": pend[s]["ts"], "cost_in": q * px * fee}
                pend[s] = None
            p = pos[s]
            if p is not None:
                ex = None
                if o <= p["stop"]: ex, why = o, "止损(跳空)"
                elif o >= p["tp"]: ex, why = o, "止盈(跳空)"
                elif lw <= p["stop"]: ex, why = p["stop"], "止损"
                elif hi >= p["tp"]: ex, why = p["tp"], "止盈"
                if ex is not None:
                    px = ex * (1 - slip); cash += p["q"] * px * (1 - fee)
                    pnl = p["q"] * px * (1 - fee) - p["q"] * p["entry"] - p["cost_in"]
                    trades.append({"symbol": s, "signal_ts": p["sig_ts"], "entry_ts": p["ts"], "exit_ts": ts, "entry": p["entry"], "stop": p["stop"], "tp": p["tp"], "exit": px, "net_pnl": pnl, "r_mult": pnl / (p["q"] * p["R"]), "reason": why})
                    pos[s] = None
            last[s] = cl
            if pos[s] is None and pend[s] is None and ts in sg[s].index:
                r = sg[s].loc[ts]
                if r["key"] and r["n_div"] >= need:
                    pend[s] = {"stop": lw - r["atr"], "ts": ts}
        expo = sum(p["q"] * last[x] for x, p in pos.items() if p is not None); nav.append({"ts": ts, "equity": cash + expo, "exposure": expo})
    open_n = sum(p is not None for p in pos.values())
    liq = cash + sum(p["q"] * last[x] * (1 - slip) * (1 - fee) for x, p in pos.items() if p is not None)
    nav = pd.DataFrame(nav); t = pd.DataFrame(trades)
    win = t[t.net_pnl > 0].net_pnl.sum() if len(t) else 0.0; loss = -t[t.net_pnl <= 0].net_pnl.sum() if len(t) else 0.0
    row = {"scope": "+".join(x.replace("USDT", "") for x in allowed), "start": start, "end": end, "net_usdt": float(liq - M.INITIAL), "max_drawdown": M.max_dd(nav["equity"]) if len(nav) else 0.0,
           "n_round_trips": int(len(t)), "win_rate": float((t.net_pnl > 0).mean()) if len(t) else None, "avg_r": float(t.r_mult.mean()) if len(t) else None,
           "profit_factor": float(win / loss) if loss > 0 else None, "avg_exposure": float((nav.exposure / nav.equity).mean()) if len(nav) else None, "open_positions_at_end": int(open_n)}
    return {"row": row, "trades": t, "nav": nav}


def a_row(bars, ctx, allowed, start, end) -> dict:
    r = M.backtest(bars, ctx, "A", allowed, start, end)["row"]
    return {k: r[k] for k in ("scope", "start", "end", "net_usdt", "max_drawdown", "n_round_trips", "win_rate", "avg_exposure", "open_positions_at_end")}


# ---------------- 4H 数据 ----------------
def fetch_4h(sym: str, start: str = M.DATA_START, end: str = M.DATA_END) -> pd.DataFrame:
    inst = {"BTCUSDT": "BTC-USDT", "ETHUSDT": "ETH-USDT"}[sym]; s0 = pd.Timestamp(start, tz="UTC"); e0 = pd.Timestamp(end, tz="UTC") + pd.Timedelta(days=1)
    after = int(e0.timestamp() * 1000); rows = []
    for _ in range(400):
        url = f"https://www.okx.com/api/v5/market/history-candles?instId={inst}&bar=4H&after={after}&limit=100"
        data = json.loads(subprocess.run(["curl", "-s", "--max-time", "20", url], capture_output=True, text=True, check=True).stdout).get("data", [])
        if not data:
            break
        rows += [{"ts": pd.Timestamp(int(x[0]), unit="ms", tz="UTC"), "open": float(x[1]), "high": float(x[2]), "low": float(x[3]), "close": float(x[4]), "volume": float(x[5])} for x in data if x[8] == "1"]
        after = int(data[-1][0])
        if pd.Timestamp(after, unit="ms", tz="UTC") <= s0:
            break
    d = pd.DataFrame(rows).drop_duplicates("ts").sort_values("ts"); d = d[(d.ts >= s0) & (d.ts < e0)].reset_index(drop=True); return d


def load_4h(refresh: bool = False) -> tuple[dict, dict]:
    DATA4H.mkdir(parents=True, exist_ok=True); out, meta = {}, {}
    for s in SYMS:
        p = DATA4H / f"okx_{s}_4h.csv"
        if refresh or not p.exists():
            fetch_4h(s).to_csv(p, index=False)
        d = pd.read_csv(p); d["ts"] = pd.to_datetime(d["ts"], utc=True); out[s] = d
        gaps = d.ts.diff().dt.total_seconds().div(3600).gt(4.01); meta[s] = {"rows": len(d), "first": str(d.ts.min()), "last": str(d.ts.max()), "n_gaps": int(gaps.sum()), "gap_after": d.ts.shift()[gaps].astype(str).tolist()[:20]}
    return out, meta


# ---------------- 主程序 ----------------
def judge(rows: list[dict]) -> dict:
    g = {(x["variant"], x["scope"], x["window"]): x for x in rows}
    d, a, d24 = g[("D2", "BTC+ETH", "主区间")], g[("A", "BTC+ETH", "主区间")], g[("D2", "BTC+ETH", "2024年以后")]
    c = {"c1_net_gt_A": d["net_usdt"] > a["net_usdt"], "c2_dd_not_worse_5pp": d["max_drawdown"] >= a["max_drawdown"] - 0.05, "c3_trades_ge_30": d["n_round_trips"] >= 30, "c4_2024_net_pos": d24["net_usdt"] > 0}
    c = {k: bool(v) for k, v in c.items()}; c["verdict"] = "半神MACD 历史表现优于 A（仅历史诊断）" if all(c.values()) else "不采用，A 不变"; return c


def main() -> dict:
    from ..pa26 import handoff26 as H
    bars = M.load(); ctxA = H.contexts(bars)["A"]; rows = []; trades = []
    try:
        b4, meta4 = load_4h()
    except Exception as e:  # noqa: BLE001
        b4, meta4 = None, {"error": str(e)}
    for w, (a, b) in WINDOWS.items():
        for allowed in (("BTCUSDT",), ("ETHUSDT",), tuple(SYMS)):
            rows.append({"variant": "A", "window": w, **a_row(bars, ctxA, allowed, a, b)})
            for v, bb, need in (("D2", bars, 1), ("D3", bars, 2), ("H2", b4, 1)):
                if bb is None:
                    continue
                x = backtest(bb, allowed, a, b, need); rows.append({"variant": v, "window": w, **x["row"]})
                if w == "主区间" and len(allowed) == 2 and len(x["trades"]):
                    trades.append(x["trades"].assign(variant=v))
    R = {"category": "历史诊断（非盲测）", "real_trading": "disabled (no implementation)", "windows": WINDOWS, "params": {"macd": [FAST, SLOW, SIG], "atr": ATR_N, "shrink": SHRINK, "tp_r": TP_R, "risk": RISK, "cap_per_symbol": CAP, "cost_bps_one_side": sum(COST)},
         "data_4h": meta4, "results": rows, "judgement": judge(rows), "generated_at_utc": str(pd.Timestamp.now(tz="UTC"))}
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "results.json").write_text(json.dumps(R, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    pd.DataFrame(rows).to_csv(OUT_DIR / "results.csv", index=False)
    if trades:
        pd.concat(trades).to_csv(OUT_DIR / "trades_main_combo.csv", index=False)
    return R


if __name__ == "__main__":
    r = main(); print(json.dumps(r["judgement"], ensure_ascii=False)); print(pd.DataFrame(r["results"]).to_string())
