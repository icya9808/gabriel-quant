"""Standalone GitHub Actions updater for GABRIEL QUANT with safe KIS Open API integration.
- Reads KIS_APP_KEY / KIS_APP_SECRET strictly from environment variables (never logged or saved).
- If keys are missing or any KIS call fails, gracefully falls back to yfinance EOD data.
- Never double-counts foreign net buy and program net buy.
- Preserves existing screener_data.json schema, 100-pt score vs probability separation, and US stocks.
"""
from datetime import datetime, timezone, timedelta
import json
from pathlib import Path
import numpy as np
import pandas as pd
import yfinance as yf

try:
    from kis_client import KISClient
except ImportError:
    from scripts.kis_client import KISClient

ROOT = Path(__file__).resolve().parent.parent
DATA_PATH = ROOT / "data" / "screener_data.json"
SMAS = [5, 10, 20, 25, 60, 112, 120, 200, 224, 240, 300, 448]
KST = timezone(timedelta(hours=9))


def round_price(price: float, grp: str) -> float:
    if not np.isfinite(price):
        return 0.0
    if grp == "US":
        return round(float(price), 2)
    p = float(price)
    tick = 1 if p < 2000 else (5 if p < 5000 else (10 if p < 20000 else (50 if p < 50000 else (100 if p < 200000 else 500))))
    return float(int(round(p / tick) * tick))


def yf_symbol(code: str, market: str, grp: str) -> str:
    if grp == "US":
        return code
    return f"{code}.KQ" if "KOSDAQ" in market.upper() else f"{code}.KS"


def compute_indicators(df: pd.DataFrame) -> pd.DataFrame:
    d = df.copy()
    c, h, l, v = d["close"], d["high"], d["low"], d["volume"].fillna(0.0)
    for w in SMAS:
        d[f"sma{w}"] = c.rolling(w, min_periods=w).mean()
    d["vol_ma20"] = v.rolling(20, min_periods=5).mean()
    d["rvol"] = np.where(d["vol_ma20"] > 0, v / d["vol_ma20"], 1.0)
    delta = c.diff()
    gain = delta.clip(lower=0.0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-delta.clip(upper=0.0)).ewm(alpha=1 / 14, adjust=False).mean()
    d["rsi14"] = (100 - 100 / (1 + (gain / loss.replace(0, np.nan)))).fillna(50.0)
    ema12 = c.ewm(span=12, adjust=False).mean()
    ema26 = c.ewm(span=26, adjust=False).mean()
    d["macd"] = ema12 - ema26
    d["macd_sig"] = d["macd"].ewm(span=9, adjust=False).mean()
    d["macd_hist"] = d["macd"] - d["macd_sig"]
    d["obv"] = (np.sign(c.diff().fillna(0.0)) * v).cumsum()
    bb_m = c.rolling(20, min_periods=20).mean()
    bb_s = c.rolling(20, min_periods=20).std()
    d["bb_up"], d["bb_dn"] = bb_m + 2 * bb_s, bb_m - 2 * bb_s
    d["bb_pctb"] = np.where((d["bb_up"] - d["bb_dn"]) > 0, (c - d["bb_dn"]) / (d["bb_up"] - d["bb_dn"]), 0.5)
    d["bb_bw"] = np.where(bb_m > 0, (d["bb_up"] - d["bb_dn"]) / bb_m * 100.0, 0.0)
    prev_c = c.shift(1)
    tr = pd.concat([(h - l), (h - prev_c).abs(), (l - prev_c).abs()], axis=1).max(axis=1)
    d["atr14"] = tr.ewm(alpha=1 / 14, adjust=False).mean()
    d["atr_pct"] = np.where(c > 0, d["atr14"] / c * 100.0, 0.0)
    up_m, dn_m = h.diff(), -l.diff()
    p_dm = np.where((up_m > dn_m) & (up_m > 0), up_m, 0.0)
    m_dm = np.where((dn_m > up_m) & (dn_m > 0), dn_m, 0.0)
    atr_s = tr.ewm(alpha=1 / 14, adjust=False).mean().replace(0, np.nan)
    p_di = 100 * pd.Series(p_dm, index=d.index).ewm(alpha=1 / 14, adjust=False).mean() / atr_s
    m_di = 100 * pd.Series(m_dm, index=d.index).ewm(alpha=1 / 14, adjust=False).mean() / atr_s
    dx = (100 * (p_di - m_di).abs() / (p_di + m_di).replace(0, np.nan)).fillna(0.0)
    d["adx14"] = dx.ewm(alpha=1 / 14, adjust=False).mean()
    tp = (h + l + c) / 3.0
    mf = tp * v
    tp_d = tp.diff()
    pos_s = pd.Series(np.where(tp_d > 0, mf, 0.0), index=d.index).rolling(14, min_periods=5).sum()
    neg_s = pd.Series(np.where(tp_d < 0, mf, 0.0), index=d.index).rolling(14, min_periods=5).sum().replace(0, np.nan)
    d["mfi14"] = (100 - 100 / (1 + pos_s / neg_s)).fillna(50.0)
    tenkan = (h.rolling(9).max() + l.rolling(9).min()) / 2.0
    kijun = (h.rolling(26).max() + l.rolling(26).min()) / 2.0
    span_a = (tenkan + kijun) / 2.0
    span_b = (h.rolling(52).max() + l.rolling(52).min()) / 2.0
    d["ichi_span_a"] = span_a.shift(26)
    d["ichi_span_b"] = span_b.shift(26)
    d["pcloud_top"] = np.maximum(span_a, span_b)
    for hz in [1, 2, 3, 5, 10]:
        d[f"fwd_{hz}d"] = c.shift(-hz) / c - 1.0
    return d


def empirical_probs(df: pd.DataFrame, grp: str) -> dict:
    rt = 0.0030 if grp == "KR" else 0.0018
    thr = 0.005
    if len(df) < 120:
        return {str(h): None for h in [1, 2, 3, 5, 10]} | {"sample_n": 0, "basis": "표본 부족(산출 불가)"}
    hist = df.iloc[:-10].copy()
    now = df.iloc[-1]
    rsi_now = float(now["rsi14"])
    ab20 = bool(pd.notna(now["sma20"]) and now["close"] >= now["sma20"])
    ab60 = bool(pd.notna(now["sma60"]) and now["close"] >= now["sma60"])
    sub = hist[((hist["close"] >= hist["sma20"]) == ab20) & ((hist["close"] >= hist["sma60"]) == ab60) & ((hist["rsi14"] - rsi_now).abs() <= 14.0)]
    basis = "유사 레짐 조건부 표본"
    if len(sub) < 35:
        sub = hist[((hist["rsi14"] - rsi_now).abs() <= 18.0)]
        basis = "RSI 유사 구간 표본"
    if len(sub) < 30:
        sub = hist
        basis = "종목 전체 과거 표본"
    out = {"sample_n": int(len(sub)), "basis": basis}
    for h in [1, 2, 3, 5, 10]:
        arr = sub[f"fwd_{h}d"].dropna().values
        if len(arr) < 20:
            out[str(h)] = None
            continue
        net = arr - rt
        up = float(np.mean(arr > thr)) * 100.0
        dn = float(np.mean(arr < -thr)) * 100.0
        fl = max(0.0, 100.0 - up - dn)
        tot = up + dn + fl
        up_r = round(up / tot * 100.0, 1)
        dn_r = round(dn / tot * 100.0, 1)
        out[str(h)] = {
            "up": up_r, "flat": round(100.0 - up_r - dn_r, 1), "down": dn_r,
            "exp_net_pct": round(float(np.mean(net)) * 100.0, 2),
            "win_net_pct": round(float(np.mean(net > 0)) * 100.0, 1),
        }
    return out


def fetch_df(sym: str) -> pd.DataFrame | None:
    try:
        df = yf.Ticker(sym).history(start="2016-01-01", auto_adjust=False)
        if df is None or df.empty:
            return None
        df = df.reset_index()
        out = pd.DataFrame({
            "date": pd.to_datetime(df["Date"]).dt.strftime("%Y-%m-%d"),
            "open": pd.to_numeric(df["Open"], errors="coerce"),
            "high": pd.to_numeric(df["High"], errors="coerce"),
            "low": pd.to_numeric(df["Low"], errors="coerce"),
            "close": pd.to_numeric(df["Close"], errors="coerce"),
            "volume": pd.to_numeric(df["Volume"], errors="coerce").fillna(0.0),
        })
        out = out.dropna(subset=["close"]).reset_index(drop=True)
        out = out[out["volume"] > 0].reset_index(drop=True)
        out["change_pct"] = out["close"].pct_change().fillna(0.0) * 100.0
        out["est_trading_value"] = out["close"] * out["volume"]
        return out if len(out) >= 30 else None
    except Exception as e:
        print(f"WARN fetch failed {sym}: {e}")
        return None


def update_one(old: dict, raw_df: pd.DataFrame, sector_rank: dict, mkt_regime: str, kis_snap: dict | None = None) -> dict:
    df = compute_indicators(raw_df)
    last, prev = df.iloc[-1], df.iloc[-2]
    grp = old["group"]
    close = float(last["close"])
    chg_pct = float(last["change_pct"])
    vol = int(last["volume"])
    tval = round(float(last["est_trading_value"]), 0)
    price_source = "yfinance"

    # Overlay verified KIS live quote if available (never breaks historical indicators)
    kis_meta = {"connected": False, "source": "미연동"}
    if kis_snap and grp == "KR":
        kp = kis_snap.get("price") or {}
        if kp.get("price"):
            close = float(kp["price"])
            if kp.get("chg_pct") is not None:
                chg_pct = float(kp["chg_pct"])
            if kp.get("volume") is not None:
                vol = int(kp["volume"])
            if kp.get("tval") is not None:
                tval = int(kp["tval"])
            price_source = "KIS_FHKST01010100"
        inv = kis_snap.get("investor")
        prog = kis_snap.get("program")
        ccnl = kis_snap.get("ccnl")
        kis_meta = {
            "connected": bool(kp.get("price") or inv or prog or ccnl),
            "price_source": price_source,
            "strength_pct": ccnl.get("strength_pct") if ccnl else None,
            "strength_tr_id": ccnl.get("tr_id") if ccnl else None,
            "frgn_ntby_qty": inv.get("frgn_ntby_qty") if inv else None,
            "orgn_ntby_qty": inv.get("orgn_ntby_qty") if inv else None,
            "prsn_ntby_qty": inv.get("prsn_ntby_qty") if inv else None,
            "investor_tr_id": inv.get("tr_id") if inv else None,
            "investor_date": inv.get("date") if inv else None,
            "pgtr_ntby_qty": prog.get("pgtr_ntby_qty") if prog else None,
            "program_tr_id": prog.get("tr_id") if prog else None,
            "note": "외국인·프로그램 순매수 중복 합산 금지",
        }

    rvol = float(last["rvol"]) if np.isfinite(last["rvol"]) else 1.0
    smas, sma_gaps = {}, {}
    for w in SMAS:
        val = last[f"sma{w}"]
        if pd.notna(val) and val > 0:
            smas[str(w)] = round_price(float(val), grp)
            sma_gaps[str(w)] = round((close / float(val) - 1.0) * 100.0, 2)
        else:
            smas[str(w)], sma_gaps[str(w)] = None, None
    def gt(a, b): return smas.get(str(a)) is not None and smas.get(str(b)) is not None and smas[str(a)] > smas[str(b)]
    def lt(a, b): return smas.get(str(a)) is not None and smas.get(str(b)) is not None and smas[str(a)] < smas[str(b)]
    bull_short = gt(5, 20) and gt(20, 60)
    bull_long = gt(60, 120) and gt(120, 240)
    rev_112 = lt(112, 224) and lt(224, 448)
    near_112 = (sma_gaps.get("112") is not None) and (-4.0 <= sma_gaps["112"] <= 4.0)
    gap_5_25 = round((smas["5"] - smas["25"]) / smas["25"] * 100.0, 2) if (smas["5"] and smas["25"]) else None
    s25_slope = float((df["sma25"].iloc[-1] / df["sma25"].iloc[-6] - 1) * 100) if len(df) >= 31 and pd.notna(df["sma25"].iloc[-6]) else 0.0
    ret_5d = float((close / df["close"].iloc[-6] - 1) * 100) if len(df) >= 6 else 0.0
    ret_20d = float((close / df["close"].iloc[-21] - 1) * 100) if len(df) >= 21 else 0.0
    ret_60d = float((close / df["close"].iloc[-61] - 1) * 100) if len(df) >= 61 else 0.0
    obv_chg_20d = float(df["obv"].iloc[-1] - df["obv"].iloc[-21]) if len(df) >= 21 else 0.0
    obv_bull_div = (ret_20d <= 0.5) and (obv_chg_20d > 0)
    rsi = round(float(last["rsi14"]), 1)
    macd_hist = round(float(last["macd_hist"]), 2)
    bb_bw = round(float(last["bb_bw"]), 2)
    atr = float(last["atr14"]) if pd.notna(last["atr14"]) and last["atr14"] > 0 else close * 0.03
    hi20 = float(df["high"].iloc[-20:].max())
    lo20 = float(df["low"].iloc[-20:].min())
    box_20 = (hi20 - lo20) / lo20 * 100.0 if lo20 > 0 else 0.0
    conv_vals = [smas[k] for k in ["5", "20", "60"] if smas[k] is not None]
    ma_conv = round((max(conv_vals) - min(conv_vals)) / min(conv_vals) * 100.0, 2) if len(conv_vals) == 3 else 99.0
    long_vals = [smas[k] for k in ["60", "120", "240"] if smas[k] is not None]
    long_conv = round((max(long_vals) - min(long_vals)) / min(long_vals) * 100.0, 2) if len(long_vals) == 3 else 99.0
    ichi_a, ichi_b = last["ichi_span_a"], last["ichi_span_b"]
    ichi_pos = "구름상단" if (pd.notna(ichi_a) and pd.notna(ichi_b) and close > max(float(ichi_a), float(ichi_b))) else ("구름내부" if (pd.notna(ichi_a) and pd.notna(ichi_b) and close >= min(float(ichi_a), float(ichi_b))) else ("구름하단" if pd.notna(ichi_a) and pd.notna(ichi_b) else "산출불가"))
    pcloud_above = bool(pd.notna(last["pcloud_top"]) and close >= float(last["pcloud_top"]))
    pcloud_break = bool(pd.notna(last["pcloud_top"]) and close >= float(last["pcloud_top"]) and float(prev["close"]) < float(prev["pcloud_top"]))
    sec_info = sector_rank.get(old["sector"], {"rank": old["sector_rank"], "total": 10, "ret5d": 0.0})
    sec_top = sec_info["rank"] <= max(2, int(np.ceil(sec_info["total"] * 0.35)))

    # S6 strictly checks verified investor flow (no double counting foreign + program!)
    frgn_q = kis_meta.get("frgn_ntby_qty")
    orgn_q = kis_meta.get("orgn_ntby_qty")
    s6 = bool(frgn_q is not None and orgn_q is not None and frgn_q > 0 and orgn_q > 0)

    s1 = (ret_60d <= -8.0) and (rsi <= 52.0) and (close >= (smas["20"] or close) or macd_hist > float(prev["macd_hist"]))
    s2 = gt(5, 25) and (gap_5_25 is not None and 0.0 <= gap_5_25 <= 6.0) and (sma_gaps.get("20") is not None and -2.5 <= sma_gaps["20"] <= 3.0) and (s25_slope >= -0.3)
    s3 = bull_short and (close >= (smas["20"] or 0)) and (40.0 <= rsi <= 68.0)
    s4 = (obv_bull_div or (bb_bw <= 16.0 and box_20 <= 15.0)) and (rvol >= 0.85)
    s5 = (ma_conv <= 8.0 or long_conv <= 12.0) and (close >= (smas["20"] or close))
    s7 = sec_top and (sec_info["ret5d"] > 0) and (ret_20d <= 18.0)
    d1 = (rvol >= 1.5) and (chg_pct >= 1.0)
    d2 = (chg_pct >= 1.2) and (close >= float(last["open"])) and (rvol >= 1.2)
    d3 = (close >= hi20 * 0.985) and (rvol >= 1.3)
    d4 = (rvol >= 1.8) and (chg_pct >= 1.5) and (close >= (smas["5"] or 0))
    d5 = (ret_5d >= 2.0) and (chg_pct >= -2.5) and (close >= (smas["5"] or 0)) and (rvol >= 0.9)
    d6 = (rvol >= 1.6) and (chg_pct <= -1.0) and (rsi <= 55.0)

    # Keep score strictly separated from empirical probabilities (flow bonus only if verified from KIS)
    sc_chart = min(25, (8 if bull_short else (5 if gt(5, 20) else 0)) + (5 if 42 <= rsi <= 63 else (4 if 30 <= rsi < 42 else 0)) + (4 if macd_hist > 0 else 0) + (4 if obv_bull_div else 0) + (4 if ichi_pos == "구름상단" or pcloud_above else 0))
    sc_flow = 0
    if frgn_q is not None and orgn_q is not None:
        if frgn_q > 0 and orgn_q > 0:
            sc_flow = 20
        elif frgn_q > 0 or orgn_q > 0:
            sc_flow = 10
    sc_vol = min(15, int(round(min(rvol, 2.5) / 2.5 * 11)) + (4 if obv_chg_20d > 0 else 0))
    sc_sec = 13 if sec_info["rank"] <= 2 else (10 if sec_top else (6 if sec_info["ret5d"] > 0 else 3))
    sc_mkt = 8 if mkt_regime == "상승" else (5 if mkt_regime == "중립" else 2)
    sc_news = old["scores"]["swing_parts"].get("news", 4)
    has_flow = frgn_q is not None and orgn_q is not None
    swing_max_avail = 100 if has_flow else 75
    swing_raw = sc_chart + sc_flow + sc_vol + sc_sec + sc_mkt + sc_news
    swing_norm = round(swing_raw / swing_max_avail * 100.0, 1)

    dt_raw = min(25, int(round(min(rvol, 2.5) / 2.5 * 25))) + ((12 if chg_pct > 0 else 4) + (8 if close >= (smas["5"] or 0) else 2) + (5 if close >= float(last["open"]) else 0)) + ((10 if close >= hi20 * 0.985 else 4) + (5 if d1 or d5 else 0)) + (8 if sec_top else 4) + old["scores"]["dt_parts"].get("news", 2)
    dt_norm = round(dt_raw / 80.0 * 100.0, 1)

    probs = empirical_probs(df, grp)
    p5 = probs.get("5")
    t1 = round_price(close + 1.2 * atr, grp)
    sl_short = round_price(close * 0.97, grp)
    rr_t1 = round((t1 - close) / max(close - sl_short, 1e-6), 2)
    status = "위험" if (rsi >= 72 or (sma_gaps.get("20") or 0) >= 14.0) else ("진입 검토" if (swing_norm >= 68 and p5 and p5["up"] >= 50 and p5["exp_net_pct"] > 0.2) else ("조건부 진입" if (swing_norm >= 55 or s2 or s3 or (rev_112 and near_112)) else "관망"))

    updated = dict(old)
    updated.update({
        "as_of": str(last["date"]), "rows": int(len(df)),
        "close": round_price(close, grp), "chg_pct": round(chg_pct, 2),
        "ret_5d": round(ret_5d, 2), "ret_20d": round(ret_20d, 2), "ret_60d": round(ret_60d, 2),
        "volume": vol, "tval": tval, "rvol": round(rvol, 2),
        "price_source": price_source,
        "kis": kis_meta,
        "flow_status": (
            f"KIS 실측 ({kis_meta.get('investor_tr_id')})"
            if has_flow
            else ("미확보 (KRX/한투 API 필요)" if grp == "KR" else "미확보 (SEC 13F 분기)")
        ),
        "smas": smas, "sma_gaps": sma_gaps, "gap_5_25": gap_5_25, "ma_conv_pct": ma_conv, "long_conv_pct": long_conv,
        "bull_short": bull_short, "bull_long": bull_long, "rev_112_224_448": rev_112, "near_112": near_112, "rev_112_near": rev_112 and near_112,
        "rsi14": rsi, "macd_hist": macd_hist, "obv_bull_div": obv_bull_div, "obv_chg_20d_pos": bool(obv_chg_20d > 0),
        "bb_bw": bb_bw, "atr": round_price(atr, grp), "ichi_pos": ichi_pos, "pcloud_above": pcloud_above, "pcloud_break": pcloud_break,
        "presets": {"S1": s1, "S2": s2, "S3": s3, "S4": s4, "S5": s5, "S6": s6, "S7": s7, "D1": d1, "D2": d2, "D3": d3, "D4": d4, "D5": d5, "D6": d6, "REV112": rev_112 and near_112, "REV112_ALL": rev_112},
        "scores": {
            "swing_raw": swing_raw, "swing_max_avail": swing_max_avail, "swing_norm": swing_norm,
            "swing_parts": {"chart": sc_chart, "flow": sc_flow, "vol": sc_vol, "sector": sc_sec, "market": sc_mkt, "news": sc_news},
            "dt_raw": dt_raw, "dt_max_avail": 80, "dt_norm": dt_norm,
            "dt_parts": {**old["scores"]["dt_parts"], "exec": 0},
        },
        "probs": probs,
        "plan": {
            "e1": round_price(close * 0.985, grp), "e2": round_price(min(smas["20"] or close * 0.96, close * 0.96), grp),
            "e_brk": round_price(hi20 * 1.002, grp), "t1": t1, "t2": round_price(close + 2.2 * atr, grp),
            "t3": round_price(close + 3.4 * atr, grp), "sl_short": sl_short, "sl_tech": round_price(max(lo20 * 0.985, close * 0.92), grp), "rr_t1": rr_t1,
        },
        "status": status,
        "sector_rank": sec_info["rank"], "sector_ret5d": round(sec_info["ret5d"], 2),
    })
    return updated


def main():
    bundle = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    stocks = bundle["stocks"]

    kis = KISClient()
    kis_enabled = kis.configured and kis.ensure_token()
    today_ymd = datetime.now(KST).strftime("%Y%m%d")
    print(f"KIS status: {'CONNECTED' if kis_enabled else 'FALLBACK (missing keys or auth failed)'}")

    dfs = {}
    kis_snaps = {}
    for s in stocks:
        sym = yf_symbol(s["code"], s["market"], s["group"])
        df = fetch_df(sym)
        if df is not None:
            dfs[s["code"]] = df
            print(f"OK {s['code']} ({sym}): {df['date'].iloc[-1]} close={df['close'].iloc[-1]:.2f}")
        else:
            print(f"KEEP PRIOR {s['code']} ({sym})")
        if kis_enabled and s["group"] == "KR":
            snap = kis.fetch_kr_snapshot(s["code"], today_ymd)
            if snap.get("price") or snap.get("investor") or snap.get("program") or snap.get("ccnl"):
                kis_snaps[s["code"]] = snap

    def calc_sectors(grp):
        sec_acc = {}
        for s in stocks:
            if s["group"] != grp:
                continue
            df = dfs.get(s["code"])
            if df is None or len(df) < 21:
                continue
            r5 = float((df["close"].iloc[-1] / df["close"].iloc[-6] - 1) * 100)
            r20 = float((df["close"].iloc[-1] / df["close"].iloc[-21] - 1) * 100)
            sec_acc.setdefault(s["sector"], []).append((r5, r20, s["name"]))
        rows = [{"sector": k, "count": len(v), "ret5d": round(float(np.mean([x[0] for x in v])), 2),
                 "ret20d": round(float(np.mean([x[1] for x in v])), 2), "leaders": [x[2] for x in sorted(v, key=lambda t: -t[0])[:3]]}
                for k, v in sec_acc.items()]
        rows.sort(key=lambda r: (-r["ret5d"], -r["ret20d"]))
        rmap = {}
        for i, r in enumerate(rows, 1):
            r["rank"] = i
            rmap[r["sector"]] = {"rank": i, "total": len(rows), "ret5d": r["ret5d"]}
        return rows, rmap

    kr_secs, kr_map = calc_sectors("KR")
    us_secs, us_map = calc_sectors("US")

    def get_regime(grp):
        fl = [float(dfs[s["code"]]["close"].iloc[-1] >= dfs[s["code"]]["close"].rolling(60).mean().iloc[-1])
              for s in stocks if s["group"] == grp and s["code"] in dfs and len(dfs[s["code"]]) >= 60]
        ratio = float(np.mean(fl)) if fl else 0.5
        return ("상승" if ratio >= 0.58 else ("하락" if ratio <= 0.42 else "중립")), round(ratio * 100, 1)

    kr_reg, kr_ab = get_regime("KR")
    us_reg, us_ab = get_regime("US")

    new_stocks = []
    for s in stocks:
        if s["code"] in dfs:
            rmap = kr_map if s["group"] == "KR" else us_map
            reg = kr_reg if s["group"] == "KR" else us_reg
            new_stocks.append(update_one(s, dfs[s["code"]], rmap, reg, kis_snaps.get(s["code"])))
        else:
            new_stocks.append(s)

    bundle["generated_at"] = datetime.now(KST).strftime("%Y-%m-%d %H:%M KST")
    bundle["kis_connected"] = bool(kis_enabled and len(kis_snaps) > 0)
    bundle["kis_updated_kr_count"] = len(kis_snaps)
    bundle["stocks"] = new_stocks
    if kr_secs: bundle["sectors"]["KR"] = kr_secs
    if us_secs: bundle["sectors"]["US"] = us_secs
    bundle["universe"]["kr_regime"], bundle["universe"]["kr_above60_pct"] = kr_reg, kr_ab
    bundle["universe"]["us_regime"], bundle["universe"]["us_above60_pct"] = us_reg, us_ab
    bundle["universe"]["kr_as_of"] = max(s["as_of"] for s in new_stocks if s["group"] == "KR")
    bundle["universe"]["us_as_of"] = max(s["as_of"] for s in new_stocks if s["group"] == "US")

    DATA_PATH.write_text(json.dumps(bundle, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"Updated {DATA_PATH} (yfinance: {len(dfs)}/{len(stocks)}, KIS KR: {len(kis_snaps)})")


if __name__ == "__main__":
    main()
