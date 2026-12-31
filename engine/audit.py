"""Institutional SOE Dividend & Safety Audit Engine.

Combines all elements from csn100a-pwa's StockAuditDrawer:
- 6 Fundamental Safety Factors (weights: 20, 20, 18, 14, 14, 14 = 100)
- 4 Financial Fraud Red Flags (any 1 triggered -> immediate veto score 0/100)
- Dynamic stock-specific WACC (live CN10Y + 60d annualized volatility Blume-shrunk beta + leverage)
- Live Dividend Yield, Annual Payout Ratio, and Spread vs 30Y China Gov Bond
- Core Supply/Demand & Business Logic + Actual Controller Penetration
- 12-Dimension Dark-Cockpit Anomaly Scanner enriched for Central SOE dividend & buyback-cancellation mechanics.
"""

from __future__ import annotations

from typing import Any


ANOMALY_SCAN_DIMENSIONS: tuple[str, ...] = (
    "跨年/当期亏损",
    "营收或扣非断崖下滑",
    "纸面盈利与非经常虚高",
    "利润与经营现金流背离",
    "毛利率大幅萎缩",
    "大额信用/资产减值",
    "短期偿债吃紧",
    "虚胖股息/超额派息陷阱",
    "3年余量FCF还本覆盖不足",
    "估值透支与防追高红灯",
    "伪回购/净稀释与履约拖延",
    "管辖与银行60bp风控防火墙",
)


def fmt_amt(v: float | None) -> str:
    if v is None:
        return "--"
    av = abs(v)
    sign = "-" if v < 0 else ""
    if av >= 1e8:
        return f"{sign}{av / 1e8:.2f}亿元"
    if av >= 1e4:
        return f"{sign}{av / 1e4:.1f}万元"
    return f"{sign}{av:.0f}元"


def fmt_pct_sign(v: float | None) -> str:
    if v is None:
        return "--"
    return f"{'+' if v >= 0 else ''}{v:.1f}%"


def build_f10_url(code: str) -> str:
    pfx = "SH" if code.startswith(("6", "9")) else ("BJ" if code.startswith(("8", "4")) else "SZ")
    return f"https://emweb.securities.eastmoney.com/pc_hsf10/pages/index.html?type=web&code={pfx}{code}#/cwfx"


def estimate_stock_wacc(
    cn10y: float,
    ann_vol_60d: float | None,
    debt_ratio: float | None,
    pb: float | None,
) -> dict[str, Any]:
    """Dynamic stock-specific WACC using live CN10Y + 60d vol Blume-shrunk beta + leverage."""
    rf = cn10y
    erp = 5.5
    tax = 0.25
    mkt_vol = 22.0

    has_vol = ann_vol_60d is not None and ann_vol_60d > 2.0
    raw_beta = (0.75 * (ann_vol_60d / mkt_vol) + 0.25) if (has_vol and ann_vol_60d is not None) else 1.0
    beta = round(max(0.65, min(1.65, raw_beta)), 2)
    ke = round(rf + beta * erp, 1)

    wd = 0.20
    debt_spread = 1.6
    weight_note = "按常规 20% 债务权重估算"
    if debt_ratio is not None and 0 <= debt_ratio < 98:
        L = debt_ratio / 100.0
        B = max(0.05, 1.0 - L)
        pb_val = pb if (pb is not None and pb > 0.2) else 1.5
        E = B * pb_val
        D = 0.55 * L
        wd = max(0.02, min(0.75, D / (E + D)))
        debt_spread = 1.2 if debt_ratio < 40 else (1.8 if debt_ratio < 65 else 2.8)
        weight_note = f"结合负债率 {debt_ratio:.1f}% 与 PB {pb_val:.1f}x 推算债务权重 {round(wd * 100)}%"

    we = 1.0 - wd
    kd_after_tax = (rf + debt_spread) * (1.0 - tax)
    wacc = round(we * ke + wd * kd_after_tax, 1)
    basis = (
        f"中债10Y {rf:.2f}% + 风险溢价 {erp}% × 波动系数β {beta}"
        f"{f'（60日年化波动 {ann_vol_60d:.1f}%）' if (has_vol and ann_vol_60d is not None) else ''}"
        f" → 股权成本 {ke:.1f}%；{weight_note}，加权估算资金成本 WACC ≈ {wacc:.1f}%。"
    )
    return {"wacc": wacc, "ke": ke, "beta": beta, "basis": basis}


def _make_anomaly(
    aid: str,
    category: str,
    severity: str,
    title: str,
    metric: str,
    evidence: str,
    action_tip: str,
) -> dict[str, str]:
    sev_labels = {"critical": "高危", "warning": "警示", "info": "关注"}
    return {
        "id": aid,
        "category": category,
        "severity": severity,
        "severity_label": sev_labels.get(severity, "关注"),
        "title": title,
        "metric": metric,
        "evidence": evidence,
        "action_tip": action_tip,
    }


def resolve_soe_business_logic(
    meta: dict[str, Any],
    fin: dict[str, Any],
    platform_tag: str,
    six_nets_map: dict[str, str],
) -> dict[str, str]:
    """Build structured 4-row Ownership + Supply/Demand + Business Model profile tailored to SOE dividend stocks."""
    reg = meta["regulator"]
    group = meta["group"]
    industry = meta["industry"]
    nets = [six_nets_map.get(n, n) for n in (meta.get("six_nets") or []) if n in six_nets_map]
    nets_str = "、".join(nets)

    actual_ctrl = (fin or {}).get("actual_controller")
    ctrl_holder = (fin or {}).get("controlling_shareholder")
    ctrl_ratio = (fin or {}).get("controller_ratio")

    reg_desc = {
        "sasac": "国务院国资委实业央企（全面适用12月29日稳市加分、负债率剔除与46号令容错免责）",
        "central_other": "中央部委/科研院所控股央企（具备国家级资产底座，关注集团协同与平台托底）",
        "local_soe": "地方国资控股上市国企（响应12月29日国资委“指导地方国资建立常态化稳市机制”部署）",
        "mof_fin": "国有金融企业（受资本充足率与金融监管约束，定位高股息红利压舱石而非减资注销主线）",
        "mof_rail": "财政部直管国铁集团（脱离国资委82家实业考核加分口径，单列红利防御观察）",
    }.get(reg, "国有控股上市主体")

    ctrl_parts: list[str] = []
    if actual_ctrl:
        ctrl_parts.append(f"实控人：{actual_ctrl}")
    if ctrl_holder and ctrl_holder != actual_ctrl:
        ratio_s = f"（持股{ctrl_ratio:.1f}%）" if ctrl_ratio else ""
        ctrl_parts.append(f"控股股东：{ctrl_holder}{ratio_s}")
    else:
        ctrl_parts.append(f"归属集团：{group}")
    if platform_tag:
        ctrl_parts.append(f"运营平台：{platform_tag}")
    ownership_summary = f"{' · '.join(ctrl_parts)}。{reg_desc}。"

    if nets_str:
        demand = f"直接卡位十五五 26 万亿「{nets_str}」主干骨架建设，叠加 2027 年密集开工验收与央企订单兜底需求。"
    elif meta.get("is_cyclical"):
        demand = f"聚焦{industry}大宗供给与宏观景气周期，需求随国内外工业资本开支与运价/资源供需错配波动。"
    elif meta.get("is_tech"):
        demand = f"受益国产替代、智算中心与新质生产力资本开支扩张，核心看订单兑现与研发转化。"
    else:
        demand = f"立足{industry}国民经济基础刚需，需求韧性强、现金流可预测度高，契合 41 万亿险资长钱配置偏好。"

    if meta.get("is_tech"):
        supply = f"央企硬科技研发链长，具备国家级科研院所底座与高壁垒工艺专利，获中国国新/诚通逆周期托底。"
    elif meta.get("is_infra"):
        supply = f"具备特级工程总包资质与千亿级项目履约壁垒，行业集中度持续向头部八大建筑央企收敛。"
    elif reg == "mof_fin":
        supply = "全国性系统重要性金融牌照壁垒极高，网点与低成本负债端构筑长期稳健分红基础。"
    elif reg == "mof_rail":
        supply = "国家级干线铁路路网独家运营特许权，自然垄断属性显著、现金回款极稳。"
    else:
        supply = f"作为{group}旗下{industry}核心上市平台，拥有资源牌照、规模效应与央企供给侧自律壁垒。"

    if meta.get("is_tech"):
        model = "高PB、高研发投入商业模式，不宜自身举债回购（会剧烈摊薄每股净资产），以诚通/国新回调承接与订单兑现为核心锚点。"
    elif meta.get("is_infra"):
        model = "垫资总包+进度结算模式，高表观负债中含大比例无息经营应付；估值拔升核心取决于地方化债回款、收现比向100%靠拢与减值见顶。"
    elif meta.get("is_cyclical"):
        model = "强周期盈利弹性与高现金回流交替，须按 5–10 年跨周期中枢重算自由现金流，确保在1.60%专项贷利率下还本安全、避免顶点高息陷阱。"
    else:
        model = "稳健经营现金流+高现金分红/破净注销双轨回报；在 PB<1.0x 与 1.60% 长期再贷款利率下可形成“合并净资产调增+BVPS/EPS增厚+正息差”三重闭环。"

    return {
        "ownership_summary": ownership_summary,
        "demand": demand,
        "supply": supply,
        "model": model,
    }


def evaluate_soe_safety_audit(
    meta: dict[str, Any],
    fin: dict[str, Any],
    price: float | None,
    ann_vol_60d: float | None,
    cn10y: float,
    cn30y: float,
    pb: float | None,
    dy_pct: float | None,
    buyback: dict[str, Any],
    fcf_cover_x: float | None,
    excess_0717_pp: float | None,
    firewall_reasons: list[str],
    platform_tag: str,
    six_nets_map: dict[str, str],
) -> dict[str, Any]:
    """Run full 6-factor + 4-fraud + dynamic WACC + 30Y spread + 12-dimension SOE anomaly audit."""
    code = meta["code"]
    ok_fin = bool(fin and fin.get("ok"))
    is_fin_sector = meta["regulator"] == "mof_fin"
    report_label = (fin or {}).get("report_label") or "2026三季报基线"

    factors: list[dict[str, Any]] = []
    frauds: list[dict[str, Any]] = []

    # ---- Factor 0 (Weight 20): 欠债不多 ----
    debt_ratio = (fin or {}).get("debt_ratio")
    debt_line = meta.get("debt_line", 65)
    if is_fin_sector:
        factors.append({
            "id": "debt_ratio",
            "title": "资本充足与杠杆",
            "short_rule": "金融高杠杆特殊口径",
            "weight": 20,
            "passed": True,
            "status": "pass",
            "badge": f"金融 · {debt_ratio:.0f}%" if debt_ratio else "金融牌照",
            "reason": f"银行/保险系经营负债业务，不适用60%工业负债率标准；重点看核心一级资本充足率与G-SIB附加资本要求。",
        })
    elif debt_ratio is not None:
        passed = debt_ratio < 60.0
        sasac_note = (
            f"（卡位国资委{debt_line}%警戒带，12月29日新政已允许考核剔除稳市专项贷负债影响）"
            if (meta["regulator"] == "sasac" and 64.0 <= debt_ratio <= 74.5)
            else ""
        )
        factors.append({
            "id": "debt_ratio",
            "title": "欠债不多",
            "short_rule": "负债率 < 60%",
            "weight": 20,
            "passed": passed,
            "status": "pass" if passed else "fail",
            "badge": f"达标 · {debt_ratio:.0f}%" if passed else f"偏高 · {debt_ratio:.0f}%",
            "reason": (
                f"资产负债率 {debt_ratio:.1f}%（低于 60% 安全线），整体债务压力可控。"
                if passed
                else f"资产负债率 {debt_ratio:.1f}%（高于 60% 安全线）{sasac_note}，需结合有息负债与现金回款综合评估。"
            ),
        })
    else:
        factors.append({
            "id": "debt_ratio",
            "title": "欠债不多",
            "short_rule": "负债率 < 60%",
            "weight": 20,
            "passed": False,
            "status": "info",
            "badge": "未披露",
            "reason": "暂未拉取到最新资产负债率数据，可点右上角东财F10复核。",
        })

    # ---- Factor 1 (Weight 20): 手里有真现金 ----
    cash = (fin or {}).get("cash")
    interest_debt = (fin or {}).get("interest_debt", 0.0) or 0.0
    has_debt_detail = bool((fin or {}).get("has_debt_detail"))
    monetary = (fin or {}).get("monetary_funds")
    total_liab = (fin or {}).get("total_liab")

    if is_fin_sector:
        factors.append({
            "id": "net_cash",
            "title": "流动性储备",
            "short_rule": "金融准备金口径",
            "weight": 20,
            "passed": True,
            "status": "pass",
            "badge": "系统重要性",
            "reason": "国有大行与央企险企受央行及金融监管总局流动性覆盖率(LCR)刚性监管。",
        })
    elif cash is not None and has_debt_detail:
        net_cash = cash - interest_debt
        passed = net_cash >= 0
        factors.append({
            "id": "net_cash",
            "title": "手里有真现金",
            "short_rule": "现金 ≥ 有息债",
            "weight": 20,
            "passed": passed,
            "status": "pass" if passed else "fail",
            "badge": "净现金" if passed else "现金不够还债",
            "reason": (
                f"货币资金及理财 {fmt_amt(cash)} ＞ 有息负债 {fmt_amt(interest_debt)}，净现金 +{fmt_amt(net_cash)}，分红与回购家底厚实。"
                if passed
                else f"货币资金及理财 {fmt_amt(cash)} ＜ 有息负债 {fmt_amt(interest_debt)}，净有息负债 {fmt_amt(abs(net_cash))}，需关注偿债与再融资节奏。"
            ),
        })
    elif monetary is not None and total_liab and total_liab > 0:
        cov = (monetary / total_liab) * 100.0
        passed = cov >= 40.0
        factors.append({
            "id": "net_cash",
            "title": "手里有真现金",
            "short_rule": "现金 ≥ 有息债",
            "weight": 20,
            "passed": passed,
            "status": "pass" if passed else "fail",
            "badge": "现金充裕" if passed else "现金偏紧",
            "reason": f"货币资金 {fmt_amt(monetary)}，覆盖总负债 {fmt_amt(total_liab)} 的 {cov:.0f}%。",
        })
    else:
        factors.append({
            "id": "net_cash",
            "title": "手里有真现金",
            "short_rule": "现金 ≥ 有息债",
            "weight": 20,
            "passed": False,
            "status": "info",
            "badge": "暂未拉到",
            "reason": "暂未获取到货币资金与有息负债明细。",
        })

    # ---- Factor 2 (Weight 18): 赚回来的是真钱 ----
    ocf = (fin or {}).get("ocf")
    capex = (fin or {}).get("capex")
    fcf = (fin or {}).get("fcf")
    if ocf is not None:
        if fcf is not None and capex is not None:
            passed = ocf > 0 and fcf >= 0
            badge = "达标" if passed else ("资本开支大" if ocf > 0 else "经营失血")
            reason = (
                f"最新报告期经营净流入 {fmt_amt(ocf)}，扣除资本开支 {fmt_amt(capex)} 后自由现金流 +{fmt_amt(fcf)}，分红与还本靠真金白银。"
                if passed
                else (
                    f"经营净流入 {fmt_amt(ocf)}，但资本开支 {fmt_amt(capex)}，自由现金流 {fmt_amt(fcf)}（重资产投入期，需警惕借债分红）。"
                    if ocf > 0
                    else f"经营现金流为负（{fmt_amt(ocf)}），主业未收回真金白银，警惕纸面利润与应收拖累！"
                )
            )
            factors.append({
                "id": "fcf",
                "title": "赚回来的是真钱",
                "short_rule": "自由现金流 ≥ 0",
                "weight": 18,
                "passed": passed,
                "status": "pass" if passed else "fail",
                "badge": badge,
                "reason": reason,
            })
        else:
            passed = ocf > 0
            factors.append({
                "id": "fcf",
                "title": "赚回来的是真钱",
                "short_rule": "自由现金流 ≥ 0",
                "weight": 18,
                "passed": passed,
                "status": "pass" if passed else "fail",
                "badge": "经营为正" if passed else "经营失血",
                "reason": f"经营现金流净流入 {fmt_amt(ocf)}。",
            })
    else:
        fb_fcf = meta.get("fcf_fallback_yi")
        if fb_fcf is not None and not is_fin_sector:
            passed = fb_fcf >= 0
            factors.append({
                "id": "fcf",
                "title": "赚回来的是真钱",
                "short_rule": "自由现金流 ≥ 0",
                "weight": 18,
                "passed": passed,
                "status": "pass" if passed else "fail",
                "badge": f"基线 {'为正' if passed else '为负'}",
                "reason": f"参考2026基线自由现金流 {fb_fcf:.1f} 亿元。",
            })
        else:
            factors.append({
                "id": "fcf",
                "title": "赚回来的是真钱",
                "short_rule": "自由现金流 ≥ 0",
                "weight": 18,
                "passed": is_fin_sector,
                "status": "pass" if is_fin_sector else "info",
                "badge": "金融口径" if is_fin_sector else "暂未拉到",
                "reason": "金融企业不以传统工业CapEx自由现金流衡量。" if is_fin_sector else "暂未获取到现金流量表。",
            })

    # ---- Factor 3 (Weight 14): 花钱有节制 ----
    opex = (fin or {}).get("opex_ratio")
    prev_opex = (fin or {}).get("prev_opex_ratio")
    sga = (fin or {}).get("sga_ratio")
    prev_sga = (fin or {}).get("prev_sga_ratio")
    rd = (fin or {}).get("rd_ratio")
    if opex is not None:
        rd_note = f"（含研发 {rd:.1f}%）" if rd is not None else ""
        if prev_opex is not None:
            delta = opex - prev_opex
            sga_delta = (sga - prev_sga) if (sga is not None and prev_sga is not None) else delta
            passed = sga_delta <= 3.0 and delta <= 5.0 and (sga if sga is not None else opex) < 45.0
            factors.append({
                "id": "opex",
                "title": "花钱有节制",
                "short_rule": "费用率稳定",
                "weight": 14,
                "passed": passed,
                "status": "pass" if passed else "fail",
                "badge": f"稳定 · {opex:.1f}%" if passed else f"偏高 · {opex:.1f}%",
                "reason": (
                    f"三项费用率 {opex:.1f}%{rd_note}，较去年同期({prev_opex:.1f}%)变动 {delta:+.1f}pp，费用管控克制。"
                    if passed
                    else f"三项费用率升至 {opex:.1f}%{rd_note}，较去年同期({prev_opex:.1f}%)变动 {delta:+.1f}pp，开销偏重。"
                ),
            })
        else:
            passed = (sga if sga is not None else opex) < 35.0
            factors.append({
                "id": "opex",
                "title": "花钱有节制",
                "short_rule": "费用率稳定",
                "weight": 14,
                "passed": passed,
                "status": "pass" if passed else "fail",
                "badge": f"达标 · {opex:.1f}%" if passed else f"偏高 · {opex:.1f}%",
                "reason": f"销售+管理+研发费用率 {opex:.1f}%{rd_note}。",
            })
    else:
        factors.append({
            "id": "opex",
            "title": "花钱有节制",
            "short_rule": "费用率稳定",
            "weight": 14,
            "passed": is_fin_sector,
            "status": "pass" if is_fin_sector else "info",
            "badge": "成本收入比" if is_fin_sector else "未披露",
            "reason": "金融企业按成本收入比考核费用效率。" if is_fin_sector else "当前财报未单列销售/管理费用明细。",
        })

    # ---- Factor 4 (Weight 14): 靠主业持续赚钱（扣非利润）----
    deduct = (fin or {}).get("deduct_profit")
    deduct_yoy = (fin or {}).get("deduct_profit_yoy")
    net_p = (fin or {}).get("net_profit")
    net_p_yoy = (fin or {}).get("net_profit_yoy")
    if deduct is not None:
        share = ((deduct / net_p) * 100.0) if (net_p is not None and net_p > 0) else None
        if deduct <= 0:
            passed, badge = False, "主业亏损"
            reason = f"扣非净利润为负（{fmt_amt(deduct)}），主营业务承压。"
        elif share is not None and share < 70.0:
            passed, badge = False, f"靠补贴 · {round(share)}%"
            reason = f"扣非净利 {fmt_amt(deduct)} 仅占归母净利({fmt_amt(net_p)})的 {round(share)}%，超三成依赖非经常性收益。"
        elif deduct_yoy is not None and deduct_yoy <= -30.0:
            passed, badge = False, f"大降 {deduct_yoy:.0f}%"
            reason = f"扣非净利润同比大幅下滑 {deduct_yoy:.1f}%（{fmt_amt(deduct)}），主业盈利承压。"
        else:
            passed = True
            badge = f"扎实 · {fmt_pct_sign(deduct_yoy)}" if deduct_yoy is not None else "主业稳健"
            reason = (
                f"扣非净利润 {fmt_amt(deduct)}"
                f"{f'（同比 {fmt_pct_sign(deduct_yoy)}）' if deduct_yoy is not None else ''}"
                f"{f'，占归母净利 {min(120, round(share))}%' if share is not None else ''}，主业造血扎实。"
            )
        factors.append({
            "id": "core_profit",
            "title": "靠主业持续赚钱",
            "short_rule": "扣非扎实无暴跌",
            "weight": 14,
            "passed": passed,
            "status": "pass" if passed else "fail",
            "badge": badge,
            "reason": reason,
        })
    else:
        factors.append({
            "id": "core_profit",
            "title": "靠主业持续赚钱",
            "short_rule": "扣非扎实无暴跌",
            "weight": 14,
            "passed": False,
            "status": "info",
            "badge": "未披露",
            "reason": "暂未获取到扣非净利润明细。",
        })

    # ---- Factor 5 (Weight 14): 家底扎实（商誉 < 15% 净资产）----
    gw = (fin or {}).get("goodwill")
    eq = (fin or {}).get("parent_equity")
    if gw is not None and eq and eq > 0:
        gw_ratio = (max(0.0, gw) / eq) * 100.0
        passed = gw_ratio < 15.0
        badge = "无商誉" if gw <= 0 else (f"安全 · {gw_ratio:.1f}%" if passed else f"偏高 · {gw_ratio:.1f}%")
        reason = (
            "账面无商誉，资产干净无减值隐患。"
            if gw <= 0
            else (
                f"商誉 {fmt_amt(gw)}，仅占归母净资产 {gw_ratio:.1f}%（低于 15% 安全线），家底扎实。"
                if passed
                else f"商誉 {fmt_amt(gw)}，占归母净资产 {gw_ratio:.1f}%（超过 15% 警戒线），警惕并购减值。"
            )
        )
        factors.append({
            "id": "goodwill",
            "title": "家底扎实",
            "short_rule": "商誉 < 15%净资产",
            "weight": 14,
            "passed": passed,
            "status": "pass" if passed else "fail",
            "badge": badge,
            "reason": reason,
        })
    else:
        factors.append({
            "id": "goodwill",
            "title": "家底扎实",
            "short_rule": "商誉 < 15%净资产",
            "weight": 14,
            "passed": True if (ok_fin and (fin or {}).get("has_full_balance")) else False,
            "status": "pass" if (ok_fin and (fin or {}).get("has_full_balance")) else "info",
            "badge": "无商誉" if (ok_fin and (fin or {}).get("has_full_balance")) else "暂未拉到",
            "reason": "最新完整资产负债表未列示商誉，资产结构干净。" if (ok_fin and (fin or {}).get("has_full_balance")) else "暂未获取到商誉明细。",
        })

    # =========================================================================
    # 4 Financial Fraud Red Flags (一票否决)
    # =========================================================================
    ta = (fin or {}).get("total_assets")

    # Fraud 0: 存贷双高
    if not is_fin_sector and monetary is not None and ta and ta > 0 and has_debt_detail:
        cash_pct = (monetary / ta) * 100.0
        debt_pct = (interest_debt / ta) * 100.0
        ie = (fin or {}).get("interest_expense")
        ii = (fin or {}).get("interest_income")
        int_bad = (ie > (ii * 1.5)) if (ie is not None and ie > 0 and ii is not None) else True
        trig = cash_pct >= 25.0 and debt_pct >= 20.0 and int_bad
        frauds.append({
            "id": "cash_debt_high",
            "title": "账面有大钱还借高息债",
            "label": "存贷双高",
            "triggered": trig,
            "status": "red" if trig else "safe",
            "badge": "触发红灯" if trig else "安全",
            "reason": (
                f"货币资金 {fmt_amt(monetary)}（占总资产 {cash_pct:.1f}%），同时背负 {fmt_amt(interest_debt)} 有息债（占 {debt_pct:.1f}%），警惕现金受限或大股东资金归集！"
                if trig
                else f"货币资金占总资产 {cash_pct:.1f}%，有息负债占 {debt_pct:.1f}%，未见存贷双高异常。"
            ),
        })
    else:
        frauds.append({
            "id": "cash_debt_high",
            "title": "账面有大钱还借高息债",
            "label": "存贷双高",
            "triggered": False,
            "status": "safe" if is_fin_sector else "info",
            "badge": "金融不适用" if is_fin_sector else "未披露",
            "reason": "银行/保险业资产负债结构特殊，不适用工业存贷双高指标。" if is_fin_sector else "暂未获取到货币资金与有息负债完整明细。",
        })

    # Fraud 1: 应收/存货暴增 (> 营收增速 1.5倍)
    rev_yoy = (fin or {}).get("rev_yoy")
    rec = (fin or {}).get("receivables")
    rec_yoy = (fin or {}).get("receivables_yoy")
    inv = (fin or {}).get("inventory")
    inv_yoy = (fin or {}).get("inventory_yoy")
    if not is_fin_sector and rev_yoy is not None and (rec_yoy is not None or inv_yoy is not None):
        bads: list[str] = []
        for lbl, amt, yoy in (("应收账款", rec, rec_yoy), ("存货", inv, inv_yoy)):
            if yoy is None:
                continue
            material = (amt / ta >= 0.05) if (ta and ta > 0 and amt is not None) else True
            fast = yoy > 15.0 and ((yoy > max(rev_yoy * 1.5, rev_yoy + 15.0)) if rev_yoy > 0 else yoy > 20.0)
            if material and fast:
                bads.append(f"{lbl}同比 {fmt_pct_sign(yoy)}（{fmt_amt(amt)}）")
        trig = len(bads) > 0
        frauds.append({
            "id": "rece_inv_surge",
            "title": "欠条/库存跑赢营收1.5倍",
            "label": "应收/存货暴增",
            "triggered": trig,
            "status": "red" if trig else "safe",
            "badge": "触发红灯" if trig else "安全",
            "reason": (
                f"营收同比 {fmt_pct_sign(rev_yoy)}，但{'、'.join(bads)}大幅跑赢营收（超1.5倍警戒线），警惕赊销压货或回款恶化！"
                if trig
                else f"营收同比 {fmt_pct_sign(rev_yoy)}"
                f"{f'，应收同比 {fmt_pct_sign(rec_yoy)}' if rec_yoy is not None else ''}"
                f"{f'，存货同比 {fmt_pct_sign(inv_yoy)}' if inv_yoy is not None else ''}，未见赊销压货异常。"
            ),
        })
    else:
        frauds.append({
            "id": "rece_inv_surge",
            "title": "欠条/库存跑赢营收1.5倍",
            "label": "应收/存货暴增",
            "triggered": False,
            "status": "safe" if is_fin_sector else "info",
            "badge": "金融不适用" if is_fin_sector else "未披露",
            "reason": "金融企业重点关注不良贷款率与拨备覆盖率。" if is_fin_sector else "暂缺去年同期应收/存货同比数据。",
        })

    # Fraud 2: 其他应收或预付款异常
    or_amt = (fin or {}).get("other_rece")
    pp_amt = (fin or {}).get("prepayment")
    or_yoy = (fin or {}).get("other_rece_yoy")
    pp_yoy = (fin or {}).get("prepayment_yoy")
    if not is_fin_sector and ta and ta > 0 and (or_amt is not None or pp_amt is not None):
        o_v = max(0.0, or_amt or 0.0)
        p_v = max(0.0, pp_amt or 0.0)
        combo_pct = ((o_v + p_v) / ta) * 100.0
        or_surge = or_yoy is not None and or_yoy > 80.0 and (o_v / ta >= 0.03)
        pp_surge = pp_yoy is not None and pp_yoy > 80.0 and (p_v / ta >= 0.03)
        trig = combo_pct >= 10.0 or or_surge or pp_surge
        frauds.append({
            "id": "other_rece_surge",
            "title": "其他应收或预付款暴增",
            "label": "其他应收异常",
            "triggered": trig,
            "status": "red" if trig else "safe",
            "badge": "触发红灯" if trig else "安全",
            "reason": (
                f"其他应收({fmt_amt(o_v)}) + 预付款({fmt_amt(p_v)}) 占总资产 {combo_pct:.1f}%，警惕关联占资或资金体外循环！"
                if trig
                else f"其他应收 {fmt_amt(o_v)}、预付款 {fmt_amt(p_v)}，合计仅占总资产 {combo_pct:.1f}%，无异常。"
            ),
        })
    else:
        frauds.append({
            "id": "other_rece_surge",
            "title": "其他应收或预付款暴增",
            "label": "其他应收异常",
            "triggered": False,
            "status": "safe" if (is_fin_sector or (ok_fin and (fin or {}).get("has_full_balance"))) else "info",
            "badge": "安全" if (is_fin_sector or (ok_fin and (fin or {}).get("has_full_balance"))) else "未披露",
            "reason": "资产负债表未见大额异常其他应收或预付款项。",
        })

    # Fraud 3: 在建工程长期不转固
    cip = (fin or {}).get("cip")
    prev_cip = (fin or {}).get("prev_cip")
    fa = (fin or {}).get("fixed_asset")
    if not is_fin_sector and ta and ta > 0 and (cip is not None or fa is not None):
        c_v = max(0.0, cip or 0.0)
        f_v = max(0.0, fa or 0.0)
        cip_to_a = (c_v / ta) * 100.0
        cip_to_fa = (c_v / f_v * 100.0) if f_v > 0 else (999.0 if c_v > 0 else 0.0)
        stagnant = (c_v >= prev_cip * 0.9) if (prev_cip is not None and prev_cip > 0) else True
        trig = (cip_to_a >= 10.0 and cip_to_fa >= 40.0 and stagnant) or (cip_to_a >= 15.0 and cip_to_fa >= 80.0)
        frauds.append({
            "id": "cip_stagnant",
            "title": "在建工程长期不转固",
            "label": "在建工程不转固",
            "triggered": trig,
            "status": "red" if trig else "safe",
            "badge": "触发红灯" if trig else "安全",
            "reason": (
                f"在建工程 {fmt_amt(c_v)}（占总资产 {cip_to_a:.1f}%、相当于固定资产 {min(999, round(cip_to_fa))}%），警惕拖延折旧虚增利润！"
                if trig
                else f"在建工程 {fmt_amt(c_v)}（占总资产 {cip_to_a:.1f}%），固定资产 {fmt_amt(f_v)}，未见长期不转固异常。"
            ),
        })
    else:
        frauds.append({
            "id": "cip_stagnant",
            "title": "在建工程长期不转固",
            "label": "在建工程不转固",
            "triggered": False,
            "status": "safe" if is_fin_sector else "info",
            "badge": "金融不适用" if is_fin_sector else "未披露",
            "reason": "金融企业无大型工业在建工程。" if is_fin_sector else "财报未单列在建工程科目。",
        })

    # ---- Dynamic WACC & Annualized ROIC/ROE Spread ----
    wacc_info = estimate_stock_wacc(cn10y, ann_vol_60d, debt_ratio, pb)
    wacc = wacc_info["wacc"]
    roic_raw = (fin or {}).get("roic")
    roe_raw = (fin or {}).get("roe")
    # Eastmoney Q1/H1/Q3 ROIC/ROE are cumulative period figures; annualize to match annualized WACC
    ann_mult = 1.0
    ann_tag = ""
    if "一季报" in report_label:
        ann_mult, ann_tag = 4.0, "年化"
    elif "中报" in report_label:
        ann_mult, ann_tag = 2.0, "年化"
    elif "三季报" in report_label:
        ann_mult, ann_tag = 4.0 / 3.0, "年化"

    if roic_raw is not None and roic_raw != 0:
        ret_rate = round(roic_raw * ann_mult, 1)
        ret_source = f"{ann_tag}ROIC"
    elif roe_raw is not None and roe_raw != 0:
        ret_rate = round(roe_raw * ann_mult, 1)
        ret_source = f"{ann_tag}ROE"
    else:
        ret_rate = None
        ret_source = None
    roic_spread = round(ret_rate - wacc, 1) if ret_rate is not None else None

    # ---- Dividend Yield vs 30Y Gov Bond Spread & Annual Payout Ratio ----
    payout_ratio = (fin or {}).get("payout_ratio")
    payout_year = (fin or {}).get("payout_year")
    spread_30y = round(dy_pct - cn30y, 2) if dy_pct is not None else None
    if spread_30y is None:
        spread_30y_label = "暂缺股息"
    elif spread_30y >= 1.5:
        spread_30y_label = "高股息安全垫厚"
    elif spread_30y > 0:
        spread_30y_label = "跑赢30Y国债"
    elif spread_30y > -1.0:
        spread_30y_label = "略低于30Y国债"
    else:
        spread_30y_label = "偏成长低息"

    # ---- 12-Dimension Dark-Cockpit Anomaly Scanner (csn100a + SOE Dividend Enrichment) ----
    anomalies: list[dict[str, str]] = []

    # 1. Firewall / Jurisdiction
    if firewall_reasons:
        anomalies.append(_make_anomaly(
            "firewall", "管辖与风控防火墙", "critical",
            "触发国资委管辖/银行60bp风控隔离",
            "非实业考核池",
            "；".join(firewall_reasons),
            "金融行与国铁集团按纯红利防御对待，切忌按国资委回购注销逻辑博弈；亏损微盘遭商行60bp风控严拒，严禁抄底。",
        ))

    # 2. Current / Annual Loss
    if (net_p is not None and net_p < 0) or (deduct is not None and deduct < 0):
        anomalies.append(_make_anomaly(
            "loss", "盈利警报", "critical",
            "当期归母或扣非净利润陷入亏损",
            f"归母 {fmt_amt(net_p)}",
            f"{report_label}归母净利 {fmt_amt(net_p)}，扣非净利 {fmt_amt(deduct)}，盈利底盘受损。",
            "亏损央企在商行约60bp薄利差约束下极难获真金专项贷，务必等待主业扭亏拐点。",
        ))

    # 3. Earnings Cliff
    if net_p is not None and net_p > 0:
        if (rev_yoy is not None and rev_yoy <= -15.0) and ((net_p_yoy is not None and net_p_yoy <= -35.0) or (deduct_yoy is not None and deduct_yoy <= -40.0)):
            anomalies.append(_make_anomaly(
                "earnings_cliff", "业绩失速", "critical",
                "营收与利润双双断崖下滑",
                f"营收{rev_yoy:.0f}% · 净利{fmt_pct_sign(net_p_yoy)}",
                f"{report_label}营收同比 {fmt_pct_sign(rev_yoy)}，归母净利同比 {fmt_pct_sign(net_p_yoy)}，需求与盈利同步收缩。",
                "量价齐跌期切忌因表观低PB急于补仓，需等待单季营收与毛利企稳。",
            ))
        elif (net_p_yoy is not None and net_p_yoy <= -45.0) or (deduct_yoy is not None and deduct_yoy <= -50.0):
            anomalies.append(_make_anomaly(
                "earnings_cliff", "业绩失速", "warning",
                "盈利同比近乎腰斩",
                f"净利 {fmt_pct_sign(net_p_yoy)}",
                f"{report_label}归母净利同比 {fmt_pct_sign(net_p_yoy)}、扣非同比 {fmt_pct_sign(deduct_yoy)}，需重估动态股息持续性。",
                "盈利大幅下滑将直接压缩次年现金分红池，勿拿历史高股息率线性外推。",
            ))

    # 4. Paper Profit (Non-recurring profit dependency)
    if net_p and net_p > 0 and deduct is not None and (deduct / net_p) < 0.65:
        anomalies.append(_make_anomaly(
            "paper_profit", "盈利成色", "warning",
            "扣非净利远低于归母（非经常损益偏高）",
            f"扣非占比 {round((deduct / net_p) * 100)}%",
            f"{report_label}扣非净利 {fmt_amt(deduct)} 仅占归母净利({fmt_amt(net_p)})的 {round((deduct / net_p) * 100)}%。",
            "剔除政府补助或资产处置后真实盈利偏弱，评估股息保障时须以扣非净利为锚。",
        ))

    # 5. Profit vs Cash Flow Divergence
    if not is_fin_sector and net_p and net_p > 0 and ocf is not None and ocf < 0:
        anomalies.append(_make_anomaly(
            "cash_diverge", "现金流背离", "critical" if meta.get("is_infra") else "warning",
            "账面盈利但经营现金流净流出",
            f"OCF {fmt_amt(ocf)}",
            f"{report_label}归母净利 {fmt_amt(net_p)}，但经营活动现金流净额为 {fmt_amt(ocf)}，收现质量承压。",
            "建筑基建与工程类央企须紧盯地方化债清欠回款与收现比是否向100%靠拢。",
        ))

    # 6. Gross Margin Contraction
    gm = (fin or {}).get("gross_margin")
    prev_gm = (fin or {}).get("prev_gross_margin")
    if gm is not None and prev_gm is not None and (gm - prev_gm) <= -4.0:
        anomalies.append(_make_anomaly(
            "margin_drop", "盈利能力", "warning",
            "毛利率同比显著萎缩",
            f"{gm:.1f}% ({gm - prev_gm:+.1f}pp)",
            f"{report_label}毛利率降至 {gm:.1f}%，较去年同期({prev_gm:.1f}%)收缩 {abs(gm - prev_gm):.1f} 个百分点。",
            "核查是否为行业价格战或周期下行导致，等待毛利率止跌。",
        ))

    # 7. Heavy Credit / Asset Impairment (skip banks/insurers where loan-loss provisions are routine operations)
    imp = (fin or {}).get("impairment_loss")
    if not is_fin_sector and imp is not None and imp > 0 and net_p and net_p > 0 and (imp / net_p) >= 0.30:
        anomalies.append(_make_anomaly(
            "impairment", "减值拖累", "warning",
            "信用与资产减值吞噬超三成利润",
            f"减值占净利 {round((imp / net_p) * 100)}%",
            f"{report_label}计提资产及信用减值损失 {fmt_amt(imp)}，相当于归母净利的 {round((imp / net_p) * 100)}%。",
            "重点核查应收账款账龄结构与存货跌价，谨防年报季大额计提击穿净资产。",
        ))

    # 8. Short-term Debt Liquidity Pressure
    short_debt = (fin or {}).get("short_debt")
    if not is_fin_sector and cash is not None and short_debt and short_debt > 0 and (cash / short_debt) < 0.85:
        anomalies.append(_make_anomaly(
            "short_debt", "短债压力", "warning",
            "账面现金不足以覆盖短期有息债",
            f"现短比 {cash / short_debt:.2f}x",
            f"货币资金及理财 {fmt_amt(cash)} 低于短期有息负债 {fmt_amt(short_debt)}（覆盖率 {cash / short_debt:.2f}x）。",
            "短期再融资依赖度偏高，优先关注低息再贷款展期与经营回款改善。",
        ))

    # 9. SOE Dividend Enrichment: Hollow High-Yield / Payout > 100% / Cyclical Peak Dividend Trap
    if payout_ratio is not None and payout_ratio > 100.0:
        anomalies.append(_make_anomaly(
            "payout_over100", "红利成色陷阱", "warning",
            "年度分红率超100%（超额派息）",
            f"分红率 {payout_ratio:.0f}%",
            f"{payout_year or '最新'}年度现金分红超过当年归母净利润（{payout_ratio:.1f}%），需确认是否动用留存现金或借债派息。",
            "红利央企需区分“充沛净现金回馈”与“透支家底硬分红”，重点交叉核验自由现金流。",
        ))
    elif meta.get("is_cyclical") and dy_pct is not None and dy_pct >= 6.5:
        anomalies.append(_make_anomaly(
            "cyclical_yield_trap", "周期股息陷阱", "info",
            "强周期高表观股息（忌线性外推）",
            f"表观股息 {dy_pct:.1f}%",
            f"强周期{meta['industry']}在景气高位常呈现超高表观股息率，一旦运价或大宗价格回落将同步压缩派息与还本能力。",
            "务必展开下方「滑块压测」将周期 FCF 乘数调至 0.5x–0.7x 检验低谷期还本安全性。",
        ))

    # 10. SOE Enrichment: 3-Year FCF Loan Repayment Cover < 1.0x
    if not firewall_reasons and fcf_cover_x is not None and fcf_cover_x < 1.0:
        anomalies.append(_make_anomaly(
            "fcf_cover_low", "专项贷还本红灯", "critical" if fcf_cover_x < 0 else "warning",
            "跨周期3年余量FCF不足覆盖贷款本金",
            f"还本覆盖 {fcf_cover_x:.2f}x",
            f"按跨周期中枢FCF扣除年度现金分红后，3年余量仅覆盖假定专项贷本金的 {fcf_cover_x:.2f} 倍（安全门槛 ≥1.0x）。",
            "防“借新债发股息”与周期反噬，严控举债回购预期。",
        ))

    # 11. SOE Enrichment: Valuation Overheated (PB > 1.2x & Excess > 30pp)
    if pb is not None and pb > 1.20 and excess_0717_pp is not None and excess_0717_pp > 30.0:
        anomalies.append(_make_anomaly(
            "overheated", "防追高透支红灯", "warning",
            "估值跨过1.2x且区间超额透支",
            f"PB {pb:.2f}x · +{excess_0717_pp:.0f}pp",
            f"PB 已升至 {pb:.2f}x 且相对沪深300超额达 +{excess_0717_pp:.1f}pp，继续举债回购将开始净摊薄每股净资产。",
            "忌借政策消息追高接盘，已持仓宜按SOP阶梯止盈并轮动回PB<0.85x破净高息标的。",
        ))

    # 12. SOE Enrichment: Dilution / Incentive Buyback / Stalled Plan
    if buyback.get("dilution_flags") or buyback.get("is_stalled"):
        reasons = list(buyback.get("dilution_flags") or [])
        if buyback.get("is_stalled"):
            reasons.append(f"时间过半({buyback.get('time_elapsed_pct')}%)但实买进度仅 {buyback.get('progress_pct') or 0}%")
        anomalies.append(_make_anomaly(
            "buyback_trap", "回购防伪警示", "critical" if buyback.get("dilution_flags") else "warning",
            "检测到净稀释或履约拖延信号",
            "防伪红黄牌",
            "；".join(reasons),
            "严格执行“看全注销、不看激励；看真金实买、不看口号”，触发净稀释一票否决。",
        ))

    # ---- Final Audit Score & 1-Second Verdict (exact parity with csn100a-pwa) ----
    raw_score = sum(f["weight"] for f in factors if f["passed"])
    pass_count = sum(1 for f in factors if f["passed"])
    missed = [f["title"] for f in factors if not f["passed"]]
    triggered_frauds = [f["label"] for f in frauds if f["triggered"]]
    red_count = len(triggered_frauds)

    if red_count > 0:
        final_score = 0
        level = "danger"
        verdict_pill = "触发造假红灯 · 一票否决"
        verdict_title = "存在财务排雷红灯，严禁向下补仓"
        verdict_advice = f"触发红灯（{'、'.join(triggered_frauds)}）。无论破净多便宜都应先核实公告与财报细节，绝不盲目抄底。"
    elif firewall_reasons:
        final_score = raw_score
        level = "danger"
        verdict_pill = "防火墙隔离 · 非实业稳市池"
        verdict_title = "触发监管管辖或银行60bp风控隔离"
        verdict_advice = f"{firewall_reasons[0]}。财务体检得分 {raw_score}/100，仅供参考对照，不混入国资委回购注销事件池。"
    elif raw_score < 70 or (roic_spread is not None and roic_spread <= -0.3):
        final_score = raw_score
        level = "warning"
        verdict_pill = "体检偏弱 · 谨慎看待"
        verdict_title = "基本面或赚钱效率未过安全线"
        miss_note = f"（未达标：{'、'.join(missed)}）" if missed else ""
        sp_note = f"，且{ret_source}跑输估算资金成本" if (roic_spread is not None and roic_spread <= -0.3) else ""
        verdict_advice = f"得分 {raw_score}/100{miss_note}{sp_note}。建议结合负债红线剔除或行业盈利拐点右侧观察，不宜越跌越补。"
    elif roic_spread is not None and roic_spread < 0.3:
        final_score = raw_score
        level = "warning"
        verdict_pill = "基本面尚可 · 回报打平"
        verdict_title = "财报稳健但赚钱效率仅与成本打平"
        verdict_advice = f"得分 {raw_score}/100，无造假红灯，但{ret_source}与资金成本基本打平（{roic_spread:+.1f}%），严守破净与正息差安全边际。"
    else:
        final_score = raw_score
        level = "safe"
        verdict_pill = "安全过关 · 质地扎实"
        verdict_title = "基本面六要素达标且无造假红灯"
        sp_str = f"，赚钱效率跑赢资金成本 +{roic_spread:.1f}%" if roic_spread is not None else ""
        verdict_advice = f"得分 {raw_score}/100{sp_str}，财报健康无红灯，具备央企红利长期跟踪与分批配置底气。"

    business = resolve_soe_business_logic(meta, fin, platform_tag, six_nets_map)

    return {
        "source": (fin or {}).get("source") or "东财F10三大报表",
        "report_label": report_label,
        "f10_url": build_f10_url(code),
        "score": final_score,
        "raw_score": raw_score,
        "level": level,
        "verdict_pill": verdict_pill,
        "verdict_title": verdict_title,
        "verdict_advice": verdict_advice,
        "pass_count": pass_count,
        "red_count": red_count,
        "payout_ratio": payout_ratio,
        "payout_year": payout_year,
        "cn30y_yield": round(cn30y, 2),
        "spread_30y": spread_30y,
        "spread_30y_label": spread_30y_label,
        "roic": ret_rate,
        "roic_source": ret_source,
        "wacc": wacc,
        "roic_spread": roic_spread,
        "wacc_basis": wacc_info["basis"],
        "factors": factors,
        "frauds": frauds,
        "anomalies": anomalies,
        "anomaly_scan_dimensions": list(ANOMALY_SCAN_DIMENSIONS),
        "business": business,
    }
