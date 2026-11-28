"""展位关联凭据：统一解释「备注说明」里的展位编号。

登记（create/validate）与关联查询（exhibitor_booth_info）必须使用同一套
解释规则，避免两处各写一遍：

* 备注本身就是展位编号时，按编号精确命中；
* 备注里带业务后缀（如 ``BOOT-A01主照明``、``BOOT-B01 晚于布展``）时，
  提取其中唯一且确实存在的展位编号；
* 没有编号、编号不存在或出现多个不同编号时，视为「无法核实归属」，
  该记录仍保留原来的备注原文，但不能据此开出新的门禁凭据。

本模块只做解释，不写数据；返回的 ``credential`` 是给其他模块复用的
「查验凭据」，展位编排可直接沿用而不必再次拆分备注。
"""
from __future__ import annotations

import re
from typing import Any

from app.store import store

REMARK_FIELD = "备注说明"
BOOTH_TOKEN_PATTERN = re.compile(r"BOOT-[A-Za-z0-9]+")


def booth_tokens(remark: Any) -> list[str]:
    """按出现顺序提取备注中的展位编号片段（可能重复）。"""
    return BOOTH_TOKEN_PATTERN.findall(str(remark or ""))


def parse_booth_no(remark: Any) -> str | None:
    """把备注解释成唯一的、已登记的展位编号；无法核实归属时返回 ``None``。

    精确备注永远保持原来的读法：``BOOT-A01`` 只会解释成 ``BOOT-A01``，
    不会因为别的备注里出现相同片段而被改写成别的编号。
    """
    text = str(remark or "").strip()
    if not text:
        return None
    if store.find_booth(text) is not None:
        return text
    candidates = list(dict.fromkeys(booth_tokens(text)))
    if len(candidates) != 1:
        return None
    candidate = candidates[0]
    return candidate if store.find_booth(candidate) is not None else None


# 兼容不同调用方的习惯命名，语义完全一致。
extract_booth_no = parse_booth_no
booth_no_from_remark = parse_booth_no
parse_booth_ref = parse_booth_no


def resolve_booth_remark(remark: Any) -> dict[str, Any]:
    """返回备注解释的完整结果，供登记校验、关联查询和展位编排共用。"""
    text = str(remark or "").strip()
    candidates = list(dict.fromkeys(booth_tokens(text)))
    booth_no = parse_booth_no(text)
    booth = store.find_booth(booth_no) if booth_no else None
    return {
        "remark": text,
        "booth_no": booth_no,
        "booth": booth,
        "linked": booth is not None,
        "verifiable": booth is not None,
        "candidates": candidates,
        "ambiguous": len(candidates) > 1,
    }


def association_credential(remark: Any) -> dict[str, Any]:
    """生成可复用的关联查验凭据。

    无法核实归属时不生成凭据（``credential`` 为 ``None``），调用方不得
    用旧备注臆造新的门禁凭据。
    """
    result = resolve_booth_remark(remark)
    credential = None
    if result["verifiable"]:
        credential = {
            "type": "booth_association",
            "booth_no": result["booth_no"],
            "remark": result["remark"],
            "source": REMARK_FIELD,
            "credential_id": f"BOOTH-LINK:{result['booth_no']}",
        }
    return {
        **result,
        "ok": result["verifiable"],
        "credential": credential,
        "reason": "" if result["verifiable"] else _unverifiable_reason(result),
    }


def _unverifiable_reason(result: dict[str, Any]) -> str:
    if result["ambiguous"]:
        return f"备注说明包含多个展位编号（{'、'.join(result['candidates'])}），无法核实归属"
    if result["candidates"]:
        return f"展位 {result['candidates'][0]} 不存在，无法核实归属"
    return "备注说明中没有可核实的展位编号"


def error_label(remark: Any) -> str:
    """给校验错误用的可读编号片段，保留登记时用户填写的原貌。"""
    text = str(remark or "").strip()
    candidates = list(dict.fromkeys(booth_tokens(text)))
    if len(candidates) == 1:
        return candidates[0]
    if candidates:
        return "、".join(candidates)
    return text
