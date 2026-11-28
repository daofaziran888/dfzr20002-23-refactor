"""参展商管理领域服务：合同金额校验、展品类别与展位匹配校验。

备注中的展位号解释统一走 :mod:`app.services.booth_link`，登记校验、
确认校验和关联查询共用同一份规则，不再各写一遍前缀判断。
"""
from __future__ import annotations

from typing import Any

from app.services import booth_link, checkin
from app.services.base import BaseModuleService
from app.store import store


class ExhibitorService(BaseModuleService):
    MODULE = "exhibitor"
    ENTITY = "参展商"
    OPERATION_TERM = "确认参展"
    LIST_FIELDS = ["企业名称", "展品类别", "联系人", "合同金额", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["企业名称", "展品类别", "联系人", "合同金额"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认参展": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = []
    RELATED_MODULES = ["booth", "checkin"]

    def validate_entry(self, values: dict[str, Any]) -> list[str]:
        errors: list[str] = []
        try:
            amount = float(str(values.get("合同金额", "0")).replace("万元", "").replace(",", "").strip())
            if amount <= 0:
                errors.append("合同金额必须大于0")
        except (ValueError, AttributeError):
            errors.append("合同金额格式不正确")
        # 跨模块校验：备注说明里的展位号必须能核实到已登记的展位
        remark = booth_link.resolve_booth_remark(values.get(booth_link.REMARK_FIELD, ""))
        if remark["candidates"] and not remark["verifiable"]:
            errors.append(
                f"展位 {booth_link.error_label(values.get(booth_link.REMARK_FIELD, ''))} "
                "不存在，请先登记展位")
        return errors

    def validate_action(self, entry_id: int, action: str) -> tuple[bool, str]:
        if action == "确认参展":
            entry = store.find(self.MODULE, entry_id)
            if entry is None:
                return False, "参展商不存在"
            # 检查关联展位是否已确认（解释规则与登记、关联查询一致）
            remark = booth_link.resolve_booth_remark(entry.get(booth_link.REMARK_FIELD, ""))
            booth = remark["booth"]
            if booth and booth.get("status") != "已确认":
                return False, f"关联展位 {remark['booth_no']} 尚未确认，参展商不能确认参展"
        return True, ""

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        entry, errors = super().create_entry(values)
        if entry is not None:
            # 登记成功的合法关联顺带开出查验凭据，供施工签到入口沿用。
            checkin.issue_permit(
                int(entry["id"]),
                booth_no=booth_link.parse_booth_no(entry.get(booth_link.REMARK_FIELD, "")),
                entry="登记",
                reason="参展商登记关联",
            )
        return entry, errors

    def domain_snapshot(self) -> dict[str, Any]:
        base = super().domain_snapshot()
        rows = self.related_rows("exhibitor")
        confirmed = [r for r in rows if r.get("status") == "已确认"]
        total_amount = 0.0
        for r in confirmed:
            try:
                total_amount += float(str(r.get("合同金额", "0")).replace("万元", "").replace(",", "").strip())
            except (ValueError, AttributeError):
                pass
        base["total_contract_amount"] = total_amount
        base["booth_linked"] = sum(
            1 for r in rows
            if booth_link.resolve_booth_remark(r.get(booth_link.REMARK_FIELD, ""))["verifiable"]
        )
        return base