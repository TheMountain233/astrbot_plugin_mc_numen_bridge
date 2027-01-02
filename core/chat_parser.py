"""公屏 POST 载荷解析与 Numen <query> 发言人解析。"""
from __future__ import annotations

from dataclasses import dataclass

from ..constants import (
    _ARROW_ECHO_RE,
    _BARE_NAME_RE,
    _CHAT_LINE_RE,
    _FROM_ATTR_RE,
    _QUERY_TAG_RE,
    _SAY_LINE_RE,
    _SPEAKER_PAREN_RE,
    _VOICE_SUBTITLE_RE,
)


@dataclass(frozen=True)
class ParsedChatLine:
    name: str
    text: str
    shown: str
    is_owner: bool
    ignored_reason: str = ""
    error: str = ""


def parse_chat_payload(
    data: dict,
    *,
    self_mc_name: str = "",
    owner_mc_name: str = "",
    companion_name: str = "",
    ignore_voice_subtitle_echo: bool = True,
) -> ParsedChatLine:
    """解析 /mc/chat 收到的 dict 载荷，统一处理新旧格式与自回声/转述/语音字幕回声过滤。"""
    line = str(data.get("line") or "").strip()
    name = str(data.get("name") or "").strip()[:32]
    text = str(data.get("text") or "").strip()
    source = str(data.get("source") or "").strip().lower()
    if line:
        voice_sub = None if source == "svc_voice" else _VOICE_SUBTITLE_RE.match(line)
        if voice_sub:
            if ignore_voice_subtitle_echo:
                return ParsedChatLine("", "", "", False, ignored_reason="voice_subtitle_echo")
            name = voice_sub.group(1).strip()[:32]
            body = voice_sub.group(2).strip()[:490]
            text = f"[语音] {body}" if body else ""
        else:
            match = _CHAT_LINE_RE.match(line)
            if match:
                name = match.group(1).strip()[:32]
                text = match.group(2).strip()[:500]
            else:
                say = _SAY_LINE_RE.match(line)
                if say:
                    name = say.group(1).strip()[:32]
                    text = say.group(2).strip()[:500]
                else:
                    name = ""
                    text = line[:500]

    self_cf = str(self_mc_name or "").strip().casefold()
    owner_cf = str(owner_mc_name or "").strip().casefold()
    comp_cf = str(companion_name or "").strip().casefold()

    if not name:
        bare = _BARE_NAME_RE.match(text)
        if bare:
            candidate = bare.group(1).strip().casefold()
            if self_cf and candidate == self_cf:
                return ParsedChatLine("", "", "", False, ignored_reason="self")
            if owner_cf and candidate == owner_cf:
                name = bare.group(1).strip()[:32]
                text = bare.group(2).strip()[:500]

    if not text:
        return ParsedChatLine("", "", "", False, error="empty line")

    if name and self_cf and name.casefold() == self_cf:
        return ParsedChatLine(name, text, "", False, ignored_reason="self")

    arrow = _ARROW_ECHO_RE.match(text)
    if arrow:
        target = arrow.group(1).strip().casefold()
        if target in ({self_cf, comp_cf} - {""}):
            return ParsedChatLine(name, text, "", False, ignored_reason="query_echo")

    shown = f"{name}: {text}" if name else f"〔系统〕{text}"
    is_owner = bool(name and owner_cf and name.casefold() == owner_cf)
    return ParsedChatLine(name=name, text=text, shown=shown, is_owner=is_owner)


def query_speaker(attrs: str) -> str:
    """从 <query ... from="player@xxx (名字)"> 里取出说话人的 MC 名。"""
    raw = _FROM_ATTR_RE.search(attrs or "")
    if not raw:
        return ""
    value = raw.group(1).strip()
    paren = _SPEAKER_PAREN_RE.search(value)
    if paren:
        return paren.group(1).strip()
    return value


def extract_owner_queries(
    text: str,
    *,
    owner_mc_name: str,
    self_mc_name: str = "",
) -> tuple[list[str], list[str]]:
    """按发言人筛 <query>：返回 (主人的话, 被丢下的别的话)。"""
    owner = str(owner_mc_name or "").strip().casefold()
    self_name = str(self_mc_name or "").strip().casefold()
    mine: list[str] = []
    others: list[str] = []
    if not owner:
        return mine, others
    for match in _QUERY_TAG_RE.finditer(text or ""):
        body = (match.group(2) or "").strip()
        if not body:
            continue
        speaker = query_speaker(match.group(1)).casefold()
        if speaker and speaker == self_name:
            continue
        if speaker == owner:
            mine.append(body)
        else:
            others.append(body)
    return mine, others
