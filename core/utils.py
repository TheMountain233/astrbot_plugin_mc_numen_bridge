"""通用工具：配置读取、好友对照表解析、原生账号 ID 规范化、本机地址与令牌校验。"""
from __future__ import annotations

import hashlib
import hmac
import re
from typing import Mapping


_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_NATIVE_ID_SAFE_RE = re.compile(r"[^0-9A-Za-z._@-]+")


def is_loopback_host(host: str) -> bool:
    """判断监听主机是否为本机回环地址。"""
    h = str(host or "").strip().lower()
    return (not h) or (h in _LOOPBACK_HOSTS)


def verify_bridge_token(headers: Mapping[str, str], expected: str) -> bool:
    """恒定时间校验 X-Bridge-Token 或 Authorization: Bearer 令牌；expected 为空则放行。"""
    expected = str(expected or "").strip()
    if not expected:
        return True
    got = str(headers.get("X-Bridge-Token") or "").strip()
    if not got:
        auth = str(headers.get("Authorization") or "").strip()
        if auth[:7].lower() == "bearer ":
            got = auth[7:].strip()
    if not got:
        return False
    return hmac.compare_digest(got, expected)


def sanitize_native_user_id(raw: str, *, fallback: str = "mc_player") -> str:
    """将 MC 名字规范化为兼容陪伴插件原生校验的账号 ID。

    约束（对齐 astrbot_plugin_private_companion 的 identity_derivation._account）：
    - 不含冒号 ``:``、空白或控制字符；
    - 不含 ``..``，不以 ``.`` 开头或结尾；
    - 至少包含一个字母或数字，长度不超过 128。
    """
    text = str(raw or "").strip()
    if not text:
        return fallback
    cleaned = _NATIVE_ID_SAFE_RE.sub("_", text)
    while ".." in cleaned:
        cleaned = cleaned.replace("..", "_")
    cleaned = cleaned.strip(".")
    if not cleaned or not any(ch.isalnum() for ch in cleaned):
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
        return f"{fallback}_{digest}"
    return cleaned[:128]


def parse_bindings(raw) -> list[dict]:
    """解析好友对照表（支持列表或一行一条/逗号分隔文本，忽略 # 注释行）。"""
    if raw is None:
        return []
    if isinstance(raw, str):
        rows = [
            r.strip()
            for r in raw.replace("，", "\n").replace(",", "\n").splitlines()
            if r.strip() and not r.strip().startswith("#")
        ]
    elif isinstance(raw, (list, tuple)):
        rows = list(raw)
    else:
        raise ValueError("friend_bindings 要是列表或一行一条的文本")
    out: list[dict] = []
    seen_qq: set[str] = set()
    seen_mc: set[str] = set()
    for row in rows:
        if isinstance(row, dict):
            qq = str(row.get("qq") or "").strip()
            mc = str(row.get("mc_name") or "").strip()
        else:
            text = str(row).strip()
            if not text or text.startswith("#"):
                continue
            sep = "=" if "=" in text else ("：" if "：" in text else ":")
            if sep not in text:
                raise ValueError(f"看不懂这一行：{text[:40]}（写成 QQ号 = MC 名）")
            left, right = text.split(sep, 1)
            qq, mc = left.strip(), right.strip()
        if not qq.isdigit() or not (5 <= len(qq) <= 14):
            raise ValueError(f"QQ 号不对：{qq[:20]}")
        if not (1 <= len(mc) <= 24):
            raise ValueError(f"MC 名不对：{mc[:24]}")
        key_mc = mc.casefold()
        if qq in seen_qq or key_mc in seen_mc:
            raise ValueError(f"重复的对照：{qq} / {mc}")
        seen_qq.add(qq)
        seen_mc.add(key_mc)
        out.append({"qq": qq, "mc_name": mc})
        if len(out) > 20:
            raise ValueError("对照表最多 20 条")
    return out
