# -*- coding: utf-8 -*-
"""
チャスキ (Chaski) v8.0 — 内部活文 (Katsubun)・巡改 (Junkai)・入力モード変換 (chaski_katsubun.py)

v8.0 の独自性の核:
  1. 内部活文 (KatsubunBuffer):
     - 句点「。」の自動流しや Enter でアプリへ確定送出したあとも、直近 600字 / 200節の
       (surface, yomi, cands, p_err, reviewed) を生きたまま保持し続ける。
     - アイドル時の BackSpace (idle_bs) にも文字単位で追従し、アプリ本文とオフセットを完全同期。
  2. 巡改 (Junkai):
     - 一節つらつら書き切ったあと、誤り確率 p_err の高い「怪しい 2〜6 箇所」だけを自動抽出し、
       現在カーソルからの正確な逆算オフセット (back_offset, orig_len, expected) を返す。
     - 途中で文字数が変わる修正（例: 2字→3字）を行っても、以降の全オフセットが自動再計算される。
  3. 入力モード変換:
     - hira (あ) / kata (ア) / hankata (ｱ) / zen_ascii (Ａ) の確実な文字種変換。
"""

from __future__ import annotations
from dataclasses import dataclass, field
import re
from typing import Dict, List, Optional, Tuple

RE_KANJI = re.compile(r"[\u4E00-\u9FFF\u3400-\u4DBF]")
RE_KATA = re.compile(r"[\u30A1-\u30FAー]")
RE_PUNCT_OR_SPACE = re.compile(r"^[\s\u3000。、．，！？!?,.\-ー…‥「」『』（）()\[\]・]+$")

PARTICLE_SET = {
    "は", "が", "を", "に", "で", "と", "の", "も", "へ", "や", "か",
    "ね", "よ", "わ", "さ", "ぞ", "ぜ", "な", "て", "ば", "から", "まで", "より", "ので", "のに",
}

INPUT_MODES = ("hira", "kata", "hankata", "zen_ascii")
INPUT_MODE_LABELS = {
    "hira": "あ",
    "raw_kana": "か",
    "kata": "ア",
    "hankata": "ｱ",
    "zen_ascii": "Ａ",
}

# 半角カタカナ変換テーブル
_HANKATA_MAP: Dict[str, str] = {
    "ぁ": "ｧ", "ぃ": "ｨ", "ぅ": "ｩ", "ぇ": "ｪ", "ぉ": "ｫ",
    "ゃ": "ｬ", "ゅ": "ｭ", "ょ": "ｮ", "っ": "ｯ", "ー": "ｰ",
    "あ": "ｱ", "い": "ｲ", "う": "ｳ", "え": "ｴ", "お": "ｵ",
    "か": "ｶ", "き": "ｷ", "く": "ｸ", "け": "ｹ", "こ": "ｺ",
    "さ": "ｻ", "し": "ｼ", "す": "ｽ", "せ": "ｾ", "そ": "ｿ",
    "た": "ﾀ", "ち": "ﾁ", "つ": "ﾂ", "て": "ﾃ", "と": "ﾄ",
    "な": "ﾅ", "に": "ﾆ", "ぬ": "ﾇ", "ね": "ﾈ", "の": "ﾉ",
    "は": "ﾊ", "ひ": "ﾋ", "ふ": "ﾌ", "へ": "ﾍ", "ほ": "ﾎ",
    "ま": "ﾏ", "み": "ﾐ", "む": "ﾑ", "め": "ﾒ", "も": "ﾓ",
    "や": "ﾔ", "ゆ": "ﾕ", "よ": "ﾖ",
    "ら": "ﾗ", "り": "ﾘ", "る": "ﾙ", "れ": "ﾚ", "ろ": "ﾛ",
    "わ": "ﾜ", "を": "ｦ", "ん": "ﾝ",
    "が": "ｶﾞ", "ぎ": "ｷﾞ", "ぐ": "ｸﾞ", "げ": "ｹﾞ", "ご": "ｺﾞ",
    "ざ": "ｻﾞ", "じ": "ｼﾞ", "ず": "ｽﾞ", "ぜ": "ｾﾞ", "ぞ": "ｿﾞ",
    "だ": "ﾀﾞ", "ぢ": "ﾁﾞ", "づ": "ﾂﾞ", "で": "ﾃﾞ", "ど": "ﾄﾞ",
    "ば": "ﾊﾞ", "び": "ﾋﾞ", "ぶ": "ﾌﾞ", "べ": "ﾍﾞ", "ぼ": "ﾎﾞ",
    "ぱ": "ﾊﾟ", "ぴ": "ﾋﾟ", "ぷ": "ﾌﾟ", "ぺ": "ﾍﾟ", "ぽ": "ﾎﾟ",
    "ゔ": "ｳﾞ", "。": "｡", "、": "､", "「": "｢", "」": "｣", "・": "･",
}


def hira_to_kata(s: str) -> str:
    return "".join(chr(ord(c) + 0x60) if "\u3041" <= c <= "\u3096" else c for c in s)


def to_hankata(s: str) -> str:
    out: List[str] = []
    for c in s:
        h = chr(ord(c) - 0x60) if "\u30A1" <= c <= "\u30F6" else c
        out.append(_HANKATA_MAP.get(h, c))
    return "".join(out)


def ascii_to_zenkaku(s: str) -> str:
    out: List[str] = []
    for c in s:
        o = ord(c)
        if 0x21 <= o <= 0x7E:
            out.append(chr(o + 0xFEE0))
        elif c == " ":
            out.append("\u3000")
        else:
            out.append(c)
    return "".join(out)


def convert_for_input_mode(text: str, mode: str) -> str:
    if not text or mode == "hira":
        return text
    if mode == "kata":
        return hira_to_kata(text)
    if mode == "hankata":
        return to_hankata(text)
    if mode == "zen_ascii":
        return ascii_to_zenkaku(text)
    return text


def estimate_p_err(
    surface: str,
    yomi: str,
    cands: List[str],
    explicit: bool = False,
    from_live: bool = True,
) -> float:
    """
    文節・チャンクごとの誤り確率 p_err ∈ [0.0, 0.95] を推定する。
    - 句読点・空白・助詞・純ASCII・明示選択語は極めて低く抑え、
    - 同音異義語が多い自動漢字化語や 1文字漢字化（分/文 等）を高く評価する。
    """
    if not surface or RE_PUNCT_OR_SPACE.match(surface):
        return 0.0
    if surface in PARTICLE_SET:
        return 0.02
    if not yomi or surface.isascii():
        return 0.0
    if explicit:
        return 0.06
    uniq_cands = [c for c in cands if c]
    if len(uniq_cands) < 2:
        return 0.05

    has_kanji = bool(RE_KANJI.search(surface))
    if not has_kanji and surface == yomi:
        # ひらがなそのままは基本安全だが、漢字候補が複数控えているならやや怪しい
        kanji_alts = sum(1 for c in uniq_cands if c != surface and RE_KANJI.search(c))
        return 0.24 if kanji_alts >= 2 else 0.08

    # 同音競合数ベースの不確実性
    n_alt = len(uniq_cands) - 1
    if n_alt >= 6:
        p = 0.56
    elif n_alt >= 3:
        p = 0.42
    elif n_alt >= 2:
        p = 0.32
    else:
        p = 0.24

    # 1文字漢字の自動変換（例: 分/文, 気/木, 死/詩）は誤変換リスクが高い
    if has_kanji and len(surface) == 1:
        p += 0.24
    # 2文字漢語の同音競合（例: 確率/隔離/確立, 確信/革新/核心）
    elif has_kanji and len(surface) == 2 and n_alt >= 2:
        p += 0.14

    if from_live:
        p += 0.06

    return max(0.0, min(0.95, p))


@dataclass
class KatsubunNode:
    surface: str
    yomi: str = ""
    cands: List[str] = field(default_factory=list)
    p_err: float = 0.0
    reviewed: bool = False
    explicit: bool = False


class KatsubunBuffer:
    """
    一節まるごと（最大 600 字・200 節）を読み・候補・誤り確率つきで生かし続ける内部活文バッファ。
    """
    MAX_CHARS = 600
    MAX_NODES = 200

    def __init__(self) -> None:
        self.nodes: List[KatsubunNode] = []
        self.ring: List[tuple] = []   # 再変換用: 直近に確定した（表記, 読み, 時刻）。断脈・カーソル移動で消さない（メモリの中だけ。窓ごと）

    def clear(self) -> None:
        self.nodes.clear()

    def total_len(self) -> int:
        return sum(len(n.surface) for n in self.nodes)

    def append(
        self,
        surface: str,
        yomi: str = "",
        cands: Optional[List[str]] = None,
        explicit: bool = False,
        from_live: bool = True,
        neural_p_err: Optional[float] = None,
    ) -> None:
        if not surface:
            return
        cl: List[str] = [surface]
        if cands:
            for c in cands:
                if c and c not in cl:
                    cl.append(c)
                if len(cl) >= 9:
                    break
        p_err = estimate_p_err(surface, yomi, cl, explicit=explicit, from_live=from_live)
        # Zenzai ニューラル迷い度がある場合は巡改スコアへ統合（句読点・助詞・明示選択は保護）
        if (
            neural_p_err is not None
            and not explicit
            and surface not in PARTICLE_SET
            and not RE_PUNCT_OR_SPACE.match(surface)
            and len(cl) >= 2
        ):
            p_err = max(0.0, min(0.95, 0.35 * p_err + 0.65 * float(neural_p_err)))
        self.nodes.append(KatsubunNode(
            surface=surface,
            yomi=yomi,
            cands=cl,
            p_err=p_err,
            reviewed=explicit,
            explicit=explicit,
        ))
        self._ring_add(surface, yomi)
        self._trim()

    RING_NODES = 100
    RING_CHARS = 400
    RING_SEC = 1200.0

    def _ring_add(self, surface: str, yomi: str) -> None:
        try:
            import time as _t
            self.ring.append((surface, yomi, _t.monotonic()))
            tot = sum(len(x[0]) for x in self.ring)
            while len(self.ring) > self.RING_NODES or (tot > self.RING_CHARS and len(self.ring) > 1):
                tot -= len(self.ring.pop(0)[0])
        except Exception:
            pass

    def _trim(self) -> None:
        while len(self.nodes) > self.MAX_NODES:
            self.nodes.pop(0)
        tot = self.total_len()
        while tot > self.MAX_CHARS and len(self.nodes) > 1:
            head = self.nodes.pop(0)
            tot -= len(head.surface)

    def sync_backspace(self, count: int = 1) -> None:
        """アイドル時の通常 BackSpace で確定文字が消されたとき、活文末尾も同期削除する"""
        rem = max(0, count)
        while rem > 0 and self.nodes:
            last = self.nodes[-1]
            ln = len(last.surface)
            if rem >= ln:
                self.nodes.pop()
                rem -= ln
            else:
                last.surface = last.surface[:-rem]
                # 部分削除されたノードは候補整合が崩れるので巡改対象外にする
                last.cands = [last.surface]
                last.p_err = 0.0
                last.reviewed = True
                rem = 0

    def get_node_back_offset(self, idx: int) -> Tuple[int, int]:
        """
        ノード idx について、(文末カーソルからノード先頭までの文字数 back_offset, ノード文字数 orig_len) を返す。
        """
        if idx < 0 or idx >= len(self.nodes):
            return (0, 0)
        orig_len = len(self.nodes[idx].surface)
        right_len = sum(len(self.nodes[j].surface) for j in range(idx + 1, len(self.nodes)))
        return (orig_len + right_len, orig_len)

    def find_recent_revisable_target(self, max_scan_nodes: int = 8) -> Optional[int]:
        """
        句点流し確定の直後に変換キー（一改）を押したとき、
        末尾の句読点や助詞を飛び越して直近の修正可能な漢字・実質語ノードを返す。
        """
        n = len(self.nodes)
        start = max(0, n - max_scan_nodes)
        for idx in range(n - 1, start - 1, -1):
            node = self.nodes[idx]
            if not node.surface or RE_PUNCT_OR_SPACE.match(node.surface) or node.surface in PARTICLE_SET:
                continue
            if len(node.cands) >= 2:
                return idx
        return None

    def replace_node_surface(self, idx: int, new_surface: str) -> None:
        if 0 <= idx < len(self.nodes):
            node = self.nodes[idx]
            node.surface = new_surface
            node.reviewed = True
            node.p_err = 0.0
            if new_surface in node.cands:
                node.cands.remove(new_surface)
            node.cands.insert(0, new_surface)
