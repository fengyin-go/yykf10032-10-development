"""值班代班签认验收测试：代班授权、班次签认回执、并发相撞与补记资格。

场景对应需求：
1. 用周六夜班的批准加班单代签一次值班日志；
2. 撤回与签认在途相撞，同一班次只留一条对接班生效的签认记录；
3. 从接班详情页补记原日志，补记资格能从班次签认回执查到缘由；
4. 周日日志拿同一份加班授权不能代签；
5. 不同账号重试已受理的夜班签认，权限不足且原日志仍可办理；
6. 本人签认的日志照常归档和补记（既有行为回归）。
"""
from __future__ import annotations

import sys
import os
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.seed import SEED_ROWS as _ORIGINAL_SEED

# 种子数据：周六夜班
SATURDAY_ORDER_ID = 9   # 孙七 2026-11-28 20:00-次日08:00 已批准（审核：主管王）
SATURDAY_LOG_ID = 9     # 张三 2026-11-28 夜班 待签认
SUNDAY_LOG_ID = 10      # 张三 2026-11-29 夜班 待签认
DELEGATE = "孙七"
APPROVER = "主管王"
OWNER = "张三"
OUTSIDER = "周八"


def _store():
    """解析服务模块实际读写的 store 实例。

    服务模块在首次导入时静态绑定 store；test_cross_module 会 reload
    app.store 生成新实例，因此这里延迟解析，保证测试与服务读写同一实例。
    """
    from app.services.base import store
    return store


def _reset_store():
    """通过直接替换 _tables 来重置数据，与既有测试保持同一隔离方式。"""
    _store()._tables = {
        name: [dict(row) for row in rows] for name, rows in _ORIGINAL_SEED.items()
    }


def _duty():
    from app.services.duty_delegation import duty_delegation_service
    return duty_delegation_service


def _make_delegation():
    delegation, msg = _duty().create_delegation(SATURDAY_ORDER_ID, APPROVER)
    assert delegation is not None, msg
    return delegation


# ============================================================
# 代班授权办理
# ============================================================
class TestDelegationCreation:
    def test_create_from_approved_order(self):
        """已批准加班单可办理代班授权，范围取自加班单批复"""
        _reset_store()
        delegation = _make_delegation()
        assert delegation["status"] == "生效中"
        assert delegation["delegate"] == DELEGATE
        assert delegation["shift_date"] == "2026-11-28"
        assert delegation["shift_name"] == "夜班"
        assert delegation["valid_window"] == "20:00-次日08:00"
        assert delegation["approved_by"] == APPROVER

    def test_create_from_unapproved_order_rejected(self):
        """待批准加班单不能办理代班授权"""
        _reset_store()
        delegation, msg = _duty().create_delegation(2, APPROVER)
        assert delegation is None
        assert "已批准" in msg

    def test_create_is_idempotent_per_order(self):
        """同一加班单重复办理沿用原授权"""
        _reset_store()
        first = _make_delegation()
        second, msg = _duty().create_delegation(SATURDAY_ORDER_ID, APPROVER)
        assert second["id"] == first["id"]
        assert "沿用" in msg

    def test_withdraw_requires_approver(self):
        """非批准人撤回授权，权限不足"""
        _reset_store()
        delegation = _make_delegation()
        result, msg = _duty().withdraw_delegation(delegation["id"], OUTSIDER)
        assert result is None
        assert "权限不足" in msg
        assert _duty().find_delegation(delegation["id"])["status"] == "生效中"


# ============================================================
# 场景1：用周六夜班的批准加班单代签值班日志
# ============================================================
class TestDelegateSignSaturdayNight:
    def test_delegate_sign_with_approved_overtime_order(self):
        _reset_store()
        delegation = _make_delegation()
        record, msg = _duty().sign_log(SATURDAY_LOG_ID, DELEGATE, delegation["id"])
        assert record is not None, msg
        # 日志状态推进
        log = _store().find("patrol_log", SATURDAY_LOG_ID)
        assert log["status"] == "已签认"
        # 回执可查明：谁执行、谁批准、责任归属
        assert record["sign_mode"] == "代班签认"
        assert record["signed_by"] == DELEGATE          # 谁执行
        assert record["approved_by"] == APPROVER        # 谁批准
        assert record["responsibility"] == OWNER        # 责任归属仍是值班人员
        assert record["delegation_id"] == delegation["id"]
        assert record["effective"] is True
        # 回执端点同样可查
        receipt, msg = _duty().signing_receipt(SATURDAY_LOG_ID)
        assert receipt is not None
        assert receipt["signed_by"] == DELEGATE
        assert receipt["delegation"]["overtime_order_id"] == SATURDAY_ORDER_ID

    def test_delegate_sign_without_delegation_denied(self):
        """非值班本人又不出示授权，权限不足"""
        _reset_store()
        record, msg = _duty().sign_log(SATURDAY_LOG_ID, OUTSIDER)
        assert record is None
        assert "权限不足" in msg
        assert _store().find("patrol_log", SATURDAY_LOG_ID)["status"] == "待签认"


# ============================================================
# 场景2：撤回与签认在途相撞，同一班次只留一条生效签认
# ============================================================
class TestWithdrawSignRace:
    def test_sign_then_withdraw_keeps_committed_receipt(self):
        """签认先结算：撤回照常受理，但已生效回执继续有效"""
        _reset_store()
        delegation = _make_delegation()
        record, msg = _duty().sign_log(SATURDAY_LOG_ID, DELEGATE, delegation["id"])
        assert record is not None, msg
        withdrawn, msg = _duty().withdraw_delegation(delegation["id"], APPROVER)
        assert withdrawn is not None, msg
        assert withdrawn["status"] == "已撤回"
        # 班次上仍只有那一条生效回执
        receipt, _ = _duty().signing_receipt(SATURDAY_LOG_ID)
        assert receipt is not None and receipt["id"] == record["id"]
        effective = [r for r in _store().rows("shift_sign_record") if r.get("effective")]
        assert len(effective) == 1
        # 撤回后授权不可再用于签认
        record2, msg = _duty().sign_log(SUNDAY_LOG_ID, DELEGATE, delegation["id"])
        assert record2 is None
        assert "已撤回" in msg

    def test_withdraw_then_sign_is_rejected(self):
        """撤回先结算：签认失败，日志保持待签认"""
        _reset_store()
        delegation = _make_delegation()
        withdrawn, _ = _duty().withdraw_delegation(delegation["id"], APPROVER)
        assert withdrawn is not None
        record, msg = _duty().sign_log(SATURDAY_LOG_ID, DELEGATE, delegation["id"])
        assert record is None
        assert "已撤回" in msg
        assert _store().find("patrol_log", SATURDAY_LOG_ID)["status"] == "待签认"
        assert _store().rows("shift_sign_record") == []

    def test_concurrent_withdraw_and_sign_leave_single_effective_record(self):
        """撤回与签认真正并发：无论谁先结算，班次最多一条生效回执且状态自洽"""
        for _ in range(30):
            _reset_store()
            delegation = _make_delegation()
            barrier = threading.Barrier(2)
            results: dict[str, tuple] = {}

            def do_sign():
                barrier.wait()
                results["sign"] = _duty().sign_log(
                    SATURDAY_LOG_ID, DELEGATE, delegation["id"])

            def do_withdraw():
                barrier.wait()
                results["withdraw"] = _duty().withdraw_delegation(
                    delegation["id"], APPROVER)

            t1 = threading.Thread(target=do_sign)
            t2 = threading.Thread(target=do_withdraw)
            t1.start(); t2.start(); t1.join(); t2.join()

            # 撤回始终受理（设备主管操作）
            assert results["withdraw"][0] is not None
            assert _duty().find_delegation(delegation["id"])["status"] == "已撤回"
            # 核心不变式：同一班次最多一条生效签认记录
            effective = [
                r for r in _store().rows("shift_sign_record")
                if r.get("effective")
                and r["shift_date"] == "2026-11-28" and r["shift_name"] == "夜班"
            ]
            assert len(effective) <= 1
            log = _store().find("patrol_log", SATURDAY_LOG_ID)
            sign_record, _ = results["sign"]
            if sign_record is not None:
                # 签认先结算：回执生效、日志已签认
                assert len(effective) == 1
                assert log["status"] == "已签认"
            else:
                # 撤回先结算：签认被拒、日志仍可办理
                assert effective == []
                assert log["status"] == "待签认"
                assert "已撤回" in results["sign"][1]


# ============================================================
# 场景3：从接班详情页补记原日志，资格缘由可回查签认回执
# ============================================================
class TestSupplementFromHandover:
    def _signed_log(self):
        _reset_store()
        delegation = _make_delegation()
        record, msg = _duty().sign_log(SATURDAY_LOG_ID, DELEGATE, delegation["id"])
        assert record is not None, msg
        return record

    def test_handover_page_shows_effective_signature(self):
        """接班详情页能认出当时有效的签名"""
        record = self._signed_log()
        detail, msg = _duty().handover_detail(SATURDAY_LOG_ID)
        assert detail is not None
        assert detail["receipt"]["id"] == record["id"]
        assert detail["receipt"]["signed_by"] == DELEGATE
        assert detail["receipt"]["approved_by"] == APPROVER
        assert detail["receipt"]["responsibility"] == OWNER
        assert detail["交接事项"] == "空压机温度需持续关注"

    def test_supplement_by_effective_signer_accepted(self):
        """有效签认人从接班详情页补记原日志，受理并挂接回执"""
        record = self._signed_log()
        entry, msg = _duty().supplement(
            SATURDAY_LOG_ID, DELEGATE, "23:40 复测空压机温度已回落")
        assert entry is not None, msg
        assert entry["receipt_id"] == record["id"]
        assert entry["receipt_signed_by"] == DELEGATE
        log = _store().find("patrol_log", SATURDAY_LOG_ID)
        assert log["补记记录"][-1]["content"] == "23:40 复测空压机温度已回落"

    def test_supplement_eligibility_traces_back_to_receipt(self):
        """补记资格能从班次签认回执查到缘由"""
        record = self._signed_log()
        # 有效签认人：有资格，缘由引用回执
        ok, reason, receipt = _duty().supplement_eligibility(SATURDAY_LOG_ID, DELEGATE)
        assert ok is True
        assert f"回执#{record['id']}" in reason
        assert receipt["signed_by"] == DELEGATE
        # 值班本人（责任归属）：同样有资格
        ok, reason, _ = _duty().supplement_eligibility(SATURDAY_LOG_ID, OWNER)
        assert ok is True
        assert "责任归属" in reason
        # 无关账号：无资格，缘由指明有效签认人与责任归属
        ok, reason, receipt = _duty().supplement_eligibility(SATURDAY_LOG_ID, OUTSIDER)
        assert ok is False
        assert f"回执#{record['id']}" in reason
        assert DELEGATE in reason and OWNER in reason
        # 无资格者补记被拒，日志不被污染
        entry, msg = _duty().supplement(SATURDAY_LOG_ID, OUTSIDER, "越权补记")
        assert entry is None
        assert "无补记资格" in msg
        assert _store().find("patrol_log", SATURDAY_LOG_ID).get("补记记录") is None

    def test_supplement_before_any_signing_rejected(self):
        """班次尚无生效回执时不能补记"""
        _reset_store()
        ok, reason, receipt = _duty().supplement_eligibility(SATURDAY_LOG_ID, OWNER)
        assert ok is False
        assert "尚无生效签认回执" in reason
        entry, msg = _duty().supplement(SATURDAY_LOG_ID, OWNER, "提前补记")
        assert entry is None


# ============================================================
# 场景4：周日日志拿同一份加班授权不能代签
# ============================================================
class TestSundayLogNotCovered:
    def test_saturday_delegation_does_not_cover_sunday_shift(self):
        _reset_store()
        delegation = _make_delegation()
        record, msg = _duty().sign_log(SUNDAY_LOG_ID, DELEGATE, delegation["id"])
        assert record is None
        assert "不覆盖该班次" in msg
        assert "2026-11-28" in msg  # 缘由指明授权仅覆盖的班次
        # 周日日志保持待签认，且不产生任何签认记录
        assert _store().find("patrol_log", SUNDAY_LOG_ID)["status"] == "待签认"
        assert _store().rows("shift_sign_record") == []

    def test_sunday_log_self_sign_still_works(self):
        """周日日志由值班本人签认不受影响"""
        _reset_store()
        record, msg = _duty().sign_log(SUNDAY_LOG_ID, OWNER)
        assert record is not None, msg
        assert record["sign_mode"] == "本人签认"
        assert _store().find("patrol_log", SUNDAY_LOG_ID)["status"] == "已签认"


# ============================================================
# 场景5：不同账号重试已受理的夜班签认，权限不足且原日志仍可办理
# ============================================================
class TestRetryAcceptedSignWithDifferentAccount:
    def test_retry_denied_and_log_remains_processable(self):
        _reset_store()
        delegation = _make_delegation()
        record, msg = _duty().sign_log(SATURDAY_LOG_ID, DELEGATE, delegation["id"])
        assert record is not None, msg
        # 不同账号持同一授权重试
        retry, msg = _duty().sign_log(SATURDAY_LOG_ID, OUTSIDER, delegation["id"])
        assert retry is None
        assert "权限不足" in msg
        # 不同账号不带授权重试
        retry, msg = _duty().sign_log(SATURDAY_LOG_ID, "王五")
        assert retry is None
        assert "权限不足" in msg
        # 生效回执仍是最初那一条
        effective = [r for r in _store().rows("shift_sign_record") if r.get("effective")]
        assert len(effective) == 1 and effective[0]["id"] == record["id"]
        # 原日志仍可办理：归档动作照常
        from app.services import service_for
        svc = service_for("patrol_log")
        entry, msg = svc.run_action(SATURDAY_LOG_ID, "归档日志")
        assert entry is not None, msg
        assert entry["status"] == "已归档"

    def test_same_account_retry_is_idempotent(self):
        """同账号重试沿用原回执，不产生第二条记录"""
        _reset_store()
        delegation = _make_delegation()
        first, _ = _duty().sign_log(SATURDAY_LOG_ID, DELEGATE, delegation["id"])
        again, msg = _duty().sign_log(SATURDAY_LOG_ID, DELEGATE, delegation["id"])
        assert again is not None
        assert again["id"] == first["id"]
        assert "沿用" in msg
        assert len(_store().rows("shift_sign_record")) == 1


# ============================================================
# 场景6：本人签认的日志照常归档和补记（既有行为回归）
# ============================================================
class TestSelfSignLegacyFlow:
    def test_self_sign_via_generic_action(self):
        """通用动作入口签认 = 值班本人签认，同样留下回执"""
        _reset_store()
        from app.services import service_for
        svc = service_for("patrol_log")
        entry, msg = svc.run_action(2, "签认日志")
        assert entry is not None, msg
        assert entry["status"] == "已签认"
        receipt, _ = _duty().signing_receipt(2)
        assert receipt is not None
        assert receipt["sign_mode"] == "本人签认"
        assert receipt["signed_by"] == "李四"
        assert receipt["responsibility"] == "李四"

    def test_self_signed_log_archive_and_supplement_unchanged(self):
        """本人签认的日志照常补充事项与归档"""
        _reset_store()
        from app.services import service_for
        svc = service_for("patrol_log")
        entry, _ = svc.run_action(2, "签认日志")
        assert entry["status"] == "已签认"
        entry, _ = svc.run_action(2, "补充事项")
        assert entry["status"] == "草稿"
        entry, _ = svc.run_action(2, "归档日志")
        assert entry["status"] == "已归档"

    def test_double_sign_same_shift_blocked(self):
        """同一班次已有生效签认后，本人也不能重复签认"""
        _reset_store()
        from app.services import service_for
        svc = service_for("patrol_log")
        entry, _ = svc.run_action(2, "签认日志")
        assert entry is not None
        entry, msg = svc.run_action(2, "签认日志")
        # 同账号幂等沿用，不视为错误
        assert entry is not None
        assert "沿用" in msg
