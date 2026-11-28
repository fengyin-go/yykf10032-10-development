"""值班代班签认接口：代班授权办理/撤回、班次签认、签认回执、接班详情与补记。

与通用资源路由分离：这里的每个端点都带操作账号，权限判断由
app.services.duty_delegation 完成，路由层不做业务判断。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query

from app.schemas import (
    ActionResult,
    DelegationCreatePayload,
    DelegationWithdrawPayload,
    DutySignPayload,
    SupplementPayload,
)
from app.services.duty_delegation import duty_delegation_service

router = APIRouter(prefix="/api/duty", tags=["值班代班"])


@router.post("/delegations", response_model=ActionResult)
def create_delegation(payload: DelegationCreatePayload) -> ActionResult:
    """依据已批准加班单办理代班授权，授权范围取自加班单批复。"""
    delegation, message = duty_delegation_service.create_delegation(
        payload.overtime_order_id, payload.operator.strip(), payload.shift_name)
    return ActionResult(ok=delegation is not None, message=message, entry=delegation)


@router.get("/delegations/{delegation_id}", response_model=dict)
def get_delegation(delegation_id: int) -> dict[str, Any]:
    """查看代班授权详情（覆盖人员、班次、有效时段、批准人、当前状态）。"""
    delegation = duty_delegation_service.find_delegation(delegation_id)
    if delegation is None:
        return {"ok": False, "message": f"代班授权 {delegation_id} 不存在"}
    return {"ok": True, "delegation": delegation}


@router.post("/delegations/{delegation_id}/withdraw", response_model=ActionResult)
def withdraw_delegation(delegation_id: int, payload: DelegationWithdrawPayload) -> ActionResult:
    """设备主管撤回代班授权；已生效的签认回执继续有效。"""
    delegation, message = duty_delegation_service.withdraw_delegation(
        delegation_id, payload.operator.strip())
    return ActionResult(ok=delegation is not None, message=message, entry=delegation)


@router.post("/patrol-logs/{log_id}/sign", response_model=ActionResult)
def sign_patrol_log(log_id: int, payload: DutySignPayload) -> ActionResult:
    """签认值班日志：本人直接签认；代班签认须出示覆盖该班次的生效授权。"""
    record, message = duty_delegation_service.sign_log(
        log_id, payload.operator.strip(), payload.delegation_id)
    return ActionResult(ok=record is not None, message=message, entry=record)


@router.get("/patrol-logs/{log_id}/receipt", response_model=dict)
def signing_receipt(log_id: int) -> dict[str, Any]:
    """班次签认回执：谁执行、谁批准、责任归属及授权来源。"""
    receipt, message = duty_delegation_service.signing_receipt(log_id)
    if receipt is None:
        return {"ok": False, "message": message}
    return {"ok": True, "message": message, "receipt": receipt}


@router.get("/patrol-logs/{log_id}/handover", response_model=dict)
def handover_detail(log_id: int) -> dict[str, Any]:
    """接班详情页：日志、当时有效的签名、交接事项与补记记录。"""
    detail, message = duty_delegation_service.handover_detail(log_id)
    if detail is None:
        return {"ok": False, "message": message}
    return {"ok": True, "message": message, **detail}


@router.get("/patrol-logs/{log_id}/supplement-eligibility", response_model=dict)
def supplement_eligibility(
    log_id: int, operator: str = Query(default="")
) -> dict[str, Any]:
    """补记资格查询：结论与缘由均可从班次签认回执追溯。"""
    eligible, reason, record = duty_delegation_service.supplement_eligibility(
        log_id, operator.strip())
    return {
        "ok": True,
        "eligible": eligible,
        "reason": reason,
        "receipt": record,
    }


@router.post("/patrol-logs/{log_id}/supplements", response_model=ActionResult)
def supplement_patrol_log(log_id: int, payload: SupplementPayload) -> ActionResult:
    """从接班详情页补记原日志：按当时有效的签认回执核对补记资格。"""
    entry, message = duty_delegation_service.supplement(
        log_id, payload.operator.strip(), payload.content)
    return ActionResult(ok=entry is not None, message=message, entry=entry)
