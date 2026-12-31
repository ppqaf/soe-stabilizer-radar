"""Full-Market A-Share SOE Stabilizer Radar Pipeline.

Discovers ALL ~1,350-1,450 active A-share Central SOEs (央企) & Local SOEs (国企),
pulls full 3-statement F10 + dividends/payout + buybacks + live quotes + priority notices/K-lines,
and writes:
  - `docs/data/dashboard.json` (ultra-fast compact catalog of ALL SOEs, ~450 KB raw / ~85 KB gzipped)
  - `docs/data/d{0..9}.json` (10 sharded full audit detail bundles, loaded lazily on tap in ~40ms)
  - `docs/data/history.json` (cross-run migration & stage diff log)
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from typing import Any

from .fetcher import (
    discover_all_a_share_soes,
    fetch_bulk_buybacks,
    fetch_bulk_f10_all,
    fetch_china_bond_yields,
    fetch_priority_holders,
    fetch_relative_performance,
    fetch_stock_notices,
    fetch_tencent_quotes,
)
from .models import evaluate_stock


ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT_DIR / "config"
DATA_OUT_DIR = ROOT_DIR / "docs" / "data"
DASHBOARD_FILE = DATA_OUT_DIR / "dashboard.json"
HISTORY_FILE = DATA_OUT_DIR / "history.json"

BENCHMARK_SYMBOLS = ["sh000300", "sh000001", "sh561960", "sh510720"]
CST = timezone(timedelta(hours=8))


def _load_json(path: Path) -> Any:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _mean(vals: list[float]) -> float | None:
    if not vals:
        return None
    return round(sum(vals) / len(vals), 2)


def run_pipeline() -> dict[str, Any]:
    now_cst = datetime.now(CST)
    deep_monthly_mode = now_cst.day <= 6

    policy = _load_json(CONFIG_DIR / "policy_baseline.json")
    curated = _load_json(CONFIG_DIR / "universe.json")["stocks"]
    six_nets_map = {n["id"]: n["name"] for n in policy["six_nets"]}
    pool_name_map = {p["id"]: p["name"] for p in policy["pools"]}

    prev_history: dict[str, Any] = {}
    if HISTORY_FILE.exists():
        try:
            prev_history = _load_json(HISTORY_FILE)
        except Exception:
            prev_history = {}
    prev_snapshots: dict[str, dict[str, Any]] = prev_history.get("last_stock_states") or {}

    # 1. Discover ALL active A-share Central SOEs & Local SOEs
    all_meta, rel_info = discover_all_a_share_soes(curated)
    codes = [s["code"] for s in all_meta]
    code_set = set(codes)
    central_meta = [s for s in all_meta if s.get("ownership") == "central"]
    local_meta = [s for s in all_meta if s.get("ownership") == "local"]
    print(f"[pipeline] Discovered ALL A-share SOEs: total={len(codes)} (央企={len(central_meta)}, 国企={len(local_meta)})")

    # 2. Bulk fetch live quotes, Treasury yields, full 3-statement F10, and market buybacks
    quotes = fetch_tencent_quotes(codes + BENCHMARK_SYMBOLS)
    bonds = fetch_china_bond_yields()
    cn10y = float(bonds.get("cn10y") or 1.55)
    cn30y = float(bonds.get("cn30y") or 1.92)
    fin_map = fetch_bulk_f10_all(code_set, rel_info)
    buybacks_map, market_bb_stats = fetch_bulk_buybacks(code_set)

    # 3. Priority enrichment (K-line relative excess/vol + top-10 holders + exchange notices)
    # Cover all curated flagships + all SOEs with active buybacks + top broken-NAV SOEs by market cap
    curated_codes = {s["code"] for s in curated}
    active_bb_codes = set(buybacks_map.keys())
    below_nav_top = sorted(
        [
            c for c in codes
            if quotes.get(c) and (quotes[c].get("pb") or 99) < 1.0 and (quotes[c].get("total_mcap_yi") or 0) >= 80
        ],
        key=lambda c: -(quotes[c].get("total_mcap_yi") or 0),
    )[:140]
    kline_targets = list(curated_codes | active_bb_codes | set(below_nav_top))
    notice_targets = list(curated_codes | active_bb_codes)
    holder_targets = list(curated_codes)

    perf_map = fetch_relative_performance(kline_targets)
    holders_map = fetch_priority_holders(holder_targets)
    notices_map = fetch_stock_notices(notice_targets, deep_monthly_mode=deep_monthly_mode)

    print(
        f"[pipeline] Bulk fetched quotes={len(quotes)}, f10={len(fin_map)}, buybacks={len(buybacks_map)}, "
        f"klines={len(perf_map)-1}, notices={sum(1 for v in notices_map.values() if v)}"
    )

    # 4. Evaluate every discovered SOE
    evaluated: list[dict[str, Any]] = []
    migrations: list[dict[str, Any]] = []
    new_stage_promotions: list[dict[str, Any]] = []

    for meta in all_meta:
        code = meta["code"]
        q = quotes.get(code)
        # Skip delisted / no-quote ghosts
        if not q or not q.get("price") or q["price"] <= 0:
            continue

        rec = evaluate_stock(
            meta=meta,
            quote=q,
            fin=fin_map.get(code),
            buyback=buybacks_map.get(code),
            notices=notices_map.get(code),
            kline_perf=perf_map.get(code),
            holders_info=holders_map.get(code),
            cn10y=cn10y,
            cn30y=cn30y,
            six_nets_map=six_nets_map,
        )

        prev = prev_snapshots.get(code)
        if prev:
            prev_pool = prev.get("pool_id")
            prev_stage = int(prev.get("stage") or 0)
        else:
            prev_pool = meta.get("doc_pool") if meta.get("is_curated") else None
            prev_stage = 0

        cur_pool = rec["pool_id"]
        cur_stage = rec["buyback"]["stage"]
        rec["prev_pool_id"] = prev_pool
        rec["pool_changed"] = bool(prev_pool and prev_pool != cur_pool)
        rec["stage_upgraded"] = bool(prev and cur_stage > prev_stage)

        if rec["pool_changed"]:
            migrations.append({
                "code": code,
                "name": rec["name"],
                "ownership": rec["ownership"],
                "ownership_label": rec["ownership_label"],
                "is_below_nav": rec["is_below_nav"],
                "from_pool": prev_pool,
                "from_name": pool_name_map.get(prev_pool, prev_pool),
                "to_pool": cur_pool,
                "to_name": pool_name_map.get(cur_pool, cur_pool),
                "pb": rec["pb"],
                "debt_ratio": rec["debt_ratio"],
                "excess_0717_pp": rec["excess_0717_pp"],
                "reason": _describe_migration(rec, prev_pool, cur_pool),
            })

        if cur_stage in (3, 4, 5, 6) and cur_pool != "firewall":
            if (not prev) or cur_stage > prev_stage:
                new_stage_promotions.append({
                    "code": code,
                    "name": rec["name"],
                    "ownership_label": rec["ownership_label"],
                    "pool_id": cur_pool,
                    "pool_name": pool_name_map.get(cur_pool, cur_pool),
                    "stage": cur_stage,
                    "stage_label": rec["buyback"]["stage_label"],
                    "purpose_label": rec["buyback"]["purpose_label"],
                    "pb": rec["pb"],
                    "spread_bp": rec["spread_bp"],
                    "support_pct": rec["buyback"]["free_float_support_pct"],
                    "price_vs_avg_pct": rec["buyback"]["price_vs_avg_pct"],
                    "update_date": rec["buyback"]["update_date"],
                    "is_new_since_last_run": bool(prev and cur_stage > prev_stage),
                })

        evaluated.append(rec)

    # Objective sort: pool order -> Central SOE priority -> score desc -> spread desc -> market cap desc
    pool_order = {p["id"]: p["order"] for p in policy["pools"]}
    evaluated.sort(
        key=lambda x: (
            pool_order.get(x["pool_id"], 99),
            0 if x["ownership"] == "central" else 1,
            -x["score"],
            -(x["spread_bp"] if x["spread_bp"] is not None else -9999),
            -(x["total_mcap_yi"] or 0),
        )
    )

    # 5. Pool-level summary stats
    pool_summaries: list[dict[str, Any]] = []
    for p in policy["pools"]:
        pid = p["id"]
        members = [s for s in evaluated if s["pool_id"] == pid]
        chgs = [s["chg_pct"] for s in members if s["chg_pct"] is not None]
        pbs = [s["pb"] for s in members if s["pb"] is not None and s["pb"] < 30]
        dys = [s["dy_pct"] for s in members if s["dy_pct"] is not None]
        spreads = [s["spread_bp"] for s in members if s["spread_bp"] is not None]
        adv = sum(1 for c in chgs if c > 0)
        pool_summaries.append({
            "id": pid,
            "name": p["name"],
            "short": p["short"],
            "tone": p["tone"],
            "rule_summary": p["rule_summary"],
            "strategy": p["strategy"],
            "count": len(members),
            "central_count": sum(1 for s in members if s["ownership"] == "central"),
            "local_count": sum(1 for s in members if s["ownership"] == "local"),
            "below_nav_count": sum(1 for s in members if s["is_below_nav"]),
            "avg_chg_pct": _mean(chgs),
            "advancing_pct": round((adv / len(chgs)) * 100.0, 1) if chgs else None,
            "avg_pb": _mean(pbs),
            "avg_dy_pct": _mean(dys),
            "avg_spread_bp": round(sum(spreads) / len(spreads)) if spreads else None,
            "active_stage3plus": sum(1 for s in members if s["buyback"]["stage"] >= 3),
            "red_light_count": sum(1 for s in members if s["red_lights"]),
        })

    # 6. Six-Nets summary stats (non-firewall)
    six_nets_summary: list[dict[str, Any]] = []
    for net in policy["six_nets"]:
        nid = net["id"]
        members = [s for s in evaluated if nid in s["six_nets"] and s["pool_id"] != "firewall"]
        chgs = [s["chg_pct"] for s in members if s["chg_pct"] is not None]
        pbs = [s["pb"] for s in members if s["pb"] is not None and s["pb"] < 30]
        spreads = [s["spread_bp"] for s in members if s["spread_bp"] is not None]
        six_nets_summary.append({
            **net,
            "count": len(members),
            "avg_chg_pct": _mean(chgs),
            "avg_pb": _mean(pbs),
            "avg_spread_bp": round(sum(spreads) / len(spreads)) if spreads else None,
        })

    # 7. Full-SOE cancel-ratio thermometer
    soe_with_bb = [s for s in evaluated if s["pool_id"] != "firewall" and s["buyback"]["stage"] >= 2]
    soe_cancel_amt = 0.0
    soe_total_amt = 0.0
    soe_cancel_cnt = 0
    for s in soe_with_bb:
        amt = s["buyback"]["max_amount_yi"] or s["buyback"]["min_amount_yi"] or s["buyback"]["actual_amount_yi"] or 0.0
        soe_total_amt += amt
        if s["buyback"]["purpose"] == "cancel":
            soe_cancel_amt += amt
            soe_cancel_cnt += 1
    soe_cancel_ratio_pct = round((soe_cancel_amt / soe_total_amt) * 100.0, 1) if soe_total_amt > 0 else None

    csi300_q = quotes.get("sh000300") or {}
    sse_q = quotes.get("sh000001") or {}
    etf_q = quotes.get("sh561960") or {}
    latest_trade_date = csi300_q.get("trade_date") or next((s["trade_date"] for s in evaluated if s["trade_date"]), now_cst.strftime("%Y-%m-%d"))

    # Triage queues (prioritize Central SASAC flagships & highest-quality broken-NAV SOEs)
    actionable_green = [
        s for s in evaluated
        if s["verdict"]["level"] == "green" and s["pool_id"] in ("core_benefit", "redline_unlock")
    ][:12]

    all_red_lights = []
    for s in evaluated:
        if s["pool_id"] == "firewall":
            continue
        for rl in s["red_lights"]:
            all_red_lights.append({
                "code": s["code"],
                "name": s["name"],
                "ownership_label": s["ownership_label"],
                "is_below_nav": s["is_below_nav"],
                "pool_id": s["pool_id"],
                "pool_name": pool_name_map.get(s["pool_id"], ""),
                "type": rl["type"],
                "label": rl["label"],
                "detail": rl["detail"],
                "pb": s["pb"],
                "chg_pct": s["chg_pct"],
            })

    stalled_plans = [
        {
            "code": s["code"],
            "name": s["name"],
            "ownership_label": s["ownership_label"],
            "stage_label": s["buyback"]["stage_label"],
            "time_elapsed_pct": s["buyback"]["time_elapsed_pct"],
            "progress_pct": s["buyback"]["progress_pct"],
        }
        for s in evaluated
        if s["buyback"]["is_stalled"] and s["pool_id"] != "firewall"
    ]

    # 8. Split into compact dashboard stocks + 10 sharded detail audit files (docs/data/d{0..9}.json)
    DATA_OUT_DIR.mkdir(parents=True, exist_ok=True)
    shards: dict[str, dict[str, Any]] = {str(d): {} for d in range(10)}
    compact_stocks: list[dict[str, Any]] = []

    for s in evaluated:
        code = s["code"]
        bucket = code[-1] if code and code[-1].isdigit() else "0"
        shards[bucket][code] = {
            "audit": s["audit"],
            "recent_notices": s["buyback"].get("recent_notices") or [],
            "note": s.get("note") or "",
            "firewall_reasons": s.get("firewall_reasons") or [],
            "red_lights": s.get("red_lights") or [],
        }

        bb = s["buyback"]
        compact_stocks.append({
            "code": code,
            "name": s["name"],
            "group": s["group"],
            "ownership": s["ownership"],
            "ownership_label": s["ownership_label"],
            "regulator": s["regulator"],
            "industry": s["industry"],
            "six_nets": s["six_nets"],
            "debt_line": s["debt_line"],
            "is_cyclical": s["is_cyclical"],
            "is_infra": s["is_infra"],
            "is_tech": s["is_tech"],
            "is_below_nav": s["is_below_nav"],
            "pool_id": s["pool_id"],
            "verdict": s["verdict"],
            "score": s["score"],
            "audit_score": s["audit"]["score"],
            "audit_level": s["audit"]["level"],
            "audit_red_count": s["audit"]["red_count"],
            "price": s["price"],
            "chg_pct": s["chg_pct"],
            "trade_date": s["trade_date"],
            "pb": s["pb"],
            "pe": s["pe"],
            "bps": s["bps"],
            "dy_pct": s["dy_pct"],
            "dps": s["dps"],
            "total_mcap_yi": s["total_mcap_yi"],
            "lockup_ratio": s["lockup_ratio"],
            "true_float_mcap_yi": s["true_float_mcap_yi"],
            "debt_ratio": s["debt_ratio"],
            "report_label": s["report_label"],
            "fcf_yi": s["fcf_yi"],
            "cyc_fcf_mid_yi": s["cyc_fcf_mid_yi"],
            "annual_div_yi": s["annual_div_yi"],
            "fcf_cover_x": s["fcf_cover_x"],
            "cas33_pct": s["cas33_pct"],
            "spread_bp": s["spread_bp"],
            "delta_bvps_5pct": s["delta_bvps_5pct"],
            "delta_eps_pre_5pct": s["delta_eps_pre_5pct"],
            "delta_eps_post_5pct": s["delta_eps_post_5pct"],
            "excess_6m_pp": s["excess_6m_pp"],
            "excess_0717_pp": s["excess_0717_pp"],
            "platform_tag": s["platform_tag"],
            "red_light_types": [r["type"] for r in s["red_lights"]],
            "firewall_short": s["firewall_reasons"][0][:28] if s["firewall_reasons"] else "",
            "freshness": s["freshness"],
            "buyback": {
                "stage": bb["stage"],
                "stage_label": bb["stage_label"],
                "purpose": bb["purpose"],
                "purpose_label": bb["purpose_label"],
                "min_amount_yi": bb["min_amount_yi"],
                "max_amount_yi": bb["max_amount_yi"],
                "actual_amount_yi": bb["actual_amount_yi"],
                "avg_buy_price": bb["avg_buy_price"],
                "price_vs_avg_pct": bb["price_vs_avg_pct"],
                "free_float_support_pct": bb["free_float_support_pct"],
                "progress_pct": bb["progress_pct"],
                "time_elapsed_pct": bb["time_elapsed_pct"],
                "is_stalled": bb["is_stalled"],
                "update_date": bb["update_date"],
                "dilution_flags": bb["dilution_flags"],
            },
        })

    for bucket, payload in shards.items():
        with open(DATA_OUT_DIR / f"d{bucket}.json", "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))

    central_cnt = sum(1 for s in evaluated if s["ownership"] == "central")
    local_cnt = sum(1 for s in evaluated if s["ownership"] == "local")
    below_nav_cnt = sum(1 for s in evaluated if s["is_below_nav"])

    dashboard = {
        "meta": {
            "schema_version": "2.0.0",
            "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "generated_at_cst": now_cst.strftime("%Y-%m-%d %H:%M"),
            "latest_trade_date": latest_trade_date,
            "deep_monthly_mode": deep_monthly_mode,
            "universe_count": len(evaluated),
            "central_count": central_cnt,
            "local_count": local_cnt,
            "below_nav_count": below_nav_cnt,
            "sasac_count": sum(1 for s in evaluated if s["regulator"] == "sasac"),
            "firewall_count": sum(1 for s in evaluated if s["pool_id"] == "firewall"),
            "snapshot_id": now_cst.strftime("%Y%m%d-%H%M"),
            "repo": "ppqaf/soe-stabilizer-radar",
        },
        "benchmarks": {
            "csi300": {
                "price": csi300_q.get("price"),
                "chg_pct": csi300_q.get("chg_pct"),
                "ret_6m_pct": (perf_map.get("__csi300__") or {}).get("ret_6m_pct"),
                "ret_0717_pct": (perf_map.get("__csi300__") or {}).get("ret_0717_pct"),
            },
            "sse": {"price": sse_q.get("price"), "chg_pct": sse_q.get("chg_pct")},
            "soe_return_etf": {
                "code": "561960",
                "name": etf_q.get("name") or "央企回报ETF",
                "price": etf_q.get("price"),
                "chg_pct": etf_q.get("chg_pct"),
            },
            "bonds": bonds,
            "rates": policy["rates"],
        },
        "thermometer": {
            "cancel_ratio": {
                "baseline_2026_pct": policy["thresholds"]["cancel_ratio_baseline_2026_pct"],
                "target_2027q1_pct": policy["thresholds"]["cancel_ratio_target_2027q1_pct"],
                "sasac_pool_cancel_pct": soe_cancel_ratio_pct,
                "sasac_pool_cancel_count": soe_cancel_cnt,
                "sasac_pool_plan_count": len(soe_with_bb),
                "market_live_cancel_pct": market_bb_stats.get("live_cancel_ratio_pct"),
                "market_sample_count": market_bb_stats.get("sample_count"),
                "freshness": "全市场国央企预案实时统计 + 2026基线",
            },
            "relending": {
                "quota_yi": policy["macro_baselines"]["relending_sfisf_quota_yi"],
                "signed_yi": policy["macro_baselines"]["relending_signed_yi"],
                "disbursed_yi": policy["macro_baselines"]["relending_disbursed_yi"],
                "gap_yi": policy["macro_baselines"]["relending_gap_yi"],
                "conversion_pct": round((policy["macro_baselines"]["relending_disbursed_yi"] / policy["macro_baselines"]["relending_signed_yi"]) * 100.0, 1),
                "new_apply_yi": policy["macro_baselines"]["relending_new_apply_yi"],
                "as_of": policy["macro_baselines"]["relending_as_of"],
                "freshness": "官方季度基线",
            },
            "long_money": {
                "insurer_pool_trillion": policy["macro_baselines"]["insurer_pool_trillion"],
                "insurer_2027_est_yi": policy["macro_baselines"]["insurer_2027_net_inflow_est_yi"],
                "chengtong_guoxin_yi": policy["macro_baselines"]["chengtong_guoxin_net_buy_yi"],
                "six_nets_trillion": policy["macro_baselines"]["six_nets_total_trillion"],
            },
        },
        "triage": {
            "migrations": migrations[:20],
            "red_lights": all_red_lights[:20],
            "stalled_plans": stalled_plans[:12],
            "stage_promotions": sorted(new_stage_promotions, key=lambda x: (-x["stage"], -(x["spread_bp"] or -999)))[:15],
        },
        "pools": pool_summaries,
        "six_nets": six_nets_summary,
        "policies": policy["policies"],
        "sop_steps": policy["sop_steps"],
        "thresholds": policy["thresholds"],
        "stocks": compact_stocks,
    }

    DATA_OUT_DIR.mkdir(parents=True, exist_ok=True)
    with open(DASHBOARD_FILE, "w", encoding="utf-8") as f:
        json.dump(dashboard, f, ensure_ascii=False, separators=(",", ":"))

    new_stock_states = {
        s["code"]: {
            "pool_id": s["pool_id"],
            "stage": s["buyback"]["stage"],
            "pb": s["pb"],
            "red_light_types": [rl["type"] for rl in s["red_lights"]],
        }
        for s in evaluated
    }
    daily_log = prev_history.get("daily_log") or []
    entry = {
        "date": latest_trade_date,
        "updated_cst": now_cst.strftime("%Y-%m-%d %H:%M"),
        "universe_count": len(evaluated),
        "central_count": central_cnt,
        "local_count": local_cnt,
        "below_nav_count": below_nav_cnt,
        "csi300": csi300_q.get("price"),
        "cn10y": cn10y,
        "green_count": len(actionable_green),
    }
    if daily_log and daily_log[-1].get("date") == latest_trade_date:
        daily_log[-1] = entry
    else:
        daily_log.append(entry)
    daily_log = daily_log[-60:]

    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(
            {"updated_cst": now_cst.strftime("%Y-%m-%d %H:%M"), "last_stock_states": new_stock_states, "daily_log": daily_log},
            f,
            ensure_ascii=False,
            separators=(",", ":"),
        )

    print(
        f"[pipeline] Done! Wrote {DASHBOARD_FILE} ({DASHBOARD_FILE.stat().st_size // 1024} KB) + 10 audit shards. "
        f"Total={len(evaluated)} (央企={central_cnt}, 国企={local_cnt}, 破净={below_nav_cnt}), Green={len(actionable_green)}"
    )
    return dashboard


def _describe_migration(rec: dict[str, Any], from_pool: str | None, to_pool: str) -> str:
    pb = rec.get("pb")
    dr = rec.get("debt_ratio")
    ex = rec.get("excess_0717_pp")
    if to_pool == "overheated":
        return f"PB升至{pb}x且区间超额+{ex}pp，触发防追高止盈迁移"
    if to_pool == "core_benefit":
        return f"估值回落至PB {pb}x破净区且正息差达标，进入头号受益池"
    if to_pool == "redline_unlock":
        if dr and dr >= 64:
            return f"资产负债率达{dr}%卡位警戒带，进入红线解锁观察"
        return "周期低位回撤与PE区间触发红线解锁标签"
    if to_pool == "firewall":
        return rec["firewall_reasons"][0] if rec["firewall_reasons"] else "触发风控防火墙隔离"
    if from_pool == "core_benefit" and to_pool == "neutral_soe":
        return f"PB升至{pb}x跨过1.0x破净临界线，转入中性实业过渡池"
    return f"实时估值/财报重算引发机制池动态调整(PB {pb}x)"
