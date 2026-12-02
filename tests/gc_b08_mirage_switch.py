"""BUGFIX-08 乙：出清看板不得把切换中桩映成就绪（半成品不得进价区）。

采用甲写法落库（就绪核验与出清同事务），本册专盯乙写法的失败面：
- 「拓扑切换中仍出清成功」夹具下，看板若把 cim_topology_bridge 切换中的
  空桩状态渲染成 ready=true，即为假通；
- 就绪位与演算输入戳必须并排核对，任一侧漂移都不得视为就绪；
- 桩被误读为 synced 但输入戳不同窗时，看板仍须显示未就绪且禁出清。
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


def _begin(c: TestClient, h: dict, trade_date: str, attempt="mirage-a") -> dict:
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


def _board(c: TestClient, h: dict, pid: int) -> dict:
    return c.get(f"/api/market/dashboard/{pid}", headers=h).json()


def _period_counts(pid: int) -> tuple[int, int]:
    with connect() as conn:
        runs = conn.execute(
            "SELECT COUNT(*) c FROM clearing_runs WHERE period_id=?", (pid,)
        ).fetchone()["c"]
        snaps = conn.execute(
            "SELECT COUNT(*) c FROM clearing_snapshots WHERE period_id=?", (pid,)
        ).fetchone()["c"]
    return runs, snaps


def test_board_shows_switching_stub_not_ready():
    """失败测乙：切换中的空桩不得在看板上映成就绪。"""
    c = TestClient(app)
    h = _auth(c)
    trade_date, pid = _trade_and_period(c)
    assert c.post(f"/api/gates/{pid}/close", headers=h).status_code == 200
    sw = _begin(c, h, trade_date)

    topo = _board(c, h, pid)["topology"]
    assert topo["trade_date"] == trade_date
    assert topo["version"] == sw["version"]
    assert topo["bridge"]["module"] == "cim_topology_bridge"
    assert topo["bridge"]["state"] == "stub_501"
    assert topo["status"] == "switching"
    assert topo["phase"] == "in_progress"
    assert topo["ready"] is False
    assert topo["ready_flag"] is False
    assert topo["clearing_blocked"] is True
    assert topo["stamp_match"] is True
    assert topo["mutex_key"] == "拓扑切换互斥"
    # 空桩未就绪，出清看板不得报喜
    resp = _formal_run(c, h, pid)
    assert resp.status_code == 409, resp.text
    assert "拓扑切换未完成" in resp.json()["detail"]
    assert "拓扑桥接空桩" in resp.json()["detail"]


def test_board_does_not_fake_ready_when_stub_read_as_synced():
    """桩被误读为 synced，但就绪位与输入戳不同窗，看板仍须判未就绪。"""
    c = TestClient(app)
    h = _auth(c)
    trade_date, pid = _trade_and_period(c)
    sw = _begin(c, h, trade_date, attempt="mirage-b")
    assert (
        c.post(
            "/api/market/bids",
            headers=h,
            json={
                "period_id": pid,
                "unit_code": "U-TH-01",
                "segment_no": 2,
                "price_yuan_mwh": 410,
                "quantity_mwh": 30,
            },
        ).status_code
        == 200
    )
    assert c.post(f"/api/gates/{pid}/close", headers=h).status_code == 200
    with connect() as conn:
        conn.execute(
            """UPDATE topology_switches
               SET ready_flag=1, bridge_state='synced', status='switching'
               WHERE trade_date=? AND version=?""",
            (trade_date, sw["version"]),
        )
        conn.commit()
        assert compute_input_stamp(conn, trade_date) != sw["input_stamp"]

    topo = _board(c, h, pid)["topology"]
    assert topo["bridge"]["state"] == "synced"  # 桩字段被误读
    assert topo["ready_flag"] is True  # 就绪位被误翻
    assert topo["stamp_match"] is False  # 输入戳不同窗
    assert topo["ready"] is False  # 不得假通
    assert topo["clearing_blocked"] is True
    # 就绪位与输入戳并排可见，供核对
    assert topo["ready_input_stamp"] == sw["input_stamp"]
    assert topo["current_input_stamp"] != sw["input_stamp"]

    resp = _formal_run(c, h, pid)
    assert resp.status_code == 409, resp.text
    assert "同窗" in resp.json()["detail"]
    assert "输入戳" in resp.json()["detail"]


def test_board_ready_flag_and_stamp_side_by_side_near_ready():
    """同窗就绪后看板两栏对齐，出清放行。"""
    c = TestClient(app)
    h = _auth(c)
    trade_date, pid = _trade_and_period(c)
    sw = _begin(c, h, trade_date, attempt="mirage-c")
    with connect() as conn:
        stamp = compute_input_stamp(conn, trade_date)
        conn.execute(
            """UPDATE topology_switches
               SET status='ready', ready_flag=1, bridge_state='synced',
                   input_stamp=?, ready_at=?
               WHERE trade_date=? AND version=?""",
            (stamp, "2026-12-02T00:00:00", trade_date, sw["version"]),
        )
        conn.commit()
    topo = _board(c, h, pid)["topology"]
    assert topo["ready"] is True
    assert topo["ready_flag"] is True
    assert topo["stamp_match"] is True
    assert topo["clearing_blocked"] is False
    assert topo["ready_input_stamp"] == topo["current_input_stamp"] == stamp

    assert c.post(f"/api/gates/{pid}/close", headers=h).status_code == 200
    runs_before, snaps_before = _period_counts(pid)
    ok = _formal_run(c, h, pid)
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["topology"]["version"] == sw["version"]
    assert body["topology"]["input_stamp"] == stamp
    assert _period_counts(pid) == (runs_before + 1, snaps_before + 1)


def test_board_legacy_topology_without_switch_is_ready():
    """无切换记录时沿用现有拓扑（legacy 就绪），不得误报阻塞。"""
    c = TestClient(app)
    h = _auth(c)
    _trade_date, pid = _trade_and_period(c)
    topo = _board(c, h, pid)["topology"]
    assert topo["status"] == "legacy"
    assert topo["ready"] is True
    assert topo["clearing_blocked"] is False
    assert topo["bridge"]["module"] == "cim_topology_bridge"
    assert topo["version"] == 0
