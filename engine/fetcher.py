"""Full-Market A-Share SOE Discovery & Bulk Multi-Source Data Fetcher (Zero External Deps).

Discovers ALL active A-share listed Central SOEs (央企) and Local SOEs (国企) (~1,350-1,450 stocks)
and fetches full 3-statement Eastmoney F10 financials, dividends/payout ratios, buyback plans,
live Tencent quotes, and Treasury yields in ~30-45 seconds using bulk paginated market queries.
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

CENTRAL_SOE_KEYWORDS: tuple[str, ...] = (
    "国务院国有资产监督管理委员会", "国务院国资委", "国务院",
    "中华人民共和国财政部", "财政部", "中央汇金", "中国投资有限责任公司", "国家开发银行",
    "中国国新", "中国诚通", "中国科学院", "中国工程院", "中华人民共和国教育部", "教育部",
    "国家国防科技工业局", "国家烟草专卖局", "中华全国供销合作总社", "中央军委",
    "中国中信集团", "中国光大集团", "中国邮政", "中国国家铁路集团", "中国融通",
    "中国兵器", "中国航天", "中国航空", "中国船舶", "中国核工业", "中国广核",
    "国家电网", "中国南方电网", "中国石油", "中国石化", "中国海洋石油",
    "中国移动", "中国电信", "中国联通", "中国建筑", "中国中铁", "中国铁建",
    "中国交建", "中国电建", "中国能建", "中国化学", "中国建材", "中国宝武", "鞍钢集团",
    "中铝集团", "中国五矿", "中国远洋海运", "招商局集团", "保利集团", "华润", "中粮集团",
    "国家能源投资集团", "中国华能", "中国华电", "中国大唐", "国家电力投资集团", "中国三峡",
    "中国中车", "中国一汽", "东风汽车", "中国电子", "中国电科", "中国信科", "中国机械工业",
    "国投集团", "国家开发投资集团", "国药集团", "中国医药集团", "中国物流集团", "中国稀土集团",
    "中国电气装备", "中国有色", "新兴际华", "中国黄金", "中储粮", "中国旅游集团", "中国中煤",
    "华侨城集团", "中国东方航空", "中国南方航空", "中国航空集团", "中国一重", "东方电气",
    "哈尔滨电气", "中国铁塔", "中国中化", "中盐集团", "中国煤炭科工", "中国钢研", "中国有研",
    "矿冶科技", "中国建研院", "中国安能", "中国绿发", "中国南水北调", "中国星网", "中国资环",
    "中国铁路通信信号", "中国铁路物资", "中国林业", "中国农业发展集团", "中国节能",
    "中国冶金地质", "中国煤炭地质", "中国建筑科学研究院", "中广核", "中国通用技术",
    "中国出版", "中国电影集团", "人民日报", "新华社", "中央广播电视总台",
    "工商银行", "农业银行", "中国银行", "建设银行", "交通银行", "中国人寿", "中国人保", "中国太平", "中国再保险",
)

LOCAL_GUARD_KEYWORDS: tuple[str, ...] = (
    "省国资", "市国资", "区国资", "县国资", "省人民政府", "市人民政府",
    "区人民政府", "县人民政府", "自治区", "特别行政区", "新疆生产建设兵团",
)

LOCAL_SOE_KEYWORDS: tuple[str, ...] = (
    "国有资产监督管理", "国资委", "国资局", "国资办", "国有资产管理", "国有资产运营",
    "国有资本投资", "国有资本运营", "人民政府", "财政厅", "财政局", "财政委员会",
    "管委会", "新疆生产建设兵团", "省政府", "市政府", "区政府", "县政府",
    "国资发展中心", "国有资产中心", "国资金融", "广播电视", "报业集团", "出版传媒",
    "交通厅", "水利厅", "发展改革委", "发改委", "教育局", "卫健委", "文旅厅",
    "供销社", "供销合作", "省级国有", "市级国有",
)

MOF_FIN_KEYWORDS: tuple[str, ...] = (
    "中央汇金", "中国投资有限责任公司", "中华人民共和国财政部", "财政部",
    "工商银行", "农业银行", "中国银行", "建设银行", "交通银行", "邮储银行",
    "中国人寿", "中国人保", "中国太平", "中国中信", "中国光大",
)

FIN_INDUSTRY_KEYWORDS: tuple[str, ...] = ("银行", "保险", "证券", "多元金融", "信托", "期货")


def _http_get(url: str, timeout: float = 12.0, retries: int = 2) -> bytes:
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


def _calc_yoy(cur: float | None, prev: float | None) -> float | None:
    if cur is None or prev is None or abs(prev) < 1e-6:
        return None
    return ((cur - prev) / abs(prev)) * 100.0


def tencent_symbol(code: str) -> str:
    if code.startswith(("sh", "sz", "bj")):
        return code
    if code.startswith(("6", "9", "5")):
        return f"sh{code}"
    if code.startswith(("8", "4", "92")):
        return f"bj{code}"
    return f"sz{code}"


def secucode(code: str) -> str:
    if code.startswith(("6", "9")) and not code.startswith("92"):
        return f"{code}.SH"
    if code.startswith(("8", "4", "92")):
        return f"{code}.BJ"
    return f"{code}.SZ"


def _parse_tencent_date(ts: str) -> str:
    digits = "".join(ch for ch in str(ts) if ch.isdigit())
    if len(digits) >= 8:
        return f"{digits[0:4]}-{digits[4:6]}-{digits[6:8]}"
    return ""


def _fetch_bulk_pages(
    base_url: str,
    report_name: str,
    columns: str,
    flt: str = "",
    page_size: int = 500,
    max_pages: int = 30,
    max_workers: int = 8,
    extra: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Fetch all pages of a market-wide Eastmoney datacenter report concurrently."""
    def _get_page(page_num: int) -> dict[str, Any]:
        params: dict[str, Any] = {
            "reportName": report_name,
            "columns": columns,
            "pageSize": page_size,
            "pageNumber": page_num,
        }
        if flt:
            params["filter"] = flt
        if extra:
            params.update(extra)
        url = f"{base_url}?{urllib.parse.urlencode(params)}"
        try:
            data = json.loads(_http_get(url, timeout=14.0, retries=2))
            return data.get("result") or {}
        except Exception:
            return {}

    r1 = _get_page(1)
    rows = list(r1.get("data") or [])
    total_pages = min(max_pages, int(r1.get("pages") or 1))
    if total_pages > 1:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            for res in pool.map(_get_page, range(2, total_pages + 1)):
                rows.extend(res.get("data") or [])
    return rows


def classify_soe_controller(
    actual_controller: str | None,
    controlling_shareholder: str | None,
    industry: str = "",
) -> tuple[str | None, str | None, str]:
    """Classify an A-share company into (ownership, regulator, group_display).

    Returns:
      ownership: 'central' (央企) | 'local' (国企) | None (非国央企)
      regulator: 'sasac' | 'mof_fin' | 'mof_rail' | 'central_other' | 'local_soe' | None
      group_display: Clean parent/controller name
    """
    ctrl = (actual_controller or "").strip()
    holder = (controlling_shareholder or "").strip()
    probe = ctrl or holder
    if not probe:
        return None, None, ""

    is_local_guarded = any(g in probe for g in LOCAL_GUARD_KEYWORDS)
    is_central = (not is_local_guarded) and any(k in probe for k in CENTRAL_SOE_KEYWORDS)
    if not is_central and holder and not any(g in holder for g in LOCAL_GUARD_KEYWORDS):
        if any(k in holder for k in CENTRAL_SOE_KEYWORDS) and not ctrl:
            is_central = True

    if is_central:
        is_fin = any(k in industry for k in FIN_INDUSTRY_KEYWORDS)
        if "中国国家铁路" in probe or "中国国家铁路" in holder:
            return "central", "mof_rail", "中国国家铁路集团"
        if is_fin and any(k in f"{probe} {holder}" for k in MOF_FIN_KEYWORDS):
            return "central", "mof_fin", holder or probe
        if is_fin:
            return "central", "mof_fin", holder or probe
        if any(k in probe for k in ("中国科学院", "教育部", "中央广播", "人民日报", "新华社", "国家烟草")):
            return "central", "central_other", holder or probe
        return "central", "sasac", holder or probe

    if any(k in probe for k in LOCAL_SOE_KEYWORDS):
        return "local", "local_soe", holder or probe

    return None, None, ""


def _infer_six_nets(industry: str, name: str) -> list[str]:
    text = f"{industry} {name}"
    nets: list[str] = []
    if any(k in text for k in ("水利", "水务", "水电", "供水", "排水", "环保")):
        nets.append("water")
    if any(k in text for k in ("电网", "电力", "发电", "输变电", "特高压", "储能", "风电", "核电", "电气")):
        nets.append("grid")
    if any(k in text for k in ("管网", "燃气", "管道", "铸管", "市政", "建筑", "工程", "水泥", "钢铁")):
        nets.append("pipe")
    if any(k in text for k in ("算力", "半导体", "芯片", "光模块", "服务器", "软件", "信创", "数据", "电子")):
        nets.append("compute")
    if any(k in text for k in ("通信", "电信", "联通", "移动", "5G", "卫星", "广电")):
        nets.append("telecom")
    if any(k in text for k in ("物流", "航运", "港口", "高速", "机场", "航空", "铁路", "交通", "交建", "仓储")):
        nets.append("logistics")
    return nets[:3]


def discover_all_a_share_soes(curated_stocks: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Discover ALL active A-share Central SOEs (央企) & Local SOEs (国企), merging curated metadata."""
    curated_map = {s["code"]: dict(s) for s in curated_stocks}

    # 1. Fetch active A-share list + actual controllers + controlling shareholders + industry map in parallel
    with ThreadPoolExecutor(max_workers=4) as pool:
        f_active = pool.submit(_fetch_bulk_pages, EM_WEB_URL, "RPT_DMSK_TS_STOCKNEW", "SECURITY_CODE,SECURITY_NAME_ABBR,SECUCODE", "", 500, 15, 6)
        f_ctrl = pool.submit(_fetch_bulk_pages, EM_WEB_URL, "RPT_F10_EH_RELATION", "SECURITY_CODE,HOLDER_NAME,HOLD_RATIO,END_DATE", '(RELATED_RELATION="实际控制人")', 500, 22, 6)
        f_hold = pool.submit(_fetch_bulk_pages, EM_WEB_URL, "RPT_F10_EH_RELATION", "SECURITY_CODE,HOLDER_NAME,HOLD_RATIO,END_DATE", '(RELATED_RELATION="控股股东")', 500, 22, 6)
        f_ind = pool.submit(_fetch_bulk_pages, EM_WEB_URL, "RPT_DMSK_FN_INCOME", "SECURITY_CODE,INDUSTRY_NAME", "(REPORT_DATE='2026-09-30')", 500, 15, 6)

        active_rows = f_active.result()
        ctrl_rows = f_ctrl.result()
        hold_rows = f_hold.result()
        ind_rows = f_ind.result()

    active_names: dict[str, str] = {}
    for r in active_rows:
        sc = str(r.get("SECURITY_CODE") or "").strip()
        secu = str(r.get("SECUCODE") or "")
        if sc and len(sc) == 6 and secu.endswith((".SH", ".SZ", ".BJ")):
            # Exclude pure B-shares (900xxx / 200xxx)
            if not sc.startswith(("900", "200")):
                active_names[sc] = str(r.get("SECURITY_NAME_ABBR") or "").strip()

    ind_map: dict[str, str] = {}
    for r in ind_rows:
        sc = str(r.get("SECURITY_CODE") or "").strip()
        ind = str(r.get("INDUSTRY_NAME") or "").strip()
        if sc and ind:
            ind_map[sc] = ind

    rel_info: dict[str, dict[str, Any]] = {}
    for r in ctrl_rows:
        sc = str(r.get("SECURITY_CODE") or "").strip()
        hn = str(r.get("HOLDER_NAME") or "").strip()
        if not sc or not hn:
            continue
        dt = str(r.get("END_DATE") or "")
        cur = rel_info.setdefault(sc, {})
        if not cur.get("actual_controller") or dt > cur.get("_ctrl_dt", ""):
            cur["actual_controller"] = hn
            cur["controller_ratio"] = _safe_float(r.get("HOLD_RATIO"))
            cur["_ctrl_dt"] = dt

    for r in hold_rows:
        sc = str(r.get("SECURITY_CODE") or "").strip()
        hn = str(r.get("HOLDER_NAME") or "").strip()
        if not sc or not hn:
            continue
        dt = str(r.get("END_DATE") or "")
        cur = rel_info.setdefault(sc, {})
        if not cur.get("controlling_shareholder") or dt > cur.get("_hold_dt", ""):
            cur["controlling_shareholder"] = hn
            cur["holder_ratio"] = _safe_float(r.get("HOLD_RATIO"))
            cur["_hold_dt"] = dt

    discovered: dict[str, dict[str, Any]] = {}

    # Always keep every curated flagship stock first (enriched with live ownership='central')
    for code, cmeta in curated_map.items():
        cmeta.setdefault("ownership", "central")
        cmeta.setdefault("ownership_label", "央企")
        cmeta["is_curated"] = True
        if code in active_names and active_names[code]:
            cmeta["name"] = active_names[code]
        discovered[code] = cmeta

    # Scan ALL 5,200+ active A-shares and include EVERY Central SOE & Local SOE!
    for code, name in active_names.items():
        if code in discovered:
            continue
        rel = rel_info.get(code) or {}
        ind = ind_map.get(code) or "综合实业"
        own, reg, grp = classify_soe_controller(
            rel.get("actual_controller"),
            rel.get("controlling_shareholder"),
            ind,
        )
        if not own:
            continue

        is_fin = any(k in ind for k in FIN_INDUSTRY_KEYWORDS)
        is_infra = any(k in ind for k in ("建筑", "基础建设", "房屋建设", "专业工程", "房地产"))
        is_cyc = any(k in ind for k in ("煤炭", "石油", "钢铁", "有色", "航运", "化工", "水泥", "电力", "港口", "航空"))
        is_tech = any(k in ind for k in ("半导体", "芯片", "软件", "军工", "电子", "通信设备", "计算机", "光模块", "自动化"))

        # Clean concise group label
        short_grp = (grp or rel.get("actual_controller") or ("央企集团" if own == "central" else "地方国资"))
        short_grp = short_grp.replace("国有资产监督管理委员会", "国资委").replace("股份有限公司", "").replace("有限责任公司", "").replace("有限公司", "")
        if len(short_grp) > 16:
            short_grp = short_grp[:16]

        lockup_est = 0.483
        hr = rel.get("holder_ratio") or rel.get("controller_ratio")
        if hr and 5.0 <= hr <= 90.0:
            lockup_est = round(hr / 100.0, 3)

        discovered[code] = {
            "code": code,
            "name": name,
            "group": short_grp,
            "ownership": own,
            "ownership_label": "央企" if own == "central" else "国企",
            "regulator": "mof_fin" if (own == "local" and is_fin) else (reg or "local_soe"),
            "is_fin_sector": is_fin,
            "industry": ind,
            "six_nets": _infer_six_nets(ind, name),
            "debt_line": 90 if is_fin else (75 if is_infra else 65),
            "is_cyclical": is_cyc,
            "is_infra": is_infra,
            "is_tech": is_tech,
            "doc_pool": "firewall" if is_fin else "neutral_soe",
            "lockup_fallback": lockup_est,
            "platform_tag": "",
            "note": "",
            "is_curated": False,
        }

    return list(discovered.values()), rel_info


def fetch_tencent_quotes(symbols: list[str], batch_size: int = 50, max_workers: int = 8) -> dict[str, dict[str, Any]]:
    """Fetch batch real-time / EOD quotes from qt.gtimg.cn concurrently (handles 1,500+ stocks in ~2s)."""
    chunks = [symbols[i : i + batch_size] for i in range(0, len(symbols), batch_size)]

    def _one_chunk(chunk: list[str]) -> list[tuple[str, str, dict[str, Any]]]:
        q = ",".join(tencent_symbol(c) for c in chunk)
        rows_out: list[tuple[str, str, dict[str, Any]]] = []
        try:
            raw = _http_get(f"https://qt.gtimg.cn/q={q}", timeout=10.0, retries=2).decode("gbk", errors="ignore")
        except Exception:
            return rows_out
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
            rows_out.append((key_sym, code, rec))
        return rows_out

    out: dict[str, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        for res in pool.map(_one_chunk, chunks):
            for key_sym, code, rec in res:
                out[key_sym] = rec
                if code and code not in out:
                    out[code] = rec
    return out


def fetch_china_bond_yields() -> dict[str, Any]:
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
    return {"cn10y": 1.55, "cn30y": 1.92, "date": "", "source": "中债参考基准"}


def _detect_latest_report_dates() -> tuple[str, str, str, str]:
    """Auto-detect latest majority A-share reporting period (cur_dt, prior_yoy_dt, annual_dt, label)."""
    now = datetime.now(timezone.utc)
    yr = now.year
    candidates = [
        (f"{yr}-09-30", f"{yr - 1}-09-30", f"{yr - 1}-12-31", f"{yr}三季报"),
        (f"{yr}-06-30", f"{yr - 1}-06-30", f"{yr - 1}-12-31", f"{yr}中报"),
        (f"{yr}-03-31", f"{yr - 1}-03-31", f"{yr - 1}-12-31", f"{yr}一季报"),
        (f"{yr - 1}-12-31", f"{yr - 2}-12-31", f"{yr - 1}-12-31", f"{yr - 1}年报"),
        (f"{yr - 1}-09-30", f"{yr - 2}-09-30", f"{yr - 2}-12-31", f"{yr - 1}三季报"),
    ]
    for cur_dt, prev_dt, ann_dt, lbl in candidates:
        try:
            q = urllib.parse.urlencode({
                "reportName": "RPT_F10_FINANCE_MAINFINADATA",
                "columns": "SECURITY_CODE",
                "filter": f"(REPORT_DATE='{cur_dt}')",
                "pageSize": 1,
            })
            cnt = int((json.loads(_http_get(f"{EM_F10_URL}?{q}", timeout=8.0)).get("result") or {}).get("count") or 0)
            if cnt >= 2500:
                return cur_dt, prev_dt, ann_dt, lbl
        except Exception:
            continue
    return "2026-09-30", "2025-09-30", "2025-12-31", "2026三季报"


def fetch_bulk_f10_all(
    target_codes: set[str],
    rel_info: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Fetch full 3-statement F10 + prior-year YoY + annual dividends/payout for ALL ~1,400 SOEs in ~12 seconds!"""
    cur_dt, prev_dt, ann_dt, rep_label = _detect_latest_report_dates()
    ann_yr = ann_dt[:4]

    main_cols = "SECURITY_CODE,REPORT_DATE_NAME,EPSJB,BPS,ROEJQ,ROIC,ZCFZL,MGJYXJJE,XSMLL,KCFJCXSYJLR,KCFJCXSYJLRTZ,PARENTNETPROFIT,PARENTNETPROFITTZ,TOTALOPERATEREVETZ"
    bal_cols = "SECURITY_CODE,TOTAL_ASSETS,TOTAL_LIABILITIES,TOTAL_PARENT_EQUITY,TOTAL_EQUITY,MONETARYFUNDS,TRADE_FINASSET_NOTFVTPL,TRADE_FINASSET,SHORT_LOAN,LONG_LOAN,BOND_PAYABLE,SHORT_BOND_PAYABLE,NONCURRENT_LIAB_1YEAR,LEASE_LIAB,GOODWILL,ACCOUNTS_RECE,ACCOUNTS_RECE_YOY,NOTE_ACCOUNTS_RECE,INVENTORY,INVENTORY_YOY,TOTAL_OTHER_RECE,TOTAL_OTHER_RECE_YOY,PREPAYMENT,PREPAYMENT_YOY,CIP,FIXED_ASSET"
    inc_cols = "SECURITY_CODE,TOTAL_OPERATE_INCOME,OPERATE_INCOME,SALE_EXPENSE,MANAGE_EXPENSE,RESEARCH_EXPENSE,ASSET_IMPAIRMENT_LOSS,ASSET_IMPAIRMENT_INCOME,CREDIT_IMPAIRMENT_LOSS,CREDIT_IMPAIRMENT_INCOME,FE_INTEREST_EXPENSE,FE_INTEREST_INCOME,PARENT_NETPROFIT,DEDUCT_PARENT_NETPROFIT"
    cf_cols = "SECURITY_CODE,NETCASH_OPERATE,CONSTRUCT_LONG_ASSET"
    div_cols = "SECURITY_CODE,REPORT_DATE,PRETAX_BONUS_RMB,EX_DIVIDEND_DATE,ASSIGN_PROGRESS,TOTAL_SHARES"

    with ThreadPoolExecutor(max_workers=6) as pool:
        f_m0 = pool.submit(_fetch_bulk_pages, EM_F10_URL, "RPT_F10_FINANCE_MAINFINADATA", main_cols, f"(REPORT_DATE='{cur_dt}')", 500, 18, 6)
        f_m1 = pool.submit(_fetch_bulk_pages, EM_F10_URL, "RPT_F10_FINANCE_MAINFINADATA", "SECURITY_CODE,XSMLL", f"(REPORT_DATE='{prev_dt}')", 500, 18, 6)
        f_ma = pool.submit(_fetch_bulk_pages, EM_F10_URL, "RPT_F10_FINANCE_MAINFINADATA", "SECURITY_CODE,PARENTNETPROFIT,EPSJB", f"(REPORT_DATE='{ann_dt}')", 500, 18, 6)
        f_b0 = pool.submit(_fetch_bulk_pages, EM_F10_URL, "RPT_F10_FINANCE_GBALANCE", bal_cols, f"(REPORT_DATE='{cur_dt}')", 500, 18, 6)
        f_b1 = pool.submit(_fetch_bulk_pages, EM_F10_URL, "RPT_F10_FINANCE_GBALANCE", "SECURITY_CODE,CIP", f"(REPORT_DATE='{prev_dt}')", 500, 18, 6)
        f_i0 = pool.submit(_fetch_bulk_pages, EM_F10_URL, "RPT_F10_FINANCE_GINCOME", inc_cols, f"(REPORT_DATE='{cur_dt}')", 500, 18, 6)
        f_i1 = pool.submit(_fetch_bulk_pages, EM_F10_URL, "RPT_F10_FINANCE_GINCOME", "SECURITY_CODE,TOTAL_OPERATE_INCOME,OPERATE_INCOME,SALE_EXPENSE,MANAGE_EXPENSE,RESEARCH_EXPENSE", f"(REPORT_DATE='{prev_dt}')", 500, 18, 6)
        f_c0 = pool.submit(_fetch_bulk_pages, EM_F10_URL, "RPT_F10_FINANCE_GCASHFLOW", cf_cols, f"(REPORT_DATE='{cur_dt}')", 500, 18, 6)
        f_dv = pool.submit(_fetch_bulk_pages, EM_WEB_URL, "RPT_SHAREBONUS_DET", div_cols, f"(REPORT_DATE>='{ann_yr}-01-01')", 500, 18, 6)

        m0_map = {str(r.get("SECURITY_CODE")): r for r in f_m0.result() if str(r.get("SECURITY_CODE")) in target_codes}
        m1_map = {str(r.get("SECURITY_CODE")): r for r in f_m1.result() if str(r.get("SECURITY_CODE")) in target_codes}
        ma_map = {str(r.get("SECURITY_CODE")): r for r in f_ma.result() if str(r.get("SECURITY_CODE")) in target_codes}
        b0_map = {str(r.get("SECURITY_CODE")): r for r in f_b0.result() if str(r.get("SECURITY_CODE")) in target_codes}
        b1_map = {str(r.get("SECURITY_CODE")): r for r in f_b1.result() if str(r.get("SECURITY_CODE")) in target_codes}
        i0_map = {str(r.get("SECURITY_CODE")): r for r in f_i0.result() if str(r.get("SECURITY_CODE")) in target_codes}
        i1_map = {str(r.get("SECURITY_CODE")): r for r in f_i1.result() if str(r.get("SECURITY_CODE")) in target_codes}
        c0_map = {str(r.get("SECURITY_CODE")): r for r in f_c0.result() if str(r.get("SECURITY_CODE")) in target_codes}
        div_rows = f_dv.result()

    # Group dividends by stock code
    now_utc = datetime.now(timezone.utc)
    cutoff_ex = (now_utc - timedelta(days=380)).strftime("%Y-%m-%d")
    div_agg: dict[str, dict[str, Any]] = {}
    for r in div_rows:
        sc = str(r.get("SECURITY_CODE") or "")
        if sc not in target_codes:
            continue
        if "不分配" in str(r.get("ASSIGN_PROGRESS") or ""):
            continue
        amt = _safe_float(r.get("PRETAX_BONUS_RMB"))
        if not amt or amt <= 0:
            continue
        ex_dt = str(r.get("EX_DIVIDEND_DATE") or "")[:10]
        rep_dt = str(r.get("REPORT_DATE") or "")[:10]
        ry = rep_dt[:4]
        shares = _safe_float(r.get("TOTAL_SHARES"))
        slot = div_agg.setdefault(sc, {"ttm": 0.0, "by_yr": {}, "cash_yr": {}})
        if ex_dt and ex_dt >= cutoff_ex:
            slot["ttm"] += amt
        if len(ry) == 4:
            slot["by_yr"][ry] = slot["by_yr"].get(ry, 0.0) + amt
            if shares and shares > 0:
                slot["cash_yr"][ry] = slot["cash_yr"].get(ry, 0.0) + (amt / 10.0) * shares

    fin_map: dict[str, dict[str, Any]] = {}
    debt_fields = ("SHORT_LOAN", "NONCURRENT_LIAB_1YEAR", "LONG_LOAN", "BOND_PAYABLE", "SHORT_BOND_PAYABLE", "LEASE_LIAB")
    short_fields = {"SHORT_LOAN", "NONCURRENT_LIAB_1YEAR", "SHORT_BOND_PAYABLE"}

    for sc in target_codes:
        m0 = m0_map.get(sc)
        m1 = m1_map.get(sc)
        ma = ma_map.get(sc)
        b0 = b0_map.get(sc)
        b1 = b1_map.get(sc)
        i0 = i0_map.get(sc)
        i1 = i1_map.get(sc)
        c0 = c0_map.get(sc)
        rel = rel_info.get(sc) or {}

        if not (m0 or b0 or i0 or c0):
            continue

        total_assets = _safe_float(b0.get("TOTAL_ASSETS")) if b0 else None
        total_liab = _safe_float(b0.get("TOTAL_LIABILITIES")) if b0 else None
        parent_equity = ((_safe_float(b0.get("TOTAL_PARENT_EQUITY")) if b0 else None) or (_safe_float(b0.get("TOTAL_EQUITY")) if b0 else None))
        debt_ratio = (
            (_safe_float(m0.get("ZCFZL")) if m0 else None)
            or ((total_liab / total_assets * 100.0) if (total_assets and total_liab is not None) else None)
        )
        monetary = _safe_float(b0.get("MONETARYFUNDS")) if b0 else None
        tf = ((_safe_float(b0.get("TRADE_FINASSET_NOTFVTPL")) if b0 else None) or (_safe_float(b0.get("TRADE_FINASSET")) if b0 else None) or 0.0)
        cash = (monetary + max(0.0, tf)) if monetary is not None else None

        interest_debt = 0.0
        short_debt = 0.0
        if b0:
            for k in debt_fields:
                v = _safe_float(b0.get(k))
                if v is not None and v > 0:
                    interest_debt += v
                    if k in short_fields:
                        short_debt += v
        has_debt_detail = b0 is not None
        goodwill = _safe_float(b0.get("GOODWILL")) if b0 else None
        if b0 is not None and goodwill is None:
            goodwill = 0.0

        receivables = ((_safe_float(b0.get("ACCOUNTS_RECE")) if b0 else None) or (_safe_float(b0.get("NOTE_ACCOUNTS_RECE")) if b0 else None))
        receivables_yoy = _safe_float(b0.get("ACCOUNTS_RECE_YOY")) if b0 else None
        inventory = _safe_float(b0.get("INVENTORY")) if b0 else None
        inventory_yoy = _safe_float(b0.get("INVENTORY_YOY")) if b0 else None
        other_rece = _safe_float(b0.get("TOTAL_OTHER_RECE")) if b0 else None
        other_rece_yoy = _safe_float(b0.get("TOTAL_OTHER_RECE_YOY")) if b0 else None
        prepayment = _safe_float(b0.get("PREPAYMENT")) if b0 else None
        prepayment_yoy = _safe_float(b0.get("PREPAYMENT_YOY")) if b0 else None
        cip = _safe_float(b0.get("CIP")) if b0 else None
        if b0 is not None and cip is None:
            cip = 0.0
        prev_cip = _safe_float(b1.get("CIP")) if b1 else None
        fixed_asset = _safe_float(b0.get("FIXED_ASSET")) if b0 else None

        rev = ((_safe_float(i0.get("TOTAL_OPERATE_INCOME")) if i0 else None) or (_safe_float(i0.get("OPERATE_INCOME")) if i0 else None))
        prev_rev = ((_safe_float(i1.get("TOTAL_OPERATE_INCOME")) if i1 else None) or (_safe_float(i1.get("OPERATE_INCOME")) if i1 else None))
        se = _safe_float(i0.get("SALE_EXPENSE")) if i0 else None
        me = _safe_float(i0.get("MANAGE_EXPENSE")) if i0 else None
        re_ = _safe_float(i0.get("RESEARCH_EXPENSE")) if i0 else None
        pse = _safe_float(i1.get("SALE_EXPENSE")) if i1 else None
        pme = _safe_float(i1.get("MANAGE_EXPENSE")) if i1 else None
        pre_ = _safe_float(i1.get("RESEARCH_EXPENSE")) if i1 else None

        has_opex = bool(rev and rev > 0 and (se is not None or me is not None))
        opex_ratio = (((se or 0.0) + (me or 0.0) + (re_ or 0.0)) / rev * 100.0) if has_opex else None
        sga_ratio = (((se or 0.0) + (me or 0.0)) / rev * 100.0) if has_opex else None
        rd_ratio = ((re_ / rev * 100.0) if (rev and rev > 0 and re_ is not None) else None)
        has_p_opex = bool(prev_rev and prev_rev > 0 and (pse is not None or pme is not None))
        prev_opex_ratio = (((pse or 0.0) + (pme or 0.0) + (pre_ or 0.0)) / prev_rev * 100.0) if has_p_opex else None
        prev_sga_ratio = (((pse or 0.0) + (pme or 0.0)) / prev_rev * 100.0) if has_p_opex else None

        ai = (_safe_float(i0.get("ASSET_IMPAIRMENT_LOSS")) if i0 else None) or (_safe_float(i0.get("ASSET_IMPAIRMENT_INCOME")) if i0 else None)
        ci = (_safe_float(i0.get("CREDIT_IMPAIRMENT_LOSS")) if i0 else None) or (_safe_float(i0.get("CREDIT_IMPAIRMENT_INCOME")) if i0 else None)
        impairment_loss = sum((-v if v < 0 else v) for v in (ai, ci) if v is not None) if (ai is not None or ci is not None) else None

        np_val = (_safe_float(m0.get("PARENTNETPROFIT")) if m0 else None) or (_safe_float(i0.get("PARENT_NETPROFIT")) if i0 else None)
        dp_val = (_safe_float(m0.get("KCFJCXSYJLR")) if m0 else None) or (_safe_float(i0.get("DEDUCT_PARENT_NETPROFIT")) if i0 else None)
        ocf = _safe_float(c0.get("NETCASH_OPERATE")) if c0 else None
        capex_raw = _safe_float(c0.get("CONSTRUCT_LONG_ASSET")) if c0 else None
        capex = abs(capex_raw) if capex_raw is not None else None
        fcf = (ocf - capex) if (ocf is not None and capex is not None) else None

        # Dividends & payout ratio
        ttm_dps = None
        payout_ratio = None
        payout_year = None
        da = div_agg.get(sc)
        if da:
            prior_full = da["by_yr"].get(ann_yr, 0.0)
            chosen = da["ttm"] if da["ttm"] > 0 else prior_full
            if prior_full > chosen * 1.35:
                chosen = prior_full
            if chosen > 0:
                ttm_dps = round(chosen / 10.0, 4)
            ann_prof = _safe_float(ma.get("PARENTNETPROFIT")) if ma else None
            ann_eps = _safe_float(ma.get("EPSJB")) if ma else None
            if ann_prof and ann_prof > 0:
                if da["cash_yr"].get(ann_yr, 0.0) > 0:
                    payout_ratio = round(min(200.0, (da["cash_yr"][ann_yr] / ann_prof) * 100.0), 1)
                    payout_year = ann_yr
                elif da["by_yr"].get(ann_yr, 0.0) > 0 and ann_eps and ann_eps > 0:
                    payout_ratio = round(min(200.0, ((da["by_yr"][ann_yr] / 10.0) / ann_eps) * 100.0), 1)
                    payout_year = ann_yr

        fin_map[sc] = {
            "ok": True,
            "source": "东财F10三大报表" if b0 else "东财财报中心",
            "report_label": (m0.get("REPORT_DATE_NAME") if m0 else "") or rep_label,
            "bps": _safe_float(m0.get("BPS")) if m0 else None,
            "eps": _safe_float(m0.get("EPSJB")) if m0 else None,
            "roe": _safe_float(m0.get("ROEJQ")) if m0 else None,
            "roic": _safe_float(m0.get("ROIC")) if m0 else None,
            "debt_ratio": debt_ratio,
            "ocf_ps": _safe_float(m0.get("MGJYXJJE")) if m0 else None,
            "net_profit": np_val,
            "net_profit_yi": round(np_val / 1e8, 2) if np_val is not None else None,
            "net_profit_yoy": _safe_float(m0.get("PARENTNETPROFITTZ")) if m0 else None,
            "np_yoy": _safe_float(m0.get("PARENTNETPROFITTZ")) if m0 else None,
            "rev_yoy": _safe_float(m0.get("TOTALOPERATEREVETZ")) if m0 else None,
            "deduct_profit": dp_val,
            "deduct_profit_yoy": _safe_float(m0.get("KCFJCXSYJLRTZ")) if m0 else None,
            "gross_margin": _safe_float(m0.get("XSMLL")) if m0 else None,
            "prev_gross_margin": _safe_float(m1.get("XSMLL")) if m1 else None,
            "total_assets": total_assets,
            "total_liab": total_liab,
            "parent_equity": parent_equity,
            "monetary_funds": monetary,
            "cash": cash,
            "interest_debt": interest_debt,
            "short_debt": short_debt,
            "has_debt_detail": has_debt_detail,
            "has_full_balance": b0 is not None,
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
            "ttm_dps": ttm_dps,
            "payout_ratio": payout_ratio,
            "payout_year": payout_year,
            "actual_controller": rel.get("actual_controller"),
            "controlling_shareholder": rel.get("controlling_shareholder"),
            "controller_ratio": rel.get("holder_ratio") or rel.get("controller_ratio"),
        }
    return fin_map


def fetch_bulk_buybacks(target_codes: set[str]) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """Fetch ALL A-share buyback plans since 2024-09-01 in ~7 bulk pages (2 seconds!)."""
    cols = "DIM_SCODE,SECURITYSHORTNAME,REPURPROGRESS,REPURAMOUNTLOWER,REPURAMOUNTLIMIT,REPURAMOUNT,REPURNUM,REPUROBJECTIVE,REMARK,UPDATEDATE,DIM_TRADEDATE,REPURSTARTDATE,REPURENDDATE,REPURPRICECAP"
    rows = _fetch_bulk_pages(
        EM_WEB_URL,
        "RPTA_WEB_GETHGLIST_NEW",
        cols,
        "(UPDATEDATE>='2024-09-01')",
        page_size=500,
        max_pages=10,
        max_workers=6,
        extra={"sortColumns": "UPDATEDATE", "sortTypes": "-1"},
    )
    by_code: dict[str, dict[str, Any]] = {}
    for r in rows:
        sc = str(r.get("DIM_SCODE") or "").strip()
        if sc in target_codes and sc not in by_code:
            by_code[sc] = r

    # Market-wide recent 200 cancel ratio thermometer
    recent = rows[:200]
    tot_amt = 0.0
    can_amt = 0.0
    can_cnt = 0
    for r in recent:
        amt = (_safe_float(r.get("REPURAMOUNTLIMIT")) or _safe_float(r.get("REPURAMOUNTLOWER")) or 0.0) / 1e8
        obj = str(r.get("REPUROBJECTIVE") or "")
        is_can = any(k in obj for k in ("注销", "减少注册资本")) and ("员工持股" not in obj and "股权激励" not in obj)
        tot_amt += amt
        if is_can:
            can_amt += amt
            can_cnt += 1

    market_stats = {
        "sample_count": len(recent),
        "cancel_count": can_cnt,
        "cancel_amount_yi": round(can_amt, 1),
        "total_amount_yi": round(tot_amt, 1),
        "live_cancel_ratio_pct": round((can_amt / tot_amt) * 100.0, 1) if tot_amt > 0 else None,
        "window_label": "近200份A股最新回购预案实时统计",
    }
    return by_code, market_stats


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


def fetch_relative_performance(codes: list[str], max_workers: int = 16) -> dict[str, dict[str, Any]]:
    """Compute 6M & since-2026-07-17 total-return excess vs CSI 300 + 60d volatility."""
    csi_rows = _fetch_hfq_kline("sh000300", days=160)
    if len(csi_rows) < 20:
        return {}
    csi_by_date = {d: c for d, c in csi_rows}
    csi_latest = csi_rows[-1][1]
    csi_120_idx = max(0, len(csi_rows) - 121)
    csi_120_date, csi_120_px = csi_rows[csi_120_idx]
    csi_ret_6m = ((csi_latest - csi_120_px) / csi_120_px) * 100.0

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
        by_date = {d: c for d, c in rows}
        base_6m = by_date.get(csi_120_date) or rows[max(0, len(rows) - 121)][1]
        ret_6m = ((latest - base_6m) / base_6m) * 100.0
        excess_6m = ret_6m - csi_ret_6m

        excess_0717 = None
        if csi_ret_0717 is not None:
            base_0717 = by_date.get(anchor_date)
            if base_0717 is None:
                for d, c in rows:
                    if d >= anchor_date:
                        base_0717 = c
                        break
            if base_0717 and base_0717 > 0:
                excess_0717 = round((((latest - base_0717) / base_0717) * 100.0) - csi_ret_0717, 1)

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


def fetch_priority_holders(codes: list[str], max_workers: int = 8) -> dict[str, dict[str, Any]]:
    """Fetch top-10 freeholders for priority Central SOEs (exact >=5% lockup & Chengtong/Guoxin detection)."""
    def _one(code: str) -> tuple[str, dict[str, Any]]:
        sc = secucode(code)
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
            if not rows:
                return code, {}
            latest_end = str(rows[0].get("END_DATE") or "")[:10]
            top = [r for r in rows if str(r.get("END_DATE") or "")[:10] == latest_end]
            lockup_pct = 0.0
            ct_sum = 0.0
            gx_sum = 0.0
            for r in top:
                hname = str(r.get("HOLDER_NAME") or "")
                ratio = _safe_float(r.get("FREE_HOLDNUM_RATIO")) or 0.0
                if ratio >= 5.0 and not any(k in hname for k in ("香港中央结算", "社保", "指数", "ETF", "基金")):
                    lockup_pct += ratio
                if "诚通" in hname:
                    ct_sum += ratio
                elif "国新" in hname:
                    gx_sum += ratio
            platforms: list[str] = []
            if ct_sum > 0:
                platforms.append(f"诚通持股{ct_sum:.2f}%")
            if gx_sum > 0:
                platforms.append(f"国新持股{gx_sum:.2f}%")
            out: dict[str, Any] = {}
            if lockup_pct > 0:
                out["lockup_ratio"] = round(min(0.90, lockup_pct / 100.0), 4)
            if platforms:
                out["platform_holders"] = platforms[:2]
            return code, out
        except Exception:
            return code, {}

    holders_map: dict[str, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        for code, val in pool.map(_one, codes):
            if val:
                holders_map[code] = val
    return holders_map


def fetch_stock_notices(codes: list[str], deep_monthly_mode: bool = False) -> dict[str, list[dict[str, Any]]]:
    """Fetch recent exchange announcements for priority/active-buyback SOEs in batches."""
    out: dict[str, list[dict[str, Any]]] = {c: [] for c in codes}
    page_size = 50 if deep_monthly_mode else 35
    chunks = [codes[i : i + 18] for i in range(0, len(codes), 18)]

    def _one_chunk(chunk: list[str]) -> list[tuple[str, dict[str, str]]]:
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
        res: list[tuple[str, dict[str, str]]] = []
        try:
            data = json.loads(_http_get(f"{EM_NOTICE_URL}?{q}", timeout=10.0, retries=1))
            for it in (data.get("data") or {}).get("list") or []:
                c_list = it.get("codes") or []
                if not c_list:
                    continue
                sc = str(c_list[0].get("stock_code") or "").strip()
                art_code = it.get("art_code") or ""
                url = f"https://data.eastmoney.com/notices/detail/{sc}/{art_code}.html" if art_code else ""
                res.append((sc, {
                    "date": str(it.get("notice_date") or "")[:10],
                    "title": str(it.get("title") or "").strip(),
                    "url": url,
                }))
        except Exception:
            pass
        return res

    with ThreadPoolExecutor(max_workers=8) as pool:
        for batch in pool.map(_one_chunk, chunks):
            for sc, item in batch:
                if sc in out:
                    out[sc].append(item)
    return out
