"""值班代班签认领域服务：代班授权生命周期、班次签认回执与补记资格。

业务规则：
- 代班授权只能由「已批准」的加班单办理而来，且只覆盖加班单批准的人员、
  班次和有效时段；授权可由批准人（设备主管）撤回，撤回不影响已生效的签认回执。
- 同一班次（值班日期+值班班次）最多留下一条对接班生效的签认回执；
  回执上能查明谁执行（signed_by）、谁批准（approved_by）以及责任归属
  （responsibility，始终是日志上的值班人员）。
- 本人签认（签认人即值班人员）不需要授权；非本人签认必须出示覆盖该班次的
  生效代班授权。
- 撤回与签认相撞时，两个操作经同一把锁串行结算：先到的生效，后到的收到
  明确的失败缘由，班次上始终只有一条生效回执。
- 接班人处理补记事项时，补记资格从当时有效的签认回执核对：值班本人或
  回执上的有效签认人才具备补记资格，缘由可回查回执。
"""
from __future__ import annotations

import threading
from datetime import datetime
from typing import Any

from app.store import store

DELEGATION_TABLE = "shift_delegation"
SIGN_RECORD_TABLE = "shift_sign_record"

DELEGATION_ACTIVE = "生效中"
DELEGATION_WITHDRAWN = "已撤回"

SIGN_MODE_SELF = "本人签认"
SIGN_MODE_DELEGATE = "代班签认"


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _next_id(rows: list[dict[str, Any]]) -> int:
    return max((int(row.get("id", 0)) for row in rows), default=0) + 1


def derive_shift_name(time_range: str) -> str:
    """按加班单起止时间推断班次，如「20:00-次日08:00」→ 夜班。"""
    start = str(time_range or "").split("-")[0].strip()
    try:
        hour = int(start.split(":")[0])
    except (ValueError, IndexError):
        return "白班"
    if hour >= 19 or hour < 7:
        return "夜班"
    if hour >= 15:
        return "中班"
    return "白班"


class DutyDelegationService:
    """代班授权与班次签认回执。

    不变式：同一班次最多一条 effective 签认回执。所有写操作经同一把锁
    串行化，保证并发的「撤回」与「签认」按到达顺序结算，不会留下半状态。
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()

    # ---------- 内部查询 ----------

    def _delegations(self) -> list[dict[str, Any]]:
        return store.rows(DELEGATION_TABLE)

    def _sign_records(self) -> list[dict[str, Any]]:
        return store.rows(SIGN_RECORD_TABLE)

    def find_delegation(self, delegation_id: int) -> dict[str, Any] | None:
        for row in self._delegations():
            if int(row.get("id", 0)) == delegation_id:
                return row
        return None

    def effective_record_for_log(self, log: dict[str, Any]) -> dict[str, Any] | None:
        """查该日志所在班次当前生效的签认回执。"""
        shift_date = str(log.get("值班日期", ""))
        shift_name = str(log.get("值班班次", "") or "白班")
        for row in self._sign_records():
            if (
                row.get("effective")
                and row.get("shift_date") == shift_date
                and row.get("shift_name") == shift_name
            ):
                return row
        return None

    # ---------- 代班授权 ----------

    def create_delegation(
        self,
        overtime_order_id: int,
        operator: str,
        shift_name: str | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        """依据已批准加班单办理代班授权。授权范围完全取自加班单批复内容。"""
        with self._lock:
            order = store.find("overtime_work", overtime_order_id)
            if order is None:
                return None, f"加班单 {overtime_order_id} 不存在"
            if order.get("status") != "已批准":
                return None, (
                    f"加班单 {overtime_order_id} 当前为「{order.get('status')}」，"
                    "只有已批准的加班单才能办理代班授权"
                )
            for row in self._delegations():
                if (
                    row.get("overtime_order_id") == overtime_order_id
                    and row.get("status") == DELEGATION_ACTIVE
                ):
                    return row, f"加班单 {overtime_order_id} 已有生效中的代班授权（#{row['id']}），直接沿用"
            delegation = {
                "id": _next_id(self._delegations()),
                "overtime_order_id": overtime_order_id,
                "delegate": str(order.get("申请人", "")),
                "shift_date": str(order.get("加班日期", "")),
                "shift_name": shift_name or derive_shift_name(str(order.get("起止时间", ""))),
                "valid_window": str(order.get("起止时间", "")),
                "approved_by": str(order.get("审核人员", "")),
                "registered_by": operator,
                "status": DELEGATION_ACTIVE,
                "created_at": _now(),
                "withdrawn_by": "",
                "withdrawn_at": "",
            }
            self._delegations().append(delegation)
            return delegation, (
                f"代班授权已办理：{delegation['delegate']} 可代班 "
                f"{delegation['shift_date']} {delegation['shift_name']}"
                f"（有效时段 {delegation['valid_window']}，批准人 {delegation['approved_by']}）"
            )

    def withdraw_delegation(
        self, delegation_id: int, operator: str
    ) -> tuple[dict[str, Any] | None, str]:
        """设备主管撤回代班授权。已生效的签认回执不受影响，仅阻止后续使用。"""
        with self._lock:
            delegation = self.find_delegation(delegation_id)
            if delegation is None:
                return None, f"代班授权 {delegation_id} 不存在"
            if delegation.get("status") == DELEGATION_WITHDRAWN:
                return delegation, f"代班授权 {delegation_id} 此前已撤回，无需重复操作"
            if operator != delegation.get("approved_by"):
                return None, (
                    f"权限不足：仅批准人 {delegation.get('approved_by')} 可撤回该授权"
                )
            delegation["status"] = DELEGATION_WITHDRAWN
            delegation["withdrawn_by"] = operator
            delegation["withdrawn_at"] = _now()
            return delegation, (
                f"代班授权 {delegation_id} 已撤回；已生效的签认回执继续有效，"
                "该授权不可再用于签认"
            )

    # ---------- 班次签认 ----------

    def sign_log(
        self,
        log_id: int,
        operator: str,
        delegation_id: int | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        """签认值班日志：本人直接签认，非本人须出示覆盖该班次的生效代班授权。

        返回 (签认回执, 消息)；失败时回执为 None 且日志状态不变。
        """
        with self._lock:
            log = store.find("patrol_log", log_id)
            if log is None:
                return None, f"日志 {log_id} 不存在或已归档"
            existing = self.effective_record_for_log(log)
            if existing is not None:
                if (
                    existing.get("signed_by") == operator
                    and int(existing.get("log_id", 0)) == log_id
                ):
                    return existing, (
                        f"该班次已由此账号签认生效（回执#{existing['id']}），沿用原回执"
                    )
                return None, (
                    f"权限不足：{log.get('值班日期')} {log.get('值班班次', '白班')} "
                    f"已由 {existing.get('signed_by')} 签认生效（回执#{existing['id']}），"
                    "同一班次只保留一条生效签认"
                )
            if operator == str(log.get("值班人员", "")):
                record = self._commit_sign(log, operator, SIGN_MODE_SELF,
                                          approved_by=operator, delegation_id=None)
                return record, (
                    f"日志已签认（本人签认，回执#{record['id']}，责任归属 {record['responsibility']}）"
                )
            if delegation_id is None:
                return None, (
                    f"权限不足：{operator} 不是值班人员 {log.get('值班人员')}，"
                    "代班签认须出示依据加班单办理的代班授权"
                )
            delegation = self.find_delegation(delegation_id)
            if delegation is None:
                return None, f"代班授权 {delegation_id} 不存在"
            if delegation.get("status") != DELEGATION_ACTIVE:
                return None, f"代班授权 {delegation_id} 已撤回，不能用于签认"
            if delegation.get("delegate") != operator:
                return None, (
                    f"权限不足：代班授权 {delegation_id} 仅覆盖 {delegation.get('delegate')}，"
                    f"{operator} 不在批准人员范围内"
                )
            if (
                delegation.get("shift_date") != str(log.get("值班日期", ""))
                or delegation.get("shift_name") != str(log.get("值班班次", "") or "白班")
            ):
                return None, (
                    f"代班授权 {delegation_id} 不覆盖该班次：仅覆盖 "
                    f"{delegation.get('shift_date')} {delegation.get('shift_name')}"
                    f"（{delegation.get('valid_window')}），"
                    f"本日志为 {log.get('值班日期')} {log.get('值班班次', '白班')}"
                )
            record = self._commit_sign(log, operator, SIGN_MODE_DELEGATE,
                                       approved_by=str(delegation.get("approved_by", "")),
                                       delegation_id=delegation_id)
            return record, (
                f"日志已签认（代班签认，回执#{record['id']}：执行 {operator}，"
                f"批准 {record['approved_by']}，责任归属 {record['responsibility']}）"
            )

    def _commit_sign(
        self,
        log: dict[str, Any],
        operator: str,
        mode: str,
        *,
        approved_by: str,
        delegation_id: int | None,
    ) -> dict[str, Any]:
        """写入生效签认回执并推进日志状态。调用方必须已持有锁并完成校验。"""
        record = {
            "id": _next_id(self._sign_records()),
            "log_id": int(log.get("id", 0)),
            "shift_date": str(log.get("值班日期", "")),
            "shift_name": str(log.get("值班班次", "") or "白班"),
            "sign_mode": mode,
            "signed_by": operator,
            "approved_by": approved_by,
            "responsibility": str(log.get("值班人员", "")),
            "delegation_id": delegation_id,
            "effective": True,
            "signed_at": _now(),
        }
        self._sign_records().append(record)
        log["status"] = "已签认"
        log["pending"] = False
        log["值班状态"] = "已完成"
        return record

    # ---------- 回执与接班详情 ----------

    def signing_receipt(self, log_id: int) -> tuple[dict[str, Any] | None, str]:
        """班次签认回执：谁执行、谁批准、责任归属以及授权来源。"""
        log = store.find("patrol_log", log_id)
        if log is None:
            return None, f"日志 {log_id} 不存在或已归档"
        record = self.effective_record_for_log(log)
        if record is None:
            return None, (
                f"{log.get('值班日期')} {log.get('值班班次', '白班')} 尚无生效签认回执"
            )
        receipt = dict(record)
        delegation_id = record.get("delegation_id")
        if delegation_id is not None:
            delegation = self.find_delegation(int(delegation_id))
            if delegation is not None:
                receipt["delegation"] = dict(delegation)
        return receipt, "签认回执已生成"

    def handover_detail(self, log_id: int) -> tuple[dict[str, Any] | None, str]:
        """接班详情页数据：日志、当时有效的签名、交接事项与补记记录。"""
        log = store.find("patrol_log", log_id)
        if log is None:
            return None, f"日志 {log_id} 不存在或已归档"
        receipt, _ = self.signing_receipt(log_id)
        detail = {
            "log": dict(log),
            "receipt": receipt,
            "交接事项": log.get("交接事项", ""),
            "待跟进项": log.get("待跟进项", ""),
            "补记记录": list(log.get("补记记录", [])),
        }
        return detail, "接班详情已就绪"

    # ---------- 补记 ----------

    def supplement_eligibility(
        self, log_id: int, operator: str
    ) -> tuple[bool, str, dict[str, Any] | None]:
        """补记资格核对：结论与缘由都可从当时有效的签认回执追溯。"""
        log = store.find("patrol_log", log_id)
        if log is None:
            return False, f"日志 {log_id} 不存在或已归档", None
        record = self.effective_record_for_log(log)
        if record is None:
            return False, (
                f"{log.get('值班日期')} {log.get('值班班次', '白班')} 尚无生效签认回执，"
                "须先完成签认才能补记"
            ), None
        if operator == str(log.get("值班人员", "")):
            return True, (
                f"回执#{record['id']}：{operator} 为值班本人（责任归属），具备补记资格"
            ), record
        if operator == record.get("signed_by"):
            return True, (
                f"回执#{record['id']}：{operator} 为该班次{record.get('sign_mode')}"
                f"的有效签认人（批准人 {record.get('approved_by')}），具备补记资格"
            ), record
        return False, (
            f"回执#{record['id']}：该班次有效签认人为 {record.get('signed_by')}、"
            f"责任归属 {record.get('responsibility')}，{operator} 均不是，无补记资格"
        ), record

    def supplement(
        self, log_id: int, operator: str, content: str
    ) -> tuple[dict[str, Any] | None, str]:
        """从接班详情页补记原日志：先按回执核对资格，再追加补记记录。"""
        content = str(content or "").strip()
        if not content:
            return None, "补记内容不能为空"
        with self._lock:
            eligible, reason, record = self.supplement_eligibility(log_id, operator)
            if not eligible or record is None:
                return None, reason
            log = store.find("patrol_log", log_id)
            assert log is not None  # 资格核对已确认日志存在
            entry = {
                "id": len(log.get("补记记录", [])) + 1,
                "operator": operator,
                "content": content,
                "receipt_id": record["id"],
                "receipt_signed_by": record["signed_by"],
                "created_at": _now(),
            }
            log.setdefault("补记记录", []).append(entry)
            return entry, f"补记已受理（{reason}）"


duty_delegation_service = DutyDelegationService()
