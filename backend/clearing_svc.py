"""出清演算：正式须已关闸；拓扑就绪核验与出清结果同事务（甲写法）。"""
from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from auth import AuthHeader, require_dispatcher
from clearing_engine import merit_order_clear, replay_clearing_audit, validate_segment_curve
from db import connect, gate_is_closed, now_iso, write_audit
from topology_svc import (
    acquire_mutex,
    check_clearing_window,
    release_mutex,
)

router = APIRouter(tags=["clearing"])


class RunClearingIn(BaseModel):
    period_id: int
    run_mode: str = Field(pattern="^(formal|trial)$")
    price_cap: float = 1500.0


@router.get("/api/clearings/runs")
def list_runs(authorization: AuthHeader):
    from auth import require_user

    require_user(authorization)
    with connect() as conn:
        rows = conn.execute(
            """SELECT cr.*, dp.period_code, md.trade_date
               FROM clearing_runs cr
               JOIN delivery_periods dp ON dp.id=cr.period_id
               JOIN market_days md ON md.id=dp.market_day_id
               ORDER BY cr.id DESC LIMIT 100"""
        ).fetchall()
    return {"items": [dict(r) for r in rows]}


@router.post("/api/clearings/run")
def run_clearing(body: RunClearingIn, authorization: AuthHeader):
    user = require_dispatcher(authorization)
    with connect() as conn:
        per = conn.execute(
            """SELECT dp.id, dp.demand_mwh, md.trade_date
               FROM delivery_periods dp
               JOIN market_days md ON md.id=dp.market_day_id
               WHERE dp.id=?""",
            (body.period_id,),
        ).fetchone()
        if not per:
            raise HTTPException(404, "交割时段不存在")

        if body.run_mode == "formal" and not gate_is_closed(conn, body.period_id):
            raise HTTPException(409, "申报闸未关，禁止正式出清")

        # 正式出清落库全程持拓扑切换互斥：核验与落库同一临界区，堵住并发窗口。
        uses_mutex = body.run_mode == "formal"
        if uses_mutex:
            acquire_mutex(
                conn,
                user,
                target=f"run_clearing:{body.period_id}",
                detail="正式出清须拓扑就绪",
            )
        try:
            # 甲写法：就绪核验（含就绪位与演算输入戳同窗核对）与本笔出入同连接、
            # 同 commit；正式未就绪 / 输入戳漂移 → 抛 409，正式结果无新行。
            # 试算（trial）不进正式快照链，按原语义放行，只做拓扑凭据留痕。
            if body.run_mode == "formal":
                topology = check_clearing_window(conn, per["trade_date"], body.period_id)
            else:
                topology = {
                    "trade_date": per["trade_date"],
                    "period_id": body.period_id,
                    "trial": True,
                }

            segments = conn.execute(
                """SELECT unit_code, segment_no, price_yuan_mwh, quantity_mwh
                   FROM bid_segments WHERE period_id=? AND bid_status='submitted'""",
                (body.period_id,),
            ).fetchall()
            seg_list = [dict(s) for s in segments]
            issues = validate_segment_curve(seg_list)
            if issues:
                raise HTTPException(400, "报价段校验失败: " + "; ".join(issues[:3]))

            demand_slices = [
                {
                    "participant_key": "grid_demand",
                    "demand_mwh": float(per["demand_mwh"]),
                    "max_price_yuan_mwh": body.price_cap,
                }
            ]
            outcome = merit_order_clear(seg_list, demand_slices, price_cap=body.price_cap)
            audit_pack = replay_clearing_audit(outcome)
            payload = {
                "outcome": audit_pack,
                "topology": topology,
                "slices": [
                    {
                        "unit_code": s.unit_code,
                        "segment_no": s.segment_no,
                        "cleared_mwh": s.cleared_mwh,
                        "offer_price": s.offer_price,
                    }
                    for s in outcome.slices
                ],
                "supply_stack": list(outcome.supply_stack),
            }

            cur = conn.execute(
                """INSERT INTO clearing_runs(period_id,run_mode,marginal_price,total_cleared_mwh,
                   runner,created_at,payload_json)
                   VALUES (?,?,?,?,?,?,?)""",
                (
                    body.period_id,
                    body.run_mode,
                    outcome.marginal_price,
                    outcome.total_cleared_mwh,
                    user,
                    now_iso(),
                    json.dumps(payload, ensure_ascii=False),
                ),
            )
            run_id = cur.lastrowid

            snapshot_status = "trial" if body.run_mode == "trial" else "pending_seal"
            snap_cur = conn.execute(
                """INSERT INTO clearing_snapshots(run_id,period_id,snapshot_status,
                   marginal_price,total_cleared_mwh,detail_json,created_at)
                   VALUES (?,?,?,?,?,?,?)""",
                (
                    run_id,
                    body.period_id,
                    snapshot_status,
                    outcome.marginal_price,
                    outcome.total_cleared_mwh,
                    json.dumps(payload, ensure_ascii=False),
                    now_iso(),
                ),
            )
            snapshot_id = snap_cur.lastrowid
            write_audit(
                conn,
                user,
                "跑出清",
                f"period:{body.period_id}",
                {
                    "mode": body.run_mode,
                    "run_id": run_id,
                    "snapshot_id": snapshot_id,
                    "topology_version": topology.get("version"),
                    "input_stamp": topology.get("input_stamp"),
                },
            )
            conn.commit()
        except HTTPException:
            conn.rollback()
            raise
        finally:
            if uses_mutex:
                release_mutex(conn, user)

    return {
        "run_id": run_id,
        "snapshot_id": snapshot_id,
        "run_mode": body.run_mode,
        "shadow": False,
        "topology": topology,
        "marginal_price_yuan_mwh": outcome.marginal_price,
        "total_cleared_mwh": outcome.total_cleared_mwh,
        "persisted_formal_snapshot": body.run_mode == "formal",
        "audit": audit_pack,
    }
