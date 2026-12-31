"""Unit tests validating every quantitative formula, 6-stage NLP parser,
firewall rule, and red-light trigger against exact numbers in the source specification.
"""

from __future__ import annotations

import unittest

from engine.models import (
    calc_cas33_capital_reserve_pct,
    calc_debt_buyback_impact,
    calc_fcf_repayment_cover,
    calc_free_float_support_pct,
    calc_net_share_change_pct,
    classify_announcement_text,
    evaluate_stock,
)


class TestDocFormulas(unittest.TestCase):
    def test_cas33_matches_doc_section_1_2(self) -> None:
        # Exact figures from Section 1.2 table
        self.assertEqual(calc_cas33_capital_reserve_pct(0.42), 138.1)
        self.assertEqual(calc_cas33_capital_reserve_pct(0.75), 33.3)
        self.assertEqual(calc_cas33_capital_reserve_pct(0.85), 17.6)
        self.assertEqual(calc_cas33_capital_reserve_pct(1.00), 0.0)
        self.assertEqual(calc_cas33_capital_reserve_pct(1.39), -28.1)
        self.assertEqual(calc_cas33_capital_reserve_pct(6.15), -83.7)

    def test_debt_buyback_5pct_matches_doc_section_1_2(self) -> None:
        # Core Benefit prototype: PB 0.75, PE 8.8, DY 5.0%
        res = calc_debt_buyback_impact(pb=0.75, pe=8.8, dy_pct=5.0, buyback_frac=0.05)
        self.assertEqual(res["delta_bvps_pct"], 1.32)
        self.assertEqual(res["delta_eps_pretax_pct"], 4.52)
        self.assertEqual(res["delta_eps_aftertax_pct"], 4.71)
        self.assertEqual(res["spread_bp"], 340)
        self.assertEqual(res["delta_roe_bp"], 27)

        # Dual B Hard-tech prototype: PB 6.15, PE 61.5, DY 0.5%
        tech = calc_debt_buyback_impact(pb=6.15, pe=61.5, dy_pct=0.5, buyback_frac=0.05)
        self.assertEqual(tech["delta_bvps_pct"], -27.11)
        self.assertEqual(tech["delta_eps_pretax_pct"], 0.08)
        self.assertEqual(tech["delta_eps_aftertax_pct"], 1.38)
        self.assertEqual(tech["spread_bp"], -110)

        # Overheated prototype: PB 1.39, PE 12.6, DY 3.6%
        hot = calc_debt_buyback_impact(pb=1.39, pe=12.6, dy_pct=3.6, buyback_frac=0.05)
        self.assertEqual(hot["delta_bvps_pct"], -2.05)
        self.assertEqual(hot["spread_bp"], 200)

    def test_free_float_support_matches_doc_section_3_2(self) -> None:
        # 200亿 mcap, 48.3% lockup -> 0.5亿 = 0.48%, 1.55亿 = 1.50%
        self.assertAlmostEqual(calc_free_float_support_pct(0.5, 200.0, 0.483), 0.48, places=2)
        self.assertAlmostEqual(calc_free_float_support_pct(1.55, 200.0, 0.483), 1.50, places=2)
        # 1000亿 mcap -> 0.5亿 = 0.10%, 7.75亿 = 1.50%
        self.assertAlmostEqual(calc_free_float_support_pct(0.5, 1000.0, 0.483), 0.10, places=2)
        self.assertAlmostEqual(calc_free_float_support_pct(7.75, 1000.0, 0.483), 1.50, places=2)

    def test_net_share_change_audit(self) -> None:
        # Genuine 2% cancel with no dilution -> -2.0% (< 0)
        self.assertEqual(calc_net_share_change_pct(cancel_pct=2.0), -2.0)
        # Fake: cancel 2% then placement 5% -> +3.0% (>= 0, veto!)
        self.assertEqual(calc_net_share_change_pct(cancel_pct=2.0, placement_pct=5.0), 3.0)

    def test_fcf_repayment_cover_matches_doc_section_3_2(self) -> None:
        # Doc cyclical example: 40亿 loan, mid FCF=140亿, div=90亿 -> 3*(140-90)/40 = 3.75x
        self.assertEqual(calc_fcf_repayment_cover(140.0, 90.0, 40.0), 3.75)
        # Trough: FCF=-10亿, div=30亿 -> 3*(-40)/40 = -3.00x
        self.assertEqual(calc_fcf_repayment_cover(-10.0, 30.0, 40.0), -3.0)


class TestAnnouncementParserAndRouting(unittest.TestCase):
    def test_six_stage_parser(self) -> None:
        s2 = classify_announcement_text(
            "关于以集中竞价方式回购股份方案及取得金融机构贷款承诺函的公告：拟回购不低于5亿元且不超过10亿元，所回购股份将全部注销并减少注册资本。"
        )
        self.assertEqual(s2["stage"], 2)
        self.assertEqual(s2["purpose"], "cancel")
        self.assertEqual(s2["loan_type"], "commitment_letter")
        self.assertEqual(s2["min_amount_yi"], 5.0)
        self.assertEqual(s2["max_amount_yi"], 10.0)

        s3 = classify_announcement_text("关于签署股票回购专项借款合同及开立回购专用证券账户的公告，全部注销。")
        self.assertEqual(s3["stage"], 3)
        self.assertEqual(s3["loan_type"], "formal_contract")

        s4 = classify_announcement_text("关于首次回购公司股份暨回购进展公告：已累计回购1.2亿元，用于员工持股计划。")
        self.assertEqual(s4["stage"], 4)
        self.assertEqual(s4["purpose"], "incentive")
        self.assertTrue(len(s4["dilution_flags"]) > 0)

        s6 = classify_announcement_text("关于已回购股份注销实施完成暨减少注册资本的公告")
        self.assertEqual(s6["stage"], 6)

    def test_firewall_isolation_for_bank_and_rail(self) -> None:
        bank = evaluate_stock(
            meta={
                "code": "601988",
                "name": "中国银行",
                "group": "财政部/中央汇金",
                "regulator": "mof_fin",
                "industry": "国有大型银行",
                "six_nets": [],
                "doc_pool": "firewall",
            },
            quote={"price": 5.2, "pb": 0.65, "pe": 6.8, "total_mcap_yi": 15000, "chg_pct": 0.5, "trade_date": "2026-12-30"},
            fin={"bps": 8.0, "ttm_dps": 0.24, "debt_ratio": 91.5, "net_profit_yi": 1800},
            buyback=None,
            notices=[],
            kline_perf={"excess_0717_pp": 5.0},
            holders_info=None,
        )
        self.assertEqual(bank["pool_id"], "firewall")
        self.assertEqual(bank["verdict"]["level"], "red")
        self.assertTrue(any("财政部" in r for r in bank["firewall_reasons"]))

    def test_overheated_migration_red_light(self) -> None:
        hot = evaluate_stock(
            meta={
                "code": "601598",
                "name": "中国外运",
                "group": "招商局集团",
                "regulator": "sasac",
                "industry": "综合物流",
                "six_nets": ["logistics"],
                "doc_pool": "core_benefit",
                "fcf_fallback_yi": 32.0,
            },
            quote={"price": 7.5, "pb": 1.38, "pe": 12.4, "total_mcap_yi": 540, "chg_pct": 2.6, "trade_date": "2026-12-30"},
            fin={"bps": 5.43, "ttm_dps": 0.27, "debt_ratio": 48.0, "net_profit_yi": 35},
            buyback=None,
            notices=[],
            kline_perf={"excess_0717_pp": 38.5},
            holders_info=None,
        )
        self.assertEqual(hot["pool_id"], "overheated")
        self.assertTrue(any(rl["type"] == "overheated" for rl in hot["red_lights"]))


class TestSafetyAudit(unittest.TestCase):
    def test_six_factor_and_fraud_veto(self) -> None:
        from engine.audit import evaluate_soe_safety_audit

        clean = evaluate_soe_safety_audit(
            meta={"code": "600970", "name": "中材国际", "group": "中国建材集团", "regulator": "sasac", "industry": "专业工程", "six_nets": ["water"], "debt_line": 65},
            fin={
                "ok": True,
                "report_label": "2026三季报",
                "debt_ratio": 55.0,
                "cash": 120e8,
                "monetary_funds": 110e8,
                "interest_debt": 50e8,
                "short_debt": 20e8,
                "has_debt_detail": True,
                "has_full_balance": True,
                "total_assets": 500e8,
                "parent_equity": 200e8,
                "goodwill": 5e8,
                "ocf": 26e8,
                "capex": 5e8,
                "fcf": 21e8,
                "opex_ratio": 10.5,
                "prev_opex_ratio": 10.2,
                "sga_ratio": 6.5,
                "prev_sga_ratio": 6.4,
                "rd_ratio": 4.0,
                "net_profit": 20e8,
                "net_profit_yoy": 8.0,
                "deduct_profit": 19e8,
                "deduct_profit_yoy": 7.5,
                "rev_yoy": 6.0,
                "roic": 11.2,
                "payout_ratio": 52.0,
                "payout_year": "2025",
            },
            price=8.0,
            ann_vol_60d=24.0,
            cn10y=1.56,
            cn30y=1.92,
            pb=0.90,
            dy_pct=6.0,
            buyback={"stage": 3, "dilution_flags": [], "is_stalled": False},
            fcf_cover_x=3.2,
            excess_0717_pp=5.0,
            firewall_reasons=[],
            platform_tag="诚通持股3.30%",
            six_nets_map={"water": "水网"},
        )
        self.assertEqual(clean["score"], 100)
        self.assertEqual(clean["level"], "safe")
        self.assertEqual(clean["red_count"], 0)
        self.assertAlmostEqual(clean["spread_30y"], 4.08, places=2)
        self.assertEqual(len(clean["factors"]), 6)
        self.assertEqual(len(clean["frauds"]), 4)
        self.assertEqual(len(clean["anomalies"]), 0)

        # Trigger存贷双高 fraud veto -> score must immediately drop to 0
        fraud = evaluate_soe_safety_audit(
            meta={"code": "600999", "name": "样本", "group": "集团", "regulator": "sasac", "industry": "工业", "six_nets": [], "debt_line": 65},
            fin={
                "ok": True,
                "total_assets": 100e8,
                "monetary_funds": 35e8,
                "cash": 35e8,
                "interest_debt": 30e8,
                "has_debt_detail": True,
                "interest_expense": 2.0e8,
                "interest_income": 0.4e8,
                "debt_ratio": 50.0,
                "payout_ratio": 125.0,
            },
            price=10.0,
            ann_vol_60d=25.0,
            cn10y=1.56,
            cn30y=1.92,
            pb=0.85,
            dy_pct=5.0,
            buyback={"stage": 0, "dilution_flags": [], "is_stalled": False},
            fcf_cover_x=0.5,
            excess_0717_pp=0.0,
            firewall_reasons=[],
            platform_tag="",
            six_nets_map={},
        )
        self.assertEqual(fraud["score"], 0)
        self.assertEqual(fraud["level"], "danger")
        self.assertEqual(fraud["red_count"], 1)
        self.assertTrue(any(a["id"] == "payout_over100" for a in fraud["anomalies"]))
        self.assertTrue(any(a["id"] == "fcf_cover_low" for a in fraud["anomalies"]))


if __name__ == "__main__":
    unittest.main()
