"""End-to-end SOE Stabilizer Radar data pipeline.

Fetches live quotes, HFQ relative performance, Treasury yields, F10 financials/dividends/holders,
buyback database, and exchange notices; computes quantitative scores, pool routing,
cross-pool migrations, and outputs `docs/data/dashboard.json` + `docs/data/history.json`.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from typing import Any

from .fetcher import (
    fetch_china_bond_yields,
    fetch_eastmoney_buybacks,
    fetch_f10_and_holders,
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
    deep_monthly_mode = now_cst.day <= 6  # Covers first 3 trading days of each month

    policy = _load_json(CONFIG_DIR / "policy_baseline.json")
    universe = _load_json(CONFIG_DIR / "universe.json")
    stocks_meta: list[dict[str, Any]] = universe["stocks"]
    codes = [s["code"] for s in stocks_meta]

    prev_history: dict[str, Any] = {}
    if HISTORY_FILE.exists():
        try:
            prev_history = _load_json(HISTORY_FILE)
        except Exception:
            prev_history = {}
    prev_snapshots: dict[str, dict[str, Any]] = prev_history.get("last_stock_states") or {}

    print(f"[pipeline] Starting update for {len(codes)} SOE stocks (CST {now_cst.strftime('%Y-%m-%d %H:%M')}, deep_monthly={deep_monthly_mode})")

    # 1. Fetch live data across sources
    quotes = fetch_tencent_quotes(codes + BENCHMARK_SYMBOLS)
    bonds = fetch_china_bond_yields()
    cn10y = float(bonds.get("cn10y") or 1.55)
    cn30y = float(bonds.get("cn30y") or 1.92)
    six_nets_map = {n["id"]: n["name"] for n in policy["six_nets"]}
    perf_map = fetch_relative_performance(codes)
    fin_map, holders_map = fetch_f10_and_holders(codes)
    buybacks_map, market_bb_stats = fetch_eastmoney_buybacks(codes)
    notices_map = fetch_stock_notices(codes, deep_monthly_mode=deep_monthly_mode)

    print(
        f"[pipeline] Fetched quotes={len(quotes)}, f10={len(fin_map)}, holders={len(holders_map)}, "
        f"buybacks={len(buybacks_map)}, notices_nonempty={sum(1 for v in notices_map.values() if v)}"
    )

    # 2. Evaluate every stock
    evaluated: list[dict[str, Any]] = []
    migrations: list[dict[str, Any]] = []
    new_stage_promotions: list[dict[str, Any]] = []
    new_red_lights: list[dict[str, Any]] = []

    pool_name_map = {p["id"]: p["name"] for p in policy["pools"]}

    for meta in stocks_meta:
        code = meta["code"]
        rec = evaluate_stock(
            meta=meta,
            quote=quotes.get(code),
            fin=fin_map.get(code),
            buyback=buybacks_map.get(code),
            notices=notices_map.get(code),
            kline_perf=perf_map.get(code),
            holders_info=holders_map.get(code),
            cn10y=cn10y,
            cn30y=cn30y,
            six_nets_map=six_nets_map,
        )

        # Diff against previous persisted state (or doc baseline on first run)
        prev = prev_snapshots.get(code)
        if prev:
            prev_pool = prev.get("pool_id")
            prev_stage = int(prev.get("stage") or 0)
            prev_rls = set(prev.get("red_light_types") or [])
        else:
            prev_pool = meta.get("doc_pool")
            prev_stage = 0
            prev_rls = set()

        cur_pool = rec["pool_id"]
        cur_stage = rec["buyback"]["stage"]
        cur_rls = {rl["type"] for rl in rec["red_lights"]}

        rec["prev_pool_id"] = prev_pool
        rec["pool_changed"] = bool(prev_pool and prev_pool != cur_pool)
        rec["stage_upgraded"] = bool(prev and cur_stage > prev_stage)

        if rec["pool_changed"]:
            reason = _describe_migration(rec, prev_pool, cur_pool)
            migrations.append({
                "code": code,
                "name": rec["name"],
                "from_pool": prev_pool,
                "from_name": pool_name_map.get(prev_pool, prev_pool),
                "to_pool": cur_pool,
                "to_name": pool_name_map.get(cur_pool, cur_pool),
                "pb": rec["pb"],
                "debt_ratio": rec["debt_ratio"],
                "excess_0717_pp": rec["excess_0717_pp"],
                "reason": reason,
            })

        if cur_stage in (3, 4, 5, 6) and rec["pool_id"] != "firewall":
            if (not prev) or cur_stage > prev_stage:
                new_stage_promotions.append({
                    "code": code,
                    "name": rec["name"],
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

        added_rls = cur_rls - prev_rls
        if added_rls and rec["red_lights"]:
            for rl in rec["red_lights"]:
                if rl["type"] in added_rls:
                    new_red_lights.append({
                        "code": code,
                        "name": rec["name"],
                        "pool_id": cur_pool,
                        "pool_name": pool_name_map.get(cur_pool, cur_pool),
                        "type": rl["type"],
                        "label": rl["label"],
                        "detail": rl["detail"],
                        "pb": rec["pb"],
                    })

        evaluated.append(rec)

    # Sort stocks objectively: pool order -> score desc -> spread desc
    pool_order = {p["id"]: p["order"] for p in policy["pools"]}
    evaluated.sort(
        key=lambda x: (
            pool_order.get(x["pool_id"], 99),
            -x["score"],
            -(x["spread_bp"] if x["spread_bp"] is not None else -9999),
        )
    )

    # 3. Pool-level summary stats
    pool_summaries: list[dict[str, Any]] = []
    for p in policy["pools"]:
        pid = p["id"]
        members = [s for s in evaluated if s["pool_id"] == pid]
        chgs = [s["chg_pct"] for s in members if s["chg_pct"] is not None]
        pbs = [s["pb"] for s in members if s["pb"] is not None]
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
            "avg_chg_pct": _mean(chgs),
            "advancing_pct": round((adv / len(chgs)) * 100.0, 1) if chgs else None,
            "avg_pb": _mean(pbs),
            "avg_dy_pct": _mean(dys),
            "avg_spread_bp": round(sum(spreads) / len(spreads)) if spreads else None,
            "active_stage3plus": sum(1 for s in members if s["buyback"]["stage"] >= 3),
            "red_light_count": sum(1 for s in members if s["red_lights"]),
        })

    # 4. Six-Nets summary stats (non-firewall SASAC industrial backbone)
    six_nets_summary: list[dict[str, Any]] = []
    for net in policy["six_nets"]:
        nid = net["id"]
        members = [s for s in evaluated if nid in s["six_nets"] and s["pool_id"] != "firewall"]
        chgs = [s["chg_pct"] for s in members if s["chg_pct"] is not None]
        pbs = [s["pb"] for s in members if s["pb"] is not None]
        spreads = [s["spread_bp"] for s in members if s["spread_bp"] is not None]
        six_nets_summary.append({
            **net,
            "count": len(members),
            "avg_chg_pct": _mean(chgs),
            "avg_pb": _mean(pbs),
            "avg_spread_bp": round(sum(spreads) / len(spreads)) if spreads else None,
        })

    # 5. SASAC universe cancel-ratio thermometer + market-wide cancel-ratio
    sasac_with_bb = [s for s in evaluated if s["regulator"] == "sasac" and s["buyback"]["stage"] >= 2]
    sasac_cancel_amt = 0.0
    sasac_total_amt = 0.0
    sasac_cancel_cnt = 0
    for s in sasac_with_bb:
        amt = s["buyback"]["max_amount_yi"] or s["buyback"]["min_amount_yi"] or s["buyback"]["actual_amount_yi"] or 0.0
        sasac_total_amt += amt
        if s["buyback"]["purpose"] == "cancel":
            sasac_cancel_amt += amt
            sasac_cancel_cnt += 1
    sasac_cancel_ratio_pct = round((sasac_cancel_amt / sasac_total_amt) * 100.0, 1) if sasac_total_amt > 0 else None

    # Market benchmarks
    csi300_q = quotes.get("sh000300") or {}
    sse_q = quotes.get("sh000001") or {}
    etf_q = quotes.get("sh561960") or {}
    latest_trade_date = csi300_q.get("trade_date") or next((s["trade_date"] for s in evaluated if s["trade_date"]), now_cst.strftime("%Y-%m-%d"))

    # Triage priority queues for Home Screen ("此刻没用的，就不出现")
    actionable_green = [
        {
            "code": s["code"],
            "name": s["name"],
            "pool_id": s["pool_id"],
            "pool_name": pool_name_map.get(s["pool_id"], ""),
            "pb": s["pb"],
            "dy_pct": s["dy_pct"],
            "spread_bp": s["spread_bp"],
            "chg_pct": s["chg_pct"],
            "stage": s["buyback"]["stage"],
            "stage_label": s["buyback"]["stage_label"],
            "purpose_label": s["buyback"]["purpose_label"],
            "price_vs_avg_pct": s["buyback"]["price_vs_avg_pct"],
            "score": s["score"],
            "verdict": s["verdict"],
        }
        for s in evaluated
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
            "stage_label": s["buyback"]["stage_label"],
            "time_elapsed_pct": s["buyback"]["time_elapsed_pct"],
            "progress_pct": s["buyback"]["progress_pct"],
        }
        for s in evaluated
        if s["buyback"]["is_stalled"] and s["pool_id"] != "firewall"
    ]

    dashboard = {
        "meta": {
            "schema_version": policy["schema_version"],
            "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "generated_at_cst": now_cst.strftime("%Y-%m-%d %H:%M"),
            "latest_trade_date": latest_trade_date,
            "deep_monthly_mode": deep_monthly_mode,
            "universe_count": len(evaluated),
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
            "sse": {
                "price": sse_q.get("price"),
                "chg_pct": sse_q.get("chg_pct"),
            },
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
                "sasac_pool_cancel_pct": sasac_cancel_ratio_pct,
                "sasac_pool_cancel_count": sasac_cancel_cnt,
                "sasac_pool_plan_count": len(sasac_with_bb),
                "market_live_cancel_pct": market_bb_stats.get("live_cancel_ratio_pct"),
                "market_sample_count": market_bb_stats.get("sample_count"),
                "freshness": "盘后实时统计 + 2026基线",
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
            "actionable_green": actionable_green,
            "stage_promotions": sorted(new_stage_promotions, key=lambda x: (-x["stage"], -(x["spread_bp"] or -999)))[:12],
            "migrations": migrations[:12],
            "red_lights": all_red_lights[:15],
            "stalled_plans": stalled_plans,
        },
        "pools": pool_summaries,
        "six_nets": six_nets_summary,
        "policies": policy["policies"],
        "sop_steps": policy["sop_steps"],
        "thresholds": policy["thresholds"],
        "stocks": evaluated,
    }

    # Persist outputs
    DATA_OUT_DIR.mkdir(parents=True, exist_ok=True)
    with open(DASHBOARD_FILE, "w", encoding="utf-8") as f:
        json.dump(dashboard, f, ensure_ascii=False, separators=(",", ":"))

    # Update lightweight history for cross-run diffing & migration detection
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
        "csi300": csi300_q.get("price"),
        "cn10y": cn10y,
        "sasac_cancel_pct": sasac_cancel_ratio_pct,
        "market_cancel_pct": market_bb_stats.get("live_cancel_ratio_pct"),
        "core_avg_chg": next((p["avg_chg_pct"] for p in pool_summaries if p["id"] == "core_benefit"), None),
        "firewall_avg_chg": next((p["avg_chg_pct"] for p in pool_summaries if p["id"] == "firewall"), None),
        "green_count": len(actionable_green),
        "red_light_count": len(all_red_lights),
    }
    if daily_log and daily_log[-1].get("date") == latest_trade_date:
        daily_log[-1] = entry
    else:
        daily_log.append(entry)
    daily_log = daily_log[-60:]

    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(
            {
                "updated_cst": now_cst.strftime("%Y-%m-%d %H:%M"),
                "last_stock_states": new_stock_states,
                "daily_log": daily_log,
            },
            f,
            ensure_ascii=False,
            indent=2,
        )

    print(
        f"[pipeline] Done! Wrote {DASHBOARD_FILE} ({DASHBOARD_FILE.stat().st_size // 1024} KB). "
        f"Green={len(actionable_green)}, Migrations={len(migrations)}, RedLights={len(all_red_lights)}"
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
