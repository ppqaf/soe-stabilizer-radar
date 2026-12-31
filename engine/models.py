"""Quantitative financial models, 6-stage announcement state machine, dynamic pool router,
and 3-red-light risk radar strictly implementing the SASAC 2026-12-29 framework.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import re
from typing import Any


TERMINAL_LOAN_RATE_PCT = 1.60
AFTER_TAX_LOAN_RATE_PCT = 1.20
DEFAULT_BUYBACK_FRAC = 0.05
DEFAULT_LOCKUP_RATIO = 0.483


def calc_cas33_capital_reserve_pct(pb: float | None) -> float | None:
    """CAS 33 Art. 47: Parent buying minority stake below book adjusts consolidated capital reserve.

    Per 1 RMB invested: ΔCapitalReserve / Invested = (1 - PB) / PB.
    Check against doc Section 1.2 table:
      PB=0.42 -> +138.1%
      PB=0.75 -> +33.3%
      PB=0.85 -> +17.6%
      PB=1.00 -> 0.0%
      PB=1.39 -> -28.1%
      PB=6.15 -> -83.7%
    """
    if pb is None or pb <= 0:
        return None
    return round(((1.0 - pb) / pb) * 100.0, 1)


def calc_debt_buyback_impact(
    pb: float | None,
    pe: float | None,
    dy_pct: float | None,
    buyback_frac: float = DEFAULT_BUYBACK_FRAC,
    loan_rate_pct: float = TERMINAL_LOAN_RATE_PCT,
    tax_rate: float = 0.25,
) -> dict[str, float | None]:
    """Compute ΔBVPS%, ΔEPS% (pre-tax & after-tax), positive spread (bp), and ΔROE (bp)
    for a debt-funded cancellation buyback of fraction `buyback_frac` of total shares.
    """
    if buyback_frac <= 0 or buyback_frac >= 0.95:
        return {
            "delta_bvps_pct": None,
            "delta_eps_pretax_pct": None,
            "delta_eps_aftertax_pct": None,
            "spread_bp": None,
            "delta_roe_bp": None,
        }

    r_pre = loan_rate_pct / 100.0
    r_post = r_pre * (1.0 - tax_rate)

    delta_bvps_pct: float | None = None
    if pb is not None and pb > 0:
        delta_bvps_pct = round((buyback_frac * (1.0 - pb) / (1.0 - buyback_frac)) * 100.0, 2)

    delta_eps_pre: float | None = None
    delta_eps_post: float | None = None
    if pe is not None and pe > 0:
        delta_eps_pre = round((buyback_frac * (1.0 - pe * r_pre) / (1.0 - buyback_frac)) * 100.0, 2)
        delta_eps_post = round((buyback_frac * (1.0 - pe * r_post) / (1.0 - buyback_frac)) * 100.0, 2)

    spread_bp: float | None = None
    if dy_pct is not None:
        spread_bp = round((dy_pct - loan_rate_pct) * 100.0)

    delta_roe_bp: float | None = None
    if pb is not None and pb > 0 and pe is not None and pe > 0:
        roe0 = pb / pe
        denom_bv = 1.0 - buyback_frac * pb
        if denom_bv > 0.05:
            roe1 = (roe0 - buyback_frac * pb * r_pre) / denom_bv
            delta_roe_bp = round((roe1 - roe0) * 10000.0)

    return {
        "delta_bvps_pct": delta_bvps_pct,
        "delta_eps_pretax_pct": delta_eps_pre,
        "delta_eps_aftertax_pct": delta_eps_post,
        "spread_bp": spread_bp,
        "delta_roe_bp": delta_roe_bp,
    }


def calc_free_float_support_pct(
    min_amount_yi: float | None,
    total_mcap_yi: float | None,
    lockup_ratio: float | None = None,
) -> float | None:
    """True free-float chip support = min_amount / (total_mcap * (1 - lockup_ratio)) * 100."""
    if not min_amount_yi or min_amount_yi <= 0 or not total_mcap_yi or total_mcap_yi <= 0:
        return None
    lr = lockup_ratio if (lockup_ratio is not None and 0.0 <= lockup_ratio < 0.95) else DEFAULT_LOCKUP_RATIO
    true_float = total_mcap_yi * (1.0 - lr)
    if true_float <= 0:
        return None
    return round((min_amount_yi / true_float) * 100.0, 2)


def calc_net_share_change_pct(
    cancel_pct: float = 0.0,
    placement_pct: float = 0.0,
    cb_pct: float = 0.0,
    esop_pct: float = 0.0,
) -> float:
    """Net share change audit: (ΔN_placement + ΔN_cb + ΔN_esop - ΔN_cancel) / N0 * 100.
    Must be < 0 for genuine share reduction.
    """
    return round(placement_pct + cb_pct + esop_pct - cancel_pct, 2)


def calc_fcf_repayment_cover(
    mid_fcf_yi: float | None,
    annual_div_yi: float | None,
    loan_principal_yi: float | None,
) -> float | None:
    """3-year post-dividend residual FCF coverage of special loan principal.

    Formula: 3 * (mid_fcf - annual_div) / loan_principal >= 1.0x
    """
    if mid_fcf_yi is None or loan_principal_yi is None or loan_principal_yi <= 0:
        return None
    div = annual_div_yi or 0.0
    return round((3.0 * (mid_fcf_yi - div)) / loan_principal_yi, 2)


def classify_announcement_text(text: str) -> dict[str, Any]:
    """NLP + Regex extractor for CNINFO/Eastmoney announcements & 3-second Verifier.

    Identifies:
    - stage (1..6)
    - purpose: 'cancel' | 'incentive' | 'convert_or_stabilize' | 'unknown'
    - min_amount_yi, max_amount_yi (in 亿元)
    - loan_type: 'formal_contract' | 'commitment_letter' | 'self_funded' | 'unknown'
    - dilution_flags: list of detected dilution traps (定增/可转债/员工持股/折价激励)
    """
    t = (text or "").strip()
    if not t:
        return {
            "stage": 0,
            "stage_label": "无活跃计划",
            "purpose": "unknown",
            "purpose_label": "未明确",
            "min_amount_yi": None,
            "max_amount_yi": None,
            "loan_type": "unknown",
            "dilution_flags": [],
        }

    # Purpose detection (exclude routine forfeited-ESOP cancellation from market-buyback incentive trap)
    is_forfeited_esop_cancel = bool(re.search(r"(限制性股票.*回购注销|回购注销.*限制性股票|股权激励.*回购注销)", t))
    has_cancel = bool(re.search(r"(全部注销|予以注销|减少注册资本|注销并减少|注销已回购|依法注销)", t))
    has_incentive = (not is_forfeited_esop_cancel) and bool(re.search(r"(用于员工持股|用于股权激励|员工持股计划|股权激励计划|实施股权激励)", t))
    has_cb_or_stab = bool(re.search(r"(可转债|转换公司债券|维护公司价值及股东权益|护盘|出售)", t))

    if has_cancel and not has_incentive:
        purpose = "cancel"
        purpose_label = "全注销减资"
    elif has_incentive and has_cancel:
        purpose = "mixed"
        purpose_label = "部分注销+激励"
    elif has_incentive:
        purpose = "incentive"
        purpose_label = "员工激励(非注销)"
    elif has_cb_or_stab:
        purpose = "convert_or_stabilize"
        purpose_label = "转债/护盘(待确认注销)"
    else:
        purpose = "unknown"
        purpose_label = "用途未锁定注销"

    # Dilution flags (only flag genuine equity expansion or incentive-funded market buybacks)
    dilution_flags: list[str] = []
    if re.search(r"(向特定对象发行.*预案|非公开发行.*预案|定增预案|配股预案|向特定对象发行股票募集)", t):
        dilution_flags.append("同步定增/配股扩容风险")
    if re.search(r"(向不特定对象发行可转换公司债券|发行可转债预案)", t):
        dilution_flags.append("可转债潜在股本稀释")
    if has_incentive and re.search(r"(回购|员工持股计划.*草案)", t):
        dilution_flags.append("回购留作员工激励/持股计划")
    if re.search(r"(变更回购股份用途|更改回购用途)", t):
        dilution_flags.append("变更回购用途警示")

    # Loan type detection
    if re.search(r"(借款合同|专项贷款合同|授信协议|专户划款|已放款|提款|回购专用证券账户)", t):
        loan_type = "formal_contract"
    elif re.search(r"(贷款承诺函|贷款意向|授信承诺函|专项贷款承诺)", t):
        loan_type = "commitment_letter"
    elif re.search(r"(自有资金)", t):
        loan_type = "self_funded"
    else:
        loan_type = "unknown"

    # Stage detection (6 -> 1 priority)
    if re.search(r"(注销实施完成|完成注销|已办理完毕.*注销|注销完成|减少注册资本.*完成|通知债权人)", t):
        stage = 6
    elif re.search(r"(实施结果|回购完成|增持完成|实施完毕|届满暨实施结果)", t):
        stage = 5
    elif re.search(r"(首次回购|首次增持|回购进展|增持进展|比例达到|每增加1%|已累计回购|已累计增持)", t):
        stage = 4
    elif loan_type == "formal_contract":
        stage = 3
    elif re.search(r"(回购股份方案|回购预案|增持计划|贷款承诺函|股东大会.*回购|董事会.*回购方案)", t):
        stage = 2
    elif re.search(r"(提议回购|估值提升计划|市值管理制度|倡议|拟推动)", t):
        stage = 1
    else:
        stage = 2 if re.search(r"(回购|增持)", t) else 0

    stage_labels = {
        0: "无活跃计划",
        1: "1级·口头表态",
        2: "2级·宽泛预案",
        3: "3级·正式签约提款",
        4: "4级·场内实买推进",
        5: "5级·折价足额买完",
        6: "6级·工商注销闭环★",
    }

    # Amount range extraction (亿元 / 万元)
    min_yi: float | None = None
    max_yi: float | None = None

    m_range_yi = re.search(
        r"(?:不低于|拟(?:回购|增持)[^0-9]{0,12})?(\d+(?:\.\d+)?)\s*(?:亿元)?\s*(?:至|~|-|—|–|到)\s*(\d+(?:\.\d+)?)\s*亿元",
        t,
    )
    if m_range_yi:
        a, b = float(m_range_yi.group(1)), float(m_range_yi.group(2))
        min_yi, max_yi = min(a, b), max(a, b)
    else:
        m_low_yi = re.search(r"不低于(?:人民币)?\s*(\d+(?:\.\d+)?)\s*亿元", t)
        m_high_yi = re.search(r"不超过(?:人民币)?\s*(\d+(?:\.\d+)?)\s*亿元", t)
        m_low_wan = re.search(r"不低于(?:人民币)?\s*(\d+(?:\.\d+)?)\s*万元", t)
        m_high_wan = re.search(r"不超过(?:人民币)?\s*(\d+(?:\.\d+)?)\s*万元", t)
        if m_low_yi:
            min_yi = float(m_low_yi.group(1))
        elif m_low_wan:
            min_yi = round(float(m_low_wan.group(1)) / 10000.0, 4)
        if m_high_yi:
            max_yi = float(m_high_yi.group(1))
        elif m_high_wan:
            max_yi = round(float(m_high_wan.group(1)) / 10000.0, 4)

    return {
        "stage": stage,
        "stage_label": stage_labels.get(stage, "无活跃计划"),
        "purpose": purpose,
        "purpose_label": purpose_label,
        "min_amount_yi": round(min_yi, 3) if min_yi is not None else None,
        "max_amount_yi": round(max_yi, 3) if max_yi is not None else None,
        "loan_type": loan_type,
        "dilution_flags": dilution_flags,
    }


from .audit import evaluate_soe_safety_audit


def evaluate_stock(
    meta: dict[str, Any],
    quote: dict[str, Any] | None,
    fin: dict[str, Any] | None,
    buyback: dict[str, Any] | None,
    notices: list[dict[str, Any]] | None,
    kline_perf: dict[str, Any] | None,
    holders_info: dict[str, Any] | None,
    cn10y: float = 1.55,
    cn30y: float = 1.92,
    six_nets_map: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Combine L1-L5 data into a unified stock evaluation record with dynamic pool routing,
    3-red-light radar, 6-stage buyback state machine, and CAS 33/debt-buyback metrics.
    """
    code = meta["code"]
    name = (quote or {}).get("name") or meta["name"]
    regulator = meta["regulator"]
    ownership = meta.get("ownership") or ("local" if regulator == "local_soe" else "central")
    ownership_label = meta.get("ownership_label") or ("央企" if ownership == "central" else "国企")
    is_industrial_soe = regulator in ("sasac", "central_other", "local_soe") and not meta.get("is_fin_sector")

    price = (quote or {}).get("price")
    prev_close = (quote or {}).get("prev_close")
    chg_pct = (quote or {}).get("chg_pct")
    pb_q = (quote or {}).get("pb")
    pe_q = (quote or {}).get("pe")
    total_mcap_yi = (quote or {}).get("total_mcap_yi")
    float_mcap_yi = (quote or {}).get("float_mcap_yi")
    trade_date = (quote or {}).get("trade_date") or ""

    # F10 financials
    bps = (fin or {}).get("bps")
    pb = pb_q if (pb_q is not None and pb_q > 0) else (round(price / bps, 2) if (price and bps and bps > 0) else None)
    is_below_nav = bool(pb is not None and 0 < pb < 1.0)
    pe = pe_q if (pe_q is not None and pe_q != 0) else None
    debt_ratio = (fin or {}).get("debt_ratio")
    roe = (fin or {}).get("roe")
    rev_yoy = (fin or {}).get("rev_yoy")
    np_yoy = (fin or {}).get("np_yoy")
    net_profit_yi = (fin or {}).get("net_profit_yi")
    report_label = (fin or {}).get("report_label") or "2026三季报基线"
    is_loss = bool((net_profit_yi is not None and net_profit_yi < 0) or (pe is not None and pe < 0))
    is_st = "ST" in name.upper() or "*ST" in name.upper()
    is_par_alert = price is not None and price < 1.15

    # Dividend yield
    dps = (fin or {}).get("ttm_dps")
    dy_pct: float | None = None
    if dps is not None and dps > 0 and price and price > 0:
        dy_pct = round((dps / price) * 100.0, 2)

    # Free cash flow & OCF: prefer curated fallback if provided, else real F10 cashflow converted to 亿元
    live_fcf_yuan = (fin or {}).get("fcf")
    live_ocf_yuan = (fin or {}).get("ocf")
    fcf_yi = meta.get("fcf_fallback_yi")
    if fcf_yi is None and live_fcf_yuan is not None:
        fcf_yi = round(live_fcf_yuan / 1e8, 2)
    ocf_yi = meta.get("ocf_fallback_yi")
    if ocf_yi is None and live_ocf_yuan is not None:
        ocf_yi = round(live_ocf_yuan / 1e8, 2)
    cyc_fcf_mid_yi = meta.get("cyc_fcf_mid_yi")
    if cyc_fcf_mid_yi is None:
        cyc_fcf_mid_yi = fcf_yi

    # Lockup ratio & platform holdings (诚通 / 国新)
    lockup_ratio = (holders_info or {}).get("lockup_ratio")
    if lockup_ratio is None or lockup_ratio <= 0.05:
        lockup_ratio = meta.get("lockup_fallback", DEFAULT_LOCKUP_RATIO)
    platform_holders = (holders_info or {}).get("platform_holders") or []
    platform_tag = " · ".join(platform_holders) if platform_holders else (meta.get("platform_tag") or "")

    # Excess return vs CSI 300
    excess_6m_pp = (kline_perf or {}).get("excess_6m_pp")
    excess_since_0717_pp = (kline_perf or {}).get("excess_0717_pp")
    ret_6m_pct = (kline_perf or {}).get("ret_6m_pct")
    drawdown_high_pct = (kline_perf or {}).get("drawdown_120d_pct")

    # Core quantitative formulas (Section 1.2 & 3.2)
    cas33_pct = calc_cas33_capital_reserve_pct(pb)
    impact_5pct = calc_debt_buyback_impact(pb=pb, pe=pe, dy_pct=dy_pct, buyback_frac=0.05)
    spread_bp = impact_5pct["spread_bp"]
    vs_cn10y_bp = round((dy_pct - cn10y) * 100.0) if dy_pct is not None else None

    # 6-stage buyback state machine fusion (Eastmoney Buyback table + Live Notices)
    stage_info = _build_buyback_stage(meta, buyback, notices or [], price, total_mcap_yi, lockup_ratio)

    # 3-year FCF repayment stress test (using active plan lower/loan or default 2% mcap loan benchmark)
    loan_bench_yi = stage_info.get("min_amount_yi") or (round(total_mcap_yi * 0.02, 2) if total_mcap_yi else None)
    annual_div_yi = round((total_mcap_yi or 0.0) * ((dy_pct or 0.0) / 100.0), 2) if total_mcap_yi else 0.0
    fcf_for_stress = cyc_fcf_mid_yi if meta.get("is_cyclical") else fcf_yi
    fcf_cover_x = calc_fcf_repayment_cover(fcf_for_stress, annual_div_yi, loan_bench_yi)

    # --- Firewall & Red-Light Radar ---
    firewall_reasons: list[str] = []
    if regulator == "mof_fin" or meta.get("is_fin_sector"):
        if ownership == "central":
            firewall_reasons.append("财政部/中央汇金金融央企：不受国资委稳市加分与负债率剔除约束，受核心一级资本补充制约难减资注销")
        else:
            firewall_reasons.append("地方国有金融企业：银行/券商/保险受资本充足率约束，不适用实业减资注销稳市逻辑")
    elif regulator == "mof_rail":
        firewall_reasons.append("财政部直管国铁集团：不在国资委82家实业央企稳市考核加分口径内，禁混入国资委事件驱动池")
    if is_st:
        firewall_reasons.append("风险警示(*ST)标的：触发商业银行60bp薄利差信贷风控硬熔断")
    if is_par_alert:
        firewall_reasons.append(f"股价({price:.2f}元)逼近1元面值退市警报带，国央企身份绝非免死金牌")
    if is_industrial_soe and is_loss and (fcf_yi is not None and fcf_yi < 0):
        firewall_reasons.append("业绩亏损且自由现金流为负：商业银行60bp薄利差(弱资质PD上限0.11%)倾向严拒授信")

    red_lights: list[dict[str, str]] = []
    # Red light 1: Cash flow repayment / infra distress
    if is_industrial_soe and not firewall_reasons:
        if fcf_cover_x is not None and fcf_cover_x < 1.0 and (meta.get("is_cyclical") or meta.get("is_infra") or (fcf_yi is not None and fcf_yi < 0)):
            red_lights.append({
                "type": "cashflow",
                "label": "现流还本红灯",
                "detail": f"跨周期3年分红后余量FCF覆盖率仅 {fcf_cover_x:.2f}x (<1.0x)，防借新债发股息或现金流反噬",
            })
        elif meta.get("is_infra") and fcf_yi is not None and fcf_yi < 0:
            red_lights.append({
                "type": "cashflow",
                "label": "基建现流警示",
                "detail": f"高杠杆基建自由现金流承压({fcf_yi:.1f}亿)，须待年报核验化债回款与收现比修复",
            })

    # Red light 2: Net dilution veto
    if stage_info["dilution_flags"]:
        red_lights.append({
            "type": "dilution",
            "label": "净稀释否决红灯",
            "detail": "；".join(stage_info["dilution_flags"]),
        })

    # Red light 3: Valuation overheated
    eff_excess = excess_since_0717_pp if excess_since_0717_pp is not None else excess_6m_pp
    if pb is not None and pb > 1.20 and eff_excess is not None and eff_excess > 30.0:
        red_lights.append({
            "type": "overheated",
            "label": "估值透支红灯",
            "detail": f"PB已升至 {pb:.2f}x (>1.2x) 且区间相对沪深300超额 +{eff_excess:.1f}pp (>30pp)，举债回购开始净摊薄BVPS",
        })

    # --- Dynamic 6-Pool + Firewall Router ---
    pool_id = _route_pool(
        meta=meta,
        pb=pb,
        pe=pe,
        dy_pct=dy_pct,
        debt_ratio=debt_ratio,
        fcf_yi=fcf_yi,
        is_loss=is_loss,
        firewall_reasons=firewall_reasons,
        red_lights=red_lights,
        eff_excess=eff_excess,
        drawdown_high_pct=drawdown_high_pct,
    )

    # Triage traffic light ('green' | 'amber' | 'red' | 'gray')
    verdict = _compute_verdict(
        pool_id=pool_id,
        firewall_reasons=firewall_reasons,
        red_lights=red_lights,
        pb=pb,
        spread_bp=spread_bp,
        stage=stage_info["stage"],
        purpose=stage_info["purpose"],
        support_pct=stage_info["free_float_support_pct"],
        is_stalled=stage_info["is_stalled"],
    )

    # Composite quality score (0-100) for objective sorting within pools
    score = _compute_score(
        pool_id=pool_id,
        pb=pb,
        spread_bp=spread_bp,
        fcf_cover_x=fcf_cover_x,
        stage=stage_info["stage"],
        purpose=stage_info["purpose"],
        support_pct=stage_info["free_float_support_pct"],
        red_lights=red_lights,
        firewall_reasons=firewall_reasons,
        is_stalled=stage_info["is_stalled"],
    )

    # Full csn100a-parity + SOE-dividend enriched safety audit
    audit = evaluate_soe_safety_audit(
        meta=meta,
        fin=fin or {},
        price=price,
        ann_vol_60d=(kline_perf or {}).get("ann_vol_60d"),
        cn10y=cn10y,
        cn30y=cn30y,
        pb=pb,
        dy_pct=dy_pct,
        buyback=stage_info,
        fcf_cover_x=fcf_cover_x,
        excess_0717_pp=eff_excess,
        firewall_reasons=firewall_reasons,
        platform_tag=platform_tag,
        six_nets_map=six_nets_map or {},
    )

    # Data freshness tags
    freshness = {
        "quote": "eod" if trade_date else "baseline",
        "financial": "quarterly" if (fin and fin.get("report_label")) else "baseline",
        "announcement": "live_scan" if (notices is not None) else "baseline",
    }

    return {
        "code": code,
        "name": name,
        "group": meta["group"],
        "ownership": ownership,
        "ownership_label": ownership_label,
        "regulator": regulator,
        "industry": meta["industry"],
        "six_nets": meta.get("six_nets") or [],
        "debt_line": meta.get("debt_line", 65),
        "is_cyclical": bool(meta.get("is_cyclical")),
        "is_infra": bool(meta.get("is_infra")),
        "is_tech": bool(meta.get("is_tech")),
        "is_curated": bool(meta.get("is_curated")),
        "is_below_nav": is_below_nav,
        "pool_id": pool_id,
        "doc_pool": meta.get("doc_pool"),
        "pool_migrated_from_doc": pool_id != meta.get("doc_pool"),
        "verdict": verdict,
        "score": score,
        "price": price,
        "prev_close": prev_close,
        "chg_pct": chg_pct,
        "trade_date": trade_date,
        "pb": pb,
        "pe": pe,
        "bps": round(bps, 2) if bps else None,
        "dy_pct": dy_pct,
        "dps": round(dps, 3) if dps else None,
        "total_mcap_yi": round(total_mcap_yi, 1) if total_mcap_yi else None,
        "float_mcap_yi": round(float_mcap_yi, 1) if float_mcap_yi else None,
        "lockup_ratio": round(lockup_ratio, 3),
        "true_float_mcap_yi": round(total_mcap_yi * (1.0 - lockup_ratio), 1) if total_mcap_yi else None,
        "debt_ratio": round(debt_ratio, 2) if debt_ratio is not None else None,
        "roe": round(roe, 2) if roe is not None else None,
        "rev_yoy": round(rev_yoy, 1) if rev_yoy is not None else None,
        "np_yoy": round(np_yoy, 1) if np_yoy is not None else None,
        "net_profit_yi": round(net_profit_yi, 2) if net_profit_yi is not None else None,
        "report_label": report_label,
        "is_loss": is_loss,
        "fcf_yi": fcf_yi,
        "ocf_yi": ocf_yi,
        "cyc_fcf_mid_yi": cyc_fcf_mid_yi,
        "annual_div_yi": annual_div_yi,
        "fcf_cover_x": fcf_cover_x,
        "cas33_pct": cas33_pct,
        "spread_bp": spread_bp,
        "vs_cn10y_bp": vs_cn10y_bp,
        "delta_bvps_5pct": impact_5pct["delta_bvps_pct"],
        "delta_eps_pre_5pct": impact_5pct["delta_eps_pretax_pct"],
        "delta_eps_post_5pct": impact_5pct["delta_eps_aftertax_pct"],
        "delta_roe_bp_5pct": impact_5pct["delta_roe_bp"],
        "ret_6m_pct": ret_6m_pct,
        "excess_6m_pp": excess_6m_pp,
        "excess_0717_pp": excess_since_0717_pp,
        "drawdown_120d_pct": drawdown_high_pct,
        "platform_tag": platform_tag,
        "buyback": stage_info,
        "red_lights": red_lights,
        "firewall_reasons": firewall_reasons,
        "note": meta.get("note", ""),
        "freshness": freshness,
        "audit": audit,
    }


def _build_buyback_stage(
    meta: dict[str, Any],
    buyback: dict[str, Any] | None,
    notices: list[dict[str, Any]],
    price: float | None,
    total_mcap_yi: float | None,
    lockup_ratio: float,
) -> dict[str, Any]:
    """Fuse Eastmoney RPTA_WEB_GETHGLIST_NEW record + recent exchange announcements into 6-stage state."""
    stage = 0
    stage_label = "暂未披露新预案"
    purpose = "unknown"
    purpose_label = "待观察"
    min_yi: float | None = None
    max_yi: float | None = None
    actual_yi: float | None = None
    actual_shares_wan: float | None = None
    avg_buy_price: float | None = None
    price_cap: float | None = None
    start_date = ""
    end_date = ""
    update_date = ""
    loan_type = "unknown"
    dilution_flags: list[str] = []
    recent_titles: list[dict[str, str]] = []

    # 1. Inspect Eastmoney buyback table record
    if buyback:
        prog = str(buyback.get("REPURPROGRESS") or "")
        obj = str(buyback.get("REPUROBJECTIVE") or "")
        remark = str(buyback.get("REMARK") or "")
        combined = f"{obj} {remark}"
        parsed_bb = classify_announcement_text(combined)
        purpose = parsed_bb["purpose"]
        purpose_label = parsed_bb["purpose_label"]
        dilution_flags.extend(parsed_bb["dilution_flags"])

        low_yuan = buyback.get("REPURAMOUNTLOWER")
        cap_yuan = buyback.get("REPURAMOUNTLIMIT")
        act_yuan = buyback.get("REPURAMOUNT")
        act_num = buyback.get("REPURNUM")
        if low_yuan and float(low_yuan) > 0:
            min_yi = round(float(low_yuan) / 1e8, 3)
        if cap_yuan and float(cap_yuan) > 0:
            max_yi = round(float(cap_yuan) / 1e8, 3)
        if act_yuan and float(act_yuan) > 0:
            actual_yi = round(float(act_yuan) / 1e8, 3)
        if act_num and float(act_num) > 0:
            actual_shares_wan = round(float(act_num) / 1e4, 2)
        if act_yuan and act_num and float(act_num) > 0 and float(act_yuan) > 0:
            avg_buy_price = round(float(act_yuan) / float(act_num), 2)
        if buyback.get("REPURPRICECAP") and float(buyback["REPURPRICECAP"]) > 0:
            price_cap = round(float(buyback["REPURPRICECAP"]), 2)
        start_date = str(buyback.get("REPURSTARTDATE") or buyback.get("DIM_TRADEDATE") or "")[:10]
        end_date = str(buyback.get("REPURENDDATE") or "")[:10]
        update_date = str(buyback.get("UPDATEDATE") or buyback.get("DIM_TRADEDATE") or "")[:10]

        # Map Eastmoney REPURPROGRESS to 6-stage state machine
        # 001=董事会预案, 002=股东大会通过, 003=停止实施, 004=实施中, 005/006=完成实施
        if prog in ("005", "006"):
            stage = 6 if purpose == "cancel" else 5
        elif prog == "004" or (actual_yi and actual_yi > 0):
            stage = 4
        elif prog in ("001", "002"):
            stage = 2
        elif prog == "003":
            stage = 1

    # 2. Scan live exchange announcements (upgrade stage or catch dilution/增持/借款合同)
    best_notice_stage = 0
    for n in notices[:8]:
        title = n.get("title") or ""
        dt = n.get("date") or ""
        url = n.get("url") or ""
        if re.search(r"(回购|增持|注销|减资|贷款承诺|借款合同|市值管理|估值提升|定增|向特定对象发行|可转债|员工持股|股权激励)", title):
            recent_titles.append({"date": dt, "title": title, "url": url})
            p = classify_announcement_text(title)
            if p["stage"] > best_notice_stage:
                best_notice_stage = p["stage"]
            if p["purpose"] == "cancel" and purpose in ("unknown", "convert_or_stabilize"):
                purpose = "cancel"
                purpose_label = "全注销减资"
            if p["loan_type"] == "formal_contract":
                loan_type = "formal_contract"
            elif p["loan_type"] == "commitment_letter" and loan_type == "unknown":
                loan_type = "commitment_letter"
            for fl in p["dilution_flags"]:
                if fl not in dilution_flags:
                    dilution_flags.append(fl)
            if not update_date and dt:
                update_date = dt

    if best_notice_stage > stage:
        stage = best_notice_stage

    stage_labels = {
        0: "暂未披露新预案",
        1: "1级·口头表态",
        2: "2级·宽泛预案",
        3: "3级·正式签约提款",
        4: "4级·场内实买推进",
        5: "5级·折价足额买完",
        6: "6级·工商注销闭环★",
    }
    stage_label = stage_labels.get(stage, "暂未披露新预案")

    # Derived metrics
    support_pct = calc_free_float_support_pct(min_yi, total_mcap_yi, lockup_ratio)
    progress_pct: float | None = None
    if actual_yi is not None and min_yi and min_yi > 0:
        progress_pct = round(min(250.0, (actual_yi / min_yi) * 100.0), 1)
    elif stage >= 5:
        progress_pct = 100.0

    # Time elapsed check (Section 5.2: 时间过半实买不足25%标黄)
    time_elapsed_pct: float | None = None
    is_stalled = False
    if start_date and end_date and stage in (2, 3, 4):
        try:
            from datetime import date
            d0 = date.fromisoformat(start_date)
            d1 = date.fromisoformat(end_date)
            today = date.today()
            total_days = max(1, (d1 - d0).days)
            elapsed_days = max(0, (today - d0).days)
            time_elapsed_pct = round(min(100.0, (elapsed_days / total_days) * 100.0), 1)
            if time_elapsed_pct >= 50.0 and (progress_pct is None or progress_pct < 25.0):
                is_stalled = True
        except Exception:
            pass

    # Price premium vs average buyback cost (Section 3.1 Stage 4)
    price_vs_avg_pct: float | None = None
    if price and avg_buy_price and avg_buy_price > 0:
        price_vs_avg_pct = round(((price - avg_buy_price) / avg_buy_price) * 100.0, 1)

    return {
        "stage": stage,
        "stage_label": stage_label,
        "purpose": purpose,
        "purpose_label": purpose_label,
        "min_amount_yi": min_yi,
        "max_amount_yi": max_yi,
        "actual_amount_yi": actual_yi,
        "actual_shares_wan": actual_shares_wan,
        "avg_buy_price": avg_buy_price,
        "price_vs_avg_pct": price_vs_avg_pct,
        "price_cap": price_cap,
        "free_float_support_pct": support_pct,
        "progress_pct": progress_pct,
        "time_elapsed_pct": time_elapsed_pct,
        "is_stalled": is_stalled,
        "loan_type": loan_type,
        "start_date": start_date,
        "end_date": end_date,
        "update_date": update_date,
        "dilution_flags": dilution_flags,
        "recent_notices": recent_titles[:4],
    }


def _route_pool(
    meta: dict[str, Any],
    pb: float | None,
    pe: float | None,
    dy_pct: float | None,
    debt_ratio: float | None,
    fcf_yi: float | None,
    is_loss: bool,
    firewall_reasons: list[str],
    red_lights: list[dict[str, str]],
    eff_excess: float | None,
    drawdown_high_pct: float | None,
) -> str:
    """Dynamically route stock into one of the 6 pools + firewall, honoring live crossings."""
    if firewall_reasons:
        return "firewall"

    # Overheated check (Section 2.4 & 5.3: PB > 1.2x AND excess > 30pp)
    if any(rl["type"] == "overheated" for rl in red_lights):
        return "overheated"

    # Dual B: Hard-tech chain leaders backed by Chengtong / Guoxin (high PB)
    if meta.get("is_tech") and (pb is None or pb >= 2.2 or meta.get("doc_pool") == "dual_tech"):
        return "dual_tech"

    # Dual A: Deep-破净 high-leverage infrastructure
    if meta.get("is_infra") and ((debt_ratio is not None and debt_ratio >= 72.0) or meta.get("doc_pool") == "dual_infra"):
        return "dual_infra"

    # Redline Unlock: Debt ratio in 63%–74% critical band OR cyclical low PE / deep drawdown
    if debt_ratio is not None and 64.0 <= debt_ratio <= 74.5 and not meta.get("is_infra"):
        if meta.get("doc_pool") == "redline_unlock" or (pb is not None and pb < 1.35):
            return "redline_unlock"
    if meta.get("is_cyclical") and meta.get("doc_pool") == "redline_unlock":
        if pe is None or (0 < pe <= 16.0) or (pb is not None and pb < 1.15):
            return "redline_unlock"
    if meta.get("is_cyclical") and pe is not None and 4.0 <= pe <= 11.5 and (drawdown_high_pct is not None and drawdown_high_pct <= -15.0):
        return "redline_unlock"

    # Core Benefit: SASAC industrial + PB < 1.0 + positive FCF + solid dividend spread
    if pb is not None and pb < 1.0 and not is_loss and (fcf_yi is None or fcf_yi > 0):
        if (dy_pct is not None and dy_pct >= 2.6) or meta.get("doc_pool") == "core_benefit":
            return "core_benefit"

    # Preserve overheated doc hint when PB still elevated (>1.25x)
    if meta.get("doc_pool") == "overheated" and pb is not None and pb >= 1.25:
        return "overheated"

    return "neutral_soe"


def _compute_verdict(
    pool_id: str,
    firewall_reasons: list[str],
    red_lights: list[dict[str, str]],
    pb: float | None,
    spread_bp: float | None,
    stage: int,
    purpose: str,
    support_pct: float | None,
    is_stalled: bool,
) -> dict[str, str]:
    if firewall_reasons or pool_id == "firewall":
        return {"level": "red", "label": "防火墙隔离", "action": "禁入实业事件池"}
    if any(rl["type"] == "dilution" for rl in red_lights):
        return {"level": "red", "label": "净稀释否决", "action": "警惕伪市值管理"}
    if any(rl["type"] == "overheated" for rl in red_lights) or pool_id == "overheated":
        return {"level": "amber", "label": "防追高止盈", "action": "忌追高·阶梯兑现"}
    if pool_id == "dual_tech":
        return {"level": "blue", "label": "平台回调锚", "action": "不看自身回购·跟国新诚通"}
    if pool_id == "dual_infra":
        return {"level": "amber", "label": "高杠杆观察", "action": "等化债回款与收现比验证"}

    # Actionable green light: PB < 1.0, strong positive spread, Stage 3-6 real action & no red lights
    if not red_lights and pb is not None and pb < 1.0 and (spread_bp is not None and spread_bp >= 180):
        if stage in (3, 4, 5, 6) and purpose in ("cancel", "unknown") and not is_stalled:
            return {"level": "green", "label": "3-6级真进场", "action": "三重共振·成本区可跟踪"}
        return {"level": "green", "label": "高成色备选", "action": "破净高息·等3级签约确认"}

    if red_lights:
        return {"level": "amber", "label": red_lights[0]["label"], "action": "压测现金流后审慎评估"}
    if is_stalled:
        return {"level": "amber", "label": "履约拖延黄牌", "action": "时间过半实买不足25%"}

    return {"level": "gray", "label": "中性跟踪", "action": "监听跨池迁移信号"}


def _compute_score(
    pool_id: str,
    pb: float | None,
    spread_bp: float | None,
    fcf_cover_x: float | None,
    stage: int,
    purpose: str,
    support_pct: float | None,
    red_lights: list[dict[str, str]],
    firewall_reasons: list[str],
    is_stalled: bool,
) -> int:
    if firewall_reasons or pool_id == "firewall":
        return 10
    score = 50.0
    if pb is not None:
        if pb < 0.75:
            score += 18
        elif pb < 1.0:
            score += 14
        elif pb < 1.2:
            score += 3
        elif pb > 2.5:
            score -= 12
    if spread_bp is not None:
        if spread_bp >= 300:
            score += 16
        elif spread_bp >= 200:
            score += 12
        elif spread_bp >= 100:
            score += 6
        elif spread_bp < 0:
            score -= 12
    if stage >= 4 and purpose == "cancel":
        score += 14
    elif stage >= 3:
        score += 9
    elif stage == 2 and purpose == "cancel":
        score += 4
    if support_pct is not None and support_pct >= 1.5:
        score += 6
    if fcf_cover_x is not None:
        if fcf_cover_x >= 2.0:
            score += 5
        elif fcf_cover_x < 1.0:
            score -= 12
    if is_stalled:
        score -= 10
    score -= 14 * len(red_lights)
    return int(max(5, min(99, round(score))))
