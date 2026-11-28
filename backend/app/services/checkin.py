"""施工签到许可与回执：由可核实的参展商-展位关联开出，按查验号幂等确认。

设计要点（对应业务约束）：

* **凭据来源唯一**：许可只能由 :mod:`app.services.booth_link` 解释备注后
  生成的有效关联开出；备注无法核实归属的旧记录不会产生新凭据。
* **两处入口共用一套写入**：通用登记入口（``CheckinService.create_entry``）
  和签许可入口（:func:`issue_permit`）走同一个函数，同一关联只保留一笔
  生效中的签到。
* **同一查验号最多确认一笔**：确认流程在全局锁内完成「查重 + 落账」，
  旧单入口和新展位入口并发提交时也只会有一笔变为已确认。
* **换位冲突**：换位受理中（未生效）时，两处入口共用同一查验号只落一笔，
  实际可进入的仍是当前归属展位；换位生效后旧记录保留原展位，进入新展位
  需按新归属重新开凭据。
* **历史可回查**：签到记录上的 ``展位编号`` 是签发时的原归属，永不覆盖；
  实际可进入的展位记在 ``effective_booth_no``，由回执对外给出。
"""
from __future__ import annotations

import copy
import threading
from datetime import datetime, timedelta, timezone
from typing import Any

from app.services import booth_link
from app.services.base import BaseModuleService
from app.store import store

MODULE = "checkin"
ENTITY = "施工签到"

# 一次签到的有效期：确认后满 12 小时可再次办理新的签到。
CHECKIN_VALID_SECONDS = 12 * 3600
# 换位受理的预计审结时间，用于回执回答「何时能再次办理」。
TRANSFER_REVIEW_SECONDS = 30 * 60

_LOCK = threading.RLock()
_CHECKINS: list[dict[str, Any]] = []
_TRANSFERS: list[dict[str, Any]] = []
_IDS = {"checkin": 0, "transfer": 0}


def reset_checkin_ledger() -> None:
    """清空签到/换位台账（测试与本地重放使用）。"""
    with _LOCK:
        _CHECKINS.clear()
        _TRANSFERS.clear()
        _IDS["checkin"] = 0
        _IDS["transfer"] = 0
        store.rows(MODULE).clear()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat()


def _parse_iso(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _next_id(kind: str) -> int:
    _IDS[kind] += 1
    return _IDS[kind]


def _checkins_for(verification_no: str) -> list[dict[str, Any]]:
    """按查验号取签到；别名查验号与主查验号指向同一笔记录。"""
    vno = str(verification_no or "").strip()
    if not vno:
        return []
    return [
        r for r in _CHECKINS
        if r.get("查验号") == vno or vno in (r.get("查验号别名") or [])
    ]


def _pending_transfer(exhibitor_id: int) -> dict[str, Any] | None:
    for transfer in _TRANSFERS:
        if transfer.get("参展商编号") == exhibitor_id and transfer.get("status") == "受理中":
            return transfer
    return None


def _event(action: str, record: dict[str, Any], *, before: dict | None = None,
           extra: dict | None = None) -> None:
    payload_extra = {"booth_no": record.get("展位编号", ""), **dict(extra or {})}
    store.event_log.record(
        module=MODULE,
        entry_id=int(record.get("id", 0)),
        action=action,
        before=copy.deepcopy(before) if before else None,
        after=copy.deepcopy(record),
        extra=payload_extra,
    )


def _public_record(record: dict[str, Any]) -> dict[str, Any]:
    """对外返回签到记录时始终保留签发时的原展位，不因换位被改写。"""
    return copy.deepcopy(record)


def _mirror_to_store(record: dict[str, Any]) -> None:
    """把签到记录镜像到 ``store`` 的 checkin 表，便于概览统一聚合。

    台账仍是唯一事实来源；镜像只同步可展示字段，供 ``/api/overview`` 统计。
    """
    table = store.rows(MODULE)
    snapshot = {key: copy.deepcopy(record.get(key)) for key in (
        "id", "查验号", "参展商编号", "展位编号", "签到事由", "登记编号",
        "负责人", "生效版本", "备注说明", "status", "pending", "abnormal")}
    for row in table:
        if int(row.get("id", 0)) == int(record.get("id", 0)):
            row.clear()
            row.update(snapshot)
            return
    table.append(snapshot)


# ---------- 许可签发 ----------

def issue_permit(
    exhibitor_id: int,
    *,
    verification_no: str | None = None,
    booth_no: str | None = None,
    officer: str = "值班员",
    reason: str = "施工签到",
    entry: str = "签许可",
) -> dict[str, Any]:
    """为参展商开出一张施工签到许可。

    只有备注能核实出唯一展位归属的参展商才能开出凭据；同一关联或同一
    查验号已有生效中的签到时直接复用，不会登记成第二笔。
    """
    with _LOCK:
        exhibitor = store.find("exhibitor", int(exhibitor_id))
        if exhibitor is None:
            return {"ok": False, "code": "EXHIBITOR_NOT_FOUND",
                    "reason": f"参展商 {exhibitor_id} 不存在，不能开出签到凭据"}

        credential = booth_link.association_credential(exhibitor.get(booth_link.REMARK_FIELD, ""))
        if not credential["ok"]:
            return {
                "ok": False,
                "code": "UNVERIFIABLE_ASSOCIATION",
                "reason": f"参展商 {exhibitor_id} 的展位归属无法核实：{credential['reason']}，不能开出新的门禁凭据",
                "verification": credential,
            }

        target_booth = str(booth_no or credential["booth_no"]).strip()
        if target_booth != credential["booth_no"]:
            return {
                "ok": False,
                "code": "BOOTH_MISMATCH",
                "reason": f"参展商 {exhibitor_id} 当前归属展位 {credential['booth_no']}，不能为 {target_booth} 开出门禁凭据",
                "verification": credential,
            }

        vno = str(verification_no or "").strip() or _default_verification_no(exhibitor_id, target_booth)

        existing = _find_reusable(exhibitor_id, target_booth, vno)
        if existing is not None:
            return _issue_result(existing, idempotent=True,
                                 reason="该关联已有生效中的施工签到，复用原凭据")

        record = {
            "id": _next_id("checkin"),
            "查验号": vno,
            "参展商编号": int(exhibitor_id),
            "展位编号": target_booth,
            "签到事由": str(reason or "施工签到"),
            "登记编号": "",
            "负责人": str(officer or "值班员"),
            "生效版本": "v1.0",
            "备注说明": f"{ENTRY_LABEL.get(entry, entry)}：{target_booth}",
            "status": "待确认",
            "pending": True,
            "abnormal": False,
            "effective_booth_no": None,
            "credential": credential["credential"],
            "source": entry,
            "conflict": None,
            "created_at": _iso(_now()),
            "confirmed_at": None,
            "voided_at": None,
            "void_reason": "",
        }
        record["登记编号"] = f"CHKI-{record['id']:04d}"
        _CHECKINS.append(record)
        _mirror_to_store(record)
        _event("签发签到许可", record, extra={"verification_no": vno, "entry": entry})
        return _issue_result(record, idempotent=False, reason="施工签到许可已签发")


def _default_verification_no(exhibitor_id: int, booth_no: str) -> str:
    return f"CHK-EXH{int(exhibitor_id)}-{booth_no}"


ENTRY_LABEL = {"签许可": "值班员签发", "旧单": "旧单签到", "新展位": "新展位签到",
               "登记": "登记入口", "动作": "动作入口"}


def _find_reusable(exhibitor_id: int, booth_no: str, verification_no: str) -> dict[str, Any] | None:
    """同一关联或同一查验号已有生效记录时返回它，避免两处入口各记一笔。

    只有尚未确认的记录可以直接复用；已确认记录在同一查验号且仍处于有效期
    内时按幂等处理，超过有效期则视为新的工作，允许重新签发。
    """
    now = _now()
    for record in _CHECKINS:
        same_verification = record.get("查验号") == verification_no
        same_association = (
            record.get("参展商编号") == int(exhibitor_id)
            and record.get("展位编号") == booth_no
        )
        if record.get("status") == "待确认" and (same_verification or same_association):
            return record
        if same_verification and record.get("status") == "已确认":
            confirmed_at = _parse_iso(record.get("confirmed_at"))
            if confirmed_at is not None and now < confirmed_at + timedelta(seconds=CHECKIN_VALID_SECONDS):
                return record
    return None


def _issue_result(record: dict[str, Any], *, idempotent: bool, reason: str) -> dict[str, Any]:
    return {
        "ok": True,
        "code": "REUSED" if idempotent else "ISSUED",
        "idempotent": idempotent,
        "reason": reason,
        "entry": _public_record(record),
        "checkin_id": record.get("id"),
        "verification_no": record.get("查验号"),
        "booth_no": record.get("展位编号"),
        "credential": copy.deepcopy(record.get("credential")),
    }


# ---------- 签到确认（两处入口共用） ----------

def confirm_checkin(
    verification_no: str,
    *,
    booth_no: str | None = None,
    entry: str = "签到入口",
) -> dict[str, Any]:
    """按查验号确认签到；同一查验号最多落一笔已确认记录。

    ``booth_no`` 是当前入口想办理的展位（旧单入口传原展位，新展位入口传
    新展位）。实际能进哪个展位由确认时的真实归属决定，并写入回执。
    """
    vno = str(verification_no or "").strip()
    if not vno:
        return {"ok": False, "code": "MISSING_VERIFICATION_NO", "reason": "缺少查验号"}

    with _LOCK:
        records = _checkins_for(vno)
        if not records:
            return {"ok": False, "code": "CHECKIN_NOT_FOUND",
                    "reason": f"查验号 {vno} 没有对应的施工签到"}

        confirmed = [r for r in records if r.get("status") == "已确认"]
        if confirmed:
            return _receipt_result(confirmed[0], idempotent=True,
                                   reason="同一查验号已确认一笔，本次不再重复确认")

        primary = records[0]
        exhibitor = store.find("exhibitor", int(primary.get("参展商编号", 0)))
        if exhibitor is None:
            return {"ok": False, "code": "EXHIBITOR_NOT_FOUND",
                    "reason": f"参展商 {primary.get('参展商编号')} 不存在，不能确认签到"}

        credential = booth_link.association_credential(exhibitor.get(booth_link.REMARK_FIELD, ""))
        if not credential["ok"]:
            return {
                "ok": False,
                "code": "UNVERIFIABLE_ASSOCIATION",
                "reason": f"展位归属无法核实：{credential['reason']}，不能确认门禁凭据",
                "verification": credential,
            }

        effective_booth = credential["booth_no"]
        requested = str(booth_no or "").strip() or None
        transfer = _pending_transfer(int(primary.get("参展商编号", 0)))

        if requested and requested != effective_booth:
            # 换位尚未生效：两处入口仍然只落同一笔，实际可进入的仍是当前
            # 归属展位；回执会告知换位审结后可再次办理新展位签到。
            pending_new = transfer and transfer.get("新展位编号") == requested
            if pending_new:
                mapping_reason = (
                    f"换位仍在受理中，{requested} 尚未生效；本次按当前归属 "
                    f"{effective_booth} 确认，待换位生效后重新办理")
            else:
                mapping_reason = f"原展位 {requested} 已失效，按当前归属 {effective_booth} 落账"
        else:
            mapping_reason = ""

        target = _pick_record(records, effective_booth, requested)
        before = copy.deepcopy(target)
        now = _now()
        target["status"] = "已确认"
        target["pending"] = False
        target["effective_booth_no"] = effective_booth
        target["confirmed_at"] = _iso(now)
        target["source"] = entry
        target["conflict"] = _resolution_conflict(target, effective_booth, transfer)

        voided = 0
        for other in records:
            if other is target or other.get("status") != "待确认":
                continue
            other["status"] = "已作废"
            other["pending"] = False
            other["voided_at"] = _iso(now)
            other["void_reason"] = "同一查验号已确认一笔，重复签到合并"
            voided += 1

        _mirror_to_store(target)
        for other in records:
            if other is not target:
                _mirror_to_store(other)
        _event(
            "确认签到",
            target,
            before=before,
            extra={
                "verification_no": vno,
                "entry": entry,
                "requested_booth_no": requested,
                "effective_booth_no": effective_booth,
                "voided_duplicates": voided,
                "mapping_reason": mapping_reason,
            },
        )
        return _receipt_result(
            target,
            idempotent=False,
            reason=mapping_reason or "施工签到已确认",
            voided=voided,
        )


def _pick_record(records: list[dict[str, Any]], effective_booth: str,
                 requested: str | None) -> dict[str, Any]:
    """在两处入口的待确认记录中选出本次要落账的那一笔。"""
    candidates = [r for r in records if r.get("status") == "待确认"]
    for record in candidates:
        if record.get("展位编号") == effective_booth:
            return record
    if requested:
        for record in candidates:
            if record.get("展位编号") == requested:
                return record
    return candidates[0] if candidates else records[0]


def _resolution_conflict(record: dict[str, Any], effective_booth: str,
                         transfer: dict[str, Any] | None) -> dict[str, Any] | None:
    original = record.get("展位编号")
    if effective_booth != original:
        return {
            "type": "booth_reassigned",
            "original_booth_no": original,
            "effective_booth_no": effective_booth,
            "transfer_id": (transfer or {}).get("id"),
            "resolution": "按换位后的实际归属确认",
        }
    if transfer is not None:
        return {
            "type": "transfer_in_progress",
            "original_booth_no": original,
            "new_booth_no": transfer.get("新展位编号"),
            "transfer_id": transfer.get("id"),
            "resolution": "换位未生效，本次仍按原归属确认，换位生效后需重新办理",
        }
    return None


def void_checkin(entry_id: int, *, reason: str = "撤回记录") -> dict[str, Any]:
    """作废一笔待确认的签到（已确认记录保留，避免改写历史）。"""
    with _LOCK:
        record = _find_checkin(entry_id)
        if record is None:
            return {"ok": False, "code": "CHECKIN_NOT_FOUND", "reason": f"施工签到 {entry_id} 不存在"}
        if record.get("status") == "已确认":
            return {"ok": False, "code": "ALREADY_CONFIRMED",
                    "reason": "签到已确认，不能通过撤回改写历史"}
        before = copy.deepcopy(record)
        record["status"] = "已作废"
        record["pending"] = False
        record["voided_at"] = _iso(_now())
        record["void_reason"] = reason
        _mirror_to_store(record)
        _event("撤回签到", record, before=before, extra={"verification_no": record.get("查验号")})
        return {"ok": True, "reason": "施工签到已撤回", "entry": _public_record(record)}


# ---------- 换位受理 ----------

def request_transfer(
    exhibitor_id: int,
    new_booth_no: str,
    *,
    verification_no: str | None = None,
    officer: str = "主办方",
) -> dict[str, Any]:
    """提交换位申请；此时换位只是受理中，原归属仍然有效。"""
    with _LOCK:
        exhibitor = store.find("exhibitor", int(exhibitor_id))
        if exhibitor is None:
            return {"ok": False, "code": "EXHIBITOR_NOT_FOUND",
                    "reason": f"参展商 {exhibitor_id} 不存在，不能提交换位"}
        if store.find_booth(new_booth_no) is None:
            return {"ok": False, "code": "BOOTH_NOT_FOUND",
                    "reason": f"新展位 {new_booth_no} 不存在，无法受理换位"}

        current = booth_link.resolve_booth_remark(exhibitor.get(booth_link.REMARK_FIELD, ""))
        if current["booth_no"] == new_booth_no:
            return {"ok": False, "code": "SAME_BOOTH",
                    "reason": f"参展商 {exhibitor_id} 已在展位 {new_booth_no}"}
        if _pending_transfer(int(exhibitor_id)) is not None:
            return {"ok": False, "code": "TRANSFER_ALREADY_PENDING",
                    "reason": f"参展商 {exhibitor_id} 已有受理中的换位"}

        transfer = {
            "id": _next_id("transfer"),
            "参展商编号": int(exhibitor_id),
            "原展位编号": current["booth_no"],
            "新展位编号": str(new_booth_no).strip(),
            "查验号": str(verification_no or "").strip() or None,
            "status": "受理中",
            "pending": True,
            "负责人": officer,
            "受理时刻": _iso(_now()),
            "生效时刻": None,
            "新展位签到编号": None,
            "备注说明": f"换位受理中：{current['booth_no']} → {new_booth_no}",
        }
        _TRANSFERS.append(transfer)

        # 受理中的换位会带来一笔「新展位签到」；与旧单共用同一个查验号，
        # 后续两处入口确认时由 confirm_checkin 统一去重。
        vno = transfer["查验号"]
        if not vno:
            for record in _CHECKINS:
                if (record.get("参展商编号") == int(exhibitor_id)
                        and record.get("status") == "待确认"
                        and record.get("展位编号") == current["booth_no"]):
                    vno = record.get("查验号")
                    transfer["查验号"] = vno
                    break
        if vno:
            new_checkin = None
            for record in _checkins_for(vno):
                if (record.get("status") == "待确认"
                        and record.get("展位编号") == transfer["新展位编号"]):
                    new_checkin = record
                    break
            if new_checkin is None:
                new_checkin = _create_transfer_checkin(transfer, vno)
            else:
                transfer["新展位签到编号"] = new_checkin["id"]
            for record in _checkins_for(vno):
                if record.get("status") == "待确认" and record is not new_checkin:
                    record["conflict"] = {
                        "type": "transfer_in_progress",
                        "new_booth_no": transfer["新展位编号"],
                        "transfer_id": transfer["id"],
                    }

        _event(
            "受理换位",
            {**transfer, "id": transfer["id"]},
            extra={
                "booth_no": transfer["原展位编号"],
                "from_booth_no": transfer["原展位编号"],
                "to_booth_no": transfer["新展位编号"],
                "verification_no": transfer["查验号"],
            },
        )
        return {
            "ok": True,
            "code": "TRANSFER_ACCEPTED",
            "reason": f"换位已受理：{current['booth_no'] or '未核实'} → {transfer['新展位编号']}，尚未生效",
            "transfer": copy.deepcopy(transfer),
            "verification_no": transfer["查验号"],
            "new_checkin": _public_record(new_checkin) if transfer["新展位签到编号"] else None,
        }


def _create_transfer_checkin(transfer: dict[str, Any], verification_no: str) -> dict[str, Any]:
    record = {
        "id": _next_id("checkin"),
        "查验号": verification_no,
        "参展商编号": transfer["参展商编号"],
        "展位编号": transfer["新展位编号"],
        "签到事由": "换位后新展位签到",
        "登记编号": "",
        "负责人": transfer["负责人"],
        "生效版本": "v1.0",
        "备注说明": f"新展位签到：{transfer['新展位编号']}（换位受理中）",
        "status": "待确认",
        "pending": True,
        "abnormal": False,
        "effective_booth_no": None,
        "credential": None,
        "source": "新展位",
        "conflict": {"type": "transfer_in_progress", "transfer_id": transfer["id"]},
        "created_at": _iso(_now()),
        "confirmed_at": None,
        "voided_at": None,
        "void_reason": "",
    }
    record["登记编号"] = f"CHKI-{record['id']:04d}"
    _CHECKINS.append(record)
    _mirror_to_store(record)
    transfer["新展位签到编号"] = record["id"]
    _event("登记新展位签到", record, extra={"verification_no": verification_no, "entry": "新展位"})
    return record


def confirm_transfer(transfer_id: int) -> dict[str, Any]:
    """确认换位：更新参展商当前归属，原归属保留在换位单和旧签到记录上。"""
    with _LOCK:
        transfer = _find_transfer(transfer_id)
        if transfer is None:
            return {"ok": False, "code": "TRANSFER_NOT_FOUND", "reason": f"换位单 {transfer_id} 不存在"}
        if transfer.get("status") == "已生效":
            return {"ok": True, "code": "ALREADY_EFFECTIVE", "idempotent": True,
                    "reason": "换位已生效", "transfer": copy.deepcopy(transfer)}
        if transfer.get("status") != "受理中":
            return {"ok": False, "code": "TRANSFER_NOT_PENDING",
                    "reason": f"换位单 {transfer_id} 当前状态为 {transfer.get('status')}"}

        exhibitor = store.find("exhibitor", int(transfer["参展商编号"]))
        if exhibitor is None:
            return {"ok": False, "code": "EXHIBITOR_NOT_FOUND",
                    "reason": f"参展商 {transfer['参展商编号']} 不存在"}

        before = copy.deepcopy(exhibitor)
        old_remark = str(exhibitor.get(booth_link.REMARK_FIELD, ""))
        # 详情页仍要能查到原归属：显式保留原展位编号，备注改为新展位。
        if not exhibitor.get("原展位编号"):
            exhibitor["原展位编号"] = booth_link.resolve_booth_remark(old_remark)["booth_no"] or old_remark
        exhibitor[booth_link.REMARK_FIELD] = transfer["新展位编号"]
        exhibitor["换位生效时刻"] = _iso(_now())

        transfer["status"] = "已生效"
        transfer["pending"] = False
        transfer["生效时刻"] = exhibitor["换位生效时刻"]

        store.rebuild_indices()
        _event(
            "换位生效",
            exhibitor,
            before=before,
            extra={
                "booth_no": transfer["新展位编号"],
                "from_booth_no": transfer["原展位编号"],
                "to_booth_no": transfer["新展位编号"],
                "transfer_id": transfer["id"],
                "verification_no": transfer.get("查验号"),
            },
        )
        # 新展位的待确认签到转为可用；旧展位待确认签到保留原展位并标记冲突。
        for record in _CHECKINS:
            if record.get("参展商编号") != transfer["参展商编号"]:
                continue
            if record.get("status") != "待确认":
                continue
            if record.get("展位编号") == transfer["新展位编号"]:
                record["conflict"] = None
                record["credential"] = booth_link.association_credential(
                    exhibitor.get(booth_link.REMARK_FIELD, ""))["credential"]
            else:
                record["conflict"] = {
                    "type": "booth_reassigned",
                    "original_booth_no": record.get("展位编号"),
                    "effective_booth_no": transfer["新展位编号"],
                    "transfer_id": transfer["id"],
                }
        return {
            "ok": True,
            "code": "TRANSFER_EFFECTIVE",
            "reason": f"换位已生效：{transfer['原展位编号']} → {transfer['新展位编号']}",
            "transfer": copy.deepcopy(transfer),
            "exhibitor": copy.deepcopy(exhibitor),
            "association": booth_link.resolve_booth_remark(exhibitor.get(booth_link.REMARK_FIELD, "")),
        }


def _find_transfer(transfer_id: int) -> dict[str, Any] | None:
    for transfer in _TRANSFERS:
        if int(transfer.get("id", 0)) == int(transfer_id):
            return transfer
    return None


# ---------- 回执 / 详情 / 冲突 ----------

def _find_checkin(entry_id: int) -> dict[str, Any] | None:
    for record in _CHECKINS:
        if int(record.get("id", 0)) == int(entry_id):
            return record
    return None


def checkin_receipt(verification_no: str) -> dict[str, Any]:
    """实际签到回执：能进哪个展位、何时能再次办理。"""
    with _LOCK:
        records = _checkins_for(str(verification_no or "").strip())
        if not records:
            return {"ok": False, "code": "CHECKIN_NOT_FOUND",
                    "reason": f"查验号 {verification_no} 没有对应的施工签到"}

        confirmed = [r for r in records if r.get("status") == "已确认"]
        if not confirmed:
            pending = [r for r in records if r.get("status") == "待确认"]
            transfer = _pending_transfer(int(records[0].get("参展商编号", 0)))
            return {
                "ok": True,
                "code": "NOT_CONFIRMED",
                "verification_no": verification_no,
                "status": "待确认",
                "can_enter": False,
                "access_booth_no": None,
                "original_booth_no": records[0].get("展位编号"),
                "confirmed_count": 0,
                "pending_count": len(pending),
                "next_checkin_at": _next_checkin_at(None, transfer),
                "recheckin_allowed": False,
                "reason": "签到尚未确认，确认后才能进入展位",
            }
        return _receipt_result(confirmed[0], idempotent=False, reason="签到已确认")


def _receipt_result(record: dict[str, Any], *, idempotent: bool, reason: str,
                    voided: int = 0) -> dict[str, Any]:
    vno = record.get("查验号", "")
    transfer = _pending_transfer(int(record.get("参展商编号", 0)))
    confirmed = [r for r in _checkins_for(vno) if r.get("status") == "已确认"]
    effective = record.get("effective_booth_no") or record.get("展位编号")
    exhibitor = store.find("exhibitor", int(record.get("参展商编号", 0)))
    current = booth_link.parse_booth_no(
        exhibitor.get(booth_link.REMARK_FIELD, "")) if exhibitor else None
    # 换位已生效时，旧回执只对应原展位；进入新展位要按新归属重新办理。
    new_checkin_required = bool(
        current and current != effective and record.get("status") == "已确认")
    next_checkin_at = _next_checkin_at(record, transfer)
    if new_checkin_required:
        next_checkin_at = _iso(_now())
    return {
        "ok": True,
        "code": "ALREADY_CONFIRMED" if idempotent else "CONFIRMED",
        "idempotent": idempotent,
        "verification_no": vno,
        "receipt_no": f"RCPT-{vno}",
        "checkin_id": record.get("id"),
        "exhibitor_id": record.get("参展商编号"),
        "status": record.get("status"),
        "can_enter": record.get("status") == "已确认",
        "access_booth_no": effective if record.get("status") == "已确认" else None,
        "booth_no": effective,
        "original_booth_no": record.get("展位编号"),
        "current_booth_no": current,
        "transferred": effective != record.get("展位编号"),
        "new_checkin_required": new_checkin_required,
        "confirmed_at": record.get("confirmed_at"),
        "confirmed_count": len(confirmed),
        "voided_duplicates": voided,
        "conflict": copy.deepcopy(record.get("conflict")),
        "transfer_pending": transfer is not None,
        "next_checkin_at": next_checkin_at,
        "recheckin_allowed": new_checkin_required or _recheckin_allowed(record, transfer),
        "credential": copy.deepcopy(record.get("credential")),
        "reason": reason,
        "entry": _public_record(record),
    }


def _next_checkin_at(record: dict[str, Any] | None, transfer: dict[str, Any] | None) -> str | None:
    if transfer is not None:
        accepted = _parse_iso(transfer.get("受理时刻"))
        if accepted is not None:
            return _iso(accepted + timedelta(seconds=TRANSFER_REVIEW_SECONDS))
        return None
    if record is not None and record.get("status") == "已确认":
        confirmed_at = _parse_iso(record.get("confirmed_at"))
        if confirmed_at is not None:
            return _iso(confirmed_at + timedelta(seconds=CHECKIN_VALID_SECONDS))
    return None


def _recheckin_allowed(record: dict[str, Any] | None,
                       transfer: dict[str, Any] | None) -> bool:
    if transfer is not None:
        return False
    if record is None or record.get("status") != "已确认":
        return False
    next_at = _parse_iso(_next_checkin_at(record, transfer))
    return next_at is not None and _now() >= next_at


def checkin_detail(entry_id: int) -> dict[str, Any]:
    with _LOCK:
        record = _find_checkin(entry_id)
        if record is None:
            return {"ok": False, "code": "CHECKIN_NOT_FOUND",
                    "reason": f"施工签到 {entry_id} 不存在"}
        return {"ok": True, "entry": _public_record(record)}


def checkin_conflict(verification_no: str) -> dict[str, Any]:
    """查看查验号下旧签到与新归属的冲突情况。"""
    with _LOCK:
        records = _checkins_for(str(verification_no or "").strip())
        if not records:
            return {"ok": False, "code": "CHECKIN_NOT_FOUND",
                    "reason": f"查验号 {verification_no} 没有对应的施工签到"}
        exhibitor_id = int(records[0].get("参展商编号", 0))
        transfer = _pending_transfer(exhibitor_id)
        exhibitor = store.find("exhibitor", exhibitor_id)
        current = booth_link.resolve_booth_remark(
            exhibitor.get(booth_link.REMARK_FIELD, "") if exhibitor else "")
        old_booths = sorted({r.get("展位编号") for r in records if r.get("展位编号")})
        confirmed_records = [r for r in records if r.get("status") == "已确认"]
        original_booth = (
            confirmed_records[0].get("展位编号") if confirmed_records
            else records[0].get("展位编号")
        )
        conflict = bool(transfer) or (current["booth_no"] not in old_booths and current["booth_no"])
        return {
            "ok": True,
            "verification_no": verification_no,
            "conflict": conflict,
            "original_booth_no": original_booth,
            "original_booth_nos": old_booths,
            "current_booth_no": current["booth_no"],
            "transfer": copy.deepcopy(transfer),
            "confirmed_count": sum(1 for r in records if r.get("status") == "已确认"),
            "pending_count": sum(1 for r in records if r.get("status") == "待确认"),
            "reason": (
                "换位受理中，旧签到与新归属尚未生效" if transfer
                else "旧签到展位与当前归属不一致" if conflict
                else "旧签到与当前归属一致"
            ),
        }


# ---------- 列表 ----------

def list_checkins(*, filters: dict[str, str] | None = None,
                  keyword: str | None = None, status: str | None = None,
                  page: int = 1, size: int = 20) -> tuple[list[dict[str, Any]], int]:
    with _LOCK:
        rows = [_public_record(record) for record in _CHECKINS]
    for field, expected in (filters or {}).items():
        rows = [row for row in rows
                if expected.casefold() in str(row.get(field, "")).casefold()]
    if keyword:
        rows = [row for row in rows if keyword.casefold() in str(row.get("查验号", "")).casefold()]
    if status:
        rows = [row for row in rows if row.get("status") == status]
    total = len(rows)
    start = (page - 1) * size
    return rows[start:start + size], total


# ---------- 通用资源入口 ----------

class CheckinService(BaseModuleService):
    """施工签到模块：让通用登记入口和动作入口与许可签发共用一套写入。"""

    MODULE = "checkin"
    ENTITY = ENTITY
    OPERATION_TERM = "确认签到"
    LIST_FIELDS = ["查验号", "参展商编号", "展位编号", "签到事由", "登记编号",
                   "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["查验号", "参展商编号"]
    STATUS_ORDER = ["待确认", "已确认", "已作废"]
    ACTION_RULES = {"确认签到": "已确认", "撤回记录": "已作废"}
    NEGATIVE_ACTIONS = ["撤回记录"]
    RELATED_MODULES = ["exhibitor"]

    def list_entries(self, *, filters=None, keyword=None, status=None,
                     page=1, size=20):
        return list_checkins(filters=filters, keyword=keyword, status=status,
                             page=page, size=size)

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        return _find_checkin(entry_id)

    def validate_entry(self, values: dict[str, Any]) -> list[str]:
        errors: list[str] = []
        verification_no = str(values.get("查验号", "")).strip()
        try:
            exhibitor_id = int(str(values.get("参展商编号", "")).strip())
        except (TypeError, ValueError):
            errors.append("参展商编号必须为数字")
            return errors
        if store.find("exhibitor", exhibitor_id) is None:
            errors.append(f"参展商 {exhibitor_id} 不存在")
        if not verification_no:
            errors.append("查验号不能为空")
        return errors

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [field for field in self.REQUIRED_FIELDS
                   if not str(values.get(field) or "").strip()]
        if missing:
            return None, missing
        errors = self.validate_entry(values)
        if errors:
            return None, errors
        result = issue_permit(
            int(str(values.get("参展商编号")).strip()),
            verification_no=str(values.get("查验号")).strip(),
            booth_no=str(values.get("展位编号") or "").strip() or None,
            officer=str(values.get("负责人") or "值班员"),
            reason=str(values.get("签到事由") or "施工签到"),
            entry="登记",
        )
        if not result["ok"]:
            return None, [result["reason"]]
        return result["entry"], []

    def validate_action(self, entry_id: int, action: str) -> tuple[bool, str]:
        record = _find_checkin(entry_id)
        if record is None:
            return False, f"施工签到 {entry_id} 不存在或已归档"
        if action == "确认签到" and record.get("status") == "已确认":
            return False, "签到已确认，同一查验号最多确认一笔"
        if action == "撤回记录" and record.get("status") == "已确认":
            return False, "签到已确认，不能通过撤回改写历史"
        return True, ""

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        record = _find_checkin(entry_id)
        if record is None:
            return None, f"施工签到 {entry_id} 不存在或已归档"
        allowed, reason = self.validate_action(entry_id, action)
        if not allowed:
            return None, reason
        if action == "确认签到":
            result = confirm_checkin(str(record.get("查验号")), entry="动作")
        elif action == "撤回记录":
            result = void_checkin(entry_id)
        else:
            return None, f"动作「{action}」不属于施工签到可执行范围"
        if not result.get("ok"):
            return None, result.get("reason", "操作失败")
        return _find_checkin(entry_id), result.get("reason", "")
