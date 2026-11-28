"""影音布置领域服务：设备安装位置合规检查、信号线路连通性校验、展位关联。"""
from __future__ import annotations
from typing import Any
from app.services import booth_link
from app.services.base import BaseModuleService
from app.store import store


class AudioVisualService(BaseModuleService):
    MODULE = "audio_visual"
    ENTITY = "影音设备"
    OPERATION_TERM = "调试设备"
    LIST_FIELDS = ["设备型号", "安装位置", "信号线路", "调试试音", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["设备型号", "安装位置", "信号线路"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"调试设备": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = []
    RELATED_MODULES = ["electrical", "booth"]

    def validate_entry(self, values: dict[str, Any]) -> list[str]:
        errors: list[str] = []
        model = str(values.get("设备型号", "")).strip()
        if not model:
            errors.append("设备型号不能为空")
        # 跨模块校验：影音设备备注说明应对应有效展位（统一走 booth_link 解释）
        association = booth_link.resolve_booth_remark(values.get(booth_link.REMARK_FIELD, ""))
        if association["candidates"] and not association["verifiable"]:
            errors.append(
                f"展位 {booth_link.error_label(values.get(booth_link.REMARK_FIELD, ''))} "
                "不存在，请先登记展位")
        return errors

    def validate_action(self, entry_id: int, action: str) -> tuple[bool, str]:
        if action == "调试设备":
            entry = store.find(self.MODULE, entry_id)
            if entry is None:
                return False, "影音设备不存在"
            # 检查关联展位用电已核验
            booth_no = booth_link.parse_booth_no(entry.get(booth_link.REMARK_FIELD, ""))
            if booth_no:
                circuits = store.booth_electrical(booth_no)
                confirmed = [c for c in circuits if c.get("status") == "已确认"]
                if not confirmed:
                    return False, f"展位 {booth_no} 用电回路尚未核验，影音设备不可调试"
        return True, ""

    def domain_snapshot(self) -> dict[str, Any]:
        base = super().domain_snapshot()
        rows = store.rows(self.MODULE)
        booth_linked = sum(
            1 for r in rows
            if booth_link.parse_booth_no(r.get(booth_link.REMARK_FIELD, ""))
        )
        base["booth_linked_count"] = booth_linked
        return base