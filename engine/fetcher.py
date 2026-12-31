"""Zero-dependency Python 3.12 multi-source A-share data fetcher.

Sources:
- Tencent real-time/EOD batch quotes (`qt.gtimg.cn`)
- Tencent HFQ total-return K-lines (`web.ifzq.gtimg.cn`) for 6M & since-2026-07-17 excess return vs CSI 300
- Eastmoney Treasury Yields (`RPTA_WEB_TREASURYYIELD`) for live CN 10Y / 30Y
- Eastmoney F10 Main Financials (`RPT_F10_FINANCE_MAINFINADATA`)
- Eastmoney Dividends (`RPT_SHAREBONUS_DET`)
- Eastmoney Top-10 Freeholders (`RPT_F10_EH_FREEHOLDERS`) for real lockup & Chengtong/Guoxin detection
- Eastmoney Buyback Database (`RPTA_WEB_GETHGLIST_NEW`) for individual plans & market cancel ratio
- Eastmoney Stock Notices (`np-anotice-stock.eastmoney.com`) for live 6-stage announcement tracking
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
import json
import math
import time
from typing import Any
import urllib.parse
import urllib.request


HEADERS = {
    "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1",
    "Referer": "https://emweb.securities.eastmoney.com/",
}

EM_F10_URL = "https://datacenter.eastmoney.com/securities/api/data/v1/get"
EM_WEB_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
EM_NOTICE_URL = "https://np-anotice-stock.eastmoney.com/api/security/ann"


def _http_get(url: str, timeout: float = 10.0, retries: int = 2) -> bytes:
    last_err: Exception | None = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except Exception as exc:
            last_err = exc
            if attempt < retries:
                time.sleep(0.35 * (attempt + 1))
    raise last_err or RuntimeError(f"Failed GET {url}")


def _safe_float(v: Any) -> float | None:
    if v is None or v == "" or v == "-":
        return None
    try:
        f = float(v)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def tencent_symbol(code: str) -> str:
    if code.startswith(("sh", "sz", "bj")):
        return code
    if code.startswith(("6", "9", "5")):
        return f"sh{code}"
    if code.startswith(("8", "4")):
        return f"bj{code}"
    return f"sz{code}"


def secucode(code: str) -> str:
    if code.startswith(("6", "9")):
        return f"{code}.SH"
    if code.startswith(("8", "4")):
        return f"{code}.BJ"
    return f"{code}.SZ"


def _parse_tencent_date(ts: str) -> str:
    digits = "".join(ch for ch in str(ts) if ch.isdigit())
    if len(digits) >= 8:
        return f"{digits[0:4]}-{digits[4:6]}-{digits[6:8]}"
    return ""


def fetch_tencent_quotes(symbols: list[str], batch_size: int = 45) -> dict[str, dict[str, Any]]:
    """Fetch batch real-time / EOD quotes from qt.gtimg.cn."""
    out: dict[str, dict[str, Any]] = {}
    for i in range(0, len(symbols), batch_size):
        chunk = symbols[i : i + batch_size]
        q = ",".join(tencent_symbol(c) for c in chunk)
        try:
            raw = _http_get(f"https://qt.gtimg.cn/q={q}", timeout=10.0).decode("gbk", errors="ignore")
        except Exception:
            continue
        for line in raw.strip().splitlines():
            if '="' not in line:
                continue
            prefix, rest = line.split('="', 1)
            key_sym = prefix.replace("v_", "").strip()
            fields = rest.rstrip('";').split("~")
            if len(fields) < 47:
                continue
            code = fields[2].strip()
            price = _safe_float(fields[3])
            prev_close = _safe_float(fields[4])
            chg_pct = _safe_float(fields[32])
            pe = _safe_float(fields[39])
            pb = _safe_float(fields[46])
            float_mcap_yi = _safe_float(fields[44])
            total_mcap_yi = _safe_float(fields[45])
            amount_wan = _safe_float(fields[37])
            if (price is None or price <= 0) and prev_close and prev_close > 0:
                price = prev_close
            rec = {
                "symbol": key_sym,
                "code": code,
                "name": fields[1].strip(),
                "price": round(price, 3) if price is not None else None,
                "prev_close": round(prev_close, 3) if prev_close is not None else None,
                "chg_pct": round(chg_pct, 2) if chg_pct is not None else None,
                "pe": round(pe, 2) if pe is not None and pe != 0 else None,
                "pb": round(pb, 2) if pb is not None and pb > 0 else None,
                "float_mcap_yi": round(float_mcap_yi, 2) if float_mcap_yi and float_mcap_yi > 0 else None,
                "total_mcap_yi": round(total_mcap_yi, 2) if total_mcap_yi and total_mcap_yi > 0 else None,
                "amount_yi": round(amount_wan / 10000.0, 2) if amount_wan is not None else None,
                "trade_date": _parse_tencent_date(fields[30]),
            }
            out[key_sym] = rec
            if code and code not in out:
                out[code] = rec
    return out


def fetch_china_bond_yields() -> dict[str, Any]:
    """Fetch live China 10Y & 30Y Gov Bond yields from Eastmoney."""
    params = urllib.parse.urlencode({
        "reportName": "RPTA_WEB_TREASURYYIELD",
        "columns": "SOLAR_DATE,EMM00166466,EMM00166469",
        "pageSize": 3,
        "sortColumns": "SOLAR_DATE",
        "sortTypes": "-1",
    })
    try:
        data = json.loads(_http_get(f"{EM_WEB_URL}?{params}", timeout=10.0))
        rows = (data.get("result") or {}).get("data") or []
        for row in rows:
            y10 = _safe_float(row.get("EMM00166466"))
            y30 = _safe_float(row.get("EMM00166469"))
            if y10 is not None and y30 is not None:
                return {
                    "cn10y": round(y10, 4),
                    "cn30y": round(y30, 4),
                    "date": str(row.get("SOLAR_DATE", ""))[:10],
                    "source": "中债国债收益率曲线(实时抓取)",
                }
    except Exception:
        pass
    return {
        "cn10y": 1.55,
        "cn30y": 1.92,
        "date": "",
        "source": "中债参考基准",
    }


def _fetch_hfq_kline(symbol: str, days: int = 150) -> list[tuple[str, float]]:
    url = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={symbol},day,,,{days},hfq"
    try:
        data = json.loads(_http_get(url, timeout=8.0, retries=1))
        node = (data.get("data") or {}).get(symbol) or {}
        rows = node.get("hfqday") or node.get("day") or []
        out: list[tuple[str, float]] = []
        for r in rows:
            if len(r) >= 3:
                c = _safe_float(r[2])
                if c and c > 0:
                    out.append((str(r[0])[:10], c))
        return out
    except Exception:
        return []


def fetch_relative_performance(codes: list[str], max_workers: int = 12) -> dict[str, dict[str, Any]]:
    """Compute 6M (120 trading days) & since-2026-07-17 total-return excess vs CSI 300."""
    csi_rows = _fetch_hfq_kline("sh000300", days=160)
    if len(csi_rows) < 20:
        return {}

    csi_by_date = {d: c for d, c in csi_rows}
    csi_latest = csi_rows[-1][1]
    csi_120_idx = max(0, len(csi_rows) - 121)
    csi_120_date, csi_120_px = csi_rows[csi_120_idx]
    csi_ret_6m = ((csi_latest - csi_120_px) / csi_120_px) * 100.0

    # Anchor date: 2026-07-17 (document benchmark!)
    anchor_date = "2026-07-17"
    csi_anchor_px = csi_by_date.get(anchor_date)
    if csi_anchor_px is None:
        for d, c in csi_rows:
            if d >= anchor_date:
                csi_anchor_px = c
                anchor_date = d
                break
    csi_ret_0717 = ((csi_latest - csi_anchor_px) / csi_anchor_px) * 100.0 if csi_anchor_px else None

    def _one(code: str) -> tuple[str, dict[str, Any]]:
        rows = _fetch_hfq_kline(tencent_symbol(code), days=160)
        if len(rows) < 20:
            return code, {}
        latest = rows[-1][1]
        # 120d / 6M return
        by_date = {d: c for d, c in rows}
        base_6m = by_date.get(csi_120_date)
        if base_6m is None:
            idx = max(0, len(rows) - 121)
            base_6m = rows[idx][1]
        ret_6m = ((latest - base_6m) / base_6m) * 100.0
        excess_6m = ret_6m - csi_ret_6m

        # Since 2026-07-17 return
        excess_0717 = None
        if csi_ret_0717 is not None:
            base_0717 = by_date.get(anchor_date)
            if base_0717 is None:
                for d, c in rows:
                    if d >= anchor_date:
                        base_0717 = c
                        break
            if base_0717 and base_0717 > 0:
                ret_0717 = ((latest - base_0717) / base_0717) * 100.0
                excess_0717 = round(ret_0717 - csi_ret_0717, 1)

        # Drawdown from 120d high
        recent_high = max(c for _, c in rows[-120:])
        dd_pct = round(((latest - recent_high) / recent_high) * 100.0, 1) if recent_high > 0 else 0.0

        return code, {
            "ret_6m_pct": round(ret_6m, 1),
            "excess_6m_pp": round(excess_6m, 1),
            "excess_0717_pp": excess_0717,
            "drawdown_120d_pct": dd_pct,
        }

    results: dict[str, dict[str, Any]] = {
        "__csi300__": {
            "latest": round(csi_latest, 2),
            "latest_date": csi_rows[-1][0],
            "ret_6m_pct": round(csi_ret_6m, 2),
            "ret_0717_pct": round(csi_ret_0717, 2) if csi_ret_0717 is not None else None,
            "anchor_date": anchor_date,
        }
    }
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = [pool.submit(_one, c) for c in codes]
        for f in as_completed(futs):
            code, val = f.result()
            if val:
                results[code] = val
    return results


def _fetch_f10_one(code: str) -> tuple[str, dict[str, Any], dict[str, Any]]:
    sc = secucode(code)
    fin_out: dict[str, Any] = {}
    holders_out: dict[str, Any] = {}

    # 1. Main financial indicators
    try:
        q = urllib.parse.urlencode({
            "reportName": "RPT_F10_FINANCE_MAINFINADATA",
            "columns": "REPORT_DATE,REPORT_DATE_NAME,EPSJB,BPS,ROEJQ,ZCFZL,MGJYXJJE,PARENTNETPROFIT,TOTALOPERATEREVETZ,PARENTNETPROFITTZ",
            "filter": f'(SECUCODE="{sc}")',
            "pageSize": 2,
            "sortColumns": "REPORT_DATE",
            "sortTypes": "-1",
        })
        rows = (json.loads(_http_get(f"{EM_F10_URL}?{q}", timeout=8.0, retries=1)).get("result") or {}).get("data") or []
        if rows:
            r = rows[0]
            np_yuan = _safe_float(r.get("PARENTNETPROFIT"))
            fin_out.update({
                "report_label": r.get("REPORT_DATE_NAME") or "",
                "bps": _safe_float(r.get("BPS")),
                "eps": _safe_float(r.get("EPSJB")),
                "roe": _safe_float(r.get("ROEJQ")),
                "debt_ratio": _safe_float(r.get("ZCFZL")),
                "ocf_ps": _safe_float(r.get("MGJYXJJE")),
                "net_profit_yi": round(np_yuan / 1e8, 2) if np_yuan is not None else None,
                "rev_yoy": _safe_float(r.get("TOTALOPERATEREVETZ")),
                "np_yoy": _safe_float(r.get("PARENTNETPROFITTZ")),
            })
    except Exception:
        pass

    # 2. TTM Dividends (trailing 380d ex-dividend sum, or latest fiscal year >= 2025)
    try:
        q = urllib.parse.urlencode({
            "reportName": "RPT_SHAREBONUS_DET",
            "columns": "REPORT_DATE,PRETAX_BONUS_RMB,EX_DIVIDEND_DATE,ASSIGN_PROGRESS",
            "filter": f'(SECUCODE="{sc}")',
            "pageSize": 8,
            "sortColumns": "REPORT_DATE",
            "sortTypes": "-1",
        })
        rows = (json.loads(_http_get(f"{EM_WEB_URL}?{q}", timeout=10.0, retries=2)).get("result") or {}).get("data") or []
        now_utc = datetime.now(timezone.utc)
        cutoff_ex = (now_utc - timedelta(days=380)).strftime("%Y-%m-%d")
        min_rep_yr = str(now_utc.year - 1)  # Only count dividends from current or prior fiscal year
        ttm_per10 = 0.0
        by_year: dict[str, float] = {}
        for r in rows:
            amt = _safe_float(r.get("PRETAX_BONUS_RMB"))
            if not amt or amt <= 0:
                continue
            ex_dt = str(r.get("EX_DIVIDEND_DATE") or "")[:10]
            rep_dt = str(r.get("REPORT_DATE") or "")[:10]
            rep_yr = rep_dt[:4]
            if ex_dt and ex_dt >= cutoff_ex:
                ttm_per10 += amt
            if rep_yr >= min_rep_yr:
                by_year[rep_yr] = by_year.get(rep_yr, 0.0) + amt
        # Prefer trailing 380d ex-dividend sum; fall back to latest complete fiscal year (e.g. 2025) if higher/only one
        prior_full = by_year.get(min_rep_yr, 0.0)
        chosen = ttm_per10 if ttm_per10 > 0 else prior_full
        # If TTM only captured a single small interim payout while prior full year had interim+final, use max(ttm, prior_full)
        if prior_full > chosen * 1.35:
            chosen = prior_full
        if chosen > 0:
            fin_out["ttm_dps"] = round(chosen / 10.0, 4)
    except Exception:
        pass

    # 3. Top-10 Freeholders (for >=5% strategic lockup & Chengtong / Guoxin platform detection)
    try:
        q = urllib.parse.urlencode({
            "reportName": "RPT_F10_EH_FREEHOLDERS",
            "columns": "END_DATE,HOLDER_RANK,HOLDER_NAME,FREE_HOLDNUM_RATIO",
            "filter": f'(SECUCODE="{sc}")',
            "pageSize": 10,
            "sortColumns": "END_DATE,HOLDER_RANK",
            "sortTypes": "-1,1",
        })
        rows = (json.loads(_http_get(f"{EM_F10_URL}?{q}", timeout=8.0, retries=1)).get("result") or {}).get("data") or []
        if rows:
            latest_end = str(rows[0].get("END_DATE") or "")[:10]
            top = [r for r in rows if str(r.get("END_DATE") or "")[:10] == latest_end]
            lockup_pct = 0.0
            platforms: list[str] = []
            for r in top:
                hname = str(r.get("HOLDER_NAME") or "")
                ratio = _safe_float(r.get("FREE_HOLDNUM_RATIO")) or 0.0
                if ratio >= 5.0 and not any(k in hname for k in ("香港中央结算", "社保", "指数", "ETF", "基金")):
                    lockup_pct += ratio
                if "诚通" in hname:
                    platforms.append(f"诚通持股{ratio:.2f}%")
                elif "国新" in hname:
                    platforms.append(f"国新持股{ratio:.2f}%")
            if lockup_pct > 0:
                holders_out["lockup_ratio"] = round(min(0.90, lockup_pct / 100.0), 4)
            if platforms:
                holders_out["platform_holders"] = platforms[:2]
    except Exception:
        pass

    return code, fin_out, holders_out


def fetch_f10_and_holders(codes: list[str], max_workers: int = 6) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    fin_map: dict[str, dict[str, Any]] = {}
    holders_map: dict[str, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = [pool.submit(_fetch_f10_one, c) for c in codes]
        for f in as_completed(futs):
            code, fin, hld = f.result()
            if fin:
                fin_map[code] = fin
            if hld:
                holders_map[code] = hld
    return fin_map, holders_map


def fetch_eastmoney_buybacks(codes: list[str]) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """Fetch latest buyback plans for our universe + broad recent market cancel-ratio stats."""
    by_code: dict[str, dict[str, Any]] = {}
    # Query our universe in batches of 30
    for i in range(0, len(codes), 30):
        chunk = codes[i : i + 30]
        in_clause = ",".join(f'"{c}"' for c in chunk)
        q = urllib.parse.urlencode({
            "reportName": "RPTA_WEB_GETHGLIST_NEW",
            "columns": "DIM_SCODE,SECURITYSHORTNAME,REPURPROGRESS,REPURAMOUNTLOWER,REPURAMOUNTLIMIT,REPURAMOUNT,REPURNUM,REPUROBJECTIVE,REMARK,UPDATEDATE,DIM_TRADEDATE,REPURSTARTDATE,REPURENDDATE,REPURPRICECAP",
            "filter": f"(DIM_SCODE in ({in_clause}))",
            "pageSize": 120,
            "sortColumns": "UPDATEDATE",
            "sortTypes": "-1",
        })
        try:
            data = json.loads(_http_get(f"{EM_WEB_URL}?{q}", timeout=10.0, retries=1))
            rows = (data.get("result") or {}).get("data") or []
            for r in rows:
                sc = str(r.get("DIM_SCODE") or "").strip()
                if sc and sc not in by_code:
                    # Keep most recent plan (since 2024-09-01)
                    dt = str(r.get("UPDATEDATE") or r.get("DIM_TRADEDATE") or "")[:10]
                    if dt >= "2024-09-01":
                        by_code[sc] = r
        except Exception:
            continue

    # Fetch recent 200 market-wide buyback plans to compute live cancel-ratio thermometer
    market_stats = {
        "sample_count": 0,
        "cancel_count": 0,
        "cancel_amount_yi": 0.0,
        "total_amount_yi": 0.0,
        "live_cancel_ratio_pct": None,
        "window_label": "近200份A股最新回购预案实时统计",
    }
    try:
        q = urllib.parse.urlencode({
            "reportName": "RPTA_WEB_GETHGLIST_NEW",
            "columns": "DIM_SCODE,REPURAMOUNTLIMIT,REPURAMOUNTLOWER,REPUROBJECTIVE,DIM_TRADEDATE",
            "pageSize": 200,
            "sortColumns": "DIM_TRADEDATE",
            "sortTypes": "-1",
        })
        rows = (json.loads(_http_get(f"{EM_WEB_URL}?{q}", timeout=10.0, retries=1)).get("result") or {}).get("data") or []
        tot_amt = 0.0
        can_amt = 0.0
        can_cnt = 0
        for r in rows:
            amt = _safe_float(r.get("REPURAMOUNTLIMIT")) or _safe_float(r.get("REPURAMOUNTLOWER")) or 0.0
            amt_yi = amt / 1e8
            obj = str(r.get("REPUROBJECTIVE") or "")
            is_can = any(k in obj for k in ("注销", "减少注册资本")) and ("员工持股" not in obj and "股权激励" not in obj)
            tot_amt += amt_yi
            if is_can:
                can_amt += amt_yi
                can_cnt += 1
        if rows:
            market_stats["sample_count"] = len(rows)
            market_stats["cancel_count"] = can_cnt
            market_stats["cancel_amount_yi"] = round(can_amt, 1)
            market_stats["total_amount_yi"] = round(tot_amt, 1)
            if tot_amt > 0:
                market_stats["live_cancel_ratio_pct"] = round((can_amt / tot_amt) * 100.0, 1)
    except Exception:
        pass

    return by_code, market_stats


def fetch_stock_notices(codes: list[str], deep_monthly_mode: bool = False) -> dict[str, list[dict[str, Any]]]:
    """Fetch recent exchange announcements for our universe in batches."""
    out: dict[str, list[dict[str, Any]]] = {c: [] for c in codes}
    page_size = 60 if deep_monthly_mode else 40
    for i in range(0, len(codes), 15):
        chunk = codes[i : i + 15]
        q = urllib.parse.urlencode({
            "sr": -1,
            "page_size": page_size,
            "page_index": 1,
            "ann_type": "A",
            "client_source": "web",
            "stock_list": ",".join(chunk),
            "f_node": 0,
            "s_node": 0,
        })
        try:
            data = json.loads(_http_get(f"{EM_NOTICE_URL}?{q}", timeout=10.0, retries=1))
            items = (data.get("data") or {}).get("list") or []
            for it in items:
                c_list = it.get("codes") or []
                if not c_list:
                    continue
                sc = str(c_list[0].get("stock_code") or "").strip()
                if sc not in out:
                    continue
                art_code = it.get("art_code") or ""
                url = f"https://data.eastmoney.com/notices/detail/{sc}/{art_code}.html" if art_code else ""
                out[sc].append({
                    "date": str(it.get("notice_date") or "")[:10],
                    "title": str(it.get("title") or "").strip(),
                    "url": url,
                })
        except Exception:
            continue
    return out
