"""第二十八阶段数据：OKX 现货 15 分钟 K 线（已收盘），1H/4H 由 15 分钟重采样，日线沿用第二十六阶段文件，周线由日线重采样。"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import pandas as pd

from ..pa26 import ab26 as M

DATA_DIR = Path(__file__).resolve().parents[3] / "docs" / "brando_pa_validation" / "phase28_banmuxia_faithful" / "data"
INST = {"BTCUSDT": "BTC-USDT", "ETHUSDT": "ETH-USDT"}
START, END = M.DATA_START, M.DATA_END


def _get(url: str) -> list:
    for k in range(5):
        try:
            r = json.loads(subprocess.run(["curl", "-s", "--max-time", "20", url], capture_output=True, text=True, check=True).stdout)
            if r.get("code") == "0":
                return r["data"]
        except Exception:  # noqa: BLE001
            pass
        time.sleep(1 + 2 * k)
    raise RuntimeError(f"OKX 请求失败：{url}")


def fetch_15m(sym: str) -> pd.DataFrame:
    s0 = pd.Timestamp(START, tz="UTC"); e0 = pd.Timestamp(END, tz="UTC") + pd.Timedelta(days=1); after = int(e0.timestamp() * 1000); rows = []
    while True:
        data = _get(f"https://www.okx.com/api/v5/market/history-candles?instId={INST[sym]}&bar=15m&after={after}&limit=100")
        if not data:
            break
        rows += [(int(x[0]), float(x[1]), float(x[2]), float(x[3]), float(x[4]), float(x[5])) for x in data if x[8] == "1"]
        after = int(data[-1][0])
        if after <= int(s0.timestamp() * 1000):
            break
        time.sleep(0.12)
    d = pd.DataFrame(rows, columns=["ts", "open", "high", "low", "close", "volume"]); d["ts"] = pd.to_datetime(d["ts"], unit="ms", utc=True)
    return d.drop_duplicates("ts").sort_values("ts").query("ts >= @s0 and ts < @e0").reset_index(drop=True)


def resample(d: pd.DataFrame, rule: str) -> pd.DataFrame:
    g = d.set_index("ts").resample(rule, label="left", closed="left", origin="epoch")
    out = g.agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}).dropna(subset=["open"]); return out.reset_index()


def load(sym: str) -> dict:
    m = pd.read_csv(DATA_DIR / f"okx_{sym}_15m.csv.gz"); m["ts"] = pd.to_datetime(m["ts"], utc=True)
    dd = M.load()[sym]; w = dd.set_index("ts").resample("W-MON", label="left", closed="left").agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}).dropna().reset_index()
    return {"15m": m, "1H": resample(m, "1h"), "4H": resample(m, "4h"), "1D": dd, "1W": w}


if __name__ == "__main__":
    DATA_DIR.mkdir(parents=True, exist_ok=True); meta = {}
    for s in sys.argv[1:] or list(INST):
        d = fetch_15m(s); p = DATA_DIR / f"okx_{s}_15m.csv.gz"; d.to_csv(p, index=False, compression="gzip")
        gaps = d.ts.diff().gt(pd.Timedelta(minutes=15)); meta[s] = {"rows": len(d), "first": str(d.ts.min()), "last": str(d.ts.max()), "n_gaps": int(gaps.sum()), "missing_bars": int((d.ts.diff()[gaps] / pd.Timedelta(minutes=15) - 1).sum()), "largest_gaps": d.ts.shift()[gaps].astype(str).tolist()[:15]}
        print(s, meta[s], flush=True)
    (DATA_DIR / "manifest_15m.json").write_text(json.dumps(meta, indent=1, ensure_ascii=False), encoding="utf-8")
