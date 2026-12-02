"""CIM 电网拓扑桥接空桩（501）。

BUGFIX-08：本空桩仍是 501，但拓扑切换/出清就绪门由 topology_svc 承载。
切换发起即点名本空桩为 stub_501 未就绪，正式出清被就绪门拦下。
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException

from auth import AuthHeader, require_user
from topology_svc import bridge_stub_summary

router = APIRouter(prefix="/api/stubs/cim_topology_bridge", tags=["stubs"])


@router.get("/")
def stub_info():
    return bridge_stub_summary()


@router.get("/nodes")
def topology_nodes(authorization: AuthHeader):
    require_user(authorization)
    raise HTTPException(
        501,
        "CIM 拓扑桥接未实现：拓扑切换无法完成（拓扑桥接空桩 cim_topology_bridge），"
        "切换中禁止正式出清",
    )


@router.post("/sync")
def sync_topology(authorization: AuthHeader):
    from auth import require_dispatcher

    require_dispatcher(authorization)
    raise HTTPException(
        501,
        "CIM 同步任务未实现（拓扑桥接空桩 cim_topology_bridge），"
        "拓扑就绪位无法置位，不得承接正式出清",
    )
