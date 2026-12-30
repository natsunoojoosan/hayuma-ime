# -*- coding: utf-8 -*-
"""v11 検証版: 予測＝格子の最後に「語の途中で終わってよい節」を許す。ライブ変換と同じ格子・同じ接続コスト。"""
import bisect
import threading
from collections import OrderedDict
from lattice import end_states as _end_states_raw, Dict, Matrix

# v11: 打つたびに、手前の読み（打ち足す前と同じ文字列）の末尾の状態を作り直していた。読みが長くなると、1打鍵に100ms を超えた。
# 同じ読みの状態は、辞書と接続表が同じ間は同じなので、覚えておく。
_ES_CACHE = OrderedDict()
_ES_MAX = 4096


# R-218: 末尾の状態を、位置ごとに覚えて、1打鍵ごとには新しい位置だけを計算する（結果は lattice.end_states と同じ）。
#   位置 i の「読み切った候補」は、読み yomi[:i+1] だけで決まる（語の終わりの次の字が小書きかの検査まで）ので、打ち足しても変わらない。
#   節点（辞書・ユーザー辞書・辞書の層）が変わったら（dic.gen が変わる）、覚えたものは捨てる。複数のスレッドから呼ばれても壊れない。
_POS_CACHE = OrderedDict()
_POS_MAX = 4000
_POS_LOCK = threading.RLock()
_GEN = [None]
INCREMENTAL = True   # 設定 pred_inc_states（False で従来の計算）
_MAX_INC_LEN = 300   # これより長い読みは従来の計算（再帰の深さの用心）


def _gen_check(dic):
    g = getattr(dic, "gen", None)
    with _POS_LOCK:
        if _GEN[0] != g:
            _GEN[0] = g
            _POS_CACHE.clear()
            _ES_CACHE.clear()
    return g


def _pos_hyps(yomi, i, mat, dic, bos_rid, beam):
    """位置 i から先へ進める候補（ビーム内、安い順）。yomi[:i+1] だけで決まる。"""
    key = (yomi[:i + 1], bos_rid, beam)
    with _POS_LOCK:
        hit = _POS_CACHE.get(key)
        if hit is not None:
            _POS_CACHE.move_to_end(key)
            return hit
    if i == 0:
        raw = [(0, bos_rid)]
    else:
        raw = _raw_into(yomi, i, mat, dic, bos_rid, beam, check_next=True)
    cur = sorted(raw)[:beam]
    with _POS_LOCK:
        _POS_CACHE[key] = cur
        while len(_POS_CACHE) > _POS_MAX:
            _POS_CACHE.popitem(last=False)
    return cur


def _raw_into(yomi, j, mat, dic, bos_rid, beam, check_next):
    """位置 j で読み終わる候補の全部（ビームで切る前）。check_next: 次の字（yomi[j]）が小書きなら、ここで語を終えない（読みの途中の位置）。"""
    from lattice import MAX_WORD, SMALL, NOUN
    out = []
    if check_next and j < len(yomi) and yomi[j] in SMALL:
        return out
    for i in range(max(0, j - MAX_WORD), j):
        if yomi[i] in SMALL and i > 0:
            continue
        cur = _pos_hyps(yomi, i, mat, dic, bos_rid, beam)
        if not cur:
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
            out.append((best, rid))
    return out


def _plain_kana(yomi):
    return not any("\u3400" <= ch <= "\u9fff" for ch in yomi)


def end_states_inc(yomi, mat, dic, bos_rid=0, beam=16):
    L = len(yomi)
    if L == 0 or L > _MAX_INC_LEN or not _plain_kana(yomi):   # 漢字まじりの読み（交ぜ書き・索引の途中の結果）は、覚えない
        return _end_states_raw(yomi, mat, dic, bos_rid=bos_rid, beam=beam)
    g0 = _gen_check(dic)
    for i in range(L):   # 手前から順に用意する（再帰を深くしない）
        _pos_hyps(yomi, i, mat, dic, bos_rid, beam)
    hy = _raw_into(yomi, L, mat, dic, bos_rid, beam, check_next=False)
    out = {}
    for c, r in hy:
        if r not in out or c < out[r]:
            out[r] = c
    if getattr(dic, "gen", None) != g0:   # 計算の最中に節点が変わった。この結果は返すが、覚えさせない
        _gen_check(dic)
    return sorted((c, r) for r, c in out.items())[:6]


def end_states(yomi, mat, dic, *a, **kw):
    key = (yomi, a, tuple(sorted(kw.items())))
    g = _gen_check(dic)
    with _POS_LOCK:
        hit = _ES_CACHE.get(key)
        if hit is not None:
            _ES_CACHE.move_to_end(key)
            return hit
    val = (end_states_inc if INCREMENTAL else _end_states_raw)(yomi, mat, dic, *a, **kw)
    if getattr(dic, "gen", None) != g:
        return val   # 計算の最中に節点が変わった。覚えさせない
    with _POS_LOCK:
        _ES_CACHE[key] = val
        while len(_ES_CACHE) > _ES_MAX:
            _ES_CACHE.popitem(last=False)
    return val


def clear_cache():
    with _POS_LOCK:
        _ES_CACHE.clear()
        _POS_CACHE.clear()

SMALL = set("ゃゅょぁぃぅぇぉゎ")


def mora(y):
    """拍の数。拗音・外来音の小書きは、直前の仮名と合わせて1拍。"""
    from chaski_mora import mora_len
    return mora_len(y)   # R-115: 拍の数え方は、chaski_mora に集めた


SAVED_MORA = True    # R-151: 予測の節約量（続きの長さ）を、文字でなく拍で数える
MORA_BOUNDARY = True   # R-150: 予測の前方一致は、拍の境目で行う（「ひに」→「ひにょ…」、「きし」→「きしゃ…」のように、拍の途中で切れる一致を除く）
_SMALL_KANA = set("ぁぃぅぇぉゃゅょゎ")


def cuts_mora(y: str, n: int) -> bool:
    """y の n 文字目の次が、小書き（ゃゅょぁぃぅぇぉゎ）なら、n 文字目で切ると、拍の途中で切れる。"""
    return MORA_BOUNDARY and 0 < n < len(y) and y[n] in _SMALL_KANA


NEG_SIBLING = True    # R-125: 予測で、一段活用の基本形（〜る）の候補があるとき、同じ語幹の否定形（〜ない）を1つ併せて出す（設定 pred_neg_sibling）
_ICHIDAN_STEM_END = set("いきしちにひみりぎじぢびぴえけせてねへめれげぜでべぺ")
NEG_SIBLING_PENALTY = 400   # 基本形の候補より、すこし後ろに置く（費用の上乗せ）
WHOLE_FIRST = True     # R-199: 予測の並びで、入力全体の前方一致（s=0）を、途中から始まる候補（s>0）より先に出す（設定 pred_whole_first）
PARENT_FIRST = True    # R-117: 予測の並びで、親（接頭辞になる語）を、その派生より前に出す（設定 parent_first）
SAVE_BONUS = 450      # 節約できる打鍵1つあたりの割引
VERIFY_BONUS = 1800   # Zenz 検査で表記が一致した予測への割引
MAXTAIL = 8           # 途中の語の読みの最大長(未確定の末尾から数える)
PARTIAL_MATCH = True       # R-164: 部分一致の予測（語の後半だけ打って、全体の語を出す。設定 partial_match）
INFIX_SLOT = 2             # 1ページ目の4位から入れる件数（前方一致の1〜3位は動かさない）
INFIX_MIN_MORA = 4         # 打った後半の読みの最小の拍数
INFIX_DB_PATH = None       # 索引 dicts/chaski_infix.db（build_infix_index.py で作る）。無ければ部分一致は出ない
_INFIX_CONN = [None, False]


def _infix_conn():
    import os, sqlite3
    if _INFIX_CONN[1]:
        return _INFIX_CONN[0]
    _INFIX_CONN[1] = True
    p = INFIX_DB_PATH or os.path.join(os.path.dirname(os.path.abspath(__file__)), "dicts", "chaski_infix.db")
    try:
        if os.path.isfile(p):
            _INFIX_CONN[0] = sqlite3.connect("file:" + p.replace("\\", "/") + "?mode=ro", uri=True, check_same_thread=False)
    except Exception:
        _INFIX_CONN[0] = None
    return _INFIX_CONN[0]


def infix_cands(pending, boundaries, known_words):
    """R-164: 打った読みの後半（先頭、または、いまの変換の節の切れ目から後ろ）が、長い語の後半と合うとき、その全体の語を返す。
    返り値: [(スコア, 全体の読み, 表記, False, 起点)]。同じ表記は1件。"""
    cn = _infix_conn()
    L = len(pending)
    if cn is None or L < 2:
        return []
    starts = [0] + sorted(x for x in (boundaries or ()) if 0 < x < L)
    out, seen = [], set(known_words)
    for s0 in starts:
        tail = pending[s0:]
        if mora(tail) < INFIX_MIN_MORA or (s0 > 0 and cuts_mora(pending, s0)):
            continue
        try:
            rows = cn.execute("SELECT yomi, word, MIN(cost) FROM infix WHERE tail=? GROUP BY yomi, word ORDER BY MIN(cost) LIMIT 40", (tail,)).fetchall()
        except Exception:
            continue
        for y, w, c in rows:
            if w in seen:
                continue
            seen.add(w)
            saved = mora(y) - mora(tail)
            out.append((c - SAVE_BONUS * saved, pending[:s0] + y, w, False, s0))
    out.sort()
    return out[:60]


class History:
    """旦那様の履歴(ここでは、より前の文)から作る語・句の候補。(読み, 表記, 回数) を読みの先頭一致で引く。"""
    def __init__(self):
        self.d = {}
        self.keys = None
        self.phrases = []   # v11: 定型句（読み, 表記）。1字から出す。句読点を含んでもよい
        self.dict_extra = []   # R-200: 辞書語と同じ費用で予測に出す層（JMdict の連語。履歴の強さにはしない）。(読み, 表記, 費用)
        self._dx_keys = None
        self.works_src = None   # 作品名の層（chaski_works.Works。変換と共有。脳が、予測の前に設定する）
        self.phrase_only = set()   # R-139: 定型句の表・辞書の表だけから来た項目（旦那様の履歴ではない）。ラベルを「定型」にする

    def add_phrase(self, yomi, word):
        if yomi and word and mora(yomi) >= 2 and (yomi, word) not in self.phrases:
            if (yomi, word) not in self.d:
                self.phrase_only.add((yomi, word))
            self.phrases.append((yomi, word))
            self.d[(yomi, word)] = self.d.get((yomi, word), 0) + 6
            self.keys = None

    def add_dict_extra(self, yomi, word, cost):
        if yomi and word and mora(yomi) >= 2:
            self.dict_extra.append((yomi, word, int(cost)))
            self._dx_keys = None

    def find_dict_extra(self, prefix, limit=40):
        if self._dx_keys is None:
            self.dict_extra.sort()
            self._dx_keys = [(x[0], x[1]) for x in self.dict_extra]
        i = bisect.bisect_left(self._dx_keys, (prefix, ""))
        out = []
        while i < len(self.dict_extra) and self.dict_extra[i][0].startswith(prefix) and len(out) < limit:
            out.append(self.dict_extra[i])
            i += 1
        return out

    def add(self, yomi, word, weight=1):
        if mora(yomi) >= 3 and weight > 0:
            k = (yomi, word)
            self.d[k] = self.d.get(k, 0) + weight
            self.keys = None

    def find(self, prefix, limit=20):
        if self.keys is None:
            self.keys = sorted(self.d)
        i = bisect.bisect_left(self.keys, (prefix, ""))
        out = []
        while i < len(self.keys) and self.keys[i][0].startswith(prefix) and len(out) < limit:
            y, w = self.keys[i]
            out.append((y, w, self.d[(y, w)]))
            i += 1
        return out


_NONFINAL = None


def nonfinal_lids():
    """R-113（2026-12-07）: 活用の途中の形（動詞・形容詞の基本形以外）の品詞 ID。dicts/chaski_nonfinal_lids.txt（Mozc の id.def から作った）。
    予測は、語・句として完結した形だけを出す（「鼎の軽重を問え」「問わ」のような、続きが要る形は、単独の候補にしない）。ファイルが無ければ、除外しない。"""
    global _NONFINAL
    if _NONFINAL is None:
        st = set()
        try:
            import os
            fp = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dicts", "chaski_nonfinal_lids.txt")
            for ln in open(fp, encoding="utf-8"):
                ln = ln.strip()
                if ln and not ln.startswith("#"):
                    st.add(int(ln))
        except Exception:
            st = set()
        _NONFINAL = st
    return _NONFINAL


def dict_prefix(dic, prefix, limit=40):
    hi = prefix + "\uffff"
    rows = dic.db.execute("SELECT yomi,word,lid,rid,cost FROM entries WHERE yomi>? AND yomi<? ORDER BY cost ASC LIMIT ?",
                          (prefix, hi, limit * 3)).fetchall()
    nf = nonfinal_lids()
    if nf:
        rows = [r for r in rows if int(r[2]) not in nf]
    return rows[:limit]


def parent_first(res):
    """R-117（2026-12-07、旦那様「機動警察パトレイバーより先に…ゲームエディションが出るのは変」）: 予測の並びで、
    ある候補の表記・読みが、別の候補の接頭辞になっていて、分割位置が同じなら、親（短い方）を、最初の派生の直前に動かす。
    学習履歴由来（from_h）の派生は動かさない（学習が優先）。区切りの条件はない。親が一覧にないときは、何も足さない。"""
    if not PARENT_FIRST:
        return res
    out = list(res)
    for _ in range(40):
        moved = False
        for i in range(len(out)):
            ci = out[i]
            if ci[3]:
                continue   # 学習由来の候補は、動かさない
            for j in range(i + 1, len(out)):
                cj = out[j]
                if cj[2] != ci[2] and ci[2].startswith(cj[2]) and ci[1].startswith(cj[1]) and ci[4] == cj[4]:
                    out.insert(i, out.pop(j))
                    moved = True
                    break
            if moved:
                break
        if not moved:
            break
    return out


# ---- 線キ（2026-12-29、旦那様ご本人の「予測変換に動詞とかが出てきても活用しずらいから仕方ないような気がする　変換に出したいものと予測変換に出したいものは別」「お願いします　とかは定型句みたいなものよ」「「思います」は定型句ではない」） ----
VERB_LINE = False     # 設定 pred_verb_line: 予測から、動詞・形容詞（基本形も活用形も）の候補を外す。ただし、言い回しとして1項目に立っているもの（JMdict の exp・int、定型句の表）、辞書に活用しない品詞の行があるものは残す
POS_DECODE = None     # 辞書に行の無い候補（履歴・層）の品詞を見るための、格子の分解（脳が設定する）。None なら、末尾の品詞番号で見る
_KEEP = None
_IDCLS = None
LAST_LINE_DROP = [0]


def _keep_set():
    global _KEEP
    if _KEEP is None:
        st = set()
        try:
            import os
            fp = os.path.join(os.path.dirname(os.path.abspath(__file__)), "overlay", "chaski_pred_keep.tsv")
            for ln in open(fp, encoding="utf-8"):
                if ln.startswith("#") or not ln.strip():
                    continue
                a = ln.rstrip("\n").split("\t")
                if len(a) >= 2:
                    st.add((a[0], a[1]))
        except Exception:
            st = set()
        _KEEP = st
    return _KEEP


def _id_class(i):
    """品詞番号 → 'V'（動詞・形容詞・助動詞）／'N'（活用しない自立語・名詞など）／'O'（助詞・記号など）。Mozc の id.def から。"""
    global _IDCLS
    if _IDCLS is None:
        d = {}
        try:
            import os
            fp = os.path.join(os.path.dirname(os.path.abspath(__file__)), "overlay", "mozc_id.def")
            for ln in open(fp, encoding="utf-8"):
                a = ln.rstrip("\n").split(" ", 1)
                if len(a) == 2 and a[0].isdigit():
                    h = a[1].split(",")[0]
                    d[int(a[0])] = "V" if h in ("動詞", "形容詞", "助動詞") else ("O" if h in ("助詞", "記号", "BOS/EOS") else "N")
        except Exception:
            d = {}
        _IDCLS = d
    return _IDCLS.get(int(i), "N")


def _verb_line_drop(cands, pending, mat, dic):
    """cands（辞書 (読み全体, 表記) → (得点, 読み全体, 表記, 履歴由来か, 起点)）から、線キで外すものを消す。品詞の情報だけで決める（語ごとの例外なし）。"""
    keep = _keep_set()
    if not keep:   # 残す表が無い・読めない・空のとき: 線キは掛けず、従来の動きに戻る（言い回しまで消してしまわない）
        LAST_LINE_DROP[0] = -1
        return
    drop = []
    for key, (sc, y, w, fromh, s0) in cands.items():
        ty = y[s0:]
        if (ty, w) in keep:
            continue
        try:
            rows = dic.db.execute("SELECT lid FROM entries WHERE yomi=? AND word=? LIMIT 8;", (ty, w)).fetchall()
        except Exception:
            rows = []
        if rows:
            cl = [_id_class(r[0]) for r in rows]
            if "N" in cl:
                continue   # 辞書に、活用しない品詞の行がある
            if "V" in cl:
                drop.append(key)
            continue
        isv = False
        try:
            if POS_DECODE is not None:
                isv = bool(POS_DECODE(ty))
            else:
                st = end_states(ty, mat, dic)
                isv = bool(st) and _id_class(st[0][1]) == "V"
        except Exception:
            isv = False
        if isv:
            drop.append(key)
    for key in drop:
        cands.pop(key, None)
    LAST_LINE_DROP[0] = len(drop)


def _predict_core(pending, mat, dic, hist=None, k=3, min_word=0, boundaries=None, pages=1):
    """pending: 錨の後ろの、打った読み。返り値: [(スコア, 完全な読み, 表記, 履歴由来か)] 安い順。"""
    L = len(pending)
    cands = {}
    _loose = set()
    # v11: 定型句（登録した言い回し）は、1字から出す。読みの先頭が、打った読みと合うもの。
    if hist is not None and getattr(hist, "phrases", None) and L >= 1 and mora(pending) < 2:
        for y, w in hist.phrases:
            if y.startswith(pending) and len(y) > L and not cuts_mora(y, L):
                cands[(y, w)] = (-6000 - SAVE_BONUS * ((mora(y) - mora(pending)) if SAVED_MORA else (len(y) - L)), y, w, True, 0)
    # R-154: 先頭（s=0）からの全体の前方一致は、読みの長さにかかわらず、いつも探す（MAXTAIL は、途中から始まる合致だけの上限）。
    #   長い題名（辞書に1語で入っているもの）が、読みが9文字を超えると、見つからなくなっていた
    for s in sorted(set(range(max(0, L - MAXTAIL), L - 1)) | ({0} if L > 1 else set())):
        prefix = pending[s:]
        if MORA_BOUNDARY and prefix and prefix[0] in _SMALL_KANA:
            continue   # R-150: 拍の途中（小書きの上）から始まる予測は出さない
        m_ = mora(prefix)
        if s == 0:
            if m_ < 2:
                continue
        elif not (m_ >= 3 or (m_ >= 2 and boundaries is not None and s in boundaries)):
            continue   # 手前の仮名の途中から始まる予測は、3拍以上、または、いまの変換の節の切れ目から始まるときだけ   # 手前の仮名の途中から始まる予測は、合う読みが3拍以上のときだけ（「ぼうじゃ」に「若干」を出さない）
        st = (end_states(pending[:s], mat, dic) or [(0, 0)]) if s > 0 else [(0, 0)]   # R-163: 手前が読み切れないときは、文脈なしで続ける
        rows = [(y, w, 1851, 1851, c, False) for y, w, lid, rid, c in
                [(r[0], r[1], r[2], r[3], r[4]) for r in dict_prefix(dic, prefix)]]
        # 上の行は lid/rid を後で正しく扱うため作り直す
        rows = [(r[0], r[1], r[2], r[3], r[4], False, False, prefix) for r in dict_prefix(dic, prefix)]
        if hist is not None and getattr(hist, "dict_extra", None):   # R-200: 連語の層は、辞書語と同じ費用で（履歴の強さにしない）
            for y, w, c in hist.find_dict_extra(prefix):
                if y != prefix:
                    rows.append((y, w, 1851, 1851, c, False, False, prefix))
        if hist is not None:
            for y, w, n in hist.find(prefix):
                if y != prefix:
                    rows.append((y, w, 1851, 1851, max(300, 2800 - 500 * n), True, False, prefix))
        if CHOON_LOOSE:   # R-202: 長音 ー が1つ抜けた・余った読みも拾う（打ったとおりの読みに合う語より後ろ）
            for vp in choon_variants(prefix):
                for r in dict_prefix(dic, vp, limit=10):
                    rows.append((r[0], r[1], r[2], r[3], r[4] + LOOSE_PENALTY, False, True, vp))
        for y, w, lid, rid, c, fromh, loose, pfx in rows:
            if len(y) <= len(pfx) or mora(y) < min_word or cuts_mora(y, len(pfx)):
                continue
            prev = min(pc + mat.cost(pr, lid) for pc, pr in st)
            saved = (mora(y) - mora(pfx)) if SAVED_MORA else (len(y) - len(pfx))   # R-151: 節約量を拍で数える（設定 pred_saved_mora）
            sc = prev + c - SAVE_BONUS * saved + (0 if fromh else 0)
            key = (pending[:s] + y, w)
            if loose and key in cands and key not in _loose:
                continue
            if key not in cands or sc < cands[key][0] or (key in _loose and not loose):
                cands[key] = (sc, pending[:s] + y, w, fromh, s)
                if loose:
                    _loose.add(key)
                else:
                    _loose.discard(key)
    if NEG_SIBLING:
        try:
            nf = nonfinal_lids()
            for sc, y, w, fromh, s0 in list(cands.values()):
                if fromh or mora(y) < 3 or y[-1] != "る" or not w or w[-1] != "る" or mora(y[:-1]) < 2:
                    continue
                if y[-2] not in _ICHIDAN_STEM_END:
                    continue   # 一段活用の語幹は、い段・え段で終わる（五段の「〜まる」「〜かる」などの a・u・o 段を外す）
                ny, nw = y[:-1] + "ない", w[:-1] + "ない"
                if (ny, nw) in cands or len(ny) <= L:
                    continue
                # 語幹（一段活用なら未然形＝連用形）が、活用の途中の形として辞書にあるときだけ（規則から導く。個別語は登録しない）
                rows = dic.db.execute("SELECT lid FROM entries WHERE yomi=? AND word=? LIMIT 6;", (y[:-1], w[:-1])).fetchall()
                if rows and any(int(r[0]) in nf for r in rows):
                    cands[(ny, nw)] = (sc + NEG_SIBLING_PENALTY, ny, nw, False, s0)
        except Exception:
            pass
    LAST_WORKS_TAIL[:] = []
    if WORKS_ON and hist is not None and getattr(hist, "works_src", None) is not None and L > 1 and mora(pending) >= 2:
        # 作品名の層: 全体の前方一致だけ。普通の候補には混ぜず、脳が、本当に空いた所だけに足す（読みの短い順）
        have_ = {(c_[1], c_[2]) for c_ in cands.values()}
        wr_ = [(y_, w_) for y_, w_ in hist.works_src.prefix(pending) if mora(y_) >= min_word and not cuts_mora(y_, L) and (y_, w_) not in have_]
        wr_.sort(key=lambda r_: (len(r_[0]), r_[0]))
        LAST_WORKS_TAIL[:] = wr_[:40]
    if VERB_LINE and cands:
        _verb_line_drop(cands, pending, mat, dic)
    srt = sorted(cands.values())
    if WHOLE_FIRST:   # R-199（旦那様「案1をしてみよう」）: 安定した分け方。s=0 の中・s>0 の中の順は、いまの得点順のまま
        srt = [c for c in srt if c[4] == 0] + [c for c in srt if c[4] != 0]
    if _loose:   # R-202: 打ったとおりの読みに合う語を全部先に、ずれた読み（ー の抜き差し）の語はその後ろ
        srt = [c for c in srt if (c[1], c[2]) not in _loose] + [c for c in srt if (c[1], c[2]) in _loose]
        LAST_LOOSE.update(_loose)
    if PARTIAL_MATCH and INFIX_SLOT > 0:
        try:
            ix_ = infix_cands(pending, boundaries, {c_[2] for c_ in srt})
        except Exception:
            ix_ = []
        if ix_:   # R-164: 1ページ目の4位から INFIX_SLOT 件（前方一致の1〜3位は動かさない）、残りは、前方一致の続きのあと
            srt = srt[:3] + ix_[:INFIX_SLOT] + srt[3:] + ix_[INFIX_SLOT:]
    head = parent_first(srt[:k * 3])   # 1ページ目: 従来どおり（上位9件）
    if pages > 1:   # R-122: 2ページ目以降。1ページ目は動かさず、続きの並びにも、親先出しを効かせる
        head = head + parent_first(srt[k * 3:k * 3 * pages])
    return head


# ---- R-202: 予測の「ずれ」の許容（旦那様「予測の4つを作れ」2026-12-24 04:08 UTC） ----
WORKS_ON = False      # 設定 works_layer: 作品名の層を、予測の空きに足す（脳が設定する）
LAST_WORKS_TAIL = []  # 直前の predict で、層から拾った全体の前方一致の候補 (読み, 表記)
CHOON_LOOSE = True    # 設定 pred_loose_choon: 長音 ー が1つ抜けた・余った読みも拾う
YAKU_LOOSE = True     # 設定 pred_loose_yaku: 約物（・ : 〜 ！ ？ … － など）の有無・違いを、一致の判定で同じとみなす
LOOSE_PENALTY = 1500  # ずれた読みの語の費用への加算（並びは、打ったとおりに合う語が先）
LAST_LOOSE = set()    # 直前の predict で、ずれて拾った候補の (読み, 表記)。脳が、先頭固定の判断に使う
_YAKU = set("・:：〜～！!？?…―－-＆&×/／＝=")   # 、。と括弧は対象にしない（確定・固着・対の働きがあるため）
_VOWEL_END = set("あいうえおかきくけこさしすせそたちつてとなにぬねのはひふへほまみむめもやゆよらりるれろわがぎぐげござじずぜぞだぢづでどばびぶべぼぱぴぷぺぽゃゅょぁぃぅぇぉ")


def choon_variants(prefix):
    """読みの ー を1つ抜く・1つ足した形（足すのは、母音で終わる拍の後ろ）。"""
    out = []
    for i, c in enumerate(prefix):
        if c == "ー":
            v = prefix[:i] + prefix[i + 1:]
            if mora(v) >= 2:
                out.append(v)
    n = 0
    for i in range(len(prefix), 0, -1):
        c = prefix[i - 1]
        if c in _VOWEL_END and (i == len(prefix) or prefix[i] != "ー"):
            out.append(prefix[:i] + "ー" + prefix[i:])
            n += 1
            if n >= 10:
                break
    return out


def _nfkc(c):
    import unicodedata
    return unicodedata.normalize("NFKC", c)


def predict(pending, mat, dic, hist=None, k=3, min_word=0, boundaries=None, pages=1):
    """R-202: 約物（打った分）を一致の判定から除いて探し、打った約物を含む表記を先に並べる。長音のずれは _predict_core が拾う。"""
    LAST_LOOSE.clear()
    LAST_WORKS_TAIL[:] = []
    if not (YAKU_LOOSE and any(c in _YAKU for c in pending)):
        return _predict_core(pending, mat, dic, hist, k, min_word, boundaries, pages)
    idx = [i for i, c in enumerate(pending) if c not in _YAKU]
    clean = "".join(pending[i] for i in idx)
    typed = [_nfkc(c) for c in pending if c in _YAKU]
    if len(clean) < 1:
        return []
    cb = None
    if boundaries is not None:
        cb = {sum(1 for i in idx if i < b) for b in boundaries}
    core = _predict_core(clean, mat, dic, hist, k, min_word, cb, pages)
    LAST_WORKS_TAIL[:] = []   # 約物を除いた読みの探索では、層は使わない
    core_loose = set(LAST_LOOSE)
    LAST_LOOSE.clear()
    res, exact, rest = [], [], []
    for sc, y, w, fh, s_ in core:
        os_ = (idx[s_] if s_ < len(idx) else len(pending)) if s_ > 0 else 0
        ny = pending[:os_] + y[s_:]
        it = iter("".join(_nfkc(c) for c in w))
        ok = all(t in it for t in typed)
        item = (sc, ny, w, fh, os_)
        if (y, w) in core_loose or not ok:
            LAST_LOOSE.add((ny, w))
        (exact if (ok and (y, w) not in core_loose) else rest).append(item)
    return exact + rest
