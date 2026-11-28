"""值班日志领域服务：签认动作接入班次签认回执，其余动作沿用通用骨架。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.duty_delegation import duty_delegation_service


class PatrolLogService(BaseModuleService):
    MODULE = "patrol_log"
    ENTITY = "日志"
    OPERATION_TERM = "签认日志"
    LIST_FIELDS = ["值班日期", "值班人员", "值班班次", "本班事项", "异常处置", "交接事项", "待跟进项", "值班状态", "备注说明"]
    REQUIRED_FIELDS = ["值班日期", "值班人员", "本班事项"]
    STATUS_ORDER = ["草稿", "待签认", "已签认", "已归档"]
    ACTION_RULES = {"签认日志": "已签认", "补充事项": "草稿", "归档日志": "已归档"}
    NEGATIVE_ACTIONS = []

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        if action == "签认日志":
            # 通用动作入口不带账号，按既有约定视为值班本人签认；
            # 代班签认走 /api/duty/patrol-logs/{id}/sign 出示代班授权。
            log = self.get_entry(entry_id)
            if log is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
            record, message = duty_delegation_service.sign_log(
                entry_id, str(log.get("值班人员", "")))
            if record is None:
                return None, message
            return self.get_entry(entry_id), message
        return super().run_action(entry_id, action)
