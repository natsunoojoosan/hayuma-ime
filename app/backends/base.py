# -*- coding: utf-8 -*-
"""チャスキ v10.0 抽象変換バックエンド (backends/base.py)"""

from __future__ import annotations
from dataclasses import dataclass, field
from typing import List, Optional

SEG_NONE      = 0
SEG_UNDERLINE = 1
SEG_HIGHLIGHT = 2


@dataclass
class Segment:
    annotation: int
    value: str
    key: str = ""
    lid: int = 0
    rid: int = 0
    bhead: Optional[bool] = None   # 写し: 文節の先頭か（None＝品詞から決める）


@dataclass
class Candidate:
    index: int
    value: str
    cand_id: int
    key: str = ""
    category: int = 0
    description: str = ""
    lid: int = 0
    rid: int = 0
    path: Optional[list] = None   # 写し: 節の列で表す候補（[(読み, 表記, lid, rid)…]）


@dataclass
class BackendOutput:
    consumed: bool = False
    activated: Optional[bool] = None
    result_value: str = ""
    result_key: str = ""
    result_rid: int = 0
    segments: List[Segment] = field(default_factory=list)
    has_cand_window: bool = False
    cand_focused_index: Optional[int] = None
    cand_total_size: int = 0
    cand_page_size: int = 9
    candidates: List[Candidate] = field(default_factory=list)
    all_candidates: List[Candidate] = field(default_factory=list)
    deletion_offset: int = 0
    deletion_length: int = 0
    pending_cb_bytes: Optional[bytes] = None
    pending_cb_delay_ms: int = 0


class ConversionBackend:
    @property
    def name(self) -> str:
        return "AbstractBackend"

    @property
    def connected(self) -> bool:
        return False

    @property
    def is_native(self) -> bool:
        return False

    def ensure_ready(self) -> bool:
        return False

    def close(self) -> None:
        pass

    def set_ime_open(self, is_open: bool) -> Optional[BackendOutput]:
        raise NotImplementedError

    def submit(self) -> Optional[BackendOutput]:
        raise NotImplementedError

    def reset_context(self) -> Optional[BackendOutput]:
        raise NotImplementedError

    def undo(self, preceding_text: Optional[str] = None, following_text: Optional[str] = None) -> Optional[BackendOutput]:
        raise NotImplementedError

    def select_candidate(self, cand_id: int, preceding_text: Optional[str] = None, following_text: Optional[str] = None) -> Optional[BackendOutput]:
        raise NotImplementedError

    def delete_candidate_history(self, cand_id: int, preceding_text: Optional[str] = None, following_text: Optional[str] = None) -> Optional[BackendOutput]:
        raise NotImplementedError

    def convert_page(self, next_page: bool, preceding_text: Optional[str] = None, following_text: Optional[str] = None) -> Optional[BackendOutput]:
        raise NotImplementedError

    def send_char(self, ch: str, preceding_text: Optional[str] = None, following_text: Optional[str] = None, key_string: Optional[str] = None) -> Optional[BackendOutput]:
        raise NotImplementedError

    def send_special(self, action: str, preceding_text: Optional[str] = None, following_text: Optional[str] = None, follow_live: bool = False) -> Optional[BackendOutput]:
        raise NotImplementedError

    def poll_callback(self, cb_bytes: bytes, preceding_text: Optional[str] = None, following_text: Optional[str] = None) -> Optional[BackendOutput]:
        return None

    def poll_callback_until_ready(
        self, cb_bytes: bytes, preceding_text: Optional[str] = None, following_text: Optional[str] = None,
        prev_surface: str = "", max_retries: int = 3, max_retry_wait_ms: int = 30,
    ) -> Optional[BackendOutput]:
        return self.poll_callback(cb_bytes, preceding_text=preceding_text, following_text=following_text)
