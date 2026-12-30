# -*- coding: utf-8 -*-
"""v11: 訂正・確定の記録（左文脈, 読み, 選んだ出力）。ローカルのみ。secret_mode では書かない。
用途: ①再起動後も残る補正 ②Zenz の左文脈へ文体の例を添える ③評価の物差し ④将来の追加学習"""
from chaski_mora import mora_len
import json, os, threading, time

BASE = os.path.dirname(os.path.abspath(__file__))
import chaski_paths as _paths
DATA_DIR = _paths.data_dir()   # v11: 書き込むデータの置き場（%APPDATA%\Hayuma。試験は CHASKI_DATA_DIR）
LOG_PATH = os.path.join(DATA_DIR, "learn_log.jsonl")
MAX_BYTES = 8 * 1024 * 1024
_lock = threading.Lock()

# v11: 学習するのは、語・句の単位まで。文（長い読み、句読点を含む表記）は、学習しない。
# 文を学習すると、読みの先頭が合っただけの予測で、文の一部が出てくる。
MAX_UNIT_YOMI = 14
_SENT_MARKS = "、。！？\n"
_SPACES = " 　	"


MAX_NAME_YOMI = 30   # 固有名詞（カタカナ・英字が大半の表記）は、長くてもよい


def _name_like(word: str) -> bool:
    n = sum(1 for c in word if "゠" <= c <= "ヿ" or c.isascii() and c.isalnum() or c in "・ー")
    return len(word) >= 4 and n * 10 >= len(word) * 6


PURGE_PATH = os.path.join(DATA_DIR, "learn_purge.tsv")
_purge_cache = [None, frozenset()]   # [更新時刻, 組の集合]


def purged():
    """学習から外す（読み, 表記）の組。learn_purge.tsv（1行に「読み<タブ>表記」。行頭 # はコメント）。
    学習ログの読み込み・記録、予測の履歴の読み込み・記録、融合予測の履歴のすべてに効く。更新時刻で、読み直す。"""
    try:
        m = os.path.getmtime(PURGE_PATH) if os.path.isfile(PURGE_PATH) else 0.0
    except OSError:
        m = 0.0
    if _purge_cache[0] != m:
        out = set()
        try:
            if m:
                with open(PURGE_PATH, encoding="utf-8") as f:
                    for ln in f:
                        ln = ln.rstrip("\r\n")
                        if ln and not ln.startswith("#") and "\t" in ln:
                            y_, w_ = ln.split("\t", 1)
                            out.add((y_.strip(), w_.strip()))
        except OSError:
            pass
        _purge_cache[0] = m
        _purge_cache[1] = frozenset(out)
    return _purge_cache[1]


def is_purged(yomi: str, word: str) -> bool:
    return (yomi, word) in purged()


FORGOT_PATH = os.path.join(DATA_DIR, "learn_forgot.tsv")   # 「忘れる」の印（語<タブ>時刻）。除外表（learn_purge.tsv。手で書く・恒久）とは別。
_forgot_cache = [None, {}]


def forgot() -> dict:
    """忘れた語 → 忘れた時刻（epoch 秒、同じ語は最も遅い時刻）。更新時刻で読み直す。"""
    try:
        m = os.path.getmtime(FORGOT_PATH) if os.path.isfile(FORGOT_PATH) else 0.0
    except OSError:
        m = 0.0
    if _forgot_cache[0] != m:
        out = {}
        try:
            if m:
                with open(FORGOT_PATH, encoding="utf-8") as f:
                    for ln in f:
                        parts = ln.rstrip("\r\n").split("\t")
                        if len(parts) >= 2 and parts[0] and parts[1].isdigit():
                            out[parts[0]] = max(out.get(parts[0], 0), int(parts[1]))
        except OSError:
            pass
        _forgot_cache[0] = m
        _forgot_cache[1] = out
    return _forgot_cache[1]


def is_forgotten(word: str, t) -> bool:
    """この語の、時刻 t の学習の記録は、「忘れる」より前か（前なら、効かせない）。t が無ければ 0 とみなす（時刻の無い古い行は、忘れる前のもの）。
    あとから、自分で選んだ（時刻が忘れた時刻より後の）記録は、ふつうに効く。"""
    T = forgot().get(word)
    if T is None:
        return False
    try:
        return int(t or 0) <= T
    except (TypeError, ValueError):
        return True


def forget_mark(word: str, when=None) -> bool:
    """「忘れる」: その語の、いままでの学習（ログの時刻が、この時刻以前の行）を効かなくする印を足す。ログそのものは消さない。"""
    w = (word or "").strip()
    if not w or "\t" in w or "\n" in w:
        return False
    try:
        os.makedirs(os.path.dirname(FORGOT_PATH), exist_ok=True)
        need_nl = False
        if os.path.isfile(FORGOT_PATH) and os.path.getsize(FORGOT_PATH) > 0:
            with open(FORGOT_PATH, "rb") as f:
                f.seek(-1, 2)
                need_nl = f.read(1) not in (b"\n", b"\r")
        with open(FORGOT_PATH, "a", encoding="utf-8", newline="\n") as f:
            if need_nl:
                f.write("\n")
            f.write(w + "\t" + str(int(when if when is not None else time.time())) + "\n")
        _forgot_cache[0] = None
        return True
    except OSError:
        return False


def is_unit(yomi: str, word: str) -> bool:
    if not yomi or not word or any(c in word for c in _SENT_MARKS):
        return False
    if any(c in _SPACES for c in yomi) or any(c in _SPACES for c in word):
        return False   # 空白だけの節・空白を含む語は、学習しない（空白は、変換の対象でなく、記号。R-95）
    if mora_len(yomi) <= MAX_UNIT_YOMI:
        return True
    # 長いものは、カタカナ・英字が大半で、ひらがなが2字までのもの（名前・作品名）だけ。「…は良きライバルです」のような、名前を含む文は、ひらがなが多いので、外す
    n_hira = sum(1 for c in word if "ぁ" <= c <= "ゖ")
    return mora_len(yomi) <= MAX_NAME_YOMI and _name_like(word) and n_hira <= 2


# R-103: 学習の単位は「助詞で切った自立語の節」。節の端の助詞（トウカイテイオー「と」）は、学習しない。
# 例外（そのまま学習）: ①辞書が、その形のまま語として持つもの（一度に・もっと・ところで）②同じ組を3回以上確定した定型句。
# 句点・読点で終わる形は、is_unit が文として外すので、ここでは扱わない。
_PTL_TAIL = ("から", "まで", "より", "って", "とか", "と", "を", "が", "に", "で", "は", "も", "の", "へ", "や")
_PTL_HEAD = ("と", "を", "が", "に", "で", "は", "も", "の", "へ", "や")
PTL_MIN_YOMI = 2      # 剥いだあとに残る読みの最小字数。これ未満なら、学習しない
PTL_KANA_MIN = 3      # 表記が仮名だけのときは、残る読みが3字以上のときだけ剥ぐ（「もっと→もっ」を避ける）
PTL_REPEAT = 3        # 同じ組をこの回数以上確定したら、定型句として、そのまま学習する
DICT_HAS = None       # 辞書に（読み, 表記）があるか。脳が起動時に差す。無ければ、辞書の例外は働かない


def _is_hira(c: str) -> bool:
    return "ぁ" <= c <= "ゖ"


def normalize_unit(yomi: str, word: str, seen: int = 0):
    """学習する組を返す。末尾・先頭の助詞を剥いだ形、そのまま、または None（学習しない）。
    seen: 同じ（読み, 表記）をこれまでに確定した回数（今回を含む）。"""
    y, w = yomi, word
    if not y or not w:
        return None
    if seen >= PTL_REPEAT:
        return (y, w)
    try:
        if DICT_HAS is not None and DICT_HAS(y, w):
            return (y, w)
    except Exception:
        pass
    changed = False
    for _ in range(2):   # 「のは」「のも」「にも」のように、助詞が重なるときは、両方剥ぐ（2026-12-06 旦那様「両方剥ぐ」）
        hit = False
        for p in _PTL_TAIL:
            if y.endswith(p) and w.endswith(p) and len(w) > len(p) and len(y) > len(p):
                y2, w2 = y[: -len(p)], w[: -len(p)]
                if w2.endswith("っ"):
                    break
                y, w, changed, hit = y2, w2, True, True
                break
        if not hit:
            break
    for _ in range(2):   # 先頭も、重なるときは両方
        hit = False
        for p in _PTL_HEAD:
            if y.startswith(p) and w.startswith(p) and len(w) > len(p) and len(y) > len(p):
                w2 = w[len(p):]
                if _is_hira(w2[0]):
                    break   # 残りが仮名で始まるとき（とにかく・はなし・になる）は、助詞か語の一部か分からないので、剥がない
                y, w, changed, hit = y[len(p):], w2, True, True
                break
        if not hit:
            break
    if not changed:
        return (y, w)
    need = PTL_KANA_MIN if all(_is_hira(c) for c in w) else PTL_MIN_YOMI
    if mora_len(y) < need:
        return None
    return (y, w)


# R-124（2026-12-07、旦那様「誤学習もあるから、除去する仕組みを作らなきゃ」）: 学習の入口で、断片を拒否する。
# ①仮名1字（読みが同じでも、断片） ②記号を含む（自動の確定のときだけ。自分で選んだ記号・絵文字は、学習する） ③英数の短い断片（2字以下。同じく自動のときだけ）。
# 辞書が、その形を語として持つ組は、そのまま学習する（DICT_HAS）。
FRAGMENT_REJECT = True
_KEEP_MARKS = "ー・々〆ヶ"


def fragment_reason(yomi: str, word: str, explicit: bool = False):
    """断片なら、理由（文字列）。学習してよければ None。"""
    if not FRAGMENT_REJECT or not word:
        return None
    if len(word) == 1 and (_is_hira(word) or "゠" <= word <= "ヿ"):
        return "仮名1字"   # 辞書にある（は→は）ものも、断片として学習しない
    try:
        if DICT_HAS is not None and DICT_HAS(yomi, word):
            return None   # 辞書が語として持つ形（記号・英数を含む）は、学習する
    except Exception:
        pass
    if not explicit:
        if any(not (c.isalnum() or c in _KEEP_MARKS) for c in word):
            return "記号を含む"
        if word.isascii() and len(word) <= 2:
            return "英数の短い断片"
    return None


def append(yomi: str, word: str, left_ctx: str = "", explicit: bool = False, rej: bool = False, left_reading: str = "") -> None:
    if not yomi or not word or not is_unit(yomi, word) or is_purged(yomi, word):
        return
    rec = {"t": int(time.time()), "y": yomi, "w": word, "l": (left_ctx or "")[-300:], "x": bool(explicit)}
    if left_reading:
        rec["ly"] = left_reading[-4:]   # R-174: 同じ入力の中の、左の読み（末尾4字）。学習を、左の読みとセットで効かせる
    if rej:
        rec["rej"] = True   # Zenz の補正を、旦那様が元に戻した記録
    try:
        with _lock:
            if os.path.isfile(LOG_PATH) and os.path.getsize(LOG_PATH) > MAX_BYTES:
                os.replace(LOG_PATH, LOG_PATH + ".1")
            with open(LOG_PATH, "a", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass


def load_boosts(max_boost: int = 1200, per_pick: int = 300):
    """明示の選択（explicit）の回数 → 候補コストの減算量。{(読み, 語, 左の読み（無ければ空）): 減算量(負)}（R-174）"""
    cnt = {}
    for path in (LOG_PATH + ".1", LOG_PATH):
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue
                    if r.get("x") and is_unit(r.get("y", ""), r.get("w", "")) and not is_purged(r.get("y", ""), r.get("w", "")) and not is_forgotten(r.get("w", ""), r.get("t")):
                        k = (r["y"], r["w"], (r.get("ly") or "")[-4:])
                        cnt[k] = cnt.get(k, 0) + 1
        except OSError:
            pass
    return {k: -min(max_boost, per_pick * c) for k, c in cnt.items()}



def read_records():
    raw = []
    for path in (LOG_PATH + ".1", LOG_PATH):
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    try:
                        raw.append(json.loads(line))
                    except ValueError:
                        pass
        except OSError:
            pass
    # 同じ（読み, 表記）を明示で3回以上選んだものは、言い回しとして、長くても句読点を含んでも、学習する
    cnt = {}
    for r in raw:
        if r.get("x"):
            k = (r.get("y", ""), r.get("w", ""))
            cnt[k] = cnt.get(k, 0) + 1
    out = []
    for r in raw:
        y, w = r.get("y", ""), r.get("w", "")
        if is_purged(y, w) or is_forgotten(w, r.get("t")):
            continue
        # 補正の受け入れ（acc）も、単位の検査を通ったものだけ（文は、学習の対象にしない）
        if is_unit(y, w) or r.get("rej") or (cnt.get((y, w), 0) >= 3 and 0 < mora_len(y) <= 40):
            out.append(r)
    return out
