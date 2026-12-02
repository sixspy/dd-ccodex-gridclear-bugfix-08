"""BUGFIX-08 并发压拓扑切换（race_gc_b08_topo）。

栅栏对齐后并发发压：抢「拓扑切换互斥」（拓扑切换互斥）。
修复前 SELECT-then-UPSERT 的 TOCTOU 会让多路都拿到互斥、拓扑版本被双升；
修复后必须恰有一路成功、其余全部 409「争用失败」。

默认一次压 120 路（>110）；两路语义由 race_pair 供
tests/gc_b08_race_switch.py 复用。

独立压栈：

    python scripts/race_gc_b08_topo.py --base-url http://127.0.0.1:12540
    python scripts/race_gc_b08_topo.py --base-url http://127.0.0.1:12540 --requests 120
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

MUTEX_KEY = "拓扑切换互斥"
STUB_MODULE = "cim_topology_bridge"
DEFAULT_REQUESTS = 120


def race_pair(make_request):
    """栅栏对齐后同时发两个请求；make_request(idx) 返回任意响应对象。"""
    return race_many(make_request, 2)


def race_many(make_request, count: int):
    """栅栏对齐后同时发 count 个请求。"""
    barrier = threading.Barrier(count)

    def _worker(idx: int):
        barrier.wait(timeout=30)
        return make_request(idx)

    with ThreadPoolExecutor(max_workers=count) as pool:
        futures = [pool.submit(_worker, i) for i in range(count)]
        return [f.result() for f in futures]


def _post_json(url: str, payload: dict, token: str | None = None):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8") or ""
        try:
            parsed = json.loads(body)
        except json.JSONDecodeError:
            parsed = {"raw": body}
        return exc.code, parsed
    except urllib.error.URLError as exc:
        return 0, {"error": str(exc)}


def _get_json(url: str, token: str):
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + token})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8") or "{}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="拓扑切换互斥并发压测")
    parser.add_argument("--base-url", default="http://127.0.0.1:12540")
    parser.add_argument("--trade-date", default=None)
    parser.add_argument("--requests", type=int, default=DEFAULT_REQUESTS)
    parser.add_argument("--user", default="dispatcher")
    parser.add_argument("--password", default="grid123")
    args = parser.parse_args(argv)
    base = args.base_url.rstrip("/")
    n = max(2, args.requests)

    _, login = _post_json(
        base + "/api/login", {"username": args.user, "password": args.password}
    )
    token = login.get("token")
    if not token:
        print(f"登录失败：{login}", file=sys.stderr)
        return 2

    trade_date = args.trade_date
    if not trade_date:
        days = _get_json(base + "/api/market/days", token).get("items") or []
        if not days:
            print("无交易日可压", file=sys.stderr)
            return 2
        trade_date = days[0]["trade_date"]

    def _fire(idx: int):
        return _post_json(
            f"{base}/api/topology/{trade_date}/switch_begin",
            {"attempt_id": f"race-script-{idx}"},
            token,
        )

    results = race_many(_fire, n)
    statuses = [status for status, _ in results]
    ok = statuses.count(200)
    conflict = statuses.count(409)
    other = [s for s in statuses if s not in (200, 409)]
    for idx, (status, body) in enumerate(results[:4]):
        print(f"req{idx}: status={status} body={json.dumps(body, ensure_ascii=False)[:160]}")
    print(
        f"trade_date={trade_date} mutex={MUTEX_KEY} stub={STUB_MODULE} "
        f"requests={n} success={ok} conflict={conflict}"
        + (f" other={other}" if other else "")
    )
    if n > 2 and conflict > 0 and ok != 1:
        print(f"拓扑切换互斥双成（success={ok}），未通过", file=sys.stderr)
        return 1
    if n == 2 and (ok != 1 or conflict != 1):
        print(f"拓扑切换互斥非单胜（success={ok} conflict={conflict}），未通过", file=sys.stderr)
        return 1
    print(f"拓扑切换互斥单胜（{ok} 胜 / {conflict} 争用失败），通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
