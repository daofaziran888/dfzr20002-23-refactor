"""施工签到与换位接口：许可签发、按查验号确认、回执、冲突与换位受理。

路径固定在 ``/api/checkin`` 下，注册顺序放在通用资源路由之前，避免
``/api/{module}/{entry_id}`` 把 ``permits``、``receipt`` 等固定路径吃掉。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.services import checkin

checkin_router = APIRouter(prefix="/api/checkin", tags=["施工签到"])


class PermitPayload(BaseModel):
    exhibitor_id: int
    verification_no: str | None = None
    booth_no: str | None = None
    officer: str = "值班员"
    reason: str = "施工签到"


class ConfirmPayload(BaseModel):
    booth_no: str | None = None
    entry: str = "签到入口"


class TransferPayload(BaseModel):
    exhibitor_id: int
    new_booth_no: str
    verification_no: str | None = None
    officer: str = "主办方"


class ReceiptPayload(BaseModel):
    days: int = Field(default=0, ge=0)


@checkin_router.post("/permits")
def issue_permit(payload: PermitPayload) -> dict[str, Any]:
    """值班员为参展商签发施工签到许可（只接受可核实的当前归属）。"""
    result = checkin.issue_permit(
        payload.exhibitor_id,
        verification_no=payload.verification_no,
        booth_no=payload.booth_no,
        officer=payload.officer,
        reason=payload.reason,
        entry="签许可",
    )
    if not result["ok"]:
        raise HTTPException(status_code=400, detail=result["reason"])
    return result


@checkin_router.post("/transfers")
def request_transfer(payload: TransferPayload) -> dict[str, Any]:
    """提交换位：受理中不影响原归属，也不改写旧签到。"""
    result = checkin.request_transfer(
        payload.exhibitor_id,
        payload.new_booth_no,
        verification_no=payload.verification_no,
        officer=payload.officer,
    )
    if not result["ok"]:
        raise HTTPException(status_code=400, detail=result["reason"])
    return result


@checkin_router.post("/transfers/{transfer_id}/confirm")
def confirm_transfer(transfer_id: int) -> dict[str, Any]:
    """确认换位生效；原归属仍保留在换位单和旧签到记录上。"""
    result = checkin.confirm_transfer(transfer_id)
    if not result["ok"]:
        raise HTTPException(status_code=400, detail=result["reason"])
    return result


@checkin_router.get("/transfers/{transfer_id}")
def transfer_detail(transfer_id: int) -> dict[str, Any]:
    transfer = checkin._find_transfer(transfer_id)
    if transfer is None:
        raise HTTPException(status_code=404, detail=f"换位单 {transfer_id} 不存在")
    return {"ok": True, "transfer": transfer}


@checkin_router.post("/{verification_no}/confirm")
def confirm(verification_no: str, payload: ConfirmPayload | None = None) -> dict[str, Any]:
    """旧单入口和新展位入口都走这里：同一查验号最多确认一笔。"""
    body = payload or ConfirmPayload()
    result = checkin.confirm_checkin(
        verification_no, booth_no=body.booth_no, entry=body.entry)
    if not result["ok"]:
        raise HTTPException(status_code=400, detail=result["reason"])
    return result


@checkin_router.get("/{verification_no}/receipt")
def receipt(verification_no: str) -> dict[str, Any]:
    """实际签到回执：能进哪个展位、何时能再次办理。"""
    result = checkin.checkin_receipt(verification_no)
    if not result["ok"]:
        raise HTTPException(status_code=404, detail=result["reason"])
    return result


@checkin_router.get("/{verification_no}/conflict")
def conflict(verification_no: str) -> dict[str, Any]:
    """旧签到与新归属的冲突结论。"""
    result = checkin.checkin_conflict(verification_no)
    if not result["ok"]:
        raise HTTPException(status_code=404, detail=result["reason"])
    return result
