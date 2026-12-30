# -*- coding: utf-8 -*-
"""
チャスキ (Chaski) v10.0 — 仮名直結 & 自前ローマ字→かな 1拍入力層 (chaski_input.py)
"""

from __future__ import annotations
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

SMALL_YOON = set("ゃゅょぁぃぅぇぉゎ")

DAKUTEN_MAP: Dict[str, str] = {
    "う": "ゔ",
    "か": "が", "き": "ぎ", "く": "ぐ", "け": "げ", "こ": "ご",
    "さ": "ざ", "し": "じ", "す": "ず", "せ": "ぜ", "そ": "ぞ",
    "た": "だ", "ち": "ぢ", "つ": "づ", "て": "で", "と": "ど",
    "は": "ば", "ひ": "び", "ふ": "ぶ", "へ": "べ", "ほ": "ぼ",
}
HANDAKUTEN_MAP: Dict[str, str] = {
    "は": "ぱ", "ひ": "ぴ", "ふ": "ぷ", "へ": "ぺ", "ほ": "ぽ",
}

ROMAJI_TABLE: Dict[str, str] = {
    "a": "あ", "i": "い", "u": "う", "e": "え", "o": "お",
    "-": "ー", ",": "、", ".": "。", "[": "「", "]": "」", "{": "『", "}": "』", "/": "・",   # IME オンで届く半角の [ ] { } は「」『』に。半角のまま出したいときは、先に ql を付ける（ql の次の1字は、そのまま出る）。IME オフは、脳が通さない
    "~": "〜", "!": "！", "?": "？", "(": "（", ")": "）",
    ":": "：", ";": "；", "<": "＜", ">": "＞",   # 和文で使いがちな全角。ほかの記号と数字は、半角のまま（全角の数字は qw＋数字）
    "ka": "か", "ki": "き", "ku": "く", "ke": "け", "ko": "こ",
    "ca": "か", "cu": "く", "co": "こ",
    "sa": "さ", "si": "し", "shi": "し", "su": "す", "se": "せ", "so": "そ",
    "ci": "し", "ce": "せ",
    "ta": "た", "ti": "ち", "chi": "ち", "tu": "つ", "tsu": "つ", "te": "て", "to": "と",
    "na": "な", "ni": "に", "nu": "ぬ", "ne": "ね", "no": "の",
    "ha": "は", "hi": "ひ", "hu": "ふ", "fu": "ふ", "he": "へ", "ho": "ほ",
    "ma": "ま", "mi": "み", "mu": "む", "me": "め", "mo": "も",
    "ya": "や", "yu": "ゆ", "yo": "よ",
    "ra": "ら", "ri": "り", "ru": "る", "re": "れ", "ro": "ろ",
    "wa": "わ", "wi": "うぃ", "we": "うぇ", "wo": "を",
    "wyi": "ゐ", "wye": "ゑ",
    "nn": "ん", "n'": "ん", "xn": "ん",
    "ga": "が", "gi": "ぎ", "gu": "ぐ", "ge": "げ", "go": "ご",
    "za": "ざ", "zi": "じ", "ji": "じ", "zu": "ず", "ze": "ぜ", "zo": "ぞ",
    "da": "だ", "di": "ぢ", "du": "づ", "de": "で", "do": "ど",
    "ba": "ば", "bi": "び", "bu": "ぶ", "be": "べ", "bo": "ぼ",
    "pa": "ぱ", "pi": "ぴ", "pu": "ぷ", "pe": "ぺ", "po": "ぽ",
    "kya": "きゃ", "kyi": "きぃ", "kyu": "きゅ", "kye": "きぇ", "kyo": "きょ",
    "gya": "ぎゃ", "gyi": "ぎぃ", "gyu": "ぎゅ", "gye": "ぎぇ", "gyo": "ぎょ",
    "sya": "しゃ", "syi": "しぃ", "syu": "しゅ", "sye": "しぇ", "syo": "しょ",
    "sha": "しゃ", "shu": "しゅ", "she": "しぇ", "sho": "しょ",
    "zya": "じゃ", "zyi": "じぃ", "zyu": "じゅ", "zye": "じぇ", "zyo": "じょ",
    "ja": "じゃ", "jya": "じゃ", "jyi": "じぃ", "ju": "じゅ", "jyu": "じゅ",
    "je": "じぇ", "jye": "じぇ", "jo": "じょ", "jyo": "じょ",
    "tya": "ちゃ", "tyi": "ちぃ", "tyu": "ちゅ", "tye": "ちぇ", "tyo": "ちょ",
    "cha": "ちゃ", "cya": "ちゃ", "chu": "ちゅ", "cyu": "ちゅ",
    "che": "ちぇ", "cye": "ちぇ", "cho": "ちょ", "cyo": "ちょ",
    "dya": "ぢゃ", "dyi": "ぢぃ", "dyu": "ぢゅ", "dye": "ぢぇ", "dyo": "ぢょ",
    "nya": "にゃ", "nyi": "にぃ", "nyu": "にゅ", "nye": "にぇ", "nyo": "にょ",
    "hya": "ひゃ", "hyi": "ひぃ", "hyu": "ひゅ", "hye": "ひぇ", "hyo": "ひょ",
    "bya": "びゃ", "byi": "びぃ", "byu": "びゅ", "bye": "びぇ", "byo": "びょ",
    "pya": "ぴゃ", "pyi": "ぴぃ", "pyu": "ぴゅ", "pye": "ぴぇ", "pyo": "ぴょ",
    "mya": "みゃ", "myi": "みぃ", "myu": "みゅ", "mye": "みぇ", "myo": "みょ",
    "rya": "りゃ", "ryi": "りぃ", "ryu": "りゅ", "rye": "りぇ", "ryo": "りょ",
    "fa": "ふぁ", "fi": "ふぃ", "fe": "ふぇ", "fo": "ふぉ", "fyu": "ふゅ", "fya": "ふゃ", "fyo": "ふょ",
    "va": "ゔぁ", "vi": "ゔぃ", "vu": "ゔ", "ve": "ゔぇ", "vo": "ゔぉ", "vyu": "ゔゅ", "vya": "ゔゃ", "vyo": "ゔょ",
    "wha": "うぁ", "whi": "うぃ", "whu": "う", "whe": "うぇ", "who": "うぉ",
    "tha": "てゃ", "thi": "てぃ", "thu": "てゅ", "the": "てぇ", "tho": "てょ",
    "dha": "でゃ", "dhi": "でぃ", "dhu": "でゅ", "dhe": "でぇ", "dho": "でょ",
    "twu": "とぅ", "dwu": "どぅ",
    "tsa": "つぁ", "tsi": "つぃ", "tse": "つぇ", "tso": "つぉ",
    "kwa": "くぁ", "kwi": "くぃ", "kwe": "くぇ", "kwo": "くぉ",
    "qa": "くぁ", "qi": "くぃ", "qu": "くぅ", "qe": "くぇ", "qo": "くぉ",
    "gwa": "ぐぁ", "gwi": "ぐぃ", "gwe": "ぐぇ", "gwo": "ぐぉ",
    "ye": "いぇ",
    "la": "ぁ", "li": "ぃ", "lu": "ぅ", "le": "ぇ", "lo": "ぉ",
    "xa": "ぁ", "xi": "ぃ", "xu": "ぅ", "xe": "ぇ", "xo": "ぉ",
    "lya": "ゃ", "lyu": "ゅ", "lyo": "ょ", "xya": "ゃ", "xyu": "ゅ", "xyo": "ょ",
    "ltu": "っ", "ltsu": "っ", "xtu": "っ", "xtsu": "っ",
    "lwa": "ゎ", "xwa": "ゎ", "lka": "ヵ", "xka": "ヵ", "lke": "ヶ", "xke": "ヶ",
    "zh": "←", "zj": "↓", "zk": "↑", "zl": "→",
    "z.": "…", "z,": "‥", "z-": "〜", "z=": "―", "z/": "・",
    "z[": "『", "z]": "』", "z(": "（", "z)": "）",
}

FULLWIDTH_BRACES: Dict[str, str] = {"｛": "『", "｝": "』", "［": "「", "］": "」"}

ROMAJI_PREFIXES = set()
for _k in ROMAJI_TABLE:
    for _i in range(1, len(_k)):
        ROMAJI_PREFIXES.add(_k[:_i])
ROMAJI_PREFIXES.add("q")

KANCHOKU_SKIPPED = []   # 読み込まなかった行（打鍵の列が、仮名のローマ字などとぶつかる、重複、など）と、その理由
KANCHOKU_PREFIX = set()   # 漢直の打鍵の列の先頭2字（表から作る。例 xq, xw）


def load_kanchoku(path: str) -> int:
    """v11: 漢直の表（タブ区切り: 打鍵の列<TAB>漢字や語）を、ローマ字の表に足す。ファームが送る打鍵の列と、入る文字を対応させる。
    先頭が # の行と、空行は無視。仮名のローマ字と衝突する打鍵の列（他の表の先頭になる、など）は、足さない。返り値は足した数。"""
    import os
    if not os.path.isfile(path):
        return 0
    n = 0
    with open(path, "r", encoding="utf-8-sig") as f:   # メモ帳の BOM つきでも読める
        for line in f:
            line = line.rstrip("\r\n")
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) < 2 or not parts[0] or not parts[1]:
                continue
            code, text = parts[0].lower(), parts[1]
            if code in ROMAJI_TABLE or code in ROMAJI_PREFIXES:
                KANCHOKU_SKIPPED.append((code, "すでにある打鍵の列（重複、または仮名のローマ字とぶつかる）"))
                continue
            if any(k.startswith(code) or code.startswith(k) for k in ROMAJI_TABLE if k != code and (len(k) >= 3)):
                KANCHOKU_SKIPPED.append((code, "ほかの打鍵の列の先頭になる（長さがそろっていない）"))
                continue
            ROMAJI_TABLE[code] = text
            if len(code) >= 3:
                KANCHOKU_PREFIX.add(code[:2])
            for j in range(1, len(code)):
                ROMAJI_PREFIXES.add(code[:j])
            n += 1
    return n


SOKUON_CONSONANTS = set("bcdfghjklmpqrstvwxyz")


def to_hiragana(s: str) -> str:
    return "".join(chr(ord(c) - 0x60) if "\u30A1" <= c <= "\u30F6" else c for c in s)


@dataclass
class InputAction:
    kind: str
    text: str = ""
    pending_roma: str = ""


# v11: 診断用。仮名が消えた瞬間（入力の全消去、漢直の外れた列の廃棄）を、呼び出し元つきで記録する。脳が、debug_keys のときに設定する。
DIAG_HOOK = None


def _diag(kind: str, info: str, depth: int = 2) -> None:
    hook = DIAG_HOOK
    if hook is None:
        return
    try:
        import sys as _sys
        f = _sys._getframe(depth)
        hook(kind, f"{info} 呼び出し元={f.f_code.co_name}:{f.f_lineno}")
    except Exception:
        pass


AUTO_PAIRS: Dict[str, str] = {"「": "」", "『": "』", "（": "）", "【": "】"}   # R-130: 開き括弧を打つと、閉じ括弧も入る

def pending_closers(text: str) -> str:
    """R-131: 影字の閉じ括弧。text（確定前の読み全体）の、閉じていない開き括弧に対する閉じ括弧を、内側から外側の順に並べる。
    読みだけから決める（状態を持たない）ので、開き括弧を BS で消す・閉じ括弧を打つ・Esc で全消去、のどれでも、自然に整合する。"""
    st: List[str] = []
    for ch in text:
        if ch in AUTO_PAIRS:
            st.append(AUTO_PAIRS[ch])
        elif st and ch == st[-1]:
            st.pop()
    return "".join(reversed(st))


class ChaskiInputEngine:
    AUTO_PAIR: bool = True   # R-130（脳が、設定 auto_pair で上書き）
    AUTO_PAIR_SHADOW: bool = True   # R-131: 閉じ括弧は、読みに入れず、影字で出す（脳が、設定 auto_pair_shadow で上書き。false で R-130 の本物の文字）
    def __init__(self, scheme: str = "romaji"):
        self.scheme: str = "romaji"   # v11: JIS かな入力は、やめた（案A: キーボードは、ローマ字を送る）
        self.yomi: str = ""
        self.cursor: int = 0
        self.pending_roma: str = ""
        self.np_en_pending: str = ""
        self.swallow: int = 0   # 漢直の外れた打鍵の列の、残りを捨てる数
        self.swallow_until: float = 0.0

    def clear(self) -> None:
        if self.yomi or self.pending_roma:
            _diag("入力を全消去", f"読み{len(self.yomi)}字・待ち「{self.pending_roma}」")
        self.swallow = 0
        self.yomi = ""
        self.cursor = 0
        self.pending_roma = ""
        self.np_en_pending = ""

    def set_yomi(self, yomi: str, cursor: Optional[int] = None) -> None:
        self.yomi = to_hiragana(yomi or "")
        self.cursor = len(self.yomi) if cursor is None else max(0, min(len(self.yomi), cursor))
        self.pending_roma = ""
        self.np_en_pending = ""

    def is_empty(self) -> bool:
        return not self.yomi and not self.pending_roma

    def flush_pending_n(self) -> bool:
        if self.pending_roma == "n":
            self.pending_roma = ""
            self._insert_kana("ん")
            return True
        return False

    def _insert_kana(self, kana: str) -> None:
        if not kana:
            return
        if self.AUTO_PAIR and not self.AUTO_PAIR_SHADOW and len(kana) == 1:
            # R-130（2026-12-13、旦那様ご本人の「括弧の自動対応」）: 開き括弧で閉じ括弧も入れ、カーソルは中。閉じ括弧を打つと、先にある同じ閉じ括弧を越える。
            if kana in AUTO_PAIRS:
                self.yomi = self.yomi[:self.cursor] + kana + AUTO_PAIRS[kana] + self.yomi[self.cursor:]
                self.cursor += 1
                return
            if kana in AUTO_PAIRS.values() and self.yomi[self.cursor:self.cursor + 1] == kana:
                self.cursor += 1
                return
        self.yomi = self.yomi[:self.cursor] + kana + self.yomi[self.cursor:]
        self.cursor += len(kana)

    def _combine_dakuten(self, mark: str) -> str:
        tbl = DAKUTEN_MAP if mark == "゛" else HANDAKUTEN_MAP
        if self.cursor > 0:
            prev_ch = self.yomi[self.cursor - 1]
            comb = tbl.get(prev_ch)
            if comb:
                self.yomi = self.yomi[:self.cursor - 1] + comb + self.yomi[self.cursor:]
                return comb
        self._insert_kana(mark)
        return mark

    def feed_unicode_kana(self, text: str) -> InputAction:
        if not text:
            return InputAction("noop")
        self.flush_pending_n()
        self.pending_roma = ""
        h = to_hiragana(text)
        h = FULLWIDTH_BRACES.get(h, h)   # 全角の中括弧は、二重鉤括弧に（半角の { } は、英字配列用に、そのまま）
        if h == "゛" or h == "゜":
            c = self._combine_dakuten(h)
            return InputAction("kana", c)
        self._insert_kana(h)
        if h == "、":
            return InputAction("comma", h)
        if h == "。":
            return InputAction("period", h)
        return InputAction("kana", h)

    def feed_key(
        self,
        ch: str = "",
        vk: int = 0,
        scan: int = 0,
        shift: bool = False,
        enable_q_english: bool = True,
    ) -> InputAction:
        if self.swallow > 0 and ch and ch.isalpha():
            import time as _t
            if _t.monotonic() <= self.swallow_until:
                self.swallow -= 1
                _diag("漢直の外れた列の残りを捨てた", f"残り{self.swallow}", 1)
                return InputAction("pending", "", "")
            self.swallow = 0   # 期限切れ（0.6秒）。別の入力として扱う
        if self.np_en_pending:
            mode_q = self.np_en_pending
            self.np_en_pending = ""
            if ch:
                if mode_q == "wide":   # qw + 1字: 全角で出す（数字を全角にしたいとき）
                    o = ord(ch[0])
                    return InputAction("kochaku_raw", chr(o + 0xFEE0) if 0x21 <= o <= 0x7E else ch[0])
                letter = ch[0].upper() if mode_q == "upper" else ch[0].lower()
                return InputAction("kochaku_raw", letter)
            return InputAction("noop")

        if ch and ord(ch[0]) >= 0x3000:
            return self.feed_unicode_kana(ch)

        if not ch:
            return InputAction("noop")
        c = ch[0].lower()

        if enable_q_english and self.pending_roma == "q" and c in ("l", "x", "z", "w"):
            self.pending_roma = ""
            if c == "z":
                return InputAction("kochaku_raw", " ")
            self.np_en_pending = "upper" if c == "x" else ("wide" if c == "w" else "lower")
            return InputAction("pending", "")

        if self.pending_roma == "n" and c not in ("a", "i", "u", "e", "o", "y", "n", "'"):
            self._insert_kana("ん")
            self.pending_roma = ""

        if len(self.pending_roma) == 1 and self.pending_roma == c and c in SOKUON_CONSONANTS and c != "n":
            self._insert_kana("っ")
            return InputAction("pending", "っ", self.pending_roma)

        cand = self.pending_roma + c

        # v11: 漢直の打鍵の列の途中（先頭が xq など）で、表に無い列になったら、その列を丸ごと捨てる（読みに、でたらめな字を入れない）
        if len(cand) >= 3 and cand[:2] in KANCHOKU_PREFIX and cand not in ROMAJI_TABLE and cand not in ROMAJI_PREFIXES:
            _diag("漢直の外れた列を捨てた", f"列={cand}", 1)
            self.pending_roma = ""
            import time as _t
            self.swallow_until = _t.monotonic() + 0.6
            self.swallow = 4 - len(cand)   # 3字めで外れたときは、4字めも捨てる（列の残りが、仮名に化けないように）
            return InputAction("pending", "", "")

        if cand in ROMAJI_TABLE:
            out_k = ROMAJI_TABLE[cand]
            self.pending_roma = ""
            self._insert_kana(out_k)
            if out_k == "、":
                return InputAction("comma", out_k)
            if out_k == "。":
                return InputAction("period", out_k)
            return InputAction("kana", out_k)

        if cand in ROMAJI_PREFIXES:
            self.pending_roma = cand
            return InputAction("pending", "", self.pending_roma)

        if self.pending_roma:
            if self.pending_roma == "n":
                self._insert_kana("ん")
            self.pending_roma = ""
            if c in ROMAJI_TABLE:
                out_k = ROMAJI_TABLE[c]
                self._insert_kana(out_k)
                if out_k == "、":
                    return InputAction("comma", out_k)
                if out_k == "。":
                    return InputAction("period", out_k)
                return InputAction("kana", out_k)
            if c in ROMAJI_PREFIXES:
                self.pending_roma = c
                return InputAction("pending", "", self.pending_roma)

        self._insert_kana(ch[0])
        return InputAction("kana", ch[0])

    def backspace(self, mora_bs: bool = True) -> bool:
        if self.np_en_pending:
            self.np_en_pending = ""
            return True
        if self.pending_roma:
            self.pending_roma = self.pending_roma[:-1]
            return True
        if self.cursor <= 0 or not self.yomi:
            return False
        if self.AUTO_PAIR and not self.AUTO_PAIR_SHADOW and AUTO_PAIRS.get(self.yomi[self.cursor - 1]) and self.yomi[self.cursor:self.cursor + 1] == AUTO_PAIRS[self.yomi[self.cursor - 1]]:
            self.yomi = self.yomi[:self.cursor - 1] + self.yomi[self.cursor + 1:]   # R-130: 空の括弧の対は、BS で、開きと閉じを一緒に消す
            self.cursor -= 1
            return True
        del_n = 1
        if (
            mora_bs
            and self.cursor >= 2
            and self.yomi[self.cursor - 1] in SMALL_YOON
            and ("\u3041" <= self.yomi[self.cursor - 2] <= "\u3096" or self.yomi[self.cursor - 2] == "ゔ")
        ):
            del_n = 2
        self.yomi = self.yomi[:self.cursor - del_n] + self.yomi[self.cursor:]
        self.cursor -= del_n
        return True

    def delete_forward(self) -> bool:
        if self.pending_roma:
            self.pending_roma = ""
            return True
        if self.cursor < len(self.yomi):
            del_n = 1
            if self.cursor + 1 < len(self.yomi) and self.yomi[self.cursor + 1] in SMALL_YOON:
                del_n = 2
            self.yomi = self.yomi[:self.cursor] + self.yomi[self.cursor + del_n:]
            return True
        return False

    def move_left(self) -> bool:
        self.flush_pending_n()
        self.pending_roma = ""
        if self.cursor > 0:
            self.cursor -= 1
            return True
        return False

    def move_right(self) -> bool:
        self.flush_pending_n()
        self.pending_roma = ""
        if self.cursor < len(self.yomi):
            self.cursor += 1
            return True
        return False

    def move_home(self) -> bool:
        self.flush_pending_n()
        self.pending_roma = ""
        if self.cursor > 0:
            self.cursor = 0
            return True
        return False

    def move_end(self) -> bool:
        self.flush_pending_n()
        self.pending_roma = ""
        if self.cursor < len(self.yomi):
            self.cursor = len(self.yomi)
            return True
        return False
