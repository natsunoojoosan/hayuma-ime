# -*- coding: utf-8 -*-
"""
チャスキ v7.5 超軽量オンメモリ予測・左右文脈・ピン留め・逆引きエンジン (chaski_pred.py)

v7.5 の追加機能:
  1. 候補の「先頭に固定」(ピン留め):
     - pinned[yomi] = word を永続保存（非同期デバウンス保存）。
     - 同一読み・前方一致のいずれでもピン留め語を最優先（コスト極小・注釈「固定」）へ引き上げる。
     - ライブ変換が別表記を出していても、ピン留め語があれば影字 1 位へ即提示する。
  2. 選択文字列の再変換用・読み逆引き (lookup_yomi_for_reconvert):
     - ひらがな・カタカナはそのままひらがな読み化。
     - 漢字語はピン留め・履歴・オンメモリ辞書 (_word_to_yomi) から最有力読みを O(1) 逆引き。
     - 複合語や送り仮名付きでも最長一致の貪欲分解で読みを復元（例: 「確信を」→「かくしんを」）。
"""

from __future__ import annotations
from chaski_mora import mora_len, mora_prefix
import ast
from dataclasses import dataclass
import datetime
import json
import math
import operator
import os
import re
import sqlite3
import threading
import time
from typing import Dict, List, Optional, Set, Tuple

from backends.base import Candidate, Segment

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LIGHT_TSV_PATH = os.path.join(BASE_DIR, "dicts", "chaski_light_v7.tsv")
MEGA_DB_PATH = os.path.join(BASE_DIR, "dicts", "chaski_mega_v8.db")
CULTURE_TSV_PATH = os.path.join(BASE_DIR, "dicts", "chaski_culture_dialect.tsv")
import chaski_paths as _paths
DATA_DIR = _paths.data_dir()   # v11: 書き込むデータの置き場（%APPDATA%\Hayuma。試験は CHASKI_DATA_DIR）
HISTORY_PATH = os.path.join(DATA_DIR, "chaski_v7_history.json")

SMALL_YOON = set("ゃゅょぁぃぅぇぉゎ")
TRAILING_PARTICLES = set("はがをにでとのもへや")
RE_KANJI_RUN = re.compile(r"[\u4E00-\u9FFF\u3400-\u4DBF]{2,}")
RE_KANJI_CHAR = re.compile(r"[\u4E00-\u9FFF\u3400-\u4DBF]")

Z_SYMBOL_MAP: Dict[str, str] = {
    "zh": "←",
    "zj": "↓",
    "zk": "↑",
    "zl": "→",
    "z.": "…",
    "z,": "‥",
    "z-": "〜",
    "z=": "―",
    "z/": "・",
    "z[": "『",
    "z]": "』",
    "z(": "（",
    "z)": "）",
}

def to_hiragana(s: str) -> str:
    return "".join(chr(ord(c) - 0x60) if "\u30A1" <= c <= "\u30F6" else c for c in s)


def is_kana_yomi(s: str) -> bool:
    if not s:
        return False
    for c in s:
        if ("\u3041" <= c <= "\u3096") or c in "ーゔ":
            continue
        return False
    return True


def is_valid_mora_prefix(full_yomi: str, y_prefix: str) -> bool:
    if not full_yomi.startswith(y_prefix):
        return False
    if len(full_yomi) > len(y_prefix) and full_yomi[len(y_prefix)] in SMALL_YOON:
        return False
    return True


def _sim(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    m = min(len(a), len(b))
    c = 0
    for i in range(m):
        if a[i] == b[i]:
            c += 1
        else:
            break
    return c / max(len(a), len(b))


def _ctx_tail_key(left_ctx: str) -> str:
    s = left_ctx.strip()
    if not s:
        return ""
    for sep in ("。", "、", "\n", " ", "　", "「", "」", "（", "）"):
        idx = s.rfind(sep)
        if idx >= 0:
            s = s[idx + 1:]
    return s[-3:] if len(s) >= 2 else s


def _ctx_head_key(right_ctx: str) -> str:
    s = right_ctx.strip()
    if not s:
        return ""
    for sep in ("。", "、", "\n", " ", "　"):
        idx = s.find(sep)
        if idx >= 0:
            s = s[:idx]
    return s[:3]


# R-152: 索引の鍵を拍で作る（先頭2・3・4拍）。False で従来（先頭2・3・4字）。脳が設定 pred_mora_keys で切り替える。
MORA_KEYS = True


@dataclass
class PredCandidate:
    origin_yomi_offset: int
    full_yomi: str
    word: str
    full_commit: str
    base_surf: str
    delta_mora: int
    prob: float
    gain: float
    source: str
    mozc_cand_id: Optional[int] = None
    description: str = ""


import chaski_learn as _learn


class PurifiedPredictor:
    COST_SCALE = 560.0
    REF_COST = 4300.0
    O_PER_MORA = 1.72
    O_COMMIT_BONUS = 0.85
    C_ACC = 1.00
    C_ERR = 0.24
    HALF_LIFE_DAYS = 30.0
    HALVE_DAYS = 64.0   # R-104: 隣接・次語・助詞の回数を、この日数ごとに半分にし、0 になれば消す（0 で無効）
    SAVE_DEBOUNCE_SEC = 2.0

    def __init__(
        self,
        light_tsv_path: str = LIGHT_TSV_PATH,
        culture_tsv_path: str = CULTURE_TSV_PATH,
        hist_path: str = HISTORY_PATH,
        mega_db_path: str = MEGA_DB_PATH,
    ):
        self.light_tsv_path = light_tsv_path
        self.culture_tsv_path = culture_tsv_path
        self.hist_path = hist_path
        self.mega_db_path = mega_db_path
        self._mega_conn: Optional[sqlite3.Connection] = None
        self.l2_entries: int = 0
        self.total_entries: int = 0
        self.secret_mode: bool = False
        self._lock = threading.RLock()

        self._mega_has_p4m = False
        self._idx2: Dict[str, List[Tuple[int, str, str, str]]] = {}
        self._idx3: Dict[str, List[Tuple[int, str, str, str]]] = {}
        self._idx4: Dict[str, List[Tuple[int, str, str, str]]] = {}
        self._exact: Dict[str, List[Tuple[int, str]]] = {}
        self._word_cost: Dict[str, int] = {}
        self._word_to_yomi: Dict[str, Tuple[int, str]] = {}

        self.words_hist: Dict[str, Dict[str, dict]] = {}
        self.recent_hist: Dict[str, Dict[str, int]] = {}
        self.bigrams_left: Dict[str, Dict[str, int]] = {}
        self.bigrams_right: Dict[str, Dict[str, int]] = {}
        self.ptl_seen: Dict[str, int] = {}   # R-103: 助詞で終わる・始まる組を、確定した回数（3回で定型句として、そのまま学習する）
        self.next_hist: Dict[str, Dict[str, int]] = {}   # R-98: 次語予測の履歴。直前の語（節）→ 次に来た語 → 回数。変換の重みには入れない
        self.blocked_words: Set[str] = set()
        self.pinned: Dict[str, str] = {}  # yomi -> pinned word

        self._dirty: bool = False
        self._dirty_ts: float = 0.0
        self._stop_save = threading.Event()
        self._wake_save = threading.Event()
        self._save_thread = threading.Thread(target=self._async_save_worker, daemon=True, name="ChaskiAsyncSave")
        self._save_thread.start()

        self._load_memory_dicts()
        self._open_mega_db()
        self.halve_ts = 0.0
        self._load_history()
        if not self.halve_ts:
            self.halve_ts = time.time()
            self._schedule_save()

    def _schedule_save(self) -> None:
        self._dirty = True
        self._dirty_ts = time.monotonic()
        self._wake_save.set()

    def halve_counts(self, now=None, force=False) -> int:
        """R-104（azooKey 式）: bigrams・next_hist・ptl_seen の回数を HALVE_DAYS ごとに半分にし、0 で消す。
        語の履歴（words）は、読み出し時の連続の減衰（HALF_LIFE_DAYS）があるので、ここでは触らない。返り値は消えた項目数。ロックを持って呼ぶ。"""
        now = time.time() if now is None else now
        per = float(self.HALVE_DAYS) * 86400.0
        if per <= 0:
            return 0
        if not getattr(self, "halve_ts", 0):
            self.halve_ts = now   # 記録が無い版は、いまから数え始める（初回は半減しない）
            return 0
        if not force and now - self.halve_ts < per:
            return 0
        k = max(1, int((now - self.halve_ts) // per)) if not force else 1
        gone = 0
        for tbl in (self.bigrams_left, self.bigrams_right, self.next_hist):
            for key in list(tbl.keys()):
                mp = tbl[key]
                for w in list(mp.keys()):
                    n = int(mp[w]) >> k
                    if n <= 0:
                        del mp[w]
                        gone += 1
                    else:
                        mp[w] = n
                if not mp:
                    del tbl[key]
        for key in list(self.ptl_seen.keys()):
            n = int(self.ptl_seen[key]) >> k
            if n <= 0:
                del self.ptl_seen[key]
                gone += 1
            else:
                self.ptl_seen[key] = n
        self.halve_ts = self.halve_ts + k * per if not force else now
        self._dirty = True
        return gone

    def _snapshot_payload_locked(self) -> dict:
        try:
            self.halve_counts()
        except Exception:
            pass
        return {
            "schema": 2,
            "halve_ts": getattr(self, "halve_ts", 0),
            "words": {y: {w: dict(meta) for w, meta in mp.items()} for y, mp in self.words_hist.items()},
            "bigrams_left": {k: dict(mp) for k, mp in self.bigrams_left.items()},
            "bigrams_right": {k: dict(mp) for k, mp in self.bigrams_right.items()},
            "next_hist": {k: dict(mp) for k, mp in self.next_hist.items()},
            "ptl_seen": dict(self.ptl_seen),
            "blocked": sorted(self.blocked_words),
            "pinned": dict(self.pinned),
        }

    def _write_payload_to_disk(self, payload: dict) -> None:
        if getattr(self, "_save_blocked", False):
            return   # 読めなかった履歴の写しが残せていない: 上書きしない
        try:
            parent = os.path.dirname(os.path.abspath(self.hist_path))
            if parent and not os.path.isdir(parent):
                os.makedirs(parent, exist_ok=True)
            tmp = self.hist_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.hist_path)
        except Exception:
            pass

    def _async_save_worker(self) -> None:
        while not self._stop_save.is_set():
            self._wake_save.wait(timeout=1.0)
            self._wake_save.clear()
            while self._dirty and not self._stop_save.is_set():
                wait_rem = self.SAVE_DEBOUNCE_SEC - (time.monotonic() - self._dirty_ts)
                if wait_rem > 0.02:
                    self._stop_save.wait(timeout=min(wait_rem, 0.5))
                    continue
                with self._lock:
                    if not self._dirty:
                        break
                    payload = self._snapshot_payload_locked()
                    self._dirty = False
                self._write_payload_to_disk(payload)

    def flush_history(self, stop_worker: bool = False) -> None:
        payload = None
        with self._lock:
            if self._dirty:
                payload = self._snapshot_payload_locked()
                self._dirty = False
        if payload is not None:
            self._write_payload_to_disk(payload)
        if stop_worker:
            self._stop_save.set()
            self._wake_save.set()

    def _open_mega_db(self) -> None:
        if self._mega_conn is not None:
            try:
                self._mega_conn.close()
            except Exception:
                pass
            self._mega_conn = None
        self.l2_entries = 0
        if not os.path.isfile(self.mega_db_path):
            return
        try:
            conn = sqlite3.connect(self.mega_db_path, check_same_thread=False)
            conn.execute("PRAGMA query_only = ON;")
            conn.execute("PRAGMA cache_size = -16000;")
            row = conn.execute("SELECT val FROM meta WHERE key = 'l2_entries'").fetchone()
            self.l2_entries = int(row[0]) if row else 0
            self._mega_conn = conn
            try:
                self._mega_has_p4m = any(r[1] == "p4m" for r in conn.execute("PRAGMA table_info(mega)").fetchall())
            except Exception:
                self._mega_has_p4m = False
        except Exception:
            self._mega_conn = None
            self.l2_entries = 0

    def reload_db(self) -> bool:
        with self._lock:
            self._load_memory_dicts()
            self._open_mega_db()
            return (self.total_entries + self.l2_entries) > 0

    def _load_memory_dicts(self) -> None:
        raw: Dict[Tuple[str, str], Tuple[int, str]] = {}

        if os.path.isfile(self.light_tsv_path):
            try:
                with open(self.light_tsv_path, "r", encoding="utf-8") as f:
                    for line in f:
                        if not line or line[0] == "#":
                            continue
                        parts = line.rstrip("\r\n").split("\t")
                        if len(parts) < 3:
                            continue
                        y, w, c = parts[0], parts[1], int(parts[2])
                        prev = raw.get((y, w))
                        if prev is None or c < prev[0]:
                            raw[(y, w)] = (c, "辞書")
            except Exception:
                pass

        if os.path.isfile(self.culture_tsv_path):
            try:
                with open(self.culture_tsv_path, "r", encoding="utf-8") as f:
                    for line in f:
                        s = line.strip()
                        if not s or s.startswith("#"):
                            continue
                        parts = s.split("\t")
                        if len(parts) < 2:
                            continue
                        y = to_hiragana(parts[0].strip())
                        w = parts[1].strip()
                        c = int(parts[3]) if len(parts) >= 4 else 2800
                        if len(y) >= 2 and is_kana_yomi(y) and w:
                            raw[(y, w)] = (c, "独自")
            except Exception:
                pass

        idx2: Dict[str, List[Tuple[int, str, str, str]]] = {}
        idx3: Dict[str, List[Tuple[int, str, str, str]]] = {}
        idx4: Dict[str, List[Tuple[int, str, str, str]]] = {}
        exact: Dict[str, List[Tuple[int, str]]] = {}
        word_cost: Dict[str, int] = {}
        word_to_yomi: Dict[str, Tuple[int, str]] = {}

        _pk = (lambda yy, n: mora_prefix(yy, n)) if MORA_KEYS else (lambda yy, n: yy[:n])
        _ml = mora_len if MORA_KEYS else len
        for (y, w), (c, src) in raw.items():
            item = (c, y, w, src)
            _m = _ml(y)
            if _m >= 2:
                idx2.setdefault(_pk(y, 2), []).append(item)
            if _m >= 3:
                idx3.setdefault(_pk(y, 3), []).append(item)
            if _m >= 4:
                idx4.setdefault(_pk(y, 4), []).append(item)
            exact.setdefault(y, []).append((c, w))
            prev_wc = word_cost.get(w)
            if prev_wc is None or c < prev_wc:
                word_cost[w] = c
                word_to_yomi[w] = (c, y)

        for k, lst in idx2.items():
            lst.sort(key=lambda x: x[0])
            if len(lst) > 48:
                del lst[48:]
        for k, lst in idx3.items():
            lst.sort(key=lambda x: x[0])
            if len(lst) > 64:
                del lst[64:]
        for k, lst in idx4.items():
            lst.sort(key=lambda x: x[0])
        for k, lst in exact.items():
            lst.sort(key=lambda x: x[0])

        self._idx2 = idx2
        self._idx3 = idx3
        self._idx4 = idx4
        self._exact = exact
        self._word_cost = word_cost
        self._word_to_yomi = word_to_yomi
        self.total_entries = len(raw)

    def _is_garbage_sentence(self, yomi: str, word: str) -> bool:
        if "。" in word or "？" in word or "！" in word or "\n" in word:
            return True
        if len(word) > 22 or mora_len(yomi) > 30:
            return True
        return False

    def _load_history(self) -> None:
        now_ts = time.time()
        migrated = False
        if os.path.isfile(self.hist_path):
            try:
                with open(self.hist_path, "r", encoding="utf-8") as f:
                    d = json.load(f)
                if isinstance(d, dict) and d.get("schema") == 2:
                    raw_w = d.get("words", {})
                    if isinstance(raw_w, dict):
                        for y, mp in raw_w.items():
                            if not isinstance(mp, dict):
                                continue
                            for w, meta in mp.items():
                                if self._is_garbage_sentence(y, w) or not isinstance(meta, dict) or _learn.is_purged(y, w):
                                    continue
                                self.words_hist.setdefault(y, {})[w] = {
                                    "cnt": int(meta.get("cnt", 1)),
                                    "promoted": bool(meta.get("promoted", False)),
                                    "ts": float(meta.get("ts", now_ts)),
                                }
                    _pw = {w_ for (_y, w_) in _learn.purged()}   # 除外表の表記は、隣の語の記録からも外す
                    bl = d.get("bigrams_left", {})
                    if isinstance(bl, dict):
                        self.bigrams_left = {str(k): {str(w): int(c) for w, c in v.items() if str(w) not in _pw} for k, v in bl.items() if isinstance(v, dict)}
                    try:
                        self.halve_ts = float(d.get("halve_ts", 0) or 0)
                    except Exception:
                        self.halve_ts = 0.0
                    ps = d.get("ptl_seen", {})
                    if isinstance(ps, dict):
                        self.ptl_seen = {str(k): int(c) for k, c in ps.items() if isinstance(c, int)}
                    br = d.get("bigrams_right", {})
                    if isinstance(br, dict):
                        self.bigrams_right = {str(k): {str(w): int(c) for w, c in v.items() if str(w) not in _pw} for k, v in br.items() if isinstance(v, dict)}
                    nh = d.get("next_hist", {})
                    if isinstance(nh, dict):
                        self.next_hist = {str(k): {str(w): int(c) for w, c in v.items() if str(w) not in _pw} for k, v in nh.items() if isinstance(v, dict)}
                    blk = d.get("blocked", [])
                    if isinstance(blk, list):
                        self.blocked_words = {str(x) for x in blk}
                    pin = d.get("pinned", {})
                    if isinstance(pin, dict):
                        self.pinned = {to_hiragana(str(k)): str(v) for k, v in pin.items() if k and v}
                elif isinstance(d, dict):
                    migrated = True
                    for y, mp in d.items():
                        if not isinstance(mp, dict):
                            continue
                        for w, cnt_raw in mp.items():
                            cnt = int(cnt_raw)
                            if self._is_garbage_sentence(y, w):
                                continue
                            is_long_or_comma = ("、" in w) or (mora_len(y) > 7)
                            promoted = (cnt >= 2) or (not is_long_or_comma)
                            self.words_hist.setdefault(y, {})[w] = {
                                "cnt": cnt,
                                "promoted": promoted,
                                "ts": now_ts,
                            }
            except Exception:
                # 読めなかった（壊れている）: 元のファイルを日付つきの名で残す。残せなければ、保存を止める（空で上書きしない）
                try:
                    from chaski_safe import preserve_unreadable
                    self._save_blocked = not preserve_unreadable(self.hist_path)
                except Exception:
                    self._save_blocked = True
        if migrated:
            self._schedule_save()

    # ---- ピン留め (候補の右クリック「先頭に固定」) ----
    def pin_word(self, yomi: str, word: str) -> bool:
        y = to_hiragana(yomi.strip())
        w = word.strip()
        if not y or not w or not is_kana_yomi(y):
            return False
        with self._lock:
            self.blocked_words.discard(w)
            self.pinned[y] = w
            mp = self.words_hist.setdefault(y, {})
            prev = mp.get(w)
            mp[w] = {"cnt": max(3, (prev["cnt"] if prev else 0) + 1), "promoted": True, "ts": time.time()}
            self._schedule_save()
            return True

    def register_word_live(
        self,
        yomi: str,
        word: str,
        kind: int = 1,
        cost: int = 2400,
        pin: bool = False,
    ) -> Tuple[bool, str]:
        """
        単語登録ダイアログ等から 1 ショットで独自辞書 TSV へ永続追記し、
        再起動なしでオンメモリ辞書 (idx2/idx3/idx4/exact/word_to_yomi) へ即時反映する。
        """
        y = to_hiragana((yomi or "").strip())
        w = (word or "").strip()
        if mora_len(y) < 2 or not is_kana_yomi(y):
            return False, "読みは2拍以上のひらがなで入力してください"
        if not w or "\t" in w or "\n" in w or "\r" in w:
            return False, "表記が空か不正な文字を含んでいます"

        with self._lock:
            self.blocked_words.discard(w)
            try:
                parent = os.path.dirname(os.path.abspath(self.culture_tsv_path))
                if parent and not os.path.isdir(parent):
                    os.makedirs(parent, exist_ok=True)
                existing_lines = []
                updated = False
                if os.path.isfile(self.culture_tsv_path):
                    with open(self.culture_tsv_path, "r", encoding="utf-8") as f:
                        for ln in f:
                            s = ln.strip()
                            if s and not s.startswith("#"):
                                parts = s.split("\t")
                                if len(parts) >= 2 and to_hiragana(parts[0].strip()) == y and parts[1].strip() == w:
                                    existing_lines.append(f"{y}\t{w}\t{int(kind)}\t{int(cost)}\n")
                                    updated = True
                                    continue
                            existing_lines.append(ln if ln.endswith("\n") else ln + "\n")
                else:
                    existing_lines.append("# チャスキ独自辞書 (読み\t表記\t種別[0=一般,1=固有,2=定型/口語]\t基礎コスト)\n")
                if not updated:
                    existing_lines.append(f"{y}\t{w}\t{int(kind)}\t{int(cost)}\n")
                tmp = self.culture_tsv_path + ".tmp"
                with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                    f.writelines(existing_lines)
                os.replace(tmp, self.culture_tsv_path)
            except Exception as ex:
                return False, f"辞書ファイル保存エラー: {ex}"

            c = int(cost)
            item = (c, y, w, "独自")
            for klen, idx_map, cap in ((2, self._idx2, 48), (3, self._idx3, 64), (4, self._idx4, 0)):
                if (mora_len(y) if MORA_KEYS else len(y)) >= klen:
                    key = mora_prefix(y, klen) if MORA_KEYS else y[:klen]
                    lst = idx_map.setdefault(key, [])
                    lst[:] = [x for x in lst if not (x[1] == y and x[2] == w)]
                    lst.append(item)
                    lst.sort(key=lambda x: x[0])
                    if cap and len(lst) > cap:
                        del lst[cap:]
            ex_lst = self._exact.setdefault(y, [])
            ex_lst[:] = [x for x in ex_lst if x[1] != w]
            ex_lst.append((c, w))
            ex_lst.sort(key=lambda x: x[0])
            if w not in self._word_cost or c < self._word_cost[w]:
                self._word_cost[w] = c
                self._word_to_yomi[w] = (c, y)
            self.total_entries += 1

            if pin:
                self.pinned[y] = w
                self._schedule_save()

        return True, f"登録しました: {y} → {w}" + (" (先頭固定)" if pin else "")

    def unpin_word(self, yomi: str = "", word: str = "") -> bool:
        y = to_hiragana(yomi.strip())
        w = word.strip()
        removed = False
        with self._lock:
            if y and y in self.pinned:
                del self.pinned[y]
                removed = True
            if w:
                ks = [k for k, v in self.pinned.items() if v == w]
                for k in ks:
                    del self.pinned[k]
                    removed = True
            if removed:
                self._schedule_save()
        return removed

    def get_pinned(self, yomi: str) -> Optional[str]:
        y = to_hiragana(yomi.strip())
        if not y:
            return None
        with self._lock:
            return self.pinned.get(y)

    # ---- 選択文字列の再変換用・読み逆引き ----
    def lookup_typed_reading(self, text: str) -> Optional[str]:
        """自分で打った読み（ピン留め・履歴）。辞書は引かない。"""
        s = text.strip()
        if not s:
            return None
        with self._lock:
            for y, w in self.pinned.items():
                if w == s:
                    return y
            best_y, best_c = None, 0
            for y, mp in self.words_hist.items():
                meta = mp.get(s)
                if meta and int(meta.get("cnt", 0)) > best_c:
                    best_c = int(meta.get("cnt", 0))
                    best_y = y
            return best_y

    def lookup_yomi_for_reconvert(self, text: str) -> Optional[str]:
        """選択された確定文字列から再変換用のひらがな読みを復元する"""
        s = text.strip()
        rr_ = getattr(self, "rev_reader", None)   # R-145: 長い文（音声入力など）の読みの逆引き
        if not s or len(s) > (getattr(rr_, "MAXLEN", 32) if rr_ is not None else 32):
            return None
        # すでにかなのみ（ひらがな／カタカナ）ならそのまま読み化
        hira = to_hiragana(s)
        if is_kana_yomi(hira):
            return hira

        with self._lock:
            # 1) ピン留め・履歴からの完全一致逆引き
            for y, w in self.pinned.items():
                if w == s:
                    return y
            best_h_y = None
            best_h_cnt = -1
            for y, mp in self.words_hist.items():
                meta = mp.get(s)
                if meta and meta.get("cnt", 0) > best_h_cnt:
                    best_h_cnt = int(meta.get("cnt", 0))
                    best_h_y = y
            if best_h_y:
                return best_h_y

            # 2) L1 オンメモリ辞書 → L2 大型 SQLite からの完全一致逆引き
            hit = self._word_to_yomi.get(s)
            if hit:
                return hit[1]
            if self._mega_conn is not None:
                try:
                    row = self._mega_conn.execute(
                        "SELECT yomi FROM mega WHERE word = ? ORDER BY rank_score ASC LIMIT 1;",
                        (s,)
                    ).fetchone()
                    if row and row[0]:
                        return row[0]
                except Exception:
                    pass

            # 3a) R-145: 索引（語→読み）で、費用が最小になる分け方を、動的計画法で選ぶ（文の全体）
            if rr_ is not None:
                try:
                    ry_ = rr_.read(s)
                except Exception:
                    ry_ = None
                if ry_:
                    return ry_
            if len(s) > 32:
                return None
            # 3) 最長一致の貪欲分解（例: 「確信を」「確率分布の」等）
            out_yomi: List[str] = []
            i = 0
            n = len(s)
            while i < n:
                matched = False
                max_l = min(14, n - i)
                for ln in range(max_l, 1, -1):
                    sub = s[i:i + ln]
                    h_sub = self._word_to_yomi.get(sub)
                    if h_sub:
                        out_yomi.append(h_sub[1])
                        i += ln
                        matched = True
                        break
                    if self._mega_conn is not None:
                        try:
                            row = self._mega_conn.execute(
                                "SELECT yomi FROM mega WHERE word = ? ORDER BY rank_score ASC LIMIT 1;",
                                (sub,)
                            ).fetchone()
                            if row and row[0]:
                                out_yomi.append(row[0])
                                i += ln
                                matched = True
                                break
                        except Exception:
                            pass
                if matched:
                    continue
                ch = s[i]
                ch_h = to_hiragana(ch)
                if is_kana_yomi(ch_h):
                    out_yomi.append(ch_h)
                    i += 1
                    continue
                # 1文字漢字を辞書から探す
                one = self._word_to_yomi.get(ch)
                if one:
                    out_yomi.append(one[1])
                    i += 1
                    continue
                return None  # 読めない文字が含まれていれば無理に変換せず安全中断

            res = "".join(out_yomi)
            return res if (res and is_kana_yomi(res)) else None

    def record_commit(
        self,
        yomi: str,
        word: str,
        left_ctx: str = "",
        right_ctx: str = "",
        explicit: bool = False,
        seg_count: int = 1,
        left_reading: str = "",
    ):
        """学習した（読み, 表記）を返す（助詞を剥いだ形のことがある）。学習しなければ None。"""
        if self.secret_mode:
            return None
        y = to_hiragana(yomi.strip())
        w = word.strip()
        if not _learn.is_unit(y, w) or _learn.is_purged(y, w):
            return None   # v11: 文は学習しない（語・句の単位まで）。除外表の組も、学習しない
        # R-103: 節の端の助詞は、学習しない（同じ組の3回目からは、定型句として、そのまま）
        k_ = y + "	" + w
        seen = 0
        if _learn.normalize_unit(y, w, 0) != (y, w):   # 助詞が端にある組だけ、回数を数える
            with self._lock:
                seen = self.ptl_seen.get(k_, 0) + 1
                if len(self.ptl_seen) < 2000 or k_ in self.ptl_seen:
                    self.ptl_seen[k_] = min(99, seen)
        nz = _learn.normalize_unit(y, w, seen)
        if nz is None:
            return None
        if nz != (y, w):
            y, w = nz
            if not _learn.is_unit(y, w) or _learn.is_purged(y, w):
                return None
        if _learn.fragment_reason(y, w, explicit):
            return None   # R-124: 断片（仮名1字・記号・英数の短い断片）は、学習しない
        _learn.append(y, w, left_ctx, explicit, left_reading=left_reading)   # v11: 訂正の記録（再起動後も残る）
        if mora_len(y) < 2 or not w or not is_kana_yomi(y):
            return (y, w)
        if self._is_garbage_sentence(y, w):
            return (y, w)

        now_ts = time.time()
        with self._lock:
            if w in self.blocked_words:
                if explicit:
                    self.blocked_words.discard(w)
                else:
                    return (y, w)

            if mora_len(y) >= 3:
                mp = self.words_hist.setdefault(y, {})
                prev = mp.get(w)
                new_cnt = (prev["cnt"] + 1) if prev else 1
                is_short_single = (seg_count <= 1) and ("、" not in w) and (mora_len(y) <= 7)
                already_promoted = bool(prev and prev.get("promoted"))
                promoted = already_promoted or (new_cnt >= 2) or is_short_single or (explicit and len(w) <= 18)
                mp[w] = {"cnt": new_cnt, "promoted": promoted, "ts": now_ts}
                if promoted:
                    r = self.recent_hist.setdefault(y, {})
                    r[w] = r.get(w, 0) + 1

            if len(w) <= 10 and "、" not in w:
                lk = _ctx_tail_key(left_ctx)
                if lk:
                    bl = self.bigrams_left.setdefault(lk, {})
                    bl[w] = min(99, bl.get(w, 0) + 1)
                rk = _ctx_head_key(right_ctx)
                if rk:
                    br = self.bigrams_right.setdefault(rk, {})
                    br[w] = min(99, br.get(w, 0) + 1)

            self._schedule_save()
        return (y, w)

    def unrecord_commit(self, yomi: str, word: str) -> None:
        y = to_hiragana(yomi.strip())
        w = word.strip()
        if not y or not w:
            return
        with self._lock:
            rmp = self.recent_hist.get(y)
            if rmp and w in rmp:
                if rmp[w] <= 1:
                    del rmp[w]
                else:
                    rmp[w] -= 1
                if not rmp:
                    del self.recent_hist[y]
            wmp = self.words_hist.get(y)
            if wmp and w in wmp:
                if wmp[w]["cnt"] <= 1:
                    del wmp[w]
                else:
                    wmp[w]["cnt"] -= 1
                if not wmp:
                    del self.words_hist[y]
            self._schedule_save()

    # ---- R-98: 次語予測（ATOK の推測変換の、確定直後の次語候補に倣う。自分の履歴だけを根拠にする） ----
    _NW_BAD = re.compile(r"[\s　。、！？「」『』（）()\[\]\d]")
    _NW_KANJI2 = re.compile(r"^[一-鿿]{2}$")
    _NW_IDEO1 = re.compile(r"^[一-鿿々〆]$")
    NW_MIN_CHARS = 2   # R-112: 候補の表記が、この字数に満たないものは出さない（ただし漢字1字は、打つ手間が大きいので出す）

    @classmethod
    def _nw_unit_ok(cls, w: str) -> bool:
        return bool(w) and len(w) <= 12 and not cls._NW_BAD.search(w)

    def record_next(self, prev: str, nxt: str) -> None:
        """直前の語（節）prev のあとに、nxt が来た、という記録。予測の履歴にだけ書く（変換の重み・学習には入れない）。"""
        if self.secret_mode:
            return
        prev, nxt = (prev or "").strip(), (nxt or "").strip()
        if not (self._nw_unit_ok(prev) and self._nw_unit_ok(nxt)) or prev == nxt:
            return
        with self._lock:
            mp = self.next_hist.setdefault(prev, {})
            mp[nxt] = min(999, mp.get(nxt, 0) + 1)
            if len(mp) > 40:   # 弱いものから落とす
                for w_, _c in sorted(mp.items(), key=lambda kv: kv[1])[: len(mp) - 40]:
                    del mp[w_]
            if len(self.next_hist) > 20000:
                for k_ in list(self.next_hist)[:2000]:
                    del self.next_hist[k_]
            self._schedule_save()

    def unrecord_next(self, prev: str, nxt: str) -> None:
        with self._lock:
            mp = self.next_hist.get(prev)
            if mp and nxt in mp:
                if mp[nxt] <= 1:
                    del mp[nxt]
                else:
                    mp[nxt] -= 1
                if not mp:
                    del self.next_hist[prev]
                self._schedule_save()

    def predict_next(self, prev: str, limit: int = 9, min_total: int = 2, min_cnt: int = 2) -> List[str]:
        """prev のあとに来そうな語。履歴が薄いとき（prev の記録が min_total 回に満たない、または各語が min_cnt 回に満たない）は、何も返さない。
        二字の漢字だけの語（熟語）は出さない。ブロックした語・除外した語も出さない。"""
        prev = (prev or "").strip()
        if not prev:
            return []
        with self._lock:
            mp = dict(self.next_hist.get(prev, {}))
            blocked = set(self.blocked_words)
        if self.NW_MIN_COUNT > 0:   # R-136: 0拍の次語予測は、その人の履歴に確信があるときだけ（最頻の語が N 回以上）。短い語（汎用語）は出さない。補いもしない
            good = [(w, c) for w, c in sorted(mp.items(), key=lambda kv: (-kv[1], kv[0]))
                    if c >= self.NW_MIN_COUNT and w not in blocked and not self._NW_KANJI2.match(w)
                    and self._nw_word_mora(w) >= self.NW_MIN_MORA]
            return [w for w, _ in good[:limit]]
        out = []
        if sum(mp.values()) >= min_total:
            for w, c in sorted(mp.items(), key=lambda kv: (-kv[1], kv[0])):
                if c < min_cnt or w in blocked or self._NW_KANJI2.match(w):
                    continue
                if len(w) < self.NW_MIN_CHARS and not self._NW_IDEO1.match(w):
                    continue   # R-112: 仮名・記号1字は、キーボードで打つほうが早い
                out.append(w)
                if len(out) >= limit:
                    break
        fill_to = min(limit, self.NW_PAGE)   # R-122: 補いは、1ページ目の不足分だけ。2ページ目以降は、履歴の語だけ
        if self.NW_FILL and len(out) < fill_to:
            # R-119: 記録が薄いときは、ふだんよく打つ語（直前に関係なく）で補う。出ていても損がないので、末尾に足す（測定: 上位9件の命中 2.2%→4.9%）
            for w in self._nw_global_top():
                if w == prev or w in out or w in blocked or self._NW_KANJI2.match(w):
                    continue
                if len(w) < self.NW_MIN_CHARS and not self._NW_IDEO1.match(w):
                    continue
                out.append(w)
                if len(out) >= fill_to:
                    break
        return out

    NW_MIN_COUNT = 2   # R-136（設定 next_word_min_count。0 で従来の動き＝R-119 の補いを含む）
    NW_MIN_MORA = 0    # R-136（設定 next_word_min_mora。0＝拍数で絞らない。4 にすると、当たりが下がった）

    def _nw_word_mora(self, w: str) -> int:
        """語の拍数。履歴の読みがあればそれ、無ければ、仮名はそのまま、漢字は1字2拍と見なす。"""
        try:
            for y, mp_ in self.words_hist.items():
                if w in mp_:
                    return mora_len(y)
        except Exception:
            pass
        return sum(2 if ("\u4e00" <= ch <= "\u9fff" or ch == "々") else mora_len(ch) for ch in w)

    NW_FILL = True
    NW_PAGE = 9   # R-122: 1ページの件数（補いは、ここまで）

    def _nw_global_top(self, n: int = 60) -> List[str]:
        """next_hist 全体での、続く語の合計回数の上位（30秒だけ覚える）。"""
        now = time.time()
        c = getattr(self, "_nw_top_cache", None)
        if c is not None and now - c[0] < 30:
            return c[1]
        tot: Dict[str, int] = {}
        with self._lock:
            for mp in self.next_hist.values():
                for w, k in mp.items():
                    tot[w] = tot.get(w, 0) + k
        top = [w for w, _ in sorted(tot.items(), key=lambda kv: (-kv[1], kv[0]))[:n]]
        self._nw_top_cache = (now, top)
        return top

    def forget_word(self, word: str) -> bool:
        w = word.strip()
        if not w:
            return False
        with self._lock:
            self.unpin_word(word=w)
            for hist in (self.recent_hist, self.words_hist):
                empty_ys = []
                for y, mp in hist.items():
                    if w in mp:
                        del mp[w]
                        if not mp:
                            empty_ys.append(y)
                for y in empty_ys:
                    del hist[y]
            for bg in (self.bigrams_left, self.bigrams_right, self.next_hist):
                empty_ks = []
                for k, mp in bg.items():
                    if w in mp:
                        del mp[w]
                        if not mp:
                            empty_ks.append(k)
                for k in empty_ks:
                    del bg[k]
            # 「前の語になる側」: 左の文脈の末尾が w の組（bigrams_left）・右の文脈の先頭が w の組（bigrams_right）・w の次に来た語（next_hist）
            for k in [k for k in self.bigrams_left if k.endswith(w)]:
                del self.bigrams_left[k]
            for k in [k for k in self.bigrams_right if k.startswith(w)]:
                del self.bigrams_right[k]
            self.next_hist.pop(w, None)
            self.blocked_words.add(w)
            self._schedule_save()
        try:
            _learn.forget_mark(w)   # 再起動後に、学習ログから戻らないように、忘れた印を足す（ログは消さない）
        except Exception:
            pass
        return True

    def _cost_to_weight(self, cost: float) -> float:
        x = (self.REF_COST - cost) / self.COST_SCALE
        x = max(-18.0, min(14.0, x))
        return math.exp(x)

    def _query_mem_prefix(self, y_prefix: str, limit: int = 55) -> List[Tuple[int, str, str, str]]:
        ln = mora_len(y_prefix) if MORA_KEYS else len(y_prefix)
        if ln == 2:
            return self._idx2.get(y_prefix, [])[:limit]
        if ln == 3:
            return self._idx3.get(y_prefix, [])[:limit]
        if ln == 4:
            return self._idx4.get(y_prefix, [])[:limit]
        bucket = self._idx4.get(mora_prefix(y_prefix, 4) if MORA_KEYS else y_prefix[:4])
        if not bucket:
            return []
        out = []
        for item in bucket:
            if is_valid_mora_prefix(item[1], y_prefix):
                out.append(item)
                if len(out) >= limit:
                    break
        return out

    def _right_compound_bonus_cost(self, word: str, right_ctx: str) -> float:
        if not word or not right_ctx:
            return 0.0
        rk = right_ctx.lstrip()
        if not rk:
            return 0.0
        best_bonus = 0.0
        for rlen in (1, 2, 3):
            if len(rk) < rlen:
                break
            comp = word + rk[:rlen]
            wc = self._word_cost.get(comp)
            if wc is not None:
                b = max(650.0, 1900.0 - 0.19 * wc)
                if b > best_bonus:
                    best_bonus = b
        for rlen in (3, 2, 1):
            if len(rk) < rlen:
                continue
            cnt = self.bigrams_right.get(rk[:rlen], {}).get(word, 0)
            if cnt > 0:
                best_bonus += min(900.0, 420.0 + 160.0 * cnt)
                break
        return best_bonus

    def _left_context_bonus_cost(self, word: str, left_ctx: str, topic_kanji: Set[str]) -> float:
        bonus = 0.0
        if left_ctx:
            lk = _ctx_tail_key(left_ctx)
            if lk:
                for llen in (3, 2, 1):
                    if len(lk) < llen:
                        continue
                    cnt = self.bigrams_left.get(lk[-llen:], {}).get(word, 0)
                    if cnt > 0:
                        bonus += min(950.0, 460.0 + 170.0 * cnt)
                        break
        if topic_kanji and len(word) >= 2:
            shared = sum(1 for ch in set(RE_KANJI_CHAR.findall(word)) if ch in topic_kanji)
            if shared > 0:
                bonus += min(420.0, 190.0 * shared)
        return bonus

    def find_pinned_exact_override(self, segments: List[Segment]) -> Optional[PredCandidate]:
        """完全一致するピン留め語があり、ライブ表示と異なる場合に最優先影字として返す"""
        if not segments:
            return None
        full_key = to_hiragana("".join(s.key for s in segments))
        full_val = "".join(s.value for s in segments)
        pin_w = self.get_pinned(full_key)
        if pin_w and pin_w != full_val:
            return PredCandidate(
                origin_yomi_offset=0,
                full_yomi=full_key,
                word=pin_w,
                full_commit=pin_w,
                base_surf=full_val,
                delta_mora=0,
                prob=0.99,
                gain=5.0,
                source="固定",
                description="固定",
            )
        return None

    def find_right_context_override(
        self,
        segments: List[Segment],
        mozc_cands: Optional[List[Candidate]],
        right_ctx: str,
    ) -> Optional[PredCandidate]:
        if not right_ctx or not segments or len(segments) != 1 or not mozc_cands:
            return None
        seg = segments[0]
        yomi = to_hiragana(seg.key)
        cur_val = seg.value
        if not yomi or mora_len(yomi) > 4 or not cur_val:
            return None

        cur_bonus = self._right_compound_bonus_cost(cur_val, right_ctx)
        best_cand: Optional[Candidate] = None
        best_bonus = cur_bonus
        for mc in mozc_cands[:12]:
            if not mc.value or mc.value == cur_val or mc.value in self.blocked_words:
                continue
            b = self._right_compound_bonus_cost(mc.value, right_ctx)
            if b > best_bonus + 250.0:
                best_bonus = b
                best_cand = mc
        if best_cand is None:
            return None
        return PredCandidate(
            origin_yomi_offset=0,
            full_yomi=yomi,
            word=best_cand.value,
            full_commit=best_cand.value,
            base_surf=cur_val,
            delta_mora=0,
            prob=0.88,
            gain=1.50,
            source="右文脈",
            mozc_cand_id=best_cand.cand_id,
            description="右文脈",
        )

    def _extract_origins(self, segments: List[Segment]) -> List[Tuple[int, str, str, str, float]]:
        full_key = to_hiragana("".join(s.key for s in segments))
        full_val = "".join(s.value for s in segments)
        if not full_key or not full_val:
            return []

        origins: Dict[int, Tuple[int, str, str, str, float]] = {}
        offsets = [0]
        acc = 0
        for s in segments:
            acc += len(to_hiragana(s.key))
            offsets.append(acc)

        n_segs = len(segments)
        cand_seg_indices = sorted({0, max(0, n_segs - 1), max(0, n_segs - 2)})
        for s_idx in cand_seg_indices:
            y_pref = to_hiragana("".join(seg.key for seg in segments[s_idx:]))
            if mora_len(y_pref) < 2 or not is_kana_yomi(y_pref):
                continue
            off = offsets[s_idx]
            prefix_val = "".join(seg.value for seg in segments[:s_idx])
            base_surf = "".join(seg.value for seg in segments[s_idx:])
            bnd = 1.35 if (s_idx == 0 and n_segs >= 2 and mora_len(y_pref) >= 4) else 1.0
            origins[off] = (off, prefix_val, base_surf, y_pref, bnd)

        if mora_len(full_key) >= 5 and is_kana_yomi(full_key):
            for tail_len in (3, 4):
                off = len(full_key) - tail_len
                if off <= 1 or off in origins:
                    continue
                tail_y = full_key[off:]
                matched_w = None
                if full_val.endswith(tail_y):
                    matched_w = tail_y
                else:
                    for _, w in self._exact.get(tail_y, ())[:8]:
                        if w and len(w) < len(full_val) and full_val.endswith(w):
                            matched_w = w
                            break
                if matched_w:
                    origins[off] = (off, full_val[:-len(matched_w)], matched_w, tail_y, 0.96)

        # 助詞境界ノイズの抑止:
        #   末尾文節が単独助詞1拍のときは 3拍以下の「語+助詞」起点で無関係な予測がチラつかないようにする
        if len(segments) >= 2:
            last_seg_k = to_hiragana(segments[-1].key)
            if len(last_seg_k) == 1 and last_seg_k in TRAILING_PARTICLES:
                origins = {
                    off: item for off, item in origins.items()
                    if len(item[3]) >= 4
                }
        return list(origins.values())

    def _gather_prefix_weights(
        self,
        y_prefix: str,
        base_surf: str,
        left_ctx: str,
        right_ctx: str,
        topic_kanji: Set[str],
        mozc_cands: Optional[List[Candidate]] = None,
    ) -> Tuple[Dict[str, Tuple[str, float, str, Optional[int], str]], float]:
        pool: Dict[str, Tuple[str, float, str, Optional[int], str]] = {}
        u_stop = 0.0
        now_ts = time.time()

        def _merge(fy: str, w: str, base_cost: float, src: str, mcid: Optional[int] = None, desc: str = "") -> None:
            nonlocal u_stop
            if not w or w in self.blocked_words or not is_valid_mora_prefix(fy, y_prefix):
                return
            c_adj = base_cost
            c_adj -= self._left_context_bonus_cost(w, left_ctx, topic_kanji)
            c_adj -= self._right_compound_bonus_cost(w, right_ctx)
            wt = self._cost_to_weight(c_adj)
            if len(fy) == len(y_prefix) or w == base_surf or w == y_prefix:
                u_stop += wt * 0.60
                return
            prev = pool.get(w)
            if prev is None or wt > prev[1]:
                pool[w] = (fy, wt, src, mcid, desc)

        with self._lock:
            # 0) ピン留め語 (最優先)
            for fy, w in self.pinned.items():
                if is_valid_mora_prefix(fy, y_prefix):
                    _merge(fy, w, 900.0, "固定", desc="固定")

            for fy, mp in self.recent_hist.items():
                if is_valid_mora_prefix(fy, y_prefix):
                    for w, cnt in mp.items():
                        _merge(fy, w, max(1250.0, 2100.0 - 240.0 * cnt), "近脈")

            for fy, mp in self.words_hist.items():
                if is_valid_mora_prefix(fy, y_prefix):
                    for w, meta in mp.items():
                        if not meta.get("promoted", False):
                            continue
                        cnt = int(meta.get("cnt", 1))
                        age_days = max(0.0, (now_ts - float(meta.get("ts", now_ts))) / 86400.0)
                        decay = 0.5 ** (age_days / self.HALF_LIFE_DAYS)
                        eff_cnt = cnt * decay
                        c = max(1650.0, 2750.0 - 220.0 * math.log1p(eff_cnt * 2.5))
                        _merge(fy, w, c, "履歴")

            if mozc_cands:
                for rank_i, mc in enumerate(mozc_cands):
                    if base_surf and mc.value.startswith(base_surf) and len(mc.value) > len(base_surf):
                        est_fy = mc.key if (mc.key and len(mc.key) > len(y_prefix)) else (
                            y_prefix + "あ" * max(2, len(mc.value) - len(base_surf))
                        )
                        _merge(est_fy, mc.value, 2800.0 + rank_i * 350.0, "Mozc", mc.cand_id, mc.description)

            for c, fy, w, src in self._query_mem_prefix(y_prefix, limit=55):
                if is_valid_mora_prefix(fy, y_prefix):
                    _merge(fy, w, float(c), src)

            # L2 大型 SQLite (100万〜150万語超): 4拍以上で 1 クエリのみ追加検索 (< 1ms・日常2〜3拍の偏りゼロ)
            _yl = mora_len(y_prefix) if MORA_KEYS else len(y_prefix)
            if self._mega_conn is not None and _yl >= 4:
                try:
                    if _yl == 4:
                        _col = "p4m" if (MORA_KEYS and self._mega_has_p4m) else "p4"
                        rows = self._mega_conn.execute(
                            f"SELECT yomi, word, rank_score, kind FROM mega WHERE {_col} = ? ORDER BY rank_score ASC LIMIT 40;",
                            (y_prefix,)
                        ).fetchall()
                    else:
                        hi = y_prefix[:-1] + chr(ord(y_prefix[-1]) + 1)
                        rows = self._mega_conn.execute(
                            "SELECT yomi, word, rank_score, kind FROM mega WHERE yomi >= ? AND yomi < ? ORDER BY rank_score ASC LIMIT 40;",
                            (y_prefix, hi)
                        ).fetchall()
                    for fy, w, rscore, kind in rows:
                        if is_valid_mora_prefix(fy, y_prefix):
                            c_l2 = float(rscore)
                            if kind == 1 and _yl >= 4 and len(fy) > len(y_prefix):
                                c_l2 -= 320.0
                            _merge(fy, w, c_l2, "大型" if kind == 1 else "辞書")
                except Exception:
                    pass

        return pool, u_stop

    def _read_cost(self, word: str, base_surf: str, is_origin_zero: bool) -> float:
        if base_surf and word.startswith(base_surf):
            return 0.045 * min(len(word) - len(base_surf), 12)
        if len(word) <= 3 and abs(len(word) - len(base_surf)) <= 1:
            return 0.13
        return 0.18 + 0.035 * min(len(word), 12) + (0.04 if not is_origin_zero else 0.0)

    def predict_unified(
        self,
        segments: List[Segment],
        mozc_cands: Optional[List[Candidate]] = None,
        left_ctx: str = "",
        right_ctx: str = "",
        max_n: int = 9,
        min_delta_mora: int = 2,
        min_full_yomi: int = 5,
        locked_ghost: Optional[Tuple[str, str]] = None,
    ) -> List[PredCandidate]:
        if not segments:
            return []

        pin_override = self.find_pinned_exact_override(segments)
        right_override = None if pin_override else self.find_right_context_override(segments, mozc_cands, right_ctx)
        top_override = pin_override or right_override

        origins = self._extract_origins(segments)
        if not origins:
            return [top_override] if top_override else []

        topic_kanji: Set[str] = set()
        for ctx_s in (left_ctx[-80:], right_ctx[:40]):
            for run in RE_KANJI_RUN.findall(ctx_s):
                topic_kanji.update(run)

        full_key_all = to_hiragana("".join(s.key for s in segments))
        unk_cost = 4450.0 if mora_len(full_key_all) <= 3 else (5000.0 if mora_len(full_key_all) == 4 else 5400.0)
        u_unk_global = self._cost_to_weight(unk_cost)

        buckets = []
        total_Z = u_unk_global
        for off, prefix_val, base_surf, y_pref, bnd in origins:
            mc_arg = mozc_cands if off == 0 else None
            pool, u_stop = self._gather_prefix_weights(
                y_pref, base_surf,
                left_ctx=(left_ctx + prefix_val),
                right_ctx=right_ctx,
                topic_kanji=topic_kanji,
                mozc_cands=mc_arg,
            )
            if not pool:
                continue
            total_Z += bnd * (sum(item[1] for item in pool.values()) + u_stop)
            buckets.append((off, prefix_val, base_surf, y_pref, bnd, pool, u_stop))

        scored: Dict[str, PredCandidate] = {}
        if buckets and total_Z > 0.0:
            for off, prefix_val, base_surf, y_pref, bnd, pool, u_stop in buckets:
                u_unk_loc = self._cost_to_weight(4450.0 if mora_len(y_pref) <= 3 else (5000.0 if mora_len(y_pref) == 4 else 5400.0))
                local_Z = sum(item[1] for item in pool.values()) + u_stop + u_unk_loc

                eff_weights: Dict[str, float] = {}
                words_in_pool = list(pool.keys())
                for w in words_in_pool:
                    wt = pool[w][1]
                    sub_add = 0.0
                    for w2 in words_in_pool:
                        if w2 != w and len(w2) > len(w) and w2.startswith(w):
                            sub_add += 0.65 * pool[w2][1]
                    eff_weights[w] = wt + sub_add

                for w, (fy, _, src, mcid, desc) in pool.items():
                    dl = (mora_len(fy) - mora_len(y_pref)) if MORA_KEYS else (len(fy) - len(y_pref))   # R-152: 拍で数える
                    if dl <= 0:
                        continue
                    # ★v8.4 等流果・漢語インロール前提の予測純化ゲート:
                    #   二字熟語 (〜4拍・残り1拍) はライブ変換でそのまま流し打ちさせ、
                    #   本当に打鍵数を大きく削れる長語・複合語・固有名詞・定型句 (dl >= min_delta_mora
                    #   かつ len(fy) >= min_full_yomi) に影字を絞る。
                    #   ただし「固定(ピン留め)」「独自(明示登録)」は短語でも例外許可。
                    is_locked_hit = (locked_ghost is not None and w == locked_ghost[1] and fy == locked_ghost[0])
                    if src not in ("固定", "独自") and not is_locked_hit:
                        if dl < min_delta_mora or (mora_len(fy) if MORA_KEYS else len(fy)) < min_full_yomi:
                            continue
                    ewt = eff_weights[w]
                    p_global = min(0.98, (bnd * ewt) / total_Z)
                    p_local = min(0.98, ewt / local_Z)
                    prob = min(0.98, 0.55 * p_global + 0.45 * p_local)

                    o_save = self.O_PER_MORA * dl + self.O_COMMIT_BONUS
                    c_read = self._read_cost(w, base_surf, is_origin_zero=(off == 0))
                    gain = prob * (o_save - self.C_ACC) - (1.0 - prob) * self.C_ERR - c_read
                    # ★v9.0 G2 影字ヒステリシス（ロックオン安定化）:
                    #   直前まで影字に表示していた候補が現在の読みとも矛盾せず継続している限り
                    #   +0.42 の保持バイアスを与え、Tab を押す直前に別候補へ逃げる現象を防ぐ。
                    if locked_ghost is not None and w == locked_ghost[1] and fy == locked_ghost[0]:
                        gain += 0.42
                    if gain <= -0.22 and prob < 0.06:
                        continue

                    full_commit = prefix_val + w
                    cand = PredCandidate(
                        origin_yomi_offset=off,
                        full_yomi=fy,
                        word=w,
                        full_commit=full_commit,
                        base_surf=base_surf,
                        delta_mora=dl,
                        prob=prob,
                        gain=gain,
                        source=src,
                        mozc_cand_id=mcid,
                        description=desc,
                    )
                    prev = scored.get(full_commit)
                    if prev is None or cand.gain > prev.gain:
                        scored[full_commit] = cand

        selected: List[PredCandidate] = []
        if top_override is not None:
            selected.append(top_override)
            scored.pop(top_override.full_commit, None)

        ghost_elig = [c for c in scored.values() if c.gain > 0.0]
        if ghost_elig:
            top_list = sorted(ghost_elig, key=lambda c: c.gain, reverse=True)
            first = top_list[0]
            # ★v9.0 影字ヒステリシス維持: 既に表示中だった候補が現在読みでも有力(prob>=0.22 & 利得比>=0.55)なら
            #   残り拍数差による無用な乗り換えを抑え、そのまま1文字ずつ縮退させてTab採用の安定性を守る
            if locked_ghost is not None and first.source not in ("固定", "計算", "右文脈"):
                for alt in top_list[1:6]:
                    if (
                        alt.word == locked_ghost[1]
                        and alt.full_yomi == locked_ghost[0]
                        and alt.prob >= 0.22
                        and alt.gain >= first.gain * 0.55
                    ):
                        first = alt
                        break
            for alt in top_list[1:6]:
                if (
                    alt.origin_yomi_offset == first.origin_yomi_offset
                    and len(alt.word) >= 2
                    and first.word.startswith(alt.word)
                    and len(first.word) > len(alt.word)
                    and alt.gain >= first.gain * 0.42
                ):
                    first = alt
                    break
            selected.append(first)
            rem = {k: v for k, v in scored.items() if k != first.full_commit}

            for slot_i in range(len(selected), max_n):
                if not rem:
                    break
                best_k = None
                best_c = None
                best_val = -1e9
                for k, c in rem.items():
                    is_companion = (
                        slot_i == 1
                        and c.origin_yomi_offset == first.origin_yomi_offset
                        and c.word.startswith(first.word)
                        and len(c.word) >= len(first.word) + 2
                    )
                    if is_companion:
                        val = max(0.05, c.prob * (self.O_PER_MORA * c.delta_mora)) * 2.2
                    else:
                        max_s = max((_sim(c.word, prev.word) for prev in selected[:3]), default=0.0)
                        base_v = c.gain if c.gain > 0.0 else (c.prob * (self.O_PER_MORA * c.delta_mora) * 0.30)
                        val = base_v * (1.0 - 0.35 * max_s)
                    if val > best_val:
                        best_val = val
                        best_k = k
                        best_c = c
                if best_c is None:
                    break
                selected.append(best_c)
                del rem[best_k]

        return selected[:max_n]
