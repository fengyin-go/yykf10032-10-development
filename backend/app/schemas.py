"""通用接口契约；模块字段由领域服务持有，不再为每个模块复制一份模型类。"""
from __future__ import annotations

from typing import Any, Generic, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


class PageResult(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int = 1
    size: int = 20


class ActionResult(BaseModel):
    ok: bool
    message: str
    entry: dict[str, Any] | None = None


class EntryPayload(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)
    remark: str | None = None


class ActionPayload(BaseModel):
    action: str
    remark: str | None = None


# ======== 值班代班签认接口契约 ========

class DelegationCreatePayload(BaseModel):
    """依据已批准加班单办理代班授权。"""
    operator: str
    overtime_order_id: int
    shift_name: str | None = None  # 缺省时按加班单起止时间推断


class DelegationWithdrawPayload(BaseModel):
    """设备主管撤回代班授权。"""
    operator: str


class DutySignPayload(BaseModel):
    """签认值班日志：本人签认无需授权；代班签认须出示代班授权 id。"""
    operator: str
    delegation_id: int | None = None


class SupplementPayload(BaseModel):
    """从接班详情页补记原日志。"""
    operator: str
    content: str
