"""BUGFIX-08 争用：抢「拓扑切换互斥」双成即败，半成品演算双成即败。

并发双请求脚本 scripts/race_gc_b08_topo.py 的 race_pair 在此复用。
甲写法下切换中正式出清整笔失败，因此两路出清不得有任何一路落正式行。
"""
import pytest
from fastapi.testclient import TestClient

from app import app
from db import connect, init_db
from topology_svc import MUTEX_KEY

from scripts.race_gc_b08_topo import race_pair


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


def _official_count(pid: int) -> int:
    with connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) c FROM clearing_snapshots WHERE period_id=?",
            (pid,),
        ).fetchone()["c"]


def test_race_switch_mutex_single_winner():
    """并发双请求抢拓扑互斥：恰一胜一败，版本只升一次。"""
    c = TestClient(app)
    h = _auth(c)
    trade_date, _pid = _trade_and_period(c)

    def _req(idx: int):
        return c.post(
            f"/api/topology/{trade_date}/switch_begin",
            headers=h,
            json={"attempt_id": f"race-{idx}"},
        )

    results = race_pair(_req)
    statuses = [r.status_code for r in results]
    assert statuses.count(200) == 1, statuses
    assert statuses.count(409) == 1, statuses
    loser = [r for r in results if r.status_code == 409][0]
    assert "争用失败" in loser.json()["detail"]

    with connect() as conn:
        version = conn.execute(
            "SELECT version, status, ready_flag FROM topology_switches WHERE trade_date=?",
            (trade_date,),
        ).fetchone()
        conflicts = conn.execute(
            "SELECT COUNT(*) c FROM audit_logs WHERE action='争用失败' AND target=?",
            (MUTEX_KEY,),
        ).fetchone()["c"]
        leftover = conn.execute(
            "SELECT COUNT(*) c FROM row_locks WHERE lock_key=?", (MUTEX_KEY,)
        ).fetchone()["c"]
    # 临界区结束即释放互斥，不遗留死锁
    assert leftover == 0
    assert version["version"] == 1  # 不得双升
    assert version["status"] == "switching"
    assert version["ready_flag"] == 0
    assert conflicts == 1


def test_race_switch_leaves_exactly_one_mutex_row():
    """败者不得留下第二把互斥，也不得写第二条切换尝试/第二个版本。"""
    c = TestClient(app)
    h = _auth(c)
    trade_date, _pid = _trade_and_period(c)
    first = c.post(
        f"/api/topology/{trade_date}/switch_begin", headers=h, json={"attempt_id": "a"}
    )
    assert first.status_code == 200
    dup = c.post(
        f"/api/topology/{trade_date}/switch_begin", headers=h, json={"attempt_id": "b"}
    )
    assert dup.status_code == 409
    with connect() as conn:
        n_locks = conn.execute(
            "SELECT COUNT(*) c FROM row_locks WHERE lock_key=?", (MUTEX_KEY,)
        ).fetchone()["c"]
        sw = conn.execute(
            "SELECT COUNT(*) c, MAX(version) v FROM topology_switches WHERE trade_date=?",
            (trade_date,),
        ).fetchone()
    assert n_locks == 0
    assert sw["c"] == 1
    assert sw["v"] == 1


def test_race_clearing_during_switch_not_double_succeed():
    """争用失败测：切换中双路出清，半成品演算不得双成。"""
    c = TestClient(app)
    h = _auth(c)
    trade_date, pid = _trade_and_period(c)
    assert c.post(f"/api/gates/{pid}/close", headers=h).status_code == 200
    sw = c.post(
        f"/api/topology/{trade_date}/switch_begin",
        headers=h,
        json={"attempt_id": "clearing-race"},
    ).json()
    assert sw["ready"] is False
    official_before = _official_count(pid)

    def _run(idx: int):
        return c.post(
            "/api/clearings/run",
            headers=h,
            json={"period_id": pid, "run_mode": "formal"},
        )

    results = race_pair(_run)
    successes = sum(1 for r in results if r.status_code == 200)
    with connect() as conn:
        runs = conn.execute(
            "SELECT COUNT(*) c FROM clearing_runs WHERE period_id=?", (pid,)
        ).fetchone()["c"]
        official_now = conn.execute(
            "SELECT COUNT(*) c FROM clearing_snapshots WHERE period_id=?", (pid,)
        ).fetchone()["c"]
    # 甲：切换中两路都必须被拒，不得双成、亦不得单成
    assert successes == 0, [r.status_code for r in results]
    assert all(r.status_code == 409 for r in results)
    assert runs == 0
    assert official_now == official_before


def test_race_begin_and_clearing_never_both_win():
    """抢互斥与出清并发：切换赢则出清败；半成品不得进正式价区。

    两路同时发起，出清若抢在切换写入前完成，属合法（此刻仍是 legacy 就绪
    拓扑），但其快照拓扑版本必须为 0；一旦切换已进入 switching，出清必须
    409。绝不允许出清快照记录成"半个新拓扑版本"。
    该断言对两种调度顺序都成立，故能稳定压出 TOCTOU。
    """
    c = TestClient(app)
    h = _auth(c)
    trade_date, pid = _trade_and_period(c)
    assert c.post(f"/api/gates/{pid}/close", headers=h).status_code == 200

    def _req(idx: int):
        if idx == 0:
            return c.post(
                f"/api/topology/{trade_date}/switch_begin",
                headers=h,
                json={"attempt_id": "ra-0"},
            )
        return c.post(
            "/api/clearings/run",
            headers=h,
            json={"period_id": pid, "run_mode": "formal"},
        )

    results = race_pair(_req)
    begin_status = results[0].status_code
    clearing_status = results[1].status_code
    assert begin_status == 200

    with connect() as conn:
        official = conn.execute(
            "SELECT COUNT(*) c FROM clearing_snapshots WHERE period_id=?", (pid,)
        ).fetchone()["c"]
        ready = conn.execute(
            "SELECT status, ready_flag, version FROM topology_switches WHERE trade_date=?",
            (trade_date,),
        ).fetchone()
    assert ready is not None
    assert ready["status"] == "switching"
    assert ready["ready_flag"] == 0

    if clearing_status == 200:
        # 出清合法抢在切换写入前完成：其快照必须是 legacy 拓扑（版本 0）
        with connect() as conn:
            payload = conn.execute(
                "SELECT detail_json FROM clearing_snapshots WHERE period_id=?",
                (pid,),
            ).fetchone()["detail_json"]
        assert '"version": 0' in payload
        assert '"status": "legacy"' in payload
    else:
        # 切换先落 switching：出清必须被就绪门拦下，正式区为空
        assert clearing_status == 409, results[1].text
        assert "拓扑切换未完成" in results[1].json()["detail"]
        assert official == 0

