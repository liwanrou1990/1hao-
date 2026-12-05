"""BTC/ETH 入场信号卡（只读，不交易）。

汇总三样东西，给出红黄绿：
- 冻结规则 A：读前瞻模拟 docs/brando_pa_validation/phase26_pullback_ab/forward/daily.jsonl 最新一天（每日 00:17 UTC 更新）。
- 4H 半神MACD 底背离（第二十八阶段过关变体，观察中）：OKX 现货 4H 已收盘 K 线，用 pa28.macd28 同一套代码。
- Coinbase BTC 资金流：只读 data_store/brando_pa/cb_watch/state.json，不运行每小时监控脚本。

输出一行 JSON：push（是否有新的黄/绿需要推送）、push_text、card（文字卡）、page_changed、html（页面文件路径）。
"""
from __future__ import annotations

import hashlib
import html
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from brando_pa.pa28 import macd28 as X  # noqa: E402

FWD = ROOT / "docs" / "brando_pa_validation" / "phase26_pullback_ab" / "forward" / "daily.jsonl"
CB = ROOT / "data_store" / "brando_pa" / "cb_watch" / "state.json"
OUT = ROOT / "data_store" / "brando_pa" / "signal_card"
SYMS = {"BTCUSDT": ("BTC", "BTC-USDT"), "ETHUSDT": ("ETH", "ETH-USDT")}
PER_CAPITAL, RISK, CAP = 10_000.0, 0.01, 0.35
LABEL = {"green": "可以买", "yellow": "接近买点", "red": "不买，等待"}
RANK = {"red": 0, "yellow": 1, "green": 2}


def okx_4h(inst: str, pages: int = 8) -> pd.DataFrame:
    rows, after = [], ""
    for _ in range(pages):
        u = f"https://www.okx.com/api/v5/market/history-candles?instId={inst}&bar=4H&limit=100" + (f"&after={after}" if after else "")
        data = json.loads(subprocess.run(["curl", "-s", "--max-time", "20", u], capture_output=True, text=True, check=True).stdout)["data"]
        if not data:
            break
        rows += [{"ts": pd.Timestamp(int(x[0]), unit="ms", tz="UTC"), "open": float(x[1]), "high": float(x[2]), "low": float(x[3]), "close": float(x[4]), "volume": float(x[5])} for x in data if x[8] == "1"]
        after = data[-1][0]
    return pd.DataFrame(rows).drop_duplicates("ts").sort_values("ts").reset_index(drop=True)


def sizing(entry: float, stop: float) -> dict:
    R = entry - stop; qty = min(RISK * PER_CAPITAL / R, CAP * PER_CAPITAL / entry)
    return {"notional": qty * entry, "qty": qty, "loss_at_stop": qty * R}


def macd_status(d: pd.DataFrame) -> dict:
    g = X.signals(d); ind = X.indicators(d); h = ind["h"].to_numpy(); t = len(d) - 1
    last_ts = d.ts.iloc[t]; close = float(d.close.iloc[t]); out = {"bar": str(last_ts + pd.Timedelta(hours=4)), "close": close}
    if g.long.iat[t] >= 1:
        stop = float(g.stop_long.iat[t])
        if close > stop:
            R = close - stop
            return {**out, "state": "green", "why": f"底背离已确认（连续 {int(g.long.iat[t])} 次背离）", "entry": close, "stop": stop, "t1": close + X.TP1_R * R, "size": sizing(close, stop),
                    "how": "下一根 4H 开盘附近买入；到第一目标卖一半，剩下一半止损移到买入价，再用 3 倍 ATR 跟踪止盈；开盘已低于止损则放弃"}
    # 预判：假设下一根柱子继续变浅，是否会构成确认 → 黄
    hh = np.r_[h, h[-1] + max(h[-1] - h[-2], 1e-9)]; lo = np.r_[d.low.to_numpy(), close]; sg = np.r_[ind["sigma"].to_numpy(), ind["sigma"].iat[-1]]
    if h[-1] < 0 and h[-1] > h[-2] and X._chain(hh, lo, sg)[-1] >= 1:
        stop = float(d.low.iat[t] - ind["atr"].iat[t])
        return {**out, "state": "yellow", "why": "第一根变浅柱已出现，且构成底背离；下一根 4H 柱子继续变浅就确认", "stop": stop}
    if h[-1] >= 0:
        why = "MACD 柱子在零轴上方，没有底背离"
    elif h[-1] < h[-2]:
        why = "柱子还在变深，下跌动能在加速"
    else:
        why = "柱子在变浅，但不构成底背离（不够浅或价格没创新低）"
    return {**out, "state": "red", "why": why}


def a_status() -> dict:
    recs = [json.loads(x) for x in FWD.read_text(encoding="utf-8").splitlines() if x.strip()]
    day = [r for r in recs if r.get("kind") == "day" and r.get("scope") == "BTC+ETH"][-1]; res = {}
    for s in SYMS:
        sig = [x for x in day["signals"] if x["symbol"] == s and x["accepted"]]
        dec = next((x for x in day["decisions"] if x["symbol"] == s), {"action": "WAIT", "reason": ""})
        reason = dec["reason"].split(" | ")[0].removeprefix("A: ")
        for k, v in (("周线趋势 RANGE", "周线是震荡（不是上升趋势）"), ("周线趋势 DOWN", "周线是下降趋势"), ("日线 SMA200 过滤 未通过", "日线收盘在 200 日均线下方或均线没向上"), ("前置不满足：", "大趋势条件不满足：")):
            reason = reason.replace(k, v)
        if sig:
            x = sig[0]; res[s] = {"state": "green", "why": f"A 规则 {x['strategy']} 信号被接受", "stop": x.get("invalidation"), "t1": x.get("target_1"), "date": day["date"],
                                   "how": "次日开盘买入；到第一目标卖一半并把止损移到买入价，到第二目标全卖；跌破失效价全卖"}
        elif "大趋势条件不满足" in reason:
            res[s] = {"state": "red", "why": reason, "date": day["date"]}
        else:
            res[s] = {"state": "yellow", "why": "大趋势前置条件满足，等回调到支撑后的确认日：" + reason, "date": day["date"]}
    return res


def cb_flow(now: pd.Timestamp) -> dict:
    try:
        st = json.loads(CB.read_text()); cur = now.floor("h")
        hrs = [(cur - pd.Timedelta(hours=i)).strftime("%Y-%m-%dT%H") for i in range(24, 0, -1)]
        v = [st["hours"][k][0] - st["hours"][k][1] for k in hrs if k in st["hours"]]
        return {"net_24h": float(sum(v)), "net_6h": float(sum(v[-6:])), "net_1h": float(v[-1]) if v else None, "hours": len(v)}
    except Exception as e:  # noqa: BLE001
        return {"error": str(e)}


def fmt(x, nd=0) -> str:
    return "—" if x is None else f"{x:,.{nd}f}"


def card_text(sym: str, a: dict, m: dict, nd: int) -> str:
    over = max(a["state"], m["state"], key=RANK.get); dot = {"green": "🟢", "yellow": "🟡", "red": "🔴"}[over]
    L = [f"{dot} {SYMS[sym][0]}：{LABEL[over]}（4H 收盘 {fmt(m['close'], nd)}）", f"· A 规则：{LABEL[a['state']]}——{a['why']}（截至 {a['date']}）"]
    if a["state"] == "green":
        L.append(f"  止损/失效 {fmt(a.get('stop'), nd)}，第一目标 {fmt(a.get('t1'), nd)}；{a['how']}")
    L.append(f"· 4H 背离：{LABEL[m['state']]}——{m['why']}")
    if m["state"] == "green":
        z = m["size"]; L.append(f"  参考买入 {fmt(m['entry'], nd)}，止损 {fmt(m['stop'], nd)}，第一目标 {fmt(m['t1'], nd)}；每 1 万 USDT 本金买 {fmt(z['notional'])} USDT，止损约亏 {fmt(z['loss_at_stop'])}；{m['how']}")
    elif m["state"] == "yellow":
        L.append(f"  若确认，止损约 {fmt(m['stop'], nd)}")
    return "\n".join(L)


def page(cards: dict, cb: dict, now: pd.Timestamp) -> str:
    def esc(s):
        return html.escape(str(s))
    blocks = []
    for sym, c in cards.items():
        a, m, nd = c["a"], c["m"], c["nd"]; over = max(a["state"], m["state"], key=RANK.get)
        rows = [("A 规则（日线）", a), ("4H 底背离", m)]
        det = ""
        for name, x in rows:
            extra = ""
            if x["state"] == "green" and "entry" in x:
                z = x["size"]; extra = f"<dl><dt>参考买入</dt><dd>{fmt(x['entry'], nd)}</dd><dt>止损</dt><dd>{fmt(x['stop'], nd)}</dd><dt>第一目标</dt><dd>{fmt(x['t1'], nd)}</dd><dt>每 1 万 USDT</dt><dd>买 {fmt(z['notional'])} USDT，止损约亏 {fmt(z['loss_at_stop'])}</dd></dl><p class=how>{esc(x['how'])}</p>"
            elif x["state"] == "green":
                extra = f"<dl><dt>失效价</dt><dd>{fmt(x.get('stop'), nd)}</dd><dt>第一目标</dt><dd>{fmt(x.get('t1'), nd)}</dd></dl><p class=how>{esc(x['how'])}</p>"
            elif x["state"] == "yellow" and x.get("stop"):
                extra = f"<dl><dt>若确认，止损约</dt><dd>{fmt(x['stop'], nd)}</dd></dl>"
            det += f"<div class='row {x['state']}'><span class=dot></span><div><b>{name}：{LABEL[x['state']]}</b><p>{esc(x['why'])}</p>{extra}</div></div>"
        blocks.append(f"<section class='card {over}'><header><h2>{SYMS[sym][0]}</h2><span class=big>{LABEL[over]}</span><span class=px>{fmt(m['close'], nd)}</span></header>{det}</section>")
    flow = "资金流数据不可用" if "error" in cb else f"近 24 小时净{'买入' if cb['net_24h'] > 0 else '卖出'} {fmt(abs(cb['net_24h']))} BTC · 近 6 小时 {fmt(cb['net_6h'])} · 最近 1 小时 {fmt(cb['net_1h'])}"
    stamp = now.tz_convert("Asia/Shanghai").strftime("%m-%d %H:%M")
    return f"""<!DOCTYPE html><html lang=zh><head><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><title>BTC ETH 信号灯</title>
<link rel=preconnect href=https://fonts.googleapis.com><link href="https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@500;700&family=Inter:wght@400;600&display=swap" rel=stylesheet>
<style>
/* VOICE: 交易台的一张信号单，冷静、只说结论
   IDEA: 交通信号灯 + 下单票据
   PICTURE: 每个币一张大色块卡片，顶部一个结论词
   COLOUR and TYPE: 白底黑字，红黄绿只用于状态；Space Grotesk 数字 + Inter 正文
   LAYOUT: 手机单列，宽屏两列 */
:root{{color-scheme:light dark;--bg:light-dark(#ffffff,#0b0d12);--ink:light-dark(#111,#eef0f4);--mute:light-dark(#5b606b,#a3a9b5);--line:light-dark(#e6e8ee,#232733);--g:#14a44d;--y:#e2a400;--r:#d93a2b}}
:root[data-theme=light]{{color-scheme:light}}:root[data-theme=dark]{{color-scheme:dark}}
*{{box-sizing:border-box;min-width:0}}body{{margin:0;background:var(--bg);color:var(--ink);font:16px/1.55 Inter,system-ui,sans-serif}}
main{{max-width:1100px;margin:auto;padding:clamp(18px,4vw,48px) max(4vw,14px)}}
h1{{font:700 clamp(28px,5vw,44px)/1.05 'Space Grotesk',sans-serif;margin:0 0 6px}}.sub{{color:var(--mute);margin:0 0 22px;font-size:14px}}
.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,420px),1fr));gap:18px}}
.card{{border:1px solid var(--line);border-radius:14px;overflow:hidden}}
.card header{{display:flex;align-items:baseline;gap:12px;padding:18px 18px 14px;color:#fff;flex-wrap:wrap}}
.card.red header{{background:var(--r)}}.card.yellow header{{background:var(--y);color:#111}}.card.green header{{background:var(--g)}}
h2{{font:700 30px/1 'Space Grotesk',sans-serif;margin:0}}.big{{font:700 24px/1 'Space Grotesk',sans-serif}}.px{{margin-left:auto;font:600 20px/1 'Space Grotesk',sans-serif;white-space:nowrap}}
.row{{display:flex;gap:12px;padding:14px 18px;border-top:1px solid var(--line)}}.row p{{margin:4px 0 0;color:var(--mute);font-size:15px}}
.dot{{flex:none;width:14px;height:14px;border-radius:50%;margin-top:5px}}.row.red .dot{{background:var(--r)}}.row.yellow .dot{{background:var(--y)}}.row.green .dot{{background:var(--g)}}
dl{{display:grid;grid-template-columns:auto 1fr;gap:4px 14px;margin:10px 0 0;font-size:15px}}dt{{color:var(--mute)}}dd{{margin:0;font-weight:600;white-space:nowrap}}
.how{{font-size:14px}}.flow{{margin-top:18px;padding:14px 18px;border:1px solid var(--line);border-radius:14px}}
.note{{margin-top:18px;color:var(--mute);font-size:13px}}
</style></head><body><main>
<h1>BTC / ETH 入场信号灯</h1><p class=sub>更新于北京时间 {stamp} · 只做多现货 · 只是提醒，买卖由你决定，不接交易接口</p>
<div class=grid>{''.join(blocks)}</div>
<div class=flow><b>Coinbase BTC 资金流</b><p class=sub style="margin:4px 0 0">{esc(flow)}</p></div>
<p class=note>绿：规则给出买点，按参考价、止损、目标执行。黄：接近买点，等确认。红：不买。A 规则是冻结的主规则（日线，每天 08:17 北京时间更新）；4H 底背离是观察中的候选规则（历史回测探索，非验证）。仓位按每笔止损亏损不超过本金 1%、单币不超过 35% 计算。</p>
</main></body></html>"""


def main() -> dict:
    now = pd.Timestamp.now(tz="UTC"); OUT.mkdir(parents=True, exist_ok=True); stf = OUT / "state.json"
    st = json.loads(stf.read_text()) if stf.exists() else {"pushed": [], "page_hash": None}
    A = a_status(); cards, texts, pushes = {}, [], []
    for s, (name, inst) in SYMS.items():
        nd = 0 if s == "BTCUSDT" else 2
        m = macd_status(okx_4h(inst)); a = A[s]; cards[s] = {"a": a, "m": m, "nd": nd}; texts.append(card_text(s, a, m, nd))
        for src, x, key in (("A", a, a["date"]), ("4H", m, m["bar"])):
            if x["state"] != "red":
                pid = f"{src}:{s}:{x['state']}:{key}"
                if pid not in st["pushed"]:
                    pushes.append(card_text(s, a, m, nd).splitlines()[0] + f"｜{src}：{LABEL[x['state']]}"); st["pushed"].append(pid)
    cb = cb_flow(now); card = "\n".join(texts)
    if "error" not in cb:
        card += f"\n· Coinbase：近 24 小时净{'买入' if cb['net_24h'] > 0 else '卖出'} {fmt(abs(cb['net_24h']))} BTC，近 6 小时 {fmt(cb['net_6h'])}"
    key = json.dumps({s: [c["a"]["state"], c["a"]["date"], c["m"]["state"], c["m"]["bar"]] for s, c in cards.items()}, sort_keys=True)
    h = hashlib.sha256(key.encode()).hexdigest(); changed = h != st.get("page_hash")
    (OUT / "index.html").write_text(page(cards, cb, now), encoding="utf-8")
    st["page_hash"] = h; st["pushed"] = st["pushed"][-200:]; stf.write_text(json.dumps(st, ensure_ascii=False, indent=1))
    return {"push": bool(pushes), "push_text": "；".join(pushes)[:190], "card": card, "page_changed": changed, "html": str(OUT / "index.html"), "slug": st.get("slug")}


if __name__ == "__main__":
    print(json.dumps(main(), ensure_ascii=False))
