"""参展商展位关联重构 + 施工签到/换位冲突的确定性测试。

覆盖的约束：
1. 登记与关联查询共用「备注说明」里的展位号解释；
2. 已有合法记录的查询输入输出不变，线上原有备注保持原来的读法；
3. 无法核实归属的旧记录不能开出新的门禁凭据；
4. 登记入口与签许可入口不会为同一关联登记成两笔施工签到；
5. 旧签到未确认时提交换位，两处入口按同一查验号最多确认一笔；
6. 原详情页保留原归属，回执给出实际可进/可再次办理的展位与时间。
"""
import sys
import unittest

import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.services import booth_link, checkin, exhibition, service_for
from app.store import store


class CheckinTestCase(unittest.TestCase):
    """每个用例都在干净的签到、换位台账上运行，并恢复参展商归属。"""

    def setUp(self):
        checkin.reset_checkin_ledger()
        self._snapshot = {
            row["id"]: dict(row) for row in store.rows("exhibitor")
        }
        self._extra_ids = set()

    def tearDown(self):
        rows = store.rows("exhibitor")
        rows[:] = [row for row in rows if row["id"] in self._snapshot]
        for row in rows:
            original = self._snapshot[row["id"]]
            row.clear()
            row.update(original)
        store.rebuild_indices()
        checkin.reset_checkin_ledger()

    def add_exhibitor(self, exhibitor_id: int, remark: str, name: str = "测试参展商") -> dict:
        row = {
            "id": exhibitor_id, "status": "已确认", "pending": False, "abnormal": False,
            "企业名称": name, "展品类别": "测试", "联系人": "测试", "合同金额": 10,
            "登记编号": f"EXHI-{exhibitor_id:04d}", "负责人": "张策展",
            "生效版本": "v1.0", "备注说明": remark,
        }
        store.rows("exhibitor").append(row)
        store.rebuild_indices()
        return row


class TestSharedBoothRemarkInterpretation(CheckinTestCase):
    def test_registration_and_query_agree_on_plain_remark(self):
        values = {
            "企业名称": "共用解析公司", "展品类别": "测试", "联系人": "测试",
            "合同金额": "10", "备注说明": "BOOT-A03",
        }
        errors = service_for("exhibitor").validate_entry(values)
        self.assertTrue(any("不存在" in error for error in errors))
        self.assertFalse(booth_link.resolve_booth_remark("BOOT-A03")["verifiable"])

    def test_suffixed_remark_resolves_to_unique_booth(self):
        result = booth_link.resolve_booth_remark("BOOT-A01主照明")
        self.assertTrue(result["verifiable"])
        self.assertEqual(result["booth_no"], "BOOT-A01")

    def test_multiple_booth_tokens_are_not_verifiable(self):
        result = booth_link.resolve_booth_remark("BOOT-A01 与 BOOT-A02 之间")
        self.assertFalse(result["verifiable"])
        self.assertTrue(result["ambiguous"])

    def test_query_output_unchanged_for_legal_record(self):
        result = exhibition.exhibitor_booth_info(1)
        self.assertTrue(result["ok"])
        self.assertEqual(result["booth_no"], "BOOT-A01")
        self.assertTrue(result["linked"])
        self.assertEqual(result["booth"]["展位编号"], "BOOT-A01")

    def test_query_keeps_original_reading_for_legacy_remark(self):
        self.add_exhibitor(901, "早期线下登记 无编号", "旧记录")
        result = exhibition.exhibitor_booth_info(901)
        self.assertEqual(result["booth_no"], "早期线下登记 无编号")
        self.assertIsNone(result["booth"])
        self.assertFalse(result["linked"])

    def test_booth_service_reuses_association_credential(self):
        credential = exhibition.booth_association_credential("BOOT-A01")
        self.assertTrue(credential["ok"])
        self.assertEqual(credential["credential"]["booth_no"], "BOOT-A01")
        # 展位编排确认展位时沿用同一解释，不再自己比对备注字符串
        booth_service = service_for("booth")
        allowed, reason = booth_service.validate_action(1, "确认展位")
        self.assertTrue(allowed, reason)


class TestUnverifiableLegacyRecords(CheckinTestCase):
    def test_legacy_without_booth_cannot_issue_permit(self):
        self.add_exhibitor(902, "早期线下登记 无编号", "无编号旧记录")
        result = checkin.issue_permit(902)
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "UNVERIFIABLE_ASSOCIATION")
        self.assertEqual(checkin.list_checkins()[1], 0)

    def test_legacy_with_unknown_booth_cannot_issue_permit(self):
        self.add_exhibitor(903, "BOOT-ZZ99", "失效编号旧记录")
        result = checkin.issue_permit(903)
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "UNVERIFIABLE_ASSOCIATION")

    def test_unverifiable_record_keeps_original_reading(self):
        self.add_exhibitor(904, "BOOT-ZZ99", "失效编号旧记录")
        result = exhibition.exhibitor_booth_info(904)
        self.assertEqual(result["booth_no"], "BOOT-ZZ99")
        self.assertFalse(result["linked"])


class TestTwoEntrypointsShareOneCheckin(CheckinTestCase):
    def test_issue_permit_twice_reuses_single_record(self):
        first = checkin.issue_permit(1, verification_no="V-DUP")
        second = checkin.issue_permit(1, verification_no="V-DUP")
        self.assertTrue(first["ok"] and second["ok"])
        self.assertTrue(second["idempotent"])
        self.assertEqual(checkin.list_checkins()[1], 1)

    def test_registration_entry_and_permit_entry_share_association(self):
        self.add_exhibitor(905, "BOOT-B01", "登记即关联")
        created, errors = service_for("exhibitor").create_entry({
            "企业名称": "另一个", "展品类别": "测试", "联系人": "测试",
            "合同金额": "10", "备注说明": "BOOT-B01",
        })
        self.assertEqual(errors, [])
        # 通用登记入口已经为同一关联开出一张许可
        rows, total = checkin.list_checkins()
        self.assertEqual(total, 1)
        permit = checkin.issue_permit(int(created["id"]), booth_no="BOOT-B01", entry="签许可")
        self.assertTrue(permit["ok"])
        self.assertTrue(permit["idempotent"])
        self.assertEqual(checkin.list_checkins()[1], 1)

    def test_checkin_service_registration_uses_same_writer(self):
        service = service_for("checkin")
        entry, errors = service.create_entry({
            "查验号": "V-SERVICE", "参展商编号": "1", "展位编号": "BOOT-A01",
        })
        self.assertEqual(errors, [])
        self.assertEqual(entry["展位编号"], "BOOT-A01")
        entry, errors = service.create_entry({
            "查验号": "V-SERVICE", "参展商编号": "1", "展位编号": "BOOT-A01",
        })
        self.assertEqual(errors, [])
        self.assertEqual(checkin.list_checkins()[1], 1)

    def test_registration_for_wrong_booth_is_rejected(self):
        service = service_for("checkin")
        entry, errors = service.create_entry({
            "查验号": "V-WRONG", "参展商编号": "1", "展位编号": "BOOT-A02",
        })
        self.assertIsNone(entry)
        self.assertTrue(any("不能为" in error for error in errors))


class TestTransferConflictScenario(CheckinTestCase):
    """值班员签旧展位 → 换位受理中 → 两处入口按同一查验号办理。"""

    def setUp(self):
        super().setUp()
        self.permit = checkin.issue_permit(
            1, verification_no="V-CHK-A01", officer="值班员")
        self.transfer = checkin.request_transfer(
            1, "BOOT-A02", verification_no="V-CHK-A01")

    def test_permit_keeps_original_booth_before_confirmation(self):
        self.assertTrue(self.permit["ok"])
        self.assertEqual(self.permit["entry"]["展位编号"], "BOOT-A01")

    def test_transfer_is_pending_and_does_not_rewrite_assignment(self):
        self.assertTrue(self.transfer["ok"])
        self.assertEqual(self.transfer["transfer"]["status"], "受理中")
        self.assertEqual(exhibition.exhibitor_booth_info(1)["booth_no"], "BOOT-A01")

    def test_two_entrypoints_confirm_only_one(self):
        old = checkin.confirm_checkin("V-CHK-A01", booth_no="BOOT-A01", entry="旧单")
        new = checkin.confirm_checkin("V-CHK-A01", booth_no="BOOT-A02", entry="新展位")
        self.assertTrue(old["ok"] and new["ok"])
        self.assertEqual(old["confirmed_count"], 1)
        self.assertEqual(new["confirmed_count"], 1)
        self.assertTrue(new["idempotent"])
        self.assertEqual(checkin.list_checkins(status="已确认")[1], 1)
        # 实际可进入的仍是当前归属展位，新展位尚未生效
        self.assertEqual(old["access_booth_no"], "BOOT-A01")
        self.assertTrue(old["transfer_pending"])
        self.assertFalse(old["recheckin_allowed"])

    def test_detail_page_still_shows_original_booth(self):
        old = checkin.confirm_checkin("V-CHK-A01", booth_no="BOOT-A01", entry="旧单")
        detail = checkin.checkin_detail(old["checkin_id"])
        self.assertEqual(detail["entry"]["展位编号"], "BOOT-A01")

    def test_receipt_answers_booth_and_next_time(self):
        checkin.confirm_checkin("V-CHK-A01", booth_no="BOOT-A01", entry="旧单")
        receipt = checkin.checkin_receipt("V-CHK-A01")
        self.assertTrue(receipt["can_enter"])
        self.assertEqual(receipt["access_booth_no"], "BOOT-A01")
        self.assertIsNotNone(receipt["next_checkin_at"])
        self.assertFalse(receipt["recheckin_allowed"])
        self.assertEqual(receipt["confirmed_count"], 1)

    def test_transfer_effective_then_old_detail_keeps_original(self):
        old = checkin.confirm_checkin("V-CHK-A01", booth_no="BOOT-A01", entry="旧单")
        result = checkin.confirm_transfer(self.transfer["transfer"]["id"])
        self.assertTrue(result["ok"])
        self.assertEqual(exhibition.exhibitor_booth_info(1)["booth_no"], "BOOT-A02")
        detail = checkin.checkin_detail(old["checkin_id"])
        self.assertEqual(detail["entry"]["展位编号"], "BOOT-A01")

    def test_conflict_snapshot_reports_both_sides(self):
        checkin.confirm_checkin("V-CHK-A01", booth_no="BOOT-A01", entry="旧单")
        conflict = checkin.checkin_conflict("V-CHK-A01")
        self.assertTrue(conflict["conflict"])
        self.assertEqual(conflict["original_booth_no"], "BOOT-A01")
        self.assertEqual(conflict["current_booth_no"], "BOOT-A01")
        self.assertEqual(conflict["confirmed_count"], 1)

    def test_new_checkin_after_transfer_effective(self):
        old = checkin.confirm_checkin("V-CHK-A01", booth_no="BOOT-A01", entry="旧单")
        checkin.confirm_transfer(self.transfer["transfer"]["id"])
        receipt = checkin.checkin_receipt("V-CHK-A01")
        self.assertTrue(receipt["new_checkin_required"])
        self.assertEqual(receipt["original_booth_no"], "BOOT-A01")
        self.assertEqual(receipt["current_booth_no"], "BOOT-A02")
        self.assertIsNotNone(receipt["next_checkin_at"])
        # 同一查验号下旧单仍只确认一笔，不会二次落账
        again = checkin.confirm_checkin("V-CHK-A01", booth_no="BOOT-A02", entry="新展位")
        self.assertTrue(again["idempotent"])
        self.assertEqual(again["confirmed_count"], 1)
        self.assertEqual(checkin.list_checkins(status="已确认")[1], 1)
        detail = checkin.checkin_detail(old["checkin_id"])
        self.assertEqual(detail["entry"]["展位编号"], "BOOT-A01")
        # 新展位要按新归属重新开一张凭据
        fresh = checkin.issue_permit(1, verification_no="V-CHK-A02")
        self.assertTrue(fresh["ok"])
        self.assertEqual(fresh["booth_no"], "BOOT-A02")

    def test_receipt_before_any_confirmation(self):
        receipt = checkin.checkin_receipt("V-CHK-A01")
        self.assertFalse(receipt["can_enter"])
        self.assertIsNone(receipt["access_booth_no"])
        self.assertIsNotNone(receipt["next_checkin_at"])


class TestCheckinModuleService(unittest.TestCase):
    def test_checkin_registered_as_module(self):
        self.assertIsNotNone(service_for("checkin"))
        self.assertIn("checkin", {service.MODULE for service in
                                  [service_for("checkin")]})

    def test_confirmed_checkin_cannot_be_voided(self):
        checkin.reset_checkin_ledger()
        try:
            permit = checkin.issue_permit(2, verification_no="V-VOID")
            checkin.confirm_checkin("V-VOID", booth_no="BOOT-A02")
            ok, reason = service_for("checkin").validate_action(
                permit["checkin_id"], "撤回记录")
            self.assertFalse(ok)
            self.assertIn("已确认", reason)
        finally:
            checkin.reset_checkin_ledger()


if __name__ == "__main__":
    unittest.main(verbosity=2)
