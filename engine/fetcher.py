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

        # Drawdown from 120d high & 60-day annualized volatility (for dynamic WACC beta)
        recent_high = max(c for _, c in rows[-120:])
        dd_pct = round(((latest - recent_high) / recent_high) * 100.0, 1) if recent_high > 0 else 0.0

        ann_vol_60d = None
        closes_61 = [c for _, c in rows[-61:]]
        if len(closes_61) >= 21:
            rets = [
                math.log(closes_61[i] / closes_61[i - 1])
                for i in range(1, len(closes_61))
                if closes_61[i - 1] > 0 and closes_61[i] > 0
            ]
            if len(rets) >= 20:
                mean_r = sum(rets) / len(rets)
                var_r = sum((r - mean_r) ** 2 for r in rets) / max(1, len(rets) - 1)
                ann_vol_60d = round(math.sqrt(var_r) * math.sqrt(252.0) * 100.0, 1)

        return code, {
            "ret_6m_pct": round(ret_6m, 1),
            "excess_6m_pp": round(excess_6m, 1),
            "excess_0717_pp": excess_0717,
            "drawdown_120d_pct": dd_pct,
            "ann_vol_60d": ann_vol_60d,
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


def _fetch_em_report(
    url: str,
    report_name: str,
    flt: str,
    page_size: int = 8,
    extra: dict[str, str] | None = None,
    timeout: float = 9.0,
) -> list[dict[str, Any]]:
    params: dict[str, Any] = {
        "reportName": report_name,
        "columns": "ALL",
        "filter": flt,
        "pageSize": page_size,
        "sortColumns": "REPORT_DATE",
        "sortTypes": "-1",
    }
    if extra:
        params.update(extra)
    try:
        q = urllib.parse.urlencode(params)
        data = json.loads(_http_get(f"{url}?{q}", timeout=timeout, retries=1))
        return (data.get("result") or {}).get("data") or []
    except Exception:
        return []


def _find_same_season_prior(rows: list[dict[str, Any]], cur: dict[str, Any] | None) -> dict[str, Any] | None:
    if not cur or not rows:
        return None
    cur_dt = str(cur.get("REPORT_DATE", ""))[:10]
    if len(cur_dt) < 10:
        return None
    try:
        target = f"{int(cur_dt[:4]) - 1}-{cur_dt[5:10]}"
        for r in rows[1:]:
            if str(r.get("REPORT_DATE", ""))[:10] == target:
                return r
    except ValueError:
        return None
    return None


def _calc_yoy(cur: float | None, prev: float | None) -> float | None:
    if cur is None or prev is None or abs(prev) < 1e-6:
        return None
    return ((cur - prev) / abs(prev)) * 100.0


def _fetch_f10_one(code: str) -> tuple[str, dict[str, Any], dict[str, Any]]:
    sc = secucode(code)
    flt_secu = f'(SECUCODE="{sc}")'
    flt_code = f'(SECURITY_CODE="{code}")'
    hsf10 = {"source": "HSF10", "client": "PC"}

    fin_out: dict[str, Any] = {}
    holders_out: dict[str, Any] = {}

    # 1. Full 3-statement F10 + Main + Controller Relation
    main_rows = _fetch_em_report(EM_F10_URL, "RPT_F10_FINANCE_MAINFINADATA", flt_secu, 8, hsf10)
    bal_rows = _fetch_em_report(EM_F10_URL, "RPT_F10_FINANCE_GBALANCE", flt_secu, 6, hsf10)
    inc_rows = _fetch_em_report(EM_F10_URL, "RPT_F10_FINANCE_GINCOME", flt_secu, 6, hsf10)
    cf_rows = _fetch_em_report(EM_F10_URL, "RPT_F10_FINANCE_GCASHFLOW", flt_secu, 4, hsf10)
    rel_rows = _fetch_em_report(
        EM_F10_URL, "RPT_F10_EH_RELATION", flt_secu, 6, {**hsf10, "sortColumns": "END_DATE"}
    )

    is_full_f10 = len(bal_rows) > 0
    if not bal_rows:
        bal_rows = _fetch_em_report(EM_WEB_URL, "RPT_DMSK_FN_BALANCE", flt_code, 6)
    if not inc_rows:
        inc_rows = _fetch_em_report(EM_WEB_URL, "RPT_DMSK_FN_INCOME", flt_code, 6)
    if not cf_rows:
        cf_rows = _fetch_em_report(EM_WEB_URL, "RPT_DMSK_FN_CASHFLOW", flt_code, 4)

    actual_controller = None
    controlling_shareholder = None
    controller_ratio = None
    for rr in rel_rows:
        rel_type = str(rr.get("RELATED_RELATION") or "").strip()
        h_name = str(rr.get("HOLDER_NAME") or "").strip()
        if not h_name:
            continue
        if rel_type == "实际控制人" and actual_controller is None:
            actual_controller = h_name
            controller_ratio = _safe_float(rr.get("HOLD_RATIO"))
        elif rel_type == "控股股东" and controlling_shareholder is None:
            controlling_shareholder = h_name
            if controller_ratio is None:
                controller_ratio = _safe_float(rr.get("HOLD_RATIO"))

    m0 = main_rows[0] if main_rows else None
    m_yoy = _find_same_season_prior(main_rows, m0)
    b0 = bal_rows[0] if bal_rows else None
    b_yoy = _find_same_season_prior(bal_rows, b0)
    i0 = inc_rows[0] if inc_rows else None
    i_yoy = _find_same_season_prior(inc_rows, i0)
    c0 = cf_rows[0] if cf_rows else None

    if m0 or b0 or i0 or c0:
        total_assets = _safe_float(b0.get("TOTAL_ASSETS")) if b0 else None
        total_liab = _safe_float(b0.get("TOTAL_LIABILITIES")) if b0 else None
        parent_equity = ((_safe_float(b0.get("TOTAL_PARENT_EQUITY")) if b0 else None) or (_safe_float(b0.get("TOTAL_EQUITY")) if b0 else None))
        debt_ratio = (
            (_safe_float(m0.get("ZCFZL")) if m0 else None)
            or (_safe_float(b0.get("DEBT_ASSET_RATIO")) if b0 else None)
            or ((total_liab / total_assets * 100.0) if (total_assets and total_liab is not None) else None)
        )
        monetary = _safe_float(b0.get("MONETARYFUNDS")) if b0 else None
        trade_fin = ((_safe_float(b0.get("TRADE_FINASSET_NOTFVTPL")) if b0 else None) or (_safe_float(b0.get("TRADE_FINASSET")) if b0 else None) or 0.0)
        cash = (monetary + max(0.0, trade_fin)) if monetary is not None else None

        debt_fields = ["SHORT_LOAN", "NONCURRENT_LIAB_1YEAR", "LONG_LOAN", "BOND_PAYABLE", "SHORT_BOND_PAYABLE", "LEASE_LIAB"]
        short_fields = {"SHORT_LOAN", "NONCURRENT_LIAB_1YEAR", "SHORT_BOND_PAYABLE"}
        interest_debt = 0.0
        short_debt = 0.0
        any_debt_field = False
        if b0:
            for k in debt_fields:
                if k in b0:
                    any_debt_field = True
                v = _safe_float(b0.get(k))
                if v is not None and v > 0:
                    interest_debt += v
                    if k in short_fields:
                        short_debt += v
        has_debt_detail = is_full_f10 or any_debt_field

        goodwill = _safe_float(b0.get("GOODWILL")) if b0 else None
        if is_full_f10 and goodwill is None:
            goodwill = 0.0

        receivables = ((_safe_float(b0.get("ACCOUNTS_RECE")) if b0 else None) or (_safe_float(b0.get("NOTE_ACCOUNTS_RECE")) if b0 else None))
        prev_rece = ((_safe_float(b_yoy.get("ACCOUNTS_RECE")) if b_yoy else None) or (_safe_float(b_yoy.get("NOTE_ACCOUNTS_RECE")) if b_yoy else None))
        receivables_yoy = (_safe_float(b0.get("ACCOUNTS_RECE_YOY")) if b0 else None) or _calc_yoy(receivables, prev_rece)

        inventory = _safe_float(b0.get("INVENTORY")) if b0 else None
        prev_inv = _safe_float(b_yoy.get("INVENTORY")) if b_yoy else None
        inventory_yoy = (_safe_float(b0.get("INVENTORY_YOY")) if b0 else None) or _calc_yoy(inventory, prev_inv)

        other_rece = ((_safe_float(b0.get("TOTAL_OTHER_RECE")) if b0 else None) or (_safe_float(b0.get("OTHER_RECE")) if b0 else None))
        prev_or = ((_safe_float(b_yoy.get("TOTAL_OTHER_RECE")) if b_yoy else None) or (_safe_float(b_yoy.get("OTHER_RECE")) if b_yoy else None))
        other_rece_yoy = (_safe_float(b0.get("TOTAL_OTHER_RECE_YOY")) if b0 else None) or _calc_yoy(other_rece, prev_or)

        prepayment = _safe_float(b0.get("PREPAYMENT")) if b0 else None
        prev_pp = _safe_float(b_yoy.get("PREPAYMENT")) if b_yoy else None
        prepayment_yoy = (_safe_float(b0.get("PREPAYMENT_YOY")) if b0 else None) or _calc_yoy(prepayment, prev_pp)

        cip = _safe_float(b0.get("CIP")) if b0 else None
        if cip is None and is_full_f10:
            cip = 0.0
        prev_cip = _safe_float(b_yoy.get("CIP")) if b_yoy else None
        fixed_asset = _safe_float(b0.get("FIXED_ASSET")) if b0 else None

        revenue = ((_safe_float(i0.get("TOTAL_OPERATE_INCOME")) if i0 else None) or (_safe_float(i0.get("OPERATE_INCOME")) if i0 else None) or (_safe_float(m0.get("TOTALOPERATEREVE")) if m0 else None))
        prev_rev = ((_safe_float(i_yoy.get("TOTAL_OPERATE_INCOME")) if i_yoy else None) or (_safe_float(i_yoy.get("OPERATE_INCOME")) if i_yoy else None) or (_safe_float(m_yoy.get("TOTALOPERATEREVE")) if m_yoy else None))

        sale_e = _safe_float(i0.get("SALE_EXPENSE")) if i0 else None
        mgmt_e = _safe_float(i0.get("MANAGE_EXPENSE")) if i0 else None
        rd_e = _safe_float(i0.get("RESEARCH_EXPENSE")) if i0 else None
        p_sale = _safe_float(i_yoy.get("SALE_EXPENSE")) if i_yoy else None
        p_mgmt = _safe_float(i_yoy.get("MANAGE_EXPENSE")) if i_yoy else None
        p_rd = _safe_float(i_yoy.get("RESEARCH_EXPENSE")) if i_yoy else None

        has_opex = bool(revenue and revenue > 0 and (sale_e is not None or mgmt_e is not None))
        opex_ratio = (((sale_e or 0.0) + (mgmt_e or 0.0) + (rd_e or 0.0)) / revenue * 100.0) if has_opex else None
        sga_ratio = (((sale_e or 0.0) + (mgmt_e or 0.0)) / revenue * 100.0) if has_opex else None
        rd_ratio = ((rd_e / revenue * 100.0) if (revenue and revenue > 0 and rd_e is not None) else None)

        has_prev_opex = bool(prev_rev and prev_rev > 0 and (p_sale is not None or p_mgmt is not None))
        prev_opex_ratio = (((p_sale or 0.0) + (p_mgmt or 0.0) + (p_rd or 0.0)) / prev_rev * 100.0) if has_prev_opex else None
        prev_sga_ratio = (((p_sale or 0.0) + (p_mgmt or 0.0)) / prev_rev * 100.0) if has_prev_opex else None

        asset_imp = (_safe_float(i0.get("ASSET_IMPAIRMENT_LOSS")) if i0 else None) or (_safe_float(i0.get("ASSET_IMPAIRMENT_INCOME")) if i0 else None)
        credit_imp = (_safe_float(i0.get("CREDIT_IMPAIRMENT_LOSS")) if i0 else None) or (_safe_float(i0.get("CREDIT_IMPAIRMENT_INCOME")) if i0 else None)
        impairment_loss = None
        if asset_imp is not None or credit_imp is not None:
            impairment_loss = sum((-v if v < 0 else v) for v in (asset_imp, credit_imp) if v is not None)

        net_profit = (_safe_float(m0.get("PARENTNETPROFIT")) if m0 else None) or (_safe_float(i0.get("PARENT_NETPROFIT")) if i0 else None)
        prev_np = (_safe_float(m_yoy.get("PARENTNETPROFIT")) if m_yoy else None) or (_safe_float(i_yoy.get("PARENT_NETPROFIT")) if i_yoy else None)
        np_yoy = (_safe_float(m0.get("PARENTNETPROFITTZ")) if m0 else None) or _calc_yoy(net_profit, prev_np)

        deduct_profit = (_safe_float(m0.get("KCFJCXSYJLR")) if m0 else None) or (_safe_float(i0.get("DEDUCT_PARENT_NETPROFIT")) if i0 else None)
        prev_dp = (_safe_float(m_yoy.get("KCFJCXSYJLR")) if m_yoy else None) or (_safe_float(i_yoy.get("DEDUCT_PARENT_NETPROFIT")) if i_yoy else None)
        deduct_yoy = (_safe_float(m0.get("KCFJCXSYJLRTZ")) if m0 else None) or _calc_yoy(deduct_profit, prev_dp)

        ocf = _safe_float(c0.get("NETCASH_OPERATE")) if c0 else None
        capex_raw = _safe_float(c0.get("CONSTRUCT_LONG_ASSET")) if c0 else None
        capex = abs(capex_raw) if capex_raw is not None else None
        fcf = (ocf - capex) if (ocf is not None and capex is not None) else None

        fin_out.update({
            "ok": True,
            "source": "东财F10三大报表" if is_full_f10 else "东财财报中心",
            "report_label": (m0.get("REPORT_DATE_NAME") if m0 else "") or "最新财报",
            "bps": _safe_float(m0.get("BPS")) if m0 else None,
            "eps": _safe_float(m0.get("EPSJB")) if m0 else None,
            "roe": _safe_float(m0.get("ROEJQ")) if m0 else None,
            "roic": _safe_float(m0.get("ROIC")) if m0 else None,
            "debt_ratio": debt_ratio,
            "ocf_ps": _safe_float(m0.get("MGJYXJJE")) if m0 else None,
            "net_profit": net_profit,
            "net_profit_yi": round(net_profit / 1e8, 2) if net_profit is not None else None,
            "net_profit_yoy": np_yoy,
            "np_yoy": np_yoy,
            "rev_yoy": (_safe_float(m0.get("TOTALOPERATEREVETZ")) if m0 else None) or _calc_yoy(revenue, prev_rev),
            "deduct_profit": deduct_profit,
            "deduct_profit_yoy": deduct_yoy,
            "gross_margin": _safe_float(m0.get("XSMLL")) if m0 else None,
            "prev_gross_margin": _safe_float(m_yoy.get("XSMLL")) if m_yoy else None,
            "total_assets": total_assets,
            "total_liab": total_liab,
            "parent_equity": parent_equity,
            "monetary_funds": monetary,
            "cash": cash,
            "interest_debt": interest_debt,
            "short_debt": short_debt,
            "has_debt_detail": has_debt_detail,
            "has_full_balance": is_full_f10,
            "goodwill": goodwill,
            "receivables": receivables,
            "receivables_yoy": receivables_yoy,
            "inventory": inventory,
            "inventory_yoy": inventory_yoy,
            "other_rece": other_rece,
            "other_rece_yoy": other_rece_yoy,
            "prepayment": prepayment,
            "prepayment_yoy": prepayment_yoy,
            "cip": cip,
            "prev_cip": prev_cip,
            "fixed_asset": fixed_asset,
            "opex_ratio": opex_ratio,
            "prev_opex_ratio": prev_opex_ratio,
            "sga_ratio": sga_ratio,
            "prev_sga_ratio": prev_sga_ratio,
            "rd_ratio": rd_ratio,
            "impairment_loss": impairment_loss,
            "interest_expense": _safe_float(i0.get("FE_INTEREST_EXPENSE")) if i0 else None,
            "interest_income": _safe_float(i0.get("FE_INTEREST_INCOME")) if i0 else None,
            "ocf": ocf,
            "capex": capex,
            "fcf": fcf,
            "actual_controller": actual_controller,
            "controlling_shareholder": controlling_shareholder,
            "controller_ratio": controller_ratio,
        })

    # Annual net profit & EPS history for real annual dividend payout ratio
    annual_profit_by_yr: dict[str, float] = {}
    annual_eps_by_yr: dict[str, float] = {}
    for mr in main_rows:
        rdt = str(mr.get("REPORT_DATE", ""))[:10]
        if rdt.endswith("-12-31"):
            yr = rdt[:4]
            pv = _safe_float(mr.get("PARENTNETPROFIT"))
            ev = _safe_float(mr.get("EPSJB"))
            if pv is not None:
                annual_profit_by_yr[yr] = pv
            if ev is not None:
                annual_eps_by_yr[yr] = ev

    # 2. TTM Dividends & Annual Payout Ratio (trailing 380d ex-dividend sum, or latest fiscal year >= 2025)
    try:
        q = urllib.parse.urlencode({
            "reportName": "RPT_SHAREBONUS_DET",
            "columns": "REPORT_DATE,PRETAX_BONUS_RMB,EX_DIVIDEND_DATE,ASSIGN_PROGRESS,TOTAL_SHARES",
            "filter": f'(SECUCODE="{sc}")',
            "pageSize": 10,
            "sortColumns": "REPORT_DATE",
            "sortTypes": "-1",
        })
        rows = (json.loads(_http_get(f"{EM_WEB_URL}?{q}", timeout=10.0, retries=2)).get("result") or {}).get("data") or []
        now_utc = datetime.now(timezone.utc)
        cutoff_ex = (now_utc - timedelta(days=380)).strftime("%Y-%m-%d")
        min_rep_yr = str(now_utc.year - 1)
        ttm_per10 = 0.0
        by_year_per10: dict[str, float] = {}
        cash_by_yr: dict[str, float] = {}
        for r in rows:
            prog = str(r.get("ASSIGN_PROGRESS") or "")
            if "不分配" in prog:
                continue
            amt = _safe_float(r.get("PRETAX_BONUS_RMB"))
            if not amt or amt <= 0:
                continue
            ex_dt = str(r.get("EX_DIVIDEND_DATE") or "")[:10]
            rep_dt = str(r.get("REPORT_DATE") or "")[:10]
            rep_yr = rep_dt[:4]
            shares = _safe_float(r.get("TOTAL_SHARES"))
            if ex_dt and ex_dt >= cutoff_ex:
                ttm_per10 += amt
            if len(rep_yr) == 4:
                by_year_per10[rep_yr] = by_year_per10.get(rep_yr, 0.0) + amt
                if shares and shares > 0:
                    cash_by_yr[rep_yr] = cash_by_yr.get(rep_yr, 0.0) + (amt / 10.0) * shares

        prior_full = by_year_per10.get(min_rep_yr, 0.0)
        chosen = ttm_per10 if ttm_per10 > 0 else prior_full
        if prior_full > chosen * 1.35:
            chosen = prior_full
        if chosen > 0:
            fin_out["ttm_dps"] = round(chosen / 10.0, 4)

        # Compute annual payout ratio for latest profitable annual year
        for yr in sorted(annual_profit_by_yr.keys(), reverse=True):
            prof = annual_profit_by_yr[yr]
            if prof <= 0:
                continue
            if yr in cash_by_yr and cash_by_yr[yr] > 0:
                fin_out["payout_ratio"] = round(min(200.0, (cash_by_yr[yr] / prof) * 100.0), 1)
                fin_out["payout_year"] = yr
                break
            if yr in by_year_per10 and yr in annual_eps_by_yr and annual_eps_by_yr[yr] > 0:
                fin_out["payout_ratio"] = round(min(200.0, ((by_year_per10[yr] / 10.0) / annual_eps_by_yr[yr]) * 100.0), 1)
                fin_out["payout_year"] = yr
                break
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


def fetch_f10_and_holders(codes: list[str], max_workers: int = 8) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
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
