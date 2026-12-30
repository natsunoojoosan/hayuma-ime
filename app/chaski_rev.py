# -*- coding: utf-8 -*-
"""R-145: 再変換の読みの逆引き（長い文）。漢字かな混じりの文字列から、ひらがなの読みを復元する。
dicts/chaski_rev.db（build_rev_index.py で作る。語→読み→費用）を引き、費用が最小になる語の分け方を、動的計画法で選ぶ。
かな・記号はそのまま（カタカナはひらがなに）。読めない文字（索引にない漢字など）があれば None（呼び出し側が従来の方法に戻る）。"""
import os
import re
import sqlite3
from typing import Dict, List, Optional, Tuple

_HAN = re.compile(r"[一-鿿々〆ヶ]")
_HIRA = re.compile(r"[ぁ-ゖー]")
_KATA = re.compile(r"[ァ-ヶー]")
_PASS = set("、。，．！？・「」『』（）［］〜…　 ")
_ASCII = re.compile(r"[0-9A-Za-z]")


def _kata_to_hira(ch: str) -> str:
    o = ord(ch)
    return chr(o - 0x60) if 0x30A1 <= o <= 0x30F6 else ch


class ReverseReader:
    MAXLEN = 200
    WORD_PEN = 9000      # 語1つごとの加算（語が細かく割れるのを抑える）
    KANA_COST = 1200     # かな1字
    MAXWORD = 14

    def __init__(self, path: str):
        self.path = path
        self._conn: Optional[sqlite3.Connection] = None
        self._tried = False

    def ready(self) -> bool:
        if self._conn is None and not self._tried:
            self._tried = True
            try:
                if os.path.isfile(self.path):
                    c = sqlite3.connect("file:" + self.path.replace("\\", "/") + "?mode=ro", uri=True, check_same_thread=False)
                    c.execute("SELECT 1 FROM rev LIMIT 1")
                    self._conn = c
            except Exception:
                self._conn = None
        return self._conn is not None

    def _words_at(self, text: str, i: int) -> List[Tuple[int, str, int]]:
        subs = {}
        n = len(text)
        for j in range(i + 1, min(n, i + self.MAXWORD) + 1):
            sub = text[i:j]
            if _HAN.search(sub):
                subs[sub] = j
        if not subs:
            return []
        q = ",".join("?" * len(subs))
        out = []
        for w, y, c in self._conn.execute(f"SELECT word, yomi, cost FROM rev WHERE word IN ({q})", list(subs.keys())):
            out.append((subs[w], y, c))
        return out

    def read(self, text: str) -> Optional[str]:
        if not self.ready() or not text:
            return None
        text = text.replace("\r", "").replace("\n", "")
        n = len(text)
        if n == 0 or n > self.MAXLEN:
            return None
        INF = 10 ** 12
        best = [(INF, -1, "")] * (n + 1)
        best[0] = (0, -1, "")
        try:
            for i in range(n):
                cur = best[i][0]
                if cur >= INF:
                    continue
                ch = text[i]
                if _HIRA.match(ch) or _KATA.match(ch):
                    nc = cur + self.KANA_COST
                    if nc < best[i + 1][0]:
                        best[i + 1] = (nc, i, _kata_to_hira(ch))
                elif ch in _PASS or _ASCII.match(ch):
                    nc = cur + 500
                    if nc < best[i + 1][0]:
                        best[i + 1] = (nc, i, ch)
                if _HAN.match(ch) or True:
                    for j, y, c in self._words_at(text, i):
                        nc = cur + c + self.WORD_PEN
                        if nc < best[j][0]:
                            best[j] = (nc, i, y)
        except Exception:
            return None
        if best[n][0] >= INF:
            return None
        pieces = []
        pos = n
        while pos > 0:
            c, prev, y = best[pos]
            pieces.append(y)
            pos = prev
        return "".join(reversed(pieces))
