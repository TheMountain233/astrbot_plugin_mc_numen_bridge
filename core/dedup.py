"""消息去重窗口与防毫秒碰撞的 mc- 消息 ID 生成器。"""
from __future__ import annotations

import re
import time
from collections import deque


def make_dedup_key(sender_key: str, raw_text: str) -> tuple[str, str]:
    return (str(sender_key or "").strip().casefold(), re.sub(r"\s+", "", str(raw_text or "")))


class InjectDeduplicator:
    """短时间（默认 8 秒）内按 (sender_key, normalized_raw_text) 去重并生成唯一 mc- ID。"""

    def __init__(self, *, maxlen: int = 20, window_seconds: float = 8.0):
        self._recent: deque[dict] = deque(maxlen=max(1, int(maxlen)))
        self._window = float(window_seconds)
        self._seq = 0

    def is_duplicate(self, sender_key: str, raw_text: str, *, now: float | None = None) -> bool:
        ts = time.time() if now is None else now
        key = make_dedup_key(sender_key, raw_text)
        for item in self._recent:
            if item["key"] == key and ts - item["at"] < self._window:
                return True
        self._recent.append({"key": key, "at": ts})
        return False

    def next_message_id(self) -> str:
        self._seq += 1
        return f"mc-{int(time.time() * 1000)}-{self._seq}"
