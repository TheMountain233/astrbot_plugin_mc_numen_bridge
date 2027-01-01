"""发送进游戏的文本清洗、分段、Lua /say 脚本构建与 Numen 回执解析。"""
from __future__ import annotations

import re
from typing import Any


MC_SAY_MAX_LEN = 200
MC_SAY_INTERVAL = 0.3


def clean_for_mc(text: str) -> str:
    """发送进游戏前做轻量清洗：去 Markdown 标记并折叠多余空白。"""
    s = str(text or "")
    if not s.strip():
        return ""
    s = re.sub(r"```[a-zA-Z0-9_+-]*\s*\n?(.*?)```", r"\1", s, flags=re.S)
    s = re.sub(r"!\[([^\]]*)\]\([^)]+\)", r"\1", s)
    s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
    s = re.sub(r"`([^`]+)`", r"\1", s)
    s = re.sub(r"(?m)^\s{0,3}#{1,6}\s+", "", s)
    s = re.sub(r"(?m)^\s*>\s?", "", s)
    s = re.sub(r"(?m)^\s*[-*+]\s+", "", s)
    s = re.sub(r"\*\*(.+?)\*\*", r"\1", s, flags=re.S)
    s = re.sub(r"__(.+?)__", r"\1", s, flags=re.S)
    s = re.sub(r"~~(.+?)~~", r"\1", s, flags=re.S)
    s = re.sub(r"(?<!\*)\*([^\s*](?:.*?[^\s*])?)\*(?!\*)", r"\1", s)
    s = re.sub(r"(?<![A-Za-z0-9_])_([^\s_](?:.*?[^\s_])?)_(?![A-Za-z0-9_])", r"\1", s)
    return " ".join(s.split()).strip()


def split_mc_chunks(text: str, max_len: int = MC_SAY_MAX_LEN) -> list[str]:
    """按安全长度分段，优先在句末标点、逗号/顿号、空白处切分。"""
    cleaned = clean_for_mc(text)
    if not cleaned:
        return []
    limit = max(1, int(max_len))
    if len(cleaned) <= limit:
        return [cleaned]
    sentence_seps = ("。", "！", "？", "；", ".", "!", "?", ";")
    clause_seps = ("，", "、", "：", ",", ":")
    min_pos = max(1, limit // 4)
    chunks: list[str] = []
    rest = cleaned
    while len(rest) > limit:
        window = rest[:limit]
        cut = 0
        for seps, keep_sep in ((sentence_seps, True), (clause_seps, True), ((" ",), False)):
            pos = max((window.rfind(ch) for ch in seps), default=-1)
            if pos >= min_pos:
                cut = pos + 1 if keep_sep else pos
                break
        if cut <= 0:
            for seps, keep_sep in ((sentence_seps, True), (clause_seps, True), ((" ",), False)):
                pos = max((window.rfind(ch) for ch in seps), default=-1)
                if pos > 0:
                    cut = pos + 1 if keep_sep else pos
                    break
        if cut <= 0:
            cut = limit
        piece = rest[:cut].strip()
        if piece:
            chunks.append(piece)
        rest = rest[cut:].lstrip()
    if rest:
        chunks.append(rest)
    return chunks


def build_say_lua_code(chunk: str) -> str:
    """构造用 /say 发公屏并返回结构化 OK:/ERR: 前缀的 Lua 脚本。"""
    one_line = " ".join(str(chunk).splitlines()).strip()
    escaped = (
        one_line.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\0", "")
    )
    return (
        'local ok, res = pcall(minecraft.run_command, "say ' + escaped + '")\n'
        'if not ok then\n'
        '  local msg = type(res) == "table" and (res.message or res.kind) or res\n'
        '  return "ERR:" .. tostring(msg)\n'
        'end\n'
        'if type(res) == "table" and res.success == false then\n'
        '  local msg = res.error or (res.output and table.concat(res.output, " ")) or "command failed"\n'
        '  return "ERR:" .. tostring(msg)\n'
        'end\n'
        'local out = (type(res) == "table" and res.output and table.concat(res.output, " ")) or "ok"\n'
        'return "OK:" .. tostring(out)'
    )


def parse_say_receipt(receipt: str) -> tuple[bool, str]:
    """解析 Numen Lua 回执：兼容 `returned: OK:` / `OK:` 与尾部附带的 `<runtime_state>`。"""
    raw = str(receipt or "")
    head = re.split(r"<\s*(?:runtime_state|query|event)\b", raw, maxsplit=1, flags=re.I)[0]
    for line in head.splitlines():
        s = line.strip()
        if not s:
            continue
        m = re.match(r"^(?:returned:\s*)?(OK|ERR):(.*)$", s)
        if m:
            tag, detail = m.group(1), m.group(2).strip()
            return (tag == "OK", detail)
    lines = [ln.strip() for ln in head.splitlines() if ln.strip()]
    return (False, lines[-1] if lines else "")


def extract_chain_text(message_chain: Any) -> str:
    """从 AstrBot MessageChain 中提取可发送进游戏的纯文本。"""
    if message_chain is None:
        return ""
    getter = getattr(message_chain, "get_plain_text", None)
    if callable(getter):
        try:
            text = str(getter() or "").strip()
            if text:
                return text
        except Exception:
            pass
    chain = getattr(message_chain, "chain", None)
    if not isinstance(chain, (list, tuple)):
        return str(message_chain).strip()
    parts: list[str] = []
    for comp in chain:
        txt = getattr(comp, "text", None)
        if isinstance(txt, str) and txt.strip():
            parts.append(txt.strip())
    return "\n".join(parts).strip()
