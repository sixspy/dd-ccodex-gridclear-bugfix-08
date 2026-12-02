"""BUGFIX-08 甲：拓扑切换未完成禁出清（就绪核验与出清同事务）。

夹具「拓扑切换中仍出清成功」：切换进行中（CIM 拓扑桥接空桩 cim_topology_bridge
未实现、切换无法就绪）时正式出清必须整笔拒写，正式结果不得新增行；
就绪标志与演算输入戳必须同窗，半成品不得进价区。
"""
import pytest
from fastapi.testclient import TestClient

from app import app
from db import connect, init_db
from topology_svc import compute_input_stamp


@pytest.fixture(autouse=True)
def _db(tmp_path, monkeypatch):
    monkeypatch.setattr("db.DB_PATH", tmp_path / "t.db")
    init_db()
    yield


def _auth(c: TestClient, user="dispatcher", password="grid123") -> dict:
    tok = c.post("/api/login", json={"username": user, "password": password}).json()[
        "token"
    ]
    return {"Authorization": "Bearer " + tok}


def _trade_and_period(c: TestClient) -> tuple[str, int]:
    periods = c.get("/api/market/periods", headers=_auth(c)).json()["items"]
    first = periods[0]
    return first["trade_date"], first["id"]


def _begin_switch(c: TestClient, h: dict, trade_date: str, attempt="switch-a") -> dict:
    resp = c.post(
        f"/api/topology/{trade_date}/switch_begin",
        headers=h,
        json={"attempt_id": attempt},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _formal_run(c: TestClient, h: dict, pid: int):
    return c.post(
        "/api/clearings/run",
        headers=h,
        json={"period_id": pid, "run_mode": "formal"},
    )


def _period_counts(pid: int) -> tuple[int, int]:
    with connect() as conn:
        runs = conn.execute(
            "SELECT COUNT(*) c FROM clearing_runs WHERE period_id=?", (pid,)
        ).fetchone()["c"]
        snaps = conn.execute(
            "SELECT COUNT(*) c FROM clearing_snapshots WHERE period_id=?", (pid,)
        ).fetchone()["c"]
    return runs, snaps


def test_topo_switch_in_progress_blocks_formal_clearing():
    """夹具「拓扑切换中仍出清成功」：切换中出清必须被拒且点名拓扑桥接空桩。"""
    c = TestClient(app)
    h = _auth(c)
    trade_date, pid = _trade_and_period(c)

    assert c.post(f"/api/gates/{pid}/close", headers=h).status_code == 200
    switch = _begin_switch(c, h, trade_date)
    # 切换开始即写明桥接空桩身份与未就绪状态
    assert switch["bridge"]["module"] == "cim_topology_bridge"
    assert switch["bridge"]["state"] == "stub_501"
    assert switch["ready"] is False
    assert switch["status"] == "switching"

    runs_before, snaps_before = _period_counts(pid)
    resp = _formal_run(c, h, pid)
    assert resp.status_code == 409, resp.text
    detail = resp.json()["detail"]
    assert "拓扑切换未完成" in detail
    assert "拓扑桥接空桩" in detail
    # 同事务：未完成则整笔失败，正式结果无新行
    runs_after, snaps_after = _period_counts(pid)
    assert (runs_after, snaps_after) == (runs_before, snaps_before)
    with connect() as conn:
        formal = conn.execute(
            """SELECT COUNT(*) c FROM settlement_entries
               WHERE period_id=? AND entry_kind='formal'""",
            (pid,),
        ).fetchone()["c"]
    assert formal == 0


def test_failure_formal_result_not_reuse_old_topology():
    """失败测甲：切换中旧拓扑正式结果不得再被沿用/新增。"""
    c = TestClient(app)
    h = _auth(c)
    trade_date, pid = _trade_and_period(c)

    assert c.post(f"/api/gates/{pid}/close", headers=h).status_code == 200
    first = _formal_run(c, h, pid)
    assert first.status_code == 200, first.text
    snap_id = first.json()["snapshot_id"]
    assert c.post(f"/api/snapshots/{snap_id}/seal", headers=h).status_code == 200
    assert (
        c.post("/api/settlements/post_formal", headers=h, json={"period_id": pid})
        .status_code
        == 200
    )

    with connect() as conn:
        old_formal = conn.execute(
            """SELECT COUNT(*) c FROM settlement_entries
               WHERE period_id=? AND entry_kind='formal'""",
            (pid,),
        ).fetchone()["c"]
        old_snap = conn.execute(
            "SELECT MAX(id) m FROM clearing_snapshots WHERE period_id=?", (pid,)
        ).fetchone()["m"]

    switch = _begin_switch(c, h, trade_date, attempt="switch-b")
    assert switch["ready"] is False

    blocked = _formal_run(c, h, pid)
    assert blocked.status_code == 409, blocked.text
    assert "拓扑切换未完成" in blocked.json()["detail"]

    with connect() as conn:
        new_formal = conn.execute(
            """SELECT COUNT(*) c FROM settlement_entries
               WHERE period_id=? AND entry_kind='formal'""",
            (pid,),
        ).fetchone()["c"]
        new_snap = conn.execute(
            "SELECT MAX(id) m FROM clearing_snapshots WHERE period_id=?", (pid,)
        ).fetchone()["m"]
    # 正式结果无新行，仍是旧拓扑下那一批，不得借切换中桩再出清
    assert new_formal == old_formal
    assert new_snap == old_snap


def test_half_finished_ready_flag_and_stamp_must_share_window():
    """补强核对零八：假就绪且输入戳已漂移，半成品不得进价区。"""
    c = TestClient(app)
    h = _auth(c)
    trade_date, pid = _trade_and_period(c)

    assert c.post(f"/api/gates/{pid}/close", headers=h).status_code == 200
    switch = _begin_switch(c, h, trade_date, attempt="switch-c")
    switch_stamp = switch["input_stamp"]
    with connect() as conn:
        # 切换开始后模拟申报侧补录（越过界面闸门直接落库），演算输入戳漂移
        conn.execute(
            """INSERT INTO bid_segments(period_id,unit_code,segment_no,price_yuan_mwh,
               quantity_mwh,bid_status,submitted_by,submitted_at)
               VALUES (?,?,?,?,?,?,?,?)""",
            (pid, "U-TH-01", 9, 999.0, 30.0, "submitted", "trader", "2026-12-02T00:00:00"),
        )
        conn.commit()
        drifted = compute_input_stamp(conn, trade_date)
        # 人为伪造"桩已就绪"：只翻就绪位，不同窗
        conn.execute(
            """UPDATE topology_switches
               SET status='ready', ready_flag=1, bridge_state='synced'
               WHERE trade_date=? AND status='switching'""",
            (trade_date,),
        )
        conn.commit()
    assert drifted != switch_stamp

    runs_before, snaps_before = _period_counts(pid)
    resp = _formal_run(c, h, pid)
    assert resp.status_code == 409, resp.text
    detail = resp.json()["detail"]
    assert "同窗" in detail
    assert "输入戳" in detail
    # 半成品不得进价区：无新行
    assert _period_counts(pid) == (runs_before, snaps_before)


def test_ready_flag_and_stamp_same_window_allows_formal():
    """正面：就绪位与演算输入戳同窗才放行，快照记拓扑版本。"""
    c = TestClient(app)
    h = _auth(c)
    trade_date, pid = _trade_and_period(c)

    switch = _begin_switch(c, h, trade_date, attempt="switch-d")
    with connect() as conn:
        stamp = compute_input_stamp(conn, trade_date)
        conn.execute(
            """UPDATE topology_switches
               SET status='ready', ready_flag=1, bridge_state='synced',
                   input_stamp=?, ready_at=?
               WHERE trade_date=? AND version=?""",
            (stamp, "2026-12-02T00:00:00", trade_date, switch["version"]),
        )
        conn.commit()
    assert c.post(f"/api/gates/{pid}/close", headers=h).status_code == 200

    ok = _formal_run(c, h, pid)
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["topology"]["version"] == switch["version"]
    assert body["topology"]["input_stamp"] == stamp
    with connect() as conn:
        snap = conn.execute(
            "SELECT detail_json FROM clearing_snapshots WHERE id=?",
            (body["snapshot_id"],),
        ).fetchone()
    assert str(switch["version"]) in snap["detail_json"]
    assert stamp in snap["detail_json"]
