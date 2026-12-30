# -*- coding: utf-8 -*-
"""作品名の層（本人用）。読み順に並べた2本の配列（読み・表記）だけを持つ。費用は一律（COST）、品詞は固有名詞（LID）。
変換の格子と予測が、同じ1つを共有する。"""
import bisect
import os
import threading

COST = 11000
LID = 1920
_lock = threading.Lock()
_cache = {}


class Works:
    def __init__(self, path):
        ys, ws = [], []
        with open(path, encoding="utf-8") as f:
            for ln in f:
                if not ln or ln[0] == "#":
                    continue
                p = ln.rstrip("\r\n").split("\t")
                if len(p) >= 2 and p[0] and p[1]:
                    ys.append(p[0])
                    ws.append(p[1])
        if any(ys[i] > ys[i + 1] for i in range(len(ys) - 1)):
            order = sorted(range(len(ys)), key=ys.__getitem__)
            ys = [ys[i] for i in order]
            ws = [ws[i] for i in order]
        self.y, self.w = ys, ws

    def __len__(self):
        return len(self.y)

    def exact(self, yomi):
        i = bisect.bisect_left(self.y, yomi)
        out = []
        while i < len(self.y) and self.y[i] == yomi:
            out.append(self.w[i])
            i += 1
        return out

    def prefix(self, pfx, limit=400):
        """pfx で始まる（pfx と同じものは除く）読みの (読み, 表記) を、読み順に limit 件まで。"""
        i = bisect.bisect_left(self.y, pfx)
        out = []
        while i < len(self.y) and self.y[i].startswith(pfx) and len(out) < limit:
            if self.y[i] != pfx:
                out.append((self.y[i], self.w[i]))
            i += 1
        return out


def get(path):
    """path の層（更新時刻が変わったら読み直す）。無ければ None。"""
    try:
        mt = os.path.getmtime(path)
    except OSError:
        return None
    with _lock:
        c = _cache.get(path)
        if c is not None and c[0] == mt:
            return c[1]
        w = Works(path)
        _cache[path] = (mt, w)
        return w
