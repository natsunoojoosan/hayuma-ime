# -*- coding: utf-8 -*-
"""R-190（2026-12-21）: MozKey の格子の Guard（型ごとの罰則）を、はゆまの格子に書き直した物。
旦那様ご本人の「Guardの移植を始めてよい」「型を選んで移植してよい」（2026-12-21 17:02 UTC）。

出どころ（考え方と罰則の大きさ）: koyasi777/mozkey src/converter/immutable_converter.cc
  （BSD-3-Clause。Copyright 2010-2021 Google Inc.／Copyright 2026 Mozkey contributors）。
  コードは写さず、型の定義を読んで、はゆまの格子（native_backend._viterbi_decode）の形に書き直した。
  表示・条件・免責は NOTICE_guards.txt に残す。
各型は設定で入切できる（既定はすべてオフ。測定の関門を通った物だけ、旦那様に見せてからオンにする）。

実装した型（履歴を前提にしない物）:
  functional_kana   機能語（には・にも・にしか・では・とは・たの）の頭の仮名を、1仮名1漢字の語が乗っ取るのを罰する（3,500）
  grammar_proper    入力の全体を、文法の連なりに見える読みの固有名詞が占めるのを罰する（6,500）
  short_compound    ひらがな2字だけの入力が、1仮名1漢字の2語に割れるのを罰する（1,600）
  adverbial_ni      内容語＋「には（ありません等）」の連なりを、副詞「…に」の候補があるとき罰する（4,500）
未実装（履歴＝確定済みの前の節を前提にする物、語彙の判定を含む物）: 文脈による再構成（1,800／2,600）、
  サ変＋したい（1,800）・した（2,400）、行政語＋率（2,200）、地名の接尾（2,600）
"""
import json
import os

_HERE = os.path.dirname(os.path.abspath(__file__))
POS_PATH = os.path.join(_HERE, "dicts", "chaski_pos_sets.json")

FUNCTIONAL_PHRASES = ("には", "にも", "にしか", "では", "とは", "たの")
GRAMMAR_SUFFIXES = ("るな", "ない", "ます", "ました", "ません", "した", "して", "してる", "してた", "たい", "のに", "ように", "には", "にも", "では", "とは")
ADVERBIAL_NI_REST = ("にはありません", "にはございません", "にはできない", "にはいかない", "にもかかわらず")

_HIRA = lambda s: bool(s) and all("ぁ" <= c <= "ゖ" or c == "ー" for c in s)
_HAS_KANJI = lambda s: any("一" <= c <= "鿿" or c == "々" for c in s)
_ALL_KANJI = lambda s: bool(s) and all("一" <= c <= "鿿" or c == "々" for c in s)


class Guards:
    NAMES = ("functional_kana", "grammar_proper", "short_compound", "adverbial_ni")

    def __init__(self):
        self.enabled = {n: False for n in self.NAMES}
        try:
            d = json.load(open(POS_PATH, encoding="utf-8"))["sets"]
            self.unique = frozenset(d["unique"]); self.particle = frozenset(d["particle"]); self.aux = frozenset(d["aux"])
            self.kanji_num = frozenset(d["kanji_num"]); self.numeric = frozenset(d["numeric"])
            self.ready = True
        except Exception:
            self.unique = self.particle = self.aux = self.kanji_num = self.numeric = frozenset()
            self.ready = False

    def any_enabled(self) -> bool:
        return self.ready and any(self.enabled.values())

    def _is_unique(self, lid, rid):
        return lid in self.unique or rid in self.unique

    def table(self, backend, yomi: str, conn_cost=None):
        """読み全体に対する、(始まり, 終わり, 表記, lid) → 加える罰則 の表。"""
        tab = {}
        n = len(yomi)
        look = lambda sub: backend._lookup_nodes(sub, limit=18)
        en = self.enabled
        if en["functional_kana"]:
            for i in range(n):
                for ph in FUNCTIONAL_PHRASES:
                    if not yomi.startswith(ph, i):
                        continue
                    key = ph[0]
                    if ph == "たの" and not (i > 0 and yomi[i - 1] in "てで"):
                        continue
                    if not self._functional_reachable(look, ph):
                        continue
                    for w, lid, rid, c in look(key):
                        if w == key or len(w) != 1 or not _HAS_KANJI(w) or self._is_unique(lid, rid):
                            continue
                        if ph == "にしか" and not (yomi[i:] == "にしか" and (lid in self.kanji_num or rid in self.kanji_num)):
                            continue
                        pen = 3500
                        if lid in self.kanji_num or rid in self.kanji_num:
                            pen -= 700
                        tab[(i, i + 1, w, lid)] = max(tab.get((i, i + 1, w, lid), 0), max(0, pen))
        if en["grammar_proper"] and n >= 4 and yomi.endswith(GRAMMAR_SUFFIXES):
            for w, lid, rid, c in look(yomi):
                if self._is_unique(lid, rid) and not (len(w) <= 3 and _ALL_KANJI(w)):
                    tab[(0, n, w, lid)] = tab.get((0, n, w, lid), 0) + 6500
        if en["short_compound"] and n == 2 and _HIRA(yomi) and conn_cost is not None:
            self._short_compound(look, yomi, conn_cost, tab)
        if en["adverbial_ni"]:
            for i in range(n):
                for j in range(i + 2, min(n, i + 4) + 1):
                    if j >= n:
                        continue
                    rest = yomi[j:]
                    if not rest.startswith(ADVERBIAL_NI_REST):
                        continue
                    sub = yomi[i:j]
                    if not _HIRA(sub):
                        continue
                    cands = look(sub)
                    cands2 = look(sub + "に")
                    for w, lid, rid, c in cands:
                        if w == sub or not _HAS_KANJI(w) or self._is_unique(lid, rid):
                            continue
                        ok = any(w2.endswith("に") and w2 != w + "に" and not self._is_unique(l2, r2) for w2, l2, r2, c2 in cands2)
                        if ok:
                            tab[(i, j, w, lid)] = tab.get((i, j, w, lid), 0) + 4500
        return tab

    def _functional_reachable(self, look, ph):
        """句 ph が、助詞・助動詞の仮名の語の並びで書けるか（品詞で見る）。"""
        ok = self.particle | self.aux
        m = len(ph)
        reach = [False] * (m + 1)
        reach[0] = True
        for a in range(m):
            if not reach[a]:
                continue
            for b in range(a + 1, m + 1):
                if reach[b]:
                    continue
                piece = ph[a:b]
                if any(w == piece and lid in ok for w, lid, rid, c in look(piece)):
                    reach[b] = True
        return reach[m]

    def _short_compound(self, look, yomi, conn_cost, tab):
        L = [(w, lid, rid, c) for w, lid, rid, c in look(yomi[0]) if self._ika(w, yomi[0], lid, rid)]
        R = [(w, lid, rid, c) for w, lid, rid, c in look(yomi[1]) if self._ika(w, yomi[1], lid, rid)]
        whole = [c for w, lid, rid, c in look(yomi)
                 if w != yomi and _HAS_KANJI(w) and not self._is_unique(lid, rid)]
        if not L or not R or not whole:
            return
        bw = min(whole)
        for lw, ll, lr, lc in L:
            for rw, rl, rr, rc in R:
                if bw - (lc + conn_cost(lr, rl) + rc) <= 2302:
                    for (i, j, w, lid, rid) in ((0, 1, lw, ll, lr), (1, 2, rw, rl, rr)):
                        pen = 1600
                        if lid in self.kanji_num or rid in self.kanji_num or lid in self.numeric or rid in self.numeric:
                            pen -= 700
                        tab[(i, j, w, lid)] = max(tab.get((i, j, w, lid), 0), max(0, pen))

    def _ika(self, w, sub, lid, rid):
        """1仮名1漢字の語（固有名詞でない）。"""
        return w != sub and len(w) == 1 and _HAS_KANJI(w) and not self._is_unique(lid, rid)
