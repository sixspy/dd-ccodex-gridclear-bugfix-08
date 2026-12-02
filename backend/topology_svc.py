"""CIM 拓扑切换就绪门：就绪位与演算输入戳同窗方可正式出清。

BUGFIX-08 点睛：
- 拓扑桥接空桩 `cim_topology_bridge` 仍是 501 空桩；切换发起即写 `stub_501`
  未就绪态，空桩无法同步，故切换只能停在 switching，不得被映成就绪。
- 切换互斥键固定为「拓扑切换互斥」（复用 row_locks 行锁）：
  `switch_begin`、`mark_ready`、复位与出清口的「就绪核验 + 落库」临界区
  都先原子抢占它，
  堵住 SELECT-then-UPSERT 的 TOCTOU（半成品趁核验与提交之间混进价区）。
  抢互斥双成即败：恰一路成功，另一路 409「争用失败」。
- 甲写法：正式出清把就绪核验与出清结果放同一条连接、同一次 commit；
  未就绪或输入戳漂移则整笔失败，正式结果无新行。
"""
from __future__ import annotations

import hashlib
import sqlite3

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from auth import AuthHeader, require_dispatcher, require_user
from db import connect, now_iso, write_audit

router = APIRouter(tags=["topology"])

MUTEX_KEY = "拓扑切换互斥"
STUB_MODULE = "cim_topology_bridge"
STUB_STATE = "stub_501"


def _to_int(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _mutex_holder(conn: sqlite3.Connection) -> str | None:
    row = conn.execute(
        "SELECT holder FROM row_locks WHERE lock_key=?", (MUTEX_KEY,)
    ).fetchone()
    return row["holder"] if row else None


def _expire_stale_mutex(conn: sqlite3.Connection) -> None:
    """TTL 到期强制回收：进程崩溃遗留的互斥不得长期锁死出清。"""
    row = conn.execute(
        "SELECT acquired_at, ttl_seconds FROM row_locks WHERE lock_key=?",
        (MUTEX_KEY,),
    ).fetchone()
    if not row:
        return
    try:
        from datetime import datetime, timedelta

        acquired = datetime.fromisoformat(row["acquired_at"])
        if datetime.now() > acquired + timedelta(seconds=int(row["ttl_seconds"])):
            conn.execute("DELETE FROM row_locks WHERE lock_key=?", (MUTEX_KEY,))
            conn.commit()
    except (TypeError, ValueError):
        return


def acquire_mutex(
    conn: sqlite3.Connection, user: str, *, target: str, detail: str = ""
) -> None:
    """原子抢占拓扑切换互斥；抢不到即 409 争用失败（双成即败）。"""
    _expire_stale_mutex(conn)
    cur = conn.execute(
        """INSERT INTO row_locks(lock_key,holder,acquired_at,ttl_seconds)
           VALUES (?,?,?,?)
           ON CONFLICT(lock_key) DO NOTHING""",
        (MUTEX_KEY, user, now_iso(), 300),
    )
    if cur.rowcount != 1:
        holder = _mutex_holder(conn)
        write_audit(conn, user, "争用失败", MUTEX_KEY, {"holder": holder, "target": target})
        conn.commit()
        raise HTTPException(
            409,
            f"争用失败：拓扑切换互斥（{MUTEX_KEY}）已被 {holder or '他人'} 占用；{detail}",
        )


def release_mutex(conn: sqlite3.Connection, user: str) -> None:
    """收尾：回滚未提交残写，再释放本持有人的互斥（保证无半成品落库）。"""
    conn.rollback()
    if _mutex_holder(conn) == user:
        conn.execute("DELETE FROM row_locks WHERE lock_key=?", (MUTEX_KEY,))
    conn.commit()


def compute_input_stamp(conn: sqlite3.Connection, trade_date: str) -> str:
    """演算输入戳：交易日全部已提交报价段的稳定指纹。"""
    rows = conn.execute(
        """SELECT bs.unit_code, bs.segment_no, bs.price_yuan_mwh, bs.quantity_mwh
           FROM bid_segments bs
           JOIN delivery_periods dp ON dp.id=bs.period_id
           JOIN market_days md ON md.id=dp.market_day_id
           WHERE md.trade_date=? AND bs.bid_status='submitted'
           ORDER BY bs.unit_code, bs.segment_no""",
        (trade_date,),
    ).fetchall()
    parts = [
        f"{r['unit_code']}:{r['segment_no']}:{round(float(r['price_yuan_mwh']), 4)}:"
        f"{round(float(r['quantity_mwh']), 4)}"
        for r in rows
    ]
    return "sha256:" + hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def topology_state(conn: sqlite3.Connection, trade_date: str) -> dict:
    """当前拓扑状态；就绪位与输入戳并排核对，任一侧漂移即未就绪。"""
    row = conn.execute(
        "SELECT * FROM topology_switches WHERE trade_date=?", (trade_date,)
    ).fetchone()
    current_stamp = compute_input_stamp(conn, trade_date)
    holder = _mutex_holder(conn)
    base = {
        "trade_date": trade_date,
        "bridge": {"module": STUB_MODULE, "state": STUB_STATE, "implemented": False},
        "mutex_key": MUTEX_KEY,
        "mutex_held": holder is not None,
        "mutex_holder": holder,
    }
    if not row:
        return {
            **base,
            "version": 0,
            "status": "legacy",
            "phase": "legacy",
            "ready_flag": True,
            "input_stamp": current_stamp,
            "ready_input_stamp": current_stamp,
            "current_input_stamp": current_stamp,
            "stamp_match": True,
            "ready": True,
            "clearing_blocked": False,
            "attempt_id": None,
            "started_at": None,
            "ready_at": None,
        }

    bridge = dict(base["bridge"])
    bridge["state"] = row["bridge_state"]
    bridge["implemented"] = row["bridge_state"] != STUB_STATE
    ready_flag = bool(_to_int(row["ready_flag"]))
    record_stamp = row["ready_input_stamp"] or row["input_stamp"]
    # 就绪位与演算输入戳并排核对：两者必须同窗（同一戳）才可视为就绪
    stamp_match = bool(record_stamp and record_stamp == current_stamp)
    status = row["status"]
    ready = bool(ready_flag and stamp_match and status != "switching")
    if ready:
        phase = "ready"
    elif ready_flag and not stamp_match:
        phase = "drifted"
    elif status == "switching":
        phase = "in_progress"
    else:
        phase = status
    return {
        **base,
        "bridge": bridge,
        "version": _to_int(row["version"]),
        "status": status,
        "phase": phase,
        "ready_flag": ready_flag,
        "input_stamp": row["input_stamp"],
        "ready_input_stamp": record_stamp,
        "current_input_stamp": current_stamp,
        "stamp_match": stamp_match,
        "ready": ready,
        "clearing_blocked": not ready,
        "attempt_id": row["attempt_id"],
        "started_at": row["started_at"],
        "ready_at": row["ready_at"],
    }


def _raise_not_ready(st: dict) -> None:
    if st["ready_flag"] and not st["stamp_match"]:
        raise HTTPException(
            409,
            "拓扑切换未完成：拓扑就绪位与演算输入戳不同窗（半成品不得进价区）："
            f"就绪位 True / 就绪戳 {st['ready_input_stamp']} / "
            f"当前戳 {st['current_input_stamp']}；"
            f"拓扑桥接空桩（{STUB_MODULE}）未就绪，禁止出清",
        )
    raise HTTPException(
        409,
        f"拓扑切换未完成（phase={st['phase']}）：拓扑桥接空桩（{STUB_MODULE}）"
        "尚未被最新拓扑替换，禁止出清，正式结果不落新行",
    )


def check_clearing_window(
    conn: sqlite3.Connection, trade_date: str, period_id: int
) -> dict:
    """出清口调用：拓扑就绪核验，返回可写进审计包的同窗凭据。

    甲写法：调用方须在同一连接、同一事务内落正式结果；本函数只核验不提交。
    """
    st = topology_state(conn, trade_date)
    if not st["ready"]:
        _raise_not_ready(st)
    return {
        "trade_date": trade_date,
        "period_id": period_id,
        "version": st["version"],
        "status": st["status"],
        "input_stamp": st["current_input_stamp"],
        "ready_input_stamp": st["ready_input_stamp"],
        "stamp_match": st["stamp_match"],
        "ready_flag": st["ready_flag"],
        "bridge": st["bridge"],
    }


def bridge_stub_summary() -> dict:
    """空桩桥页自述：点名拓扑桥接空桩及其对出清的阻断。"""
    return {
        "module": STUB_MODULE,
        "status": "not_implemented",
        "bridge_state": STUB_STATE,
        "blocks_clearing": True,
        "switch_mutex": MUTEX_KEY,
        "ready_fields": ["ready_flag", "ready_input_stamp", "current_input_stamp"],
        "hint": "CIM 拓扑桥接未实现，切换只能停在 switching，半成品不得进价区",
    }


class SwitchBeginIn(BaseModel):
    attempt_id: str = ""


@router.get("/api/topology/{trade_date}/status")
def switch_status(trade_date: str, authorization: AuthHeader):
    require_user(authorization)
    with connect() as conn:
        return topology_state(conn, trade_date)


@router.post("/api/topology/{trade_date}/switch_begin")
def switch_begin(trade_date: str, body: SwitchBeginIn, authorization: AuthHeader):
    """发起拓扑切换：抢互斥 → 写 switching 桩态 → 释放互斥。

    空桩无法同步，状态停在 switching 且就绪位保持 0；后续出清一律被就绪门拦下。
    """
    user = require_dispatcher(authorization)
    with connect() as conn:
        acquire_mutex(
            conn,
            user,
            target=f"switch_begin:{trade_date}",
            detail=f"拓扑桥接空桩（{STUB_MODULE}）切换未完成",
        )
        try:
            row = conn.execute(
                "SELECT * FROM topology_switches WHERE trade_date=?", (trade_date,)
            ).fetchone()
            if row and row["status"] == "switching":
                write_audit(
                    conn,
                    user,
                    "争用失败",
                    MUTEX_KEY,
                    {"switching": True, "trade_date": trade_date},
                )
                conn.commit()
                raise HTTPException(409, "争用失败：该交易日拓扑切换已在进行中")
            version = (_to_int(row["version"]) if row else 0) + 1
            stamp = compute_input_stamp(conn, trade_date)
            ts = now_iso()
            conn.execute(
                """INSERT INTO topology_switches(trade_date,version,status,bridge_module,
                     bridge_state,ready_flag,input_stamp,ready_input_stamp,attempt_id,holder,
                     started_at,ready_at,updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(trade_date) DO UPDATE SET
                     version=excluded.version, status='switching',
                     bridge_module=excluded.bridge_module, bridge_state=excluded.bridge_state,
                     ready_flag=0, input_stamp=excluded.input_stamp, ready_input_stamp=NULL,
                     attempt_id=excluded.attempt_id, holder=excluded.holder,
                     started_at=excluded.started_at, ready_at=NULL,
                     updated_at=excluded.updated_at""",
                (
                    trade_date,
                    version,
                    "switching",
                    STUB_MODULE,
                    STUB_STATE,
                    0,
                    stamp,
                    None,
                    body.attempt_id,
                    user,
                    ts,
                    None,
                    ts,
                ),
            )
            write_audit(
                conn,
                user,
                "拓扑切换发起",
                f"topology:{trade_date}",
                {
                    "version": version,
                    "bridge_module": STUB_MODULE,
                    "bridge_state": STUB_STATE,
                    "mutex": MUTEX_KEY,
                    "input_stamp": stamp,
                },
            )
            conn.commit()
        except HTTPException:
            raise
        finally:
            release_mutex(conn, user)
        return topology_state(conn, trade_date)


@router.post("/api/topology/{trade_date}/mark_ready")
def mark_ready(trade_date: str, authorization: AuthHeader):
    """就绪落库：就绪位与当前演算输入戳同窗原子写入（须真实桥接已同步）。

    本版仅空桩 stub_501，一律拒绝置就绪，避免半成品假通。
    """
    user = require_dispatcher(authorization)
    with connect() as conn:
        acquire_mutex(conn, user, target=f"mark_ready:{trade_date}")
        try:
            row = conn.execute(
                "SELECT * FROM topology_switches WHERE trade_date=?", (trade_date,)
            ).fetchone()
            if not row or row["status"] != "switching":
                raise HTTPException(409, "无进行中的拓扑切换可置就绪")
            if row["bridge_state"] == STUB_STATE:
                raise HTTPException(
                    409,
                    f"拓扑桥接空桩（{STUB_MODULE}）未实现同步，无法置就绪；"
                    "半成品不得进价区",
                )
            stamp = compute_input_stamp(conn, trade_date)
            conn.execute(
                """UPDATE topology_switches
                   SET status='ready', ready_flag=1,
                       ready_input_stamp=?, input_stamp=?, ready_at=?, updated_at=?
                   WHERE trade_date=?""",
                (stamp, stamp, now_iso(), now_iso(), trade_date),
            )
            write_audit(
                conn,
                user,
                "拓扑切换完成",
                f"topology:{trade_date}",
                {"version": _to_int(row["version"]), "input_stamp": stamp},
            )
            conn.commit()
        except HTTPException:
            raise
        finally:
            release_mutex(conn, user)
        return topology_state(conn, trade_date)


@router.post("/api/topology/{trade_date}/release_mutex")
def release_mutex_endpoint(trade_date: str, authorization: AuthHeader):
    """人工复位：抢互斥 → 把进行中的切换标 failed → 释放互斥。"""
    user = require_dispatcher(authorization)
    with connect() as conn:
        acquire_mutex(
            conn,
            user,
            target=f"release_mutex:{trade_date}",
            detail="复位拓扑切换",
        )
        try:
            row = conn.execute(
                "SELECT status FROM topology_switches WHERE trade_date=?", (trade_date,)
            ).fetchone()
            if row and row["status"] == "switching":
                conn.execute(
                    """UPDATE topology_switches
                       SET status='failed', ready_flag=0, updated_at=?
                       WHERE trade_date=?""",
                    (now_iso(), trade_date),
                )
                write_audit(conn, user, "拓扑切换复位", f"topology:{trade_date}", {})
            conn.commit()
        except HTTPException:
            raise
        finally:
            release_mutex(conn, user)
    return {"released": True, "mutex_key": MUTEX_KEY}
