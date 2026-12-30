# -*- coding: utf-8 -*-
"""再変換の読みの推定（案）。打った時の読みの記録を先に使い、無ければ表記から読みを逆に引く（動的計画法、k-best）。
人名・地名の層の行（nm=1）は、同じ語に普通の読みがあれば、費用で負ける形（例外の規則・語の登録は足さない）。"""
import os, re, sqlite3, threading
from typing import List, Optional, Tuple

_HAN = re.compile(r"[一-鿿々〆ヶ]")
_HIRA = re.compile(r"[ぁ-ゖー]")
_KATA = re.compile(r"[ァ-ヶー]")
_PASS = set("、。，．！？・「」『』（）［］〜…　 ")
_ASCII = re.compile(r"[0-9A-Za-z]")


def _h(ch: str) -> str:
    o = ord(ch)
    return chr(o - 0x60) if 0x30A1 <= o <= 0x30F6 else ch


class Reconv:
    WORD_PEN = 9000
    KANA_COST = 5000
    PASS_COST = 500
    NM_PEN = 6000        # 人名・地名風の品詞だけの行（同じ語に普通の行が無い）への加算
    MAXWORD = 14
    KBEST = 6
    ALT_MARGIN = 4500    # 2番目以降の読みを出す、最良との費用差の上限
    ALT_MAXLEN = 4       # 複数の読みを出す選択の長さの上限（字）
    MAXLEN = 200

    def __init__(self, rev2_path: str):
        self.path = rev2_path
        self._conn: Optional[sqlite3.Connection] = None
        self._tried = False
        self._lock = threading.Lock()
        self._kr = {}     # 単漢字 → {読み: 費用}（普通の行）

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

    def _words_at(self, text: str, i: int):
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
        with self._lock:
            for w, y, c, nm in self._conn.execute(f"SELECT word, yomi, cost, nm FROM rev WHERE word IN ({q})", list(subs.keys())):
                out.append((subs[w], y, c + (self.NM_PEN if nm else 0)))
        return out

    def single_readings(self, ch: str):
        r = self._kr.get(ch)
        if r is None:
            r = {}
            with self._lock:
                for y, c, nm in self._conn.execute("SELECT yomi, cost, nm FROM rev WHERE word = ?", (ch,)):
                    if not nm and len(y) <= 3:
                        r[y] = c
            self._kr[ch] = r
        return r

    def readings(self, text: str, k: int = 3) -> List[Tuple[str, int]]:
        """表記→読みの候補（確からしい順、(読み, 費用)）。読めない文字があれば []。"""
        if not self.ready() or not text:
            return []
        text = text.replace("\r", "").replace("\n", "")
        n = len(text)
        if n == 0 or n > self.MAXLEN:
            return []
        K = self.KBEST if n <= self.ALT_MAXLEN else 1
        INF = 10 ** 12
        best = [[] for _ in range(n + 1)]   # [(費用, 前の位置, 前の順位, 断片)]
        best[0] = [(0, -1, -1, "")]
        try:
            for i in range(n):
                if not best[i]:
                    continue
                ch = text[i]
                trans = []
                if _HIRA.match(ch) or _KATA.match(ch):
                    trans.append((i + 1, self.KANA_COST, _h(ch)))
                elif ch in _PASS or _ASCII.match(ch):
                    trans.append((i + 1, self.PASS_COST, ch))
                for j, y, c in self._words_at(text, i):
                    trans.append((j, c + self.WORD_PEN, y))
                for j, c, piece in trans:
                    for rk, (cc, _, _, _) in enumerate(best[i]):
                        best[j].append((cc + c, i, rk, piece))
                if i + 1 <= n:
                    pass
                # 到達済みの節点を、費用の小さい K 個に絞る（次の起点になる前に）
                nxt = i + 1
                best[nxt].sort(key=lambda x: x[0])
                del best[nxt][K * 3:]
        except Exception:
            return []
        for lst in best:
            lst.sort(key=lambda x: x[0])
        out = []
        seen = set()
        for rk, ent in enumerate(best[n][:K * 3]):
            pieces = []
            pos, r = n, rk
            ok = True
            while pos > 0:
                if r >= len(best[pos]):
                    ok = False
                    break
                c, prev, prk, piece = best[pos][r]
                pieces.append(piece)
                pos, r = prev, prk
            if not ok:
                continue
            y = "".join(reversed(pieces))
            if y in seen:
                continue
            seen.add(y)
            out.append((y, ent[0]))
            if len(out) >= k:
                break
        if not out:
            return []
        if n > self.ALT_MAXLEN:
            return out[:1]
        top = out[0][1]
        return [(y, c) for (y, c) in out if c - top <= self.ALT_MARGIN]

    # ---- 打った時の記録（文節の（表記, 読み））から、選択範囲の読みを切り出す ----
    def split_node(self, w: str, y: str) -> Optional[List[str]]:
        """表記 w の各字に、読み y を割り付ける（字ごとの読みの列）。割り付けできなければ None。かなは同じかな、漢字は1〜5字の読み。"""
        n, m = len(w), len(y)
        yh = "".join(_h(c) for c in y)
        INF = 10 ** 9
        # dp[i][j] = (費用, 前の j)
        dp = [dict() for _ in range(n + 1)]
        dp[0][0] = (0, -1)
        for i in range(n):
            c = w[i]
            for j, (cost, _) in list(dp[i].items()):
                if _HAN.match(c):
                    known = self.single_readings(c) if self.ready() else {}
                    for ln in range(1, 6):
                        if j + ln > m:
                            break
                        seg = yh[j:j + ln]
                        add = 0 if seg in known else 3000 + 500 * ln
                        if i == n - 1 and j + ln != m:
                            continue
                        t = (cost + add, j)
                        if j + ln not in dp[i + 1] or t[0] < dp[i + 1][j + ln][0]:
                            dp[i + 1][j + ln] = t
                else:
                    cc = _h(c)
                    if cc == "ー":
                        for ln in (0, 1):
                            if j + ln <= m and (ln == 0 or yh[j] in "ーあいうえおん" or True):
                                t = (cost + (0 if ln else 200), j)
                                if j + ln not in dp[i + 1] or t[0] < dp[i + 1][j + ln][0]:
                                    dp[i + 1][j + ln] = t
                    elif _HIRA.match(cc):
                        if j < m and yh[j] == cc:
                            t = (cost, j)
                            if j + 1 not in dp[i + 1] or t[0] < dp[i + 1][j + 1][0]:
                                dp[i + 1][j + 1] = t
                    else:
                        t = (cost + 100, j)
                        if j not in dp[i + 1] or t[0] < dp[i + 1][j][0]:
                            dp[i + 1][j] = t
        if m not in dp[n]:
            return None
        spans = []
        j = m
        for i in range(n, 0, -1):
            pj = dp[i][j][1]
            spans.append(y[pj:j])
            j = pj
        return list(reversed(spans))

    @staticmethod
    def from_record(nodes, sel: str, left: str = "", right: str = "", reader=None) -> Optional[str]:
        """nodes: [(表記, 読み)] 直近の確定（古い順）。sel が、連なった表記に含まれ、前後の文も合うなら、打った時の読みを返す。"""
        if not sel or not nodes:
            return None
        text = "".join(w for w, _ in nodes)
        starts = []
        p = 0
        for w, _ in nodes:
            starts.append(p)
            p += len(w)
        cands = []
        pos = text.find(sel)
        while pos >= 0:
            cands.append(pos)
            pos = text.find(sel, pos + 1)
        if not cands:
            return None
        # 前後の文との一致が最も長い物、同点なら新しい物
        def score(pos_):
            a = 0
            lt = text[:pos_]
            while a < min(len(lt), len(left), 12) and lt[-1 - a] == left[-1 - a]:
                a += 1
            b = 0
            rt = text[pos_ + len(sel):]
            while b < min(len(rt), len(right), 12) and rt[b] == right[b]:
                b += 1
            return (a + b, pos_)
        pos = max(cands, key=score)
        end = pos + len(sel)
        pieces = []
        for (w, y), s0 in zip(nodes, starts):
            e0 = s0 + len(w)
            if e0 <= pos or s0 >= end:
                continue
            a, b = max(pos, s0) - s0, min(end, e0) - s0
            if not y:
                return None
            if a == 0 and b == len(w):
                pieces.append(y)
                continue
            if reader is None:
                return None
            sp = reader.split_node(w, y)
            if sp is None:
                return None
            pieces.append("".join(sp[a:b]))
        return "".join(pieces) if pieces else None
