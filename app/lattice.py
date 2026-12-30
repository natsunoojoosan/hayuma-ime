# -*- coding: utf-8 -*-
"""v11 検証版: K-best 格子。v10 の辞書 (dicts/) を読み取り専用で使う。"""
import mmap, os, sqlite3, struct, heapq

V10 = os.environ.get("HAYUMA_DICTS_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "dicts"))
NOUN = 1851
MAX_WORD = 18
SMALL = set("ゃゅょぁぃぅぇぉゎ")


class Matrix:
    def __init__(self, path=os.path.join(V10, "chaski_conn.bin")):
        f = open(path, "rb")
        magic, self.l, self.r = struct.unpack("<4sII", f.read(12))
        assert magic == b"CHSK"
        self._mm = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
        self._mv = memoryview(self._mm)[12:].cast("h")

    def cost(self, prev_rid, next_lid):
        if 0 <= prev_rid < self.r and 0 <= next_lid < self.l:
            return self._mv[prev_rid * self.l + next_lid]
        return 1200


class Dict:
    def __init__(self, path=os.path.join(V10, "chaski_dict.db")):
        self.db = sqlite3.connect("file:%s?mode=ro" % path.replace("\\", "/"), uri=True, check_same_thread=False)
        self.cache = {}

    def nodes(self, y, limit=30):
        k = (y, limit)  # v10 は limit を無視していた。ここでは含める
        c = self.cache.get(k)
        if c is None:
            c = [(w, int(l), int(r), int(co)) for w, l, r, co in self.db.execute(
                "SELECT word,lid,rid,cost FROM entries WHERE yomi=? ORDER BY cost ASC LIMIT ?", (y, limit))]
            if len(self.cache) > 20000:
                self.cache.clear()
            self.cache[k] = c
        return c



def end_states(yomi, mat, dic, bos_rid=0, beam=16):
    """yomi を読み切った時点の状態 [(コスト, 末尾 rid)]（EOS 接続は含めない）。読みが空なら BOS のみ。"""
    L = len(yomi)
    hyps = [[] for _ in range(L + 1)]
    hyps[0].append((0, bos_rid))
    for i in range(L):
        cur = sorted(hyps[i])[:beam]
        hyps[i] = cur
        if not cur:
            continue   # R-163: どの語でも読み切れない位置（例: 「にぇ」が辞書に無い）は飛ばす。空のまま min() に渡さない
        for j in range(i + 1, min(L, i + MAX_WORD) + 1):
            if (j < L and yomi[j] in SMALL) or (yomi[i] in SMALL and i > 0):
                continue
            sub = yomi[i:j]
            nd = dic.nodes(sub)
            if not nd:
                if j == i + 1:
                    nd = [(sub, NOUN, NOUN, 7800 if "\u3041" <= sub <= "\u3096" else 4500)]
                else:
                    continue
            for w, lid, rid, c in nd:
                best = min(pc + mat.cost(prid, lid) for pc, prid in cur) + c
                hyps[j].append((best, rid))
    out = {}
    for c, r in hyps[L]:
        if r not in out or c < out[r]:
            out[r] = c
    return sorted((c, r) for r, c in out.items())[:6]
