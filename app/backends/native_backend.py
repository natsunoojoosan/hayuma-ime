# -*- coding: utf-8 -*-
"""
チャスキ (Chaski) v10.0 — 完全プロセス独立 自前変換エンジン (backends/native_backend.py)
- Mozc 非依存 Viterbi + 2672x2672 mmap 接続コスト行列 + 固着帯 BOS 品詞引き継ぎ + Zenzai ラティス一本化
"""

from __future__ import annotations
from chaski_mora import mora_len
import json
import mmap
import re
_LONG_KANJI_RE = re.compile(r"^[一-龥々]{4,}$")
_KANJI1_RE = re.compile(r"^[一-龥々]$")
_KANJI2_RE = re.compile(r"^[一-龥々]{2,}$")
import os
import sqlite3
import struct
import threading
import time
import unicodedata
from typing import Dict, List, Optional, Tuple

from backends.base import (
    BackendOutput, Candidate, ConversionBackend, Segment,
    SEG_HIGHLIGHT, SEG_UNDERLINE,
)
from chaski_katsubun import ascii_to_zenkaku, hira_to_kata, to_hankata

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DICT_DB_PATH = os.path.join(BASE_DIR, "dicts", "chaski_dict.db")
CONN_BIN_PATH = os.path.join(BASE_DIR, "dicts", "chaski_conn.bin")
LIGHT_TSV_PATH = os.path.join(BASE_DIR, "dicts", "chaski_light_v7.tsv")
CULTURE_TSV_PATH = os.path.join(BASE_DIR, "dicts", "chaski_culture_dialect.tsv")
# v11（2026-12-03）: 文語の活用形（口語の辞書から、eval\gen_bungo.py で生成。app\overlay\chaski_bungo.tsv）。起動のとき、メモリ上の辞書に重ねて読む。
# 辞書の本体（chaski_dict.db）は、書き換えない。chaski_style.json の bungo_forms（既定 true）で切れる。TSV を消せば、取り除ける。
BUNGO_TSV_PATH = os.path.join(BASE_DIR, "overlay", "chaski_bungo.tsv")
TEIKEI_TSV_PATH = os.path.join(BASE_DIR, "overlay", "chaski_teikei.tsv")   # R-137: 同梱する、定型の挨拶文の表（自作。本人用のユーザー辞書とは別）
STYLE_JSON_PATH = os.path.join(BASE_DIR, "chaski_style.json")

DEFAULT_NOUN_ID = 1851
DEFAULT_PROPER_ID = 1916

DIALECT_KANA_NODES: Dict[str, int] = {
    "じゃん": 2800, "だべ": 2900, "っぺ": 2900, "ちゃう": 3100,
    "ちゃった": 3000, "てる": 3200, "とく": 3200, "よね": 3000,
    "っけ": 3000, "やん": 2900, "ばい": 2900, "さかい": 2900, "へん": 3100,
}

ATTACH_PARTICLES = {
    "は", "が", "を", "に", "で", "と", "の", "も", "へ", "や", "か",
    "ね", "よ", "わ", "さ", "ぞ", "ぜ", "な", "て", "ば", "から", "まで", "より", "ので", "のに",
    "。", "、", "？", "！",
}

PAGE_SIZE = 9
MAX_WORD_LEN = 18
INF_COST = 10 ** 12
PARTICLES = set("はがをにでとのもへやか")   # v11: 助詞になりうる1字
ALIGN_PARTICLES = set("はがをにでともへや")   # 診断用: 融合の疑いの、末尾の助詞の字


def fused_kana_segments(pairs) -> list:
    """診断用: (key, value) の並びのうち、3字以上の仮名のままの節（key＝value）で、末尾が助詞の字のもの（融合の疑い）。"""
    return [k for k, v in pairs if k == v and len(k) >= 3 and k[-1] in ALIGN_PARTICLES]


# ---- Zenz 採用の門（R-101、2026-12-06）----
# 旦那様の「しじつがん」: 格子は 資治通鑑 を出すのに、Zenz が「史実がん」を返し、それがそのまま採用されていた。
# Zenz が辞書の長い語を知らないとき、仮名（または割れた形）に戻して返す。採用の前に、格子の長い漢字語（読み min_len 字以上）を
# Zenz の出力が仮名の断片に落としていないかを見て、そうなら採用しない（見えている表記はそのまま）。
GATE_FUNC_KANA = {"から", "まで", "より", "ので", "のに", "です", "ます", "でも", "だけ", "ない", "など", "って", "けど", "ても", "たら", "では", "には", "とは", "ほど", "くらい", "ぐらい", "こと", "もの", "ため", "よう", "という", "している", "された", "ある", "いる"}


_KANJI_ANY_RE = re.compile(r"[一-龥々]")
# R-182（旦那様 2026-12-21「漢数字。なぜなら算用数字はテンキーで別に入れれるから」）: 仮名の読みから出る算用数字だけの表記には、費用を足す（漢数字を基本にする）。読み自体が数字のときは対象外
_ARABIC_ONLY_RE = re.compile(r'^[0-9０-９]+$')
NUMERAL_KANJI_PEN = 3000
NAME_TIER_TSV_PATH = os.path.join(BASE_DIR, "overlay", "chaski_name_tier.tsv")   # R-214: 固有名詞の費用の段（辞書本体は書き換えない）


def _kana_only(s: str) -> bool:
    return bool(s) and all(("ぁ" <= c <= "ゖ") or ("ァ" <= c <= "ヶ") or c in "ー・" for c in s)


def zenz_gate_reason(base_segs, new_segs, min_len: int = 5, mode: str = "A"):
    """base_segs・new_segs: [(読み, 表記)] の並び（格子の答え・Zenz を割り付けた答え）。止める理由（文字列）か、通すなら None。
    mode A: 格子の長い漢字語が、Zenz で変わったら止める。B: そのうち、仮名の断片（2字以上）を含むとき。
    C（既定）: B から、助詞・助動詞など機能語の仮名の断片を除く。"""
    pos = 0
    spans = []
    for k, v in new_segs:
        spans.append((pos, pos + len(k), k, v))
        pos += len(k)
    p = 0
    for k, v in base_segs:
        q = p + len(k)
        if mora_len(k) >= min_len and not _kana_only(v):
            over = [x for x in spans if x[0] < q and x[1] > p]
            if not (len(over) == 1 and over[0][0] == p and over[0][1] == q and over[0][3] == v):
                if mode == "A":
                    return f"{k}>{v} が {''.join(x[3] for x in over)} に変わる"
                for a, b, kk, vv in over:
                    if _kana_only(vv) and mora_len(kk) >= 2 and (mode == "B" or kk not in GATE_FUNC_KANA):
                        return f"{k}>{v} が 仮名の断片 {kk}>{vv} になる"
        p = q
    return None


PARTICLE_BONUS = 0   # 仮名のまま助詞として使う節への割引（試験で決める）
CJK_TAIL_PENALTY = 3000   # 直接入れた漢字の直後の仮名を、別の語に変換するときの上乗せ（コスト）
SMALL_KANA = set("ゃゅょぁぃぅぇぉゎ")   # v11: 拗音・外来音の小書きは、直前の仮名と切り離さない


def _to_hiragana(s: str) -> str:
    return "".join(chr(ord(c) - 0x60) if "\u30A1" <= c <= "\u30F6" else c for c in s)


class ConnectionMatrix:
    def __init__(self, bin_path: str = CONN_BIN_PATH):
        self.bin_path = bin_path
        self.lsize: int = 0
        self.rsize: int = 0
        self._fp = None
        self._mm: Optional[mmap.mmap] = None
        self._mv = None
        self._load()

    def _load(self) -> None:
        if not os.path.isfile(self.bin_path):
            return
        try:
            fp = open(self.bin_path, "rb")
            hdr = fp.read(12)
            if len(hdr) != 12:
                fp.close()
                return
            magic, lsize, rsize = struct.unpack("<4sII", hdr)
            expected_bytes = 12 + lsize * rsize * 2
            if magic != b"CHSK" or lsize <= 0 or rsize <= 0 or os.path.getsize(self.bin_path) < expected_bytes:
                fp.close()
                return
            mm = mmap.mmap(fp.fileno(), 0, access=mmap.ACCESS_READ)
            self._fp = fp
            self._mm = mm
            self._mv = memoryview(mm)[12:].cast("h")
            self.lsize = lsize
            self.rsize = rsize
        except Exception:
            self.close()

    @property
    def ready(self) -> bool:
        return self._mv is not None and self.lsize > 0

    def cost(self, prev_rid: int, next_lid: int) -> int:
        if self._mv is None:
            return 0
        if 0 <= prev_rid < self.rsize and 0 <= next_lid < self.lsize:
            return int(self._mv[prev_rid * self.lsize + next_lid])
        return 1200

    def close(self) -> None:
        if self._mv is not None:
            try:
                self._mv.release()
            except Exception:
                pass
            self._mv = None
        if self._mm is not None:
            try:
                self._mm.close()
            except Exception:
                pass
            self._mm = None
        if self._fp is not None:
            try:
                self._fp.close()
            except Exception:
                pass
            self._fp = None
        self.lsize = 0
        self.rsize = 0


_KANJI_RE = re.compile(r"[一-鿿々]")
_KATA_ONLY = re.compile(r"[ァ-ヴー]+")
_EN_WORD = re.compile(r"[A-Za-z][A-Za-z0-9 .'\-]*")
_HIRA_RE = re.compile(r"[ぁ-ゖ]")


_KJ1_RE = re.compile("^[一-鿿々]$")
_KJ2_RE = re.compile("^[一-鿿々]{2}$")



class NativeBackend(ConversionBackend):
    ZENZ_GATE = True      # R-101: Zenz 採用の門（設定 zenz_gate）
    ZENZ_PROTECT = True   # R-196: 神経の出力が、打った数字・ユーザー辞書の語を壊すときは、そのまま採らない（MozKey の採否の方針に倣う。設定 zenz_protect）
    ZENZ_REPAIR = True    # R-197: 上の保護に触れたとき、棄却でなく、その部分だけ格子の表記に戻して採る（設定 zenz_repair。false で棄却）
    GATE_MIN_LEN = 5
    GATE_MODE = "A"
    LONG_DICT_BONUS = 2500    # R-134（設定 long_dict_bonus。0 で無効）。R-184: 3500→2500
    LONG_DICT_MORA = 6        # R-184: 7→6拍（ようだいかん→陽岱鋼）
    LONG_DICT_MINCOST = 9000  # 実頻度のない一律費用（9000 以上）の長い語だけが対象
    LONG_DICT_KANA_ONLY = False
    KEEP_LEARNED_GUARD = False   # R-217（案）: shunti の出力が、格子の表示の学習した語を消すとき採用しない検査（R-203）。False＝外す（既定）、True＝従来
    GATE_SPLIT_WIDE = True   # R-133: R-129 を、単漢字を含む2〜4節の連続（仮名・記号つきも）に広げる。格子の同じ読みが辞書の漢字の1語で、神経の組が辞書にないとき不採用
    bunsetsu_focus = False       # 写し: 変換中の焦点・伸び縮みを、文節（自立語＋付属語）の単位にする
    kbest_keep_tail = True       # k-best の道で、付属語は打った読みのまま保つ（品詞で決める）
    unit_unified = True          # 文節内の候補を、同じ費用の式で一列に並べる
    ucand_k = 40
    ucand_per = 40
    ucand_cost_gap = 6907        # Mozc の境（付属語が違う候補の、費用の差）
    ucand_struct_gap = 3453      # 同（接続費用の差）
    bracket_alone = True         # 括弧は、それだけで独立した文節にし、変換の対象・候補・左右の移動に含めない（記号の種類で決める。設定 bracket_alone）
    kbest_cands = False          # 写し: 候補に、節の読みの上位の道（2語以上）を足す
    resize_kana_unit = False     # 写し: 縮め伸ばしで、ゃゅょっー を前の字から離さない
    _SMALL_TAIL = set('ゃゅょぁぃぅぇぉゎっー')
    GATE_SPLIT_ATTACH_OK = True   # R-219: R-133 の窓が「単漢字の動詞・形容詞＋付属語（助詞・助動詞・接尾・非自立）だけ」のときは止めない（着＋たい、来＋たい）。id.def の品詞だけで判定
    _BUN_CLS = None
    GATE_SPLIT_KANJI = True   # R-129: 神経の出力が、辞書にない単漢字2節（例: 間・直）を作り、格子の同じ読みが辞書の漢字の1語（漢直）のときは採用しない
    GATE_LONG_KANJI = True   # R-127: 格子の1位の漢字4字以上の語を、神経が別の表記に替えるときは、神経の出力を採用しない（nagamochi も）
    EXT_LONG = True        # R-116（案B）: 変換中の候補の窓に、焦点の節の先頭から始まる辞書の長い語を足す（設定 window_long_words）
    EXT_PER_LEN = 3        # 長さごとの上位
    EXT_MAX = 6            # 足す総数の上限
    EN_SECOND = False         # R-143（既定オフ。旦那様「普通に候補の中に混ぜればいい」）: カタカナ語の英字表記を窓の2番目に（設定 en_second）
    STICKY_BONUS = 1500       # R-142（熟語の粘り）: 直前の打鍵で出ていた熟語を維持する値引き（0で無効。設定 sticky_juku）
    INERTIA = False           # R-208（表記の慣性）: 普通は仮名で書く語（T2）の表記が、神経の出力で、画面に出ている表記と入れ替わるのは、差が境より大きいときだけ（設定 inertia）
    INERTIA_S = 2000.0        # shunti の経路の費用の差の境（1000＝スコア1）
    INERTIA_N = 1.0           # nagamochi の対数確率の差の境
    INERTIA_VARIANT = True    # R-211: 同じ語の異表記（JMdict の同じ見出し・同じ漢字の骨格。送り仮名違いなど）にも、慣性を掛ける（設定 inertia_variant）
    _VARIANT_GROUPS = None    # (読み, 表記) → 同じ群の表記の集合（overlay/chaski_variant_groups.tsv。出どころ JMdict）
    _KANA_WORDS = None        # T2 の読みの集合（overlay/chaski_kana_words.txt。最初に使うとき読む）
    STICKY_VARIANT = True     # R-176（表記ゆれの粘り）: 同じ読み・同じ品詞の仮名書き／漢字書きの組は、最初に出たほうを保つ（設定 sticky_variant）
    _sticky: Dict[Tuple[str, str], int] = {}   # R-142: 粘り（読み,表記）→ 費用の値引き。脳が打鍵ごとに設定する
    MOSHIKA = True         # R-126（もしかして候補）: 記号（コロン・波ダッシュ・中黒）を除くと、格子の1位の続きの並びと一致する辞書の題名を、1位のすぐ後ろに足す（印なし。設定 moshika_candidate）
    _MOSHIKA_SYM = re.compile(r"[:：～〜~・･\s　]")
    _MOSHIKA_INNER = re.compile(r"[^\x00-\x7f][:：～〜~][^\x00-\x7f]|[^\x00-\x7f]:(?=[^\x00-\x7f])")
    EXT_AFTER = 5          # 格子の候補の先頭からこの件数のあとに足す（上位5件の順序は変えない）
    ZENZ_STRICT = True   # v11: 打った読みを保てない Zenz の出力（辞書の語に割り付けられない）は採用しない（モズッキー君の strict reading preservation に倣う）
    def __init__(
        self,
        db_path: str = DICT_DB_PATH,
        conn_path: str = CONN_BIN_PATH,
        light_tsv_path: str = LIGHT_TSV_PATH,
        culture_tsv_path: str = CULTURE_TSV_PATH,
        bungo_tsv_path: str = BUNGO_TSV_PATH,
        bungo_forms: Optional[bool] = None,
    ):
        self.bungo_tsv_path = bungo_tsv_path
        self.bungo_forms = bungo_forms   # None: chaski_style.json の bungo_forms（既定 true）
        self.bungo_rows = 0
        self.db_path = db_path
        self.conn_path = conn_path
        self.light_tsv_path = light_tsv_path
        self.culture_tsv_path = culture_tsv_path

        self._lock = threading.RLock()
        self._conn_mat = ConnectionMatrix(conn_path)
        self._db: Optional[sqlite3.Connection] = None
        self._db_entries: int = 0
        self._mem_dict: Dict[str, List[Tuple[str, int, int, int]]] = {}
        self._user_boost: Dict[Tuple[str, str], int] = {}
        self._resize_snap = None
        # R-174: 学習を、日本語の文脈（左の読み）の中で働かせる。左の読み（末尾4字）とセットで覚える
        self.learn_ctx: bool = True            # 設定 learn_ctx。false で従来（左を見ない）
        self.learn_short_cap: int = 300        # 設定 learn_short_cap。左の読みが無い（文頭）の短い読みの、単独の学習の上限（費用）。0 で無効
        self.learn_short_mora: int = 2         # この拍数以下の読みが「短い読み」
        self._ctx_boost: Dict[Tuple[str, str], Dict[str, int]] = {}
        # R-109: 文脈の語彙ボーナス。直近の確定文に出た漢字を含む固有名詞（案B の追加語）の費用を、少し下げる
        self.ctx_bonus_enabled: bool = True
        self.ctx_kanji: frozenset = frozenset()
        self._yomi_cache: Dict[str, List[Tuple[str, int, int, int]]] = {}
        self._nodes_gen: int = 0   # R-218: 節点（語の候補）の中身が変わったら増やす。予測の覚えた状態の鍵に使う
        # R-108: ユーザー辞書（chaski_userdict.tsv）。更新時刻を見て、自動で読み直す
        self._user_dict: Dict[str, List[Tuple[str, int, int, int]]] = {}
        self.user_dict_enabled: bool = True
        self.teikei_enabled: bool = True   # R-137（設定 teikei_dict）
        self._teikei_dict: Dict[str, List[Tuple[str, int, int, int]]] = {}
        self._teikei_loaded: bool = False
        self.jmdict_enabled: bool = True   # R-138（設定 jmdict_dict）。本人用の層: データフォルダの chaski_dict_jmdict.tsv
        self._jmdict_dict: Dict[str, List[Tuple[str, int, int, int]]] = {}
        self._jmdict_loaded: bool = False
        self.name_tier_enabled: bool = True   # R-214（設定 name_tier）
        self._name_tier = None
        self.idiom_enabled: bool = True   # R-200（設定 idiom_layer）。JMdict の連語の層: データフォルダの chaski_dict_jmdict_exp.tsv
        self._idiom_dict: Dict[str, List[Tuple[str, int, int, int]]] = {}
        self.works_enabled: bool = False   # 作品名の層（設定 works_layer）。データフォルダの chaski_dict_works.tsv を chaski_works で読む
        self.works_margin: int = 300       # 同じ読みの辞書語の最高費用に足す余白（設定 works_margin）
        self._idiom_loaded: bool = False
        self.user_dict_path: str = ""
        self._ud_sig = None
        self._ud_check_t: float = 0.0
        self.ud_log = None   # 脳が、診断ログへの書き出しを入れる

        self._ime_open: bool = True
        self._cur_yomi: str = ""
        self._cur_bos_rid: int = 0
        try:
            from chaski_guards import Guards as _Guards   # R-190: MozKey の Guard（型ごとの罰則）を書き直した物。各型は設定で入切（既定オフ）
            self._guards = _Guards()
        except Exception:
            self._guards = None
        self._segments: List[Segment] = []
        self._in_conv: bool = False
        self._focus_seg: int = 0
        self._seg_cands: List[Candidate] = []
        self._cand_focus: int = 0
        self._zenz_hint_text: str = ""
        self._pre_zenz_segments: Optional[List[Segment]] = None

        self._load_dicts()

    @property
    def is_native(self) -> bool:
        return True

    @property
    def connected(self) -> bool:
        return bool(self._db is not None or self._mem_dict)

    @property
    def name(self) -> str:
        cm = f"{self._conn_mat.lsize}x{self._conn_mat.rsize}" if self._conn_mat.ready else "no-conn"
        if self._db is not None:
            return f"NativeViterbi({self._db_entries // 1000}k/{cm})"
        return f"NativeLite({len(self._mem_dict)}y/{cm})"

    def ensure_ready(self) -> bool:
        return self.connected

    def close(self) -> None:
        with self._lock:
            self._conn_mat.close()
            if self._db is not None:
                try:
                    self._db.close()
                except Exception:
                    pass
                self._db = None

    def _load_dicts(self) -> None:
        if os.path.isfile(self.db_path):
            try:
                conn = sqlite3.connect(self.db_path, check_same_thread=False)
                conn.execute("PRAGMA query_only = ON;")
                conn.execute("PRAGMA cache_size = -32000;")
                row = conn.execute("SELECT val FROM meta WHERE key = 'total_entries'").fetchone()
                self._db_entries = int(row[0]) if row else conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
                self._db = conn
            except Exception:
                self._db = None
                self._db_entries = 0

        self._load_tsv_into_mem(self.culture_tsv_path, default_cost=2600, default_pos=DEFAULT_PROPER_ID)
        if self._db is None and os.path.isfile(self.light_tsv_path):
            self._load_tsv_into_mem(self.light_tsv_path, default_cost=4500, default_pos=DEFAULT_NOUN_ID)
        for y, c in DIALECT_KANA_NODES.items():
            self._mem_dict.setdefault(y, []).append((y, DEFAULT_NOUN_ID, DEFAULT_NOUN_ID, c))
        self._load_bungo()

    def _bungo_enabled(self) -> bool:
        if self.bungo_forms is not None:
            return bool(self.bungo_forms)
        try:
            with open(STYLE_JSON_PATH, encoding="utf-8") as f:
                return bool(json.load(f).get("bungo_forms", True))
        except Exception:
            return True

    def _load_bungo(self) -> None:
        """文語の活用形（読み・表記・lid・rid・コスト）を、メモリ上の辞書に重ねる。設定で切れる。ファイルが無ければ、何もしない。"""
        self.bungo_rows = 0
        if not self._bungo_enabled() or not os.path.isfile(self.bungo_tsv_path):
            return
        try:
            with open(self.bungo_tsv_path, encoding="utf-8") as f:
                for ln in f:
                    if ln.startswith("#") or not ln.strip():
                        continue
                    p = ln.rstrip(chr(10)).split(chr(9))
                    if len(p) < 5:
                        continue
                    self._mem_dict.setdefault(p[0], []).append((p[1], int(p[2]), int(p[3]), int(p[4])))
                    self.bungo_rows += 1
        except Exception:
            pass

    def _load_tsv_into_mem(self, path: str, default_cost: int, default_pos: int) -> None:
        if not os.path.isfile(path):
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    s = line.strip()
                    if not s or s.startswith("#"):
                        continue
                    parts = s.split("\t")
                    if len(parts) < 2:
                        continue
                    y = _to_hiragana(parts[0].strip())
                    w = parts[1].strip()
                    if not y or not w:
                        continue
                    c = default_cost
                    if len(parts) >= 4:
                        try:
                            c = int(parts[3])
                        except ValueError:
                            pass
                    elif len(parts) == 3:
                        try:
                            c = int(parts[2])
                        except ValueError:
                            pass
                    self._mem_dict.setdefault(y, []).append((w, default_pos, default_pos, c))
        except Exception:
            pass

    def register_runtime_word(self, yomi: str, word: str, cost: int = 2200) -> None:
        y = _to_hiragana(yomi.strip())
        w = word.strip()
        if not y or not w:
            return
        with self._lock:
            lst = self._mem_dict.setdefault(y, [])
            lst[:] = [x for x in lst if x[0] != w]
            lst.append((w, DEFAULT_PROPER_ID, DEFAULT_PROPER_ID, cost))
            self._nodes_gen += 1
            for k_ in [k for k in self._yomi_cache if k[0] == y]:
                self._yomi_cache.pop(k_, None)

    def forget_learned(self, word: str) -> int:
        """「忘れる」: 変換側の学習（読みとセットの加算・左の読みつきの加算・実行中に登録した語）から、その語を外す。外した数を返す。"""
        w = (word or "").strip()
        n = 0
        if not w:
            return 0
        with self._lock:
            for k in [k for k in self._user_boost if k[1] == w]:
                del self._user_boost[k]; n += 1
            for k in [k for k in self._ctx_boost if k[1] == w]:
                del self._ctx_boost[k]; n += 1
            for y in list(self._mem_dict):
                lst = self._mem_dict[y]
                keep = [x for x in lst if x[0] != w]
                if len(keep) != len(lst):
                    n += len(lst) - len(keep)
                    if keep:
                        self._mem_dict[y] = keep
                    else:
                        del self._mem_dict[y]
            if n:
                self._nodes_gen += 1
                self._yomi_cache.clear()
        return n

    def boost_user_word(self, yomi: str, word: str, delta: int = -900, left: str = "") -> None:
        y = _to_hiragana(yomi.strip())
        w = word.strip()
        if not y or not w:
            return
        with self._lock:
            lk = _to_hiragana(left.strip())[-4:] if (left and self.learn_ctx) else ""
            if lk:   # R-174: 左の読みつき。同じ左の読みのときだけ効く（左を見ない学習は足さない）
                d = self._ctx_boost.setdefault((y, w), {})
                d[lk] = max(-2400, min(2000, d.get(lk, 0) + delta))
                return
            cur = self._user_boost.get((y, w), 0)
            nv = max(-2400, min(2000, cur + delta))
            if self.learn_ctx and self.learn_short_cap > 0 and delta < 0 and mora_len(y) <= self.learn_short_mora:
                nv = max(nv, -self.learn_short_cap)   # R-174: 短い読み（同音異義が多い）の単独の学習は、小さく
            self._user_boost[(y, w)] = nv

    def _ctx_boost_at(self, sub: str, w: str, yomi: str, i: int) -> int:
        """R-174: 位置 i の節（読み sub、表記 w）の、左の読みつきの学習の減算（負）。左の読みの末尾が、学習時と同じときだけ。"""
        d = self._ctx_boost.get((sub, w))
        if not d or i <= 0:
            return 0
        left = yomi[max(0, i - 4):i]
        best = 0
        for k, v in d.items():
            if left.endswith(k) and v < best:
                best = v
        return best

    @staticmethod
    def _build_kanji_index(db, kanji: str):
        by_word: Dict[str, List[Tuple[int, int, int, str]]] = {}
        by_yomi: Dict[str, List[str]] = {}
        readings = set()
        if db is not None:
            try:
                rows = db.execute("SELECT yomi, word, lid, rid, cost FROM entries WHERE word LIKE ?;", ("%" + kanji + "%",)).fetchall()
                for y, w, lid, rid, c in rows:
                    if w == kanji:
                        readings.add(y)
                        continue
                    if 2 <= len(w) <= 8:
                        by_word.setdefault(w, []).append((int(lid), int(rid), int(c), y))
                        by_yomi.setdefault(y, []).append(w)
            except Exception:
                pass
        return (by_word, by_yomi, readings)

    _KIDX_MAX = 60

    def _kanji_index(self, kanji: str, block: bool = True):
        """その漢字を含む語の索引。漢字ごとに、初回だけ辞書を走査して、覚える（約0.15秒。UT3 入りの辞書で約0.3秒）。起動のあと、よく使う漢字は、背景で先に作る（prewarm_kanji）。
        block=False（打鍵の処理の中。R-118）: 索引がまだ無ければ、その場で作らず、背景で作る手配をして None を返す。
        返り値: (by_word, by_yomi, readings)  by_word: {表記: [(lid, rid, cost, 読み)]}、by_yomi: {読み: [表記]}、readings: その漢字1字の読みの集合"""
        cache = getattr(self, "_kidx_cache", None)
        if cache is None:
            cache = self._kidx_cache = {}
        hit = cache.get(kanji)
        if hit is not None:
            return hit
        if not block:
            self._kidx_schedule(kanji)
            return None
        res = self._build_kanji_index(self._db, kanji)
        while len(cache) >= self._KIDX_MAX:   # 1字あたり約4MB。多くなりすぎないよう、古いものから捨てる
            del cache[next(iter(cache))]
        cache[kanji] = res
        return res

    def _kidx_schedule(self, kanji: str) -> None:
        """R-118: 索引を、背景の1本のスレッドで、順に作る（打鍵の処理を止めない）。"""
        import queue
        q = getattr(self, "_kidx_q", None)
        if q is None:
            q = self._kidx_q = queue.Queue()
            self._kidx_inflight = set()
            threading.Thread(target=self._kidx_worker, daemon=True, name="ChaskiKanjiIdx").start()
        if kanji in self._kidx_inflight:
            return
        self._kidx_inflight.add(kanji)
        q.put(kanji)

    def _kidx_worker(self) -> None:
        import sqlite3
        db = None
        while True:
            k = self._kidx_q.get()
            try:
                cache = getattr(self, "_kidx_cache", None)
                if cache is None:
                    cache = self._kidx_cache = {}
                if k in cache:
                    continue
                if db is None:
                    try:
                        db = sqlite3.connect("file:" + str(self.db_path).replace("\\", "/") + "?mode=ro", uri=True, check_same_thread=False)
                    except Exception:
                        db = None
                res = self._build_kanji_index(db, k) if db is not None else None
                if res is not None:
                    while len(cache) >= self._KIDX_MAX:
                        del cache[next(iter(cache))]
                    cache[k] = res
                    with self._lock:
                        # 索引が無いまま作った結果（交ぜ書きの節点）は、保存していない。いまの打鍵から、作り直す
                        for key_ in [kk for kk in self._yomi_cache if k in kk[0]]:
                            self._yomi_cache.pop(key_, None)
            except Exception:
                pass
            finally:
                self._kidx_inflight.discard(k)

    def prewarm_kanji(self, kanjis: str, pause: float = 0.0) -> int:
        """よく使う漢字の索引を、別の接続（読み取り専用）で、先に作る。打鍵の途中で、初回の走査が起きて、引っかからないように。背景のスレッドから呼ぶ。"""
        import sqlite3
        cache = getattr(self, "_kidx_cache", None)
        if cache is None:
            cache = self._kidx_cache = {}
        done = 0
        try:
            db = sqlite3.connect("file:" + str(self.db_path).replace("\\", "/") + "?mode=ro", uri=True, check_same_thread=False)
        except Exception:
            return 0
        try:
            for k in kanjis:
                if k in cache:
                    continue
                if len(cache) >= 30:   # 先に作るのは、30字まで（メモリ）
                    break
                cache[k] = self._build_kanji_index(db, k)
                done += 1
                if pause > 0:
                    time.sleep(pause)   # R-118: 1字ごとに間を置く（打鍵の処理と競合しにくくする）
        finally:
            try:
                db.close()
            except Exception:
                pass
        return done

    def _words_for_reading(self, run: str) -> List[str]:
        """読み run の語（上位）。run そのもの（仮名のまま）も、候補に入れる。"""
        cache = getattr(self, "_wfr_cache", None)
        if cache is None:
            cache = self._wfr_cache = {}
        hit = cache.get(run)
        if hit is not None:
            return hit
        out = [run]
        if self._db is not None:
            try:
                for (w,) in self._db.execute("SELECT word FROM entries WHERE yomi = ? ORDER BY cost ASC LIMIT 200;", (run,)).fetchall():
                    if w not in out:
                        out.append(w)
            except Exception:
                pass
        if len(cache) > 20000:
            cache.clear()
        cache[run] = out
        return out

    _MAZE_AUX = frozenset(["たい", "ない", "ます", "ました", "ません", "れる", "られる", "せる", "させる", "そう", "たら", "たく", "なく"])

    def _mazegaki_nodes(self, sub: str) -> List[Tuple[str, int, int, int]]:
        """交ぜ書き変換。漢直で入れた漢字（K）と、仮名（読みの一部）が混ざった読みから、対応する語を、辞書から探す。
        例: 「漢」＋「じ」→漢字、「かん」＋「字」→漢字、「新」＋「かん」＋「線」→新幹線、「手」＋「つだう」→手伝う。
        方法1: K の前後・間の仮名の並びを、読みとする語（または仮名のまま）を、辞書から出して、つなぐ。つないだ語が辞書にあれば、認める。
        方法2（K が1つのとき）: 前後の仮名と、K の読みを足した読みの語を探す（K の読みは、辞書にある1字の読み）。
        「たい」「ない」「ます」など、活用語尾・助動詞になりやすい仮名は、交ぜ書きとして使わない（「見たい」を「見台」にしない）。"""
        cjk = lambda ch: "㐀" <= ch <= "鿿"
        pos = [i for i, ch in enumerate(sub) if cjk(ch)]
        if not pos or len(pos) > 3:
            return []
        ks = [sub[i] for i in pos]
        runs: List[str] = []
        prev = 0
        for i in pos:
            runs.append(sub[prev:i])
            prev = i + 1
        runs.append(sub[prev:])
        if not any(runs) or not all(all("ぁ" <= ch <= "ゖ" or ch == "ー" for ch in r) for r in runs):
            return []
        if any(r in self._MAZE_AUX for r in runs):
            return []
        kidx = self._kanji_index(ks[0], block=False)
        if kidx is None:
            self._tl_partial().flag = True   # R-118: 索引が、まだ無い。この結果は、保存しない
            return []
        by_word, by_yomi, readings = kidx
        if not by_word:
            return []
        out: Dict[Tuple[str, int, int], int] = {}

        def consistent(y: str) -> bool:
            """語の実際の読み y が、打った仮名の並びと矛盾しないこと（先頭・末尾が合い、間の仮名が、順に含まれる）。
            「新」＋「せい」で、読みが「あらい」の「新井」を出さない（「せい」と読める「井」があっても）。"""
            if not y.startswith(runs[0]) or not y.endswith(runs[-1]) or len(y) < len(runs[0]) + len(runs[-1]) + len(ks):
                return False
            pos_ = len(runs[0])
            end_ = len(y) - len(runs[-1])
            for r in runs[1:-1]:
                j_ = y.find(r, pos_ + 1, end_)
                if j_ < 0:
                    return False
                pos_ = j_ + len(r)
            return True

        def add(w: str) -> None:
            for lid, rid, c, y in by_word.get(w, ()):
                if not consistent(y):
                    continue
                k = (w, lid, rid)
                if k not in out or c < out[k]:
                    out[k] = c

        # 方法1
        cands = [self._words_for_reading(r) if r else [""] for r in runs]
        total = 1
        for cl in cands:
            total *= len(cl)
        if total <= 40000:
            def rec(t: int, acc: str) -> None:
                if t == len(ks):
                    for sg in cands[t]:
                        w = acc + sg
                        if w in by_word:
                            add(w)
                    return
                for sg in cands[t]:
                    rec(t + 1, acc + sg + ks[t])
            rec(0, "")
        # 方法2
        if len(ks) == 1:
            a, b = runs[0], runs[1]
            for rK in readings:
                if not (1 <= len(rK) <= 4):
                    continue
                for w in by_yomi.get(a + rK + b, ()):
                    idx = w.find(ks[0])
                    if idx < 0:
                        continue
                    s0, s1 = w[:idx], w[idx + 1:]
                    if bool(s0) == bool(a) and bool(s1) == bool(b):
                        add(w)
        return [(w, lid, rid, c) for (w, lid, rid), c in out.items()]

    UD_POS = {"一般": (1851, 1851), "人名": (1923, 1922), "地名": (1924, 1924), "固有": (1920, 1920)}
    UD_DEFAULT_COST = 7000   # 一般語（多くは 6000 未満）を押しのけない高さ。下げたいときは、費用の列に書く
    UD_COST_MIN, UD_COST_MAX = 1500, 12000
    UD_MAX_LINES = 50000

    def _maybe_reload_user_dict(self) -> None:
        """更新時刻（と大きさ）が変わっていれば、読み直す。確かめるのは、2秒に1回まで。"""
        if not self.user_dict_enabled:
            if self._user_dict:
                self._user_dict = {}
                self._nodes_gen += 1
                self._yomi_cache.clear()
            return
        now = time.monotonic()
        if now - self._ud_check_t < 2.0:
            return
        self._ud_check_t = now
        path = self.user_dict_path
        if not path:
            try:
                import chaski_paths
                path = self.user_dict_path = os.path.join(chaski_paths.data_dir(), "chaski_userdict.tsv")
            except Exception:
                return
        try:
            st = os.stat(path)
            sig = (st.st_mtime_ns, st.st_size)
        except OSError:
            sig = None
        if sig == self._ud_sig:
            return
        self._ud_sig = sig
        if sig is None:
            if self._user_dict:
                self._user_dict = {}
                self._nodes_gen += 1
                self._yomi_cache.clear()
            return
        try:
            new, skipped, total = self._parse_user_dict(path)
        except Exception as ex:   # 読み込み中の失敗は、前の内容を保つ
            if self.ud_log:
                self.ud_log(f"読み込み失敗（前の内容を保つ）: {ex}")
            return
        self._user_dict = new
        self._nodes_gen += 1
        self._yomi_cache.clear()
        if self.ud_log:
            self.ud_log(f"読み込み: {total}語、飛ばした行 {skipped}")

    def _parse_user_dict(self, path: str):
        """1行 = 読み<タブ>表記[<タブ>品詞[<タブ>費用]]。データとしてだけ読む（実行しない）。"""
        out: Dict[str, List[Tuple[str, int, int, int]]] = {}
        skipped = total = 0
        try:
            import chaski_learn as _cl
            purged = _cl.is_purged
        except Exception:
            purged = lambda y, w: False
        with open(path, "r", encoding="utf-8-sig", errors="replace") as f:
            for i, ln in enumerate(f):
                if i >= self.UD_MAX_LINES:
                    skipped += 1
                    break
                ln = ln.rstrip(chr(13) + chr(10))
                if not ln.strip() or ln.lstrip().startswith("#"):
                    continue
                parts = ln.split(chr(9))
                if len(parts) < 2:
                    skipped += 1
                    continue
                y = _to_hiragana(parts[0].strip())
                w = parts[1].strip()
                if (not y or not w or len(y) > 60 or len(w) > 40 or not all(("ぁ" <= ch <= "ゖ") or ch == "ー" for ch in y)
                        or any(ord(ch) < 32 or ch == chr(0xFFFD) for ch in w)):
                    skipped += 1
                    continue
                pos = (parts[2].strip() if len(parts) > 2 else "") or "固有"
                ids = self.UD_POS.get(pos)
                if ids is None:
                    skipped += 1
                    continue
                cost = self.UD_DEFAULT_COST
                if len(parts) > 3 and parts[3].strip():
                    try:
                        cost = int(parts[3].strip())
                    except ValueError:
                        skipped += 1
                        continue
                cost = max(self.UD_COST_MIN, min(self.UD_COST_MAX, cost))
                if purged(y, w):
                    skipped += 1
                    continue
                out.setdefault(y, []).append((w, ids[0], ids[1], cost))
                total += 1
        return out, skipped, total

    def has_entry(self, yomi: str, word: str) -> bool:
        """R-103: 辞書が、この（読み, 表記）を、そのまま語として持つか（学習の、助詞の例外の判定）。"""
        for w, _l, _r, _c in self._mem_dict.get(yomi, ()):
            if w == word:
                return True
        for w, _l, _r, _c in self._user_dict.get(yomi, ()):
            if w == word:
                return True
        if self._db is not None:
            try:
                return self._db.execute("SELECT 1 FROM entries WHERE yomi = ? AND word = ? LIMIT 1;", (yomi, word)).fetchone() is not None
            except Exception:
                return False
        return False

    CTX_BONUS = 1500          # R-109: 最大の割引（費用）
    CTX_MIN_COST = 9000       # 案B の追加語（費用 9500）だけが対象。一般語は動かさない
    CTX_PROPER_LIDS = (1920, 1922, 1923, 1924)
    CTX_COMMON = frozenset("日一国会人年大十二本中長出三同時政事自行社見月分議後前の")

    def _ctx_adj(self, w: str, lid: int, base_c: int) -> int:
        """直近の確定文に出た（ありふれていない）漢字を含む追加語の固有名詞は、費用を下げる（R-109）。"""
        if not self.ctx_kanji or base_c < self.CTX_MIN_COST or lid not in self.CTX_PROPER_LIDS or len(w) < 3:
            return 0
        for ch in w:
            if ch in self.ctx_kanji and ch not in self.CTX_COMMON:
                return -self.CTX_BONUS
        return 0

    def _tl_partial(self):
        tl = getattr(self, "_tl", None)
        if tl is None:
            tl = self._tl = threading.local()
        return tl

    @classmethod
    def _bun_classes(cls):
        """文節の切れ目の規則（Mozc の id.def の品詞だけ）: A＝前に付く（助詞・助動詞・接尾・非自立）、P＝後ろに付く（接頭詞）。語ごとの例外の表は持たない。"""
        if cls._BUN_CLS is None:
            d = {}
            try:
                with open(os.path.join(BASE_DIR, "overlay", "mozc_id.def"), "r", encoding="utf-8") as f:
                    for ln in f:
                        a = ln.rstrip("\r\n").split(" ", 1)
                        if len(a) != 2 or not a[0].isdigit():
                            continue
                        pos = a[1].split(",")
                        p0 = pos[0]
                        p1 = pos[1] if len(pos) > 1 else ""
                        p2 = pos[2] if len(pos) > 2 else ""
                        lex = pos[6] if len(pos) > 6 else ""
                        if p0 == "名詞" and p1 == "非自立" and p2 in ("一般", "副詞可能") and lex not in ("の", "のん", "ん", "ン"):
                            d[int(a[0])] = "H"   # もの・こと・とき・ところ・ため など（id.def の語の項で分かれている）: 自立語とみなして文節の先頭にする（旦那様の使いやすさ・コーディネーターの決め 12-27）
                        elif p0 in ("助詞", "助動詞") or (p0 == "名詞" and p1 in ("接尾", "非自立")) or (p0 in ("動詞", "形容詞") and p1 in ("非自立", "接尾")):
                            d[int(a[0])] = "A"
                        elif p0 == "接頭詞":
                            d[int(a[0])] = "P"
                        elif p0 in ("動詞", "形容詞") and p1 == "自立":
                            d[int(a[0])] = "V"
            except OSError:
                pass
            cls._BUN_CLS = d
        return cls._BUN_CLS

    def _lookup_nodes(self, yomi: str, limit: int = 28) -> List[Tuple[str, int, int, int]]:
        self._maybe_reload_user_dict()
        cached = self._yomi_cache.get((yomi, limit))
        if cached is not None:
            return cached
        self._tl_partial().flag = False

        best_by_key: Dict[Tuple[str, int, int], int] = {}
        for w, lid, rid, c in self._mem_dict.get(yomi, ()):
            k = (w, lid, rid)
            if k not in best_by_key or c < best_by_key[k]:
                best_by_key[k] = c

        for w, lid, rid, c in self._user_dict.get(yomi, ()):
            k = (w, lid, rid)
            if k not in best_by_key or c < best_by_key[k]:
                best_by_key[k] = c

        if self.teikei_enabled:   # R-137: 同梱の定型表（初回に読む）
            if not self._teikei_loaded:
                self._teikei_loaded = True
                try:
                    if os.path.isfile(TEIKEI_TSV_PATH):
                        self._teikei_dict, _sk, _tot = self._parse_user_dict(TEIKEI_TSV_PATH)
                except Exception:
                    self._teikei_dict = {}
            for w, lid, rid, c in self._teikei_dict.get(yomi, ()):
                k = (w, lid, rid)
                if k not in best_by_key or c < best_by_key[k]:
                    best_by_key[k] = c

        if self.jmdict_enabled:   # R-138: JMdict の慣用句・四字熟語・ことわざ（本人用の層。初回に読む）
            if not self._jmdict_loaded:
                self._jmdict_loaded = True
                try:
                    import chaski_paths
                    jp_ = os.path.join(chaski_paths.data_dir(), "chaski_dict_jmdict.tsv")
                    if os.path.isfile(jp_):
                        self._jmdict_dict, _sk, _tot = self._parse_user_dict(jp_)
                except Exception:
                    self._jmdict_dict = {}
            for w, lid, rid, c in self._jmdict_dict.get(yomi, ()):
                k = (w, lid, rid)
                if k not in best_by_key or c < best_by_key[k]:
                    best_by_key[k] = c

        if getattr(self, "idiom_enabled", False):   # R-200: JMdict の連語（タグなし。本人用の層。初回に読む）
            if not self._idiom_loaded:
                self._idiom_loaded = True
                try:
                    import chaski_paths
                    ip_ = os.path.join(chaski_paths.data_dir(), "chaski_dict_jmdict_exp.tsv")
                    if os.path.isfile(ip_):
                        self._idiom_dict, _sk, _tot = self._parse_user_dict(ip_)
                except Exception:
                    self._idiom_dict = {}
            for w, lid, rid, c in self._idiom_dict.get(yomi, ()):
                k = (w, lid, rid)
                if k not in best_by_key or c < best_by_key[k]:
                    best_by_key[k] = c

        if self._db is not None:
            try:
                rows = self._db.execute(
                    "SELECT word, lid, rid, cost FROM entries WHERE yomi = ? ORDER BY cost ASC LIMIT ?;",
                    (yomi, limit)
                ).fetchall()
                for w, lid, rid, c in rows:
                    k = (w, int(lid), int(rid))
                    ci = int(c)
                    if k not in best_by_key or ci < best_by_key[k]:
                        best_by_key[k] = ci
            except Exception:
                pass

        if self.works_enabled:   # 作品名の層: 費用＝max(層の費用, 同じ読みの辞書語の最高費用＋余白)。同じ読みの普通の語には必ず負ける（例外の規則は持たない）
            try:
                import chaski_paths, chaski_works
                wl_ = chaski_works.get(os.path.join(chaski_paths.data_dir(), "chaski_dict_works.tsv"))
                wh_ = wl_.exact(yomi) if wl_ is not None else ()
            except Exception:
                wh_ = ()
            if wh_ and self._db is not None:
                try:
                    mx_ = self._db.execute("SELECT MAX(cost) FROM entries WHERE yomi = ?;", (yomi,)).fetchone()[0]
                except Exception:
                    mx_ = None
                for w in wh_:
                    ce_ = max(chaski_works.COST, int(mx_) + self.works_margin) if mx_ is not None else chaski_works.COST
                    k = (w, chaski_works.LID, chaski_works.LID)
                    if k not in best_by_key or ce_ < best_by_key[k]:
                        best_by_key[k] = ce_

        # v11: 交ぜ書き。漢直で直接入れた漢字（先頭）に、仮名が続く読み（「引く」）は、その表記のままの語を、辞書から探す。
        # これが無いと、「引」＋「く」→「引区」のように、仮名の部分だけが、別の漢字に変換される。
        if len(yomi) >= 2 and "㐀" <= yomi[0] <= "鿿" and all("ぁ" <= ch <= "ゖ" or ch == "ー" for ch in yomi[1:]):
            kidx0 = self._kanji_index(yomi[0], block=False)
            if kidx0 is None:
                self._tl_partial().flag = True   # R-118: 索引が、まだ無い
            for lid_, rid_, c_, _y in (kidx0[0].get(yomi, ()) if kidx0 is not None else ()):
                k_ = (yomi, lid_, rid_)
                if k_ not in best_by_key or c_ < best_by_key[k_]:
                    best_by_key[k_] = c_
        if len(yomi) >= 2 and any("㐀" <= ch <= "鿿" for ch in yomi):
            for w_, lid_, rid_, c_ in self._mazegaki_nodes(yomi):
                k_ = (w_, lid_, rid_)
                if k_ not in best_by_key or c_ < best_by_key[k_]:
                    best_by_key[k_] = c_
        _pen = NUMERAL_KANJI_PEN if not _ARABIC_ONLY_RE.match(yomi) else 0
        res = [(w, lid, rid, c + (_pen if (_pen and _ARABIC_ONLY_RE.match(w)) else 0)) for (w, lid, rid), c in best_by_key.items()]
        if self.name_tier_enabled:   # R-214: 複数の出どころに載る名前だけ、費用を下げる（辞書の費用が名前の既定値のものに限る）
            nt = self._name_tier
            if nt is None:
                nt = {}
                try:
                    if os.path.isfile(NAME_TIER_TSV_PATH):
                        with open(NAME_TIER_TSV_PATH, encoding="utf-8") as _f:
                            for _l in _f:
                                if _l.startswith("#"):
                                    continue
                                _r = _l.rstrip("\n").split("\t")
                                if len(_r) >= 4:
                                    nt[(_r[0], _r[1], int(_r[2]))] = int(_r[3])
                except Exception:
                    nt = {}
                self._name_tier = nt
            if nt:
                res = [(w, lid, rid, (c - nt.get((yomi, w, lid), 0)) if (c >= 9500 and (yomi, w, lid) in nt) else c) for (w, lid, rid, c) in res]
        res.sort(key=lambda x: x[3])
        if len(res) > limit:
            res = res[:limit]
        if getattr(self._tl_partial(), "flag", False):
            return res   # R-118: 漢字の索引が、まだ無いときの結果は、保存しない（索引ができたら、作り直す）
        if len(self._yomi_cache) > 4096:
            self._yomi_cache.clear()
        self._yomi_cache[(yomi, limit)] = res
        return res

    PIN_REAL_ID = True   # R-157: 固定した語を格子に置くとき、辞書に同じ（読み, 表記）があれば、その本来の品詞番号で置く（固有名詞の既定の番号だと、固定した語が、前後の連接に、正しい文脈を渡せない）

    def _pin_ids(self, sub: str, word: str):
        if self.PIN_REAL_ID:
            try:
                for w_, l_, r_, c_ in self._lookup_nodes(sub, limit=18):
                    if w_ == word:
                        return l_, r_
            except Exception:
                pass
        return DEFAULT_PROPER_ID, DEFAULT_PROPER_ID

    TWO_SPLIT_PEN = 1500   # R-185（設定 two_char_split_pen。0 で無効）

    def _two_jukugo_exists(self, reading: str, split_text: str) -> bool:
        """R-185: reading（3字以上）に、split_text とは別の、漢字だけの二字の辞書語があるか。"""
        if len(reading) < 3:
            return False
        for w, _l, _r, _c in self._lookup_nodes(reading, limit=18):
            if w != split_text and _KJ2_RE.match(w):
                return True
        return False

    def _viterbi_decode(
        self,
        yomi: str,
        bos_rid: int = 0,
        zenz_hint: str = "",
        pinned_map: Optional[Dict[str, str]] = None,
        pin_offset: int = 0,   # yomi が、全体の読みの途中から始まるとき、その位置（固定の位置は、全体の読みでの位置）
    ) -> List[Segment]:
        n = len(yomi)
        if n == 0:
            return []
        conn_cost = self._conn_mat.cost
        use_conn = self._conn_mat.ready

        if all(c in "。、！？・「」『』（）()〜…‥ー 　" or c.isascii() for c in yomi):
            return [Segment(annotation=SEG_UNDERLINE, value=yomi, key=yomi, lid=0, rid=0)]

        dp: List[Dict[int, Tuple[int, int, int, str, int, str]]] = [{} for _ in range(n + 1)]
        dp[0][bos_rid] = (0, -1, -1, "", 0, "")
        gtab = None
        _g = getattr(self, "_guards", None)
        if _g is not None and _g.any_enabled():
            try:
                gtab = _g.table(self, yomi, conn_cost if use_conn else (lambda a, b: 0 if a == 0 else 200)) if pin_offset == 0 else None
            except Exception:
                gtab = None
        zh = zenz_hint or ""

        # v11: 旦那様が変換して固定した語は、あとから打ち足しても動かさない（確定ではないが、位置と表記を固定する）。
        # 長い読みから順に、左から探した最初の出現を区間にする。区間をまたぐ語・区間の中の語は作らない。
        spans: List[Tuple[int, int, str]] = []
        hp = getattr(self, "hard_pin", None) or {}
        if hp:
            taken = [False] * n
            for hk in sorted(hp.keys(), key=lambda k: -len(k)):
                if not hk:
                    continue
                hv = hp[hk]
                if isinstance(hv, tuple):
                    # (表記, 固定した位置)。その位置に、いまも同じ読みがあるときだけ。別の所の同じ読みは、固定しない
                    p0 = hv[1] - pin_offset
                    at = p0 if (0 <= p0 and yomi[p0:p0 + len(hk)] == hk and not any(taken[p0:p0 + len(hk)])) else -1
                else:
                    at = yomi.find(hk)
                    while at >= 0 and any(taken[at:at + len(hk)]):
                        at = yomi.find(hk, at + 1)
                if at >= 0 and ((at + len(hk) < n and yomi[at + len(hk)] in SMALL_KANA) or yomi[at] in SMALL_KANA):
                    at = -1   # 小書き仮名の途中で切れる固定は、置けない
                if at >= 0:
                    for q in range(at, at + len(hk)):
                        taken[q] = True
                    spans.append((at, at + len(hk), hv[0] if isinstance(hv, tuple) else hv))

        for i in range(n):
            prev_states = dp[i]
            if not prev_states:
                continue
            if len(prev_states) > 14:
                dp[i] = dict(sorted(prev_states.items(), key=lambda kv: kv[1][0])[:14])
                prev_states = dp[i]

            max_j = min(n, i + MAX_WORD_LEN)
            if spans:
                # R-159: 固定した語は、読みが MAX_WORD_LEN を超えても、固定した表記のまま置く（辞書の探索の上限は変えない）
                for (sa_, sb_, _sw_) in spans:
                    if sa_ == i and sb_ > max_j:
                        max_j = min(n, sb_)
            any_added = False

            for j in range(i + 1, max_j + 1):
                if j < n and yomi[j] in SMALL_KANA:
                    continue   # 語は小書き仮名の直前では終われない
                if yomi[i] in SMALL_KANA and i > 0:
                    continue   # 小書き仮名から語を始めない
                sub = yomi[i:j]
                hard_node = None
                if spans:
                    crossed = False
                    for (sa, sb, sw) in spans:
                        if i < sb and j > sa:
                            if i == sa and j == sb:
                                hard_node = sw
                            else:
                                crossed = True
                            break
                    if crossed:
                        continue
                if hard_node is not None:
                    _l1, _r1 = self._pin_ids(sub, hard_node)
                    nodes = [(hard_node, _l1, _r1, 800)]
                else:
                    nodes = list(self._lookup_nodes(sub, limit=18))

                if hard_node is None and pinned_map and sub in pinned_map:
                    pw = pinned_map[sub]
                    _l2, _r2 = self._pin_ids(sub, pw)
                    nodes.insert(0, (pw, _l2, _r2, 800))

                if zh and not getattr(self, "_hint_partial", False) and i == 0 and j == n and not any(nd[0] == zh for nd in nodes):
                    nodes.append((zh, DEFAULT_NOUN_ID, DEFAULT_NOUN_ID, 4200))

                if not nodes:
                    if j == i + 1:
                        unk_c = 7800 if ("\u3041" <= sub <= "\u3096") else 4500
                        nodes = [(sub, DEFAULT_NOUN_ID, DEFAULT_NOUN_ID, unk_c)]
                    else:
                        continue

                any_added = True
                dst = dp[j]

                # v11: 交ぜ書き。漢直で直接入れた漢字の直後の仮名は、仮名のまま残りやすくする（「見たい」の「たい」が「帯」になる、など）
                after_cjk = i > 0 and "㐀" <= yomi[i - 1] <= "鿿" and all("ぁ" <= ch <= "ゖ" or ch == "ー" for ch in sub)
                for w, lid, rid, base_c in nodes:
                    w_cost = base_c + self._user_boost.get((sub, w), 0)
                    if gtab:
                        w_cost += gtab.get((i, j, w, lid), 0)   # R-190
                    if self._ctx_boost:
                        w_cost += self._ctx_boost_at(sub, w, yomi, i)   # R-174
                    if self._sticky:
                        w_cost -= self._sticky.get((sub, w), 0)   # R-142: 直前の打鍵で1位にあった熟語を、次の打鍵でも維持する（粘り）
                    if self.ctx_kanji:
                        w_cost += self._ctx_adj(w, lid, base_c)
                    if after_cjk and w != sub:
                        w_cost += CJK_TAIL_PENALTY
                    if self.LONG_DICT_BONUS and base_c >= self.LONG_DICT_MINCOST and hard_node is None and w != sub and len(sub) >= 2 and mora_len(sub) >= self.LONG_DICT_MORA and (not self.LONG_DICT_KANA_ONLY or any("\u3041" <= ch <= "\u3096" for ch in w)) and _KANJI_ANY_RE.search(w):
                        w_cost -= self.LONG_DICT_BONUS   # R-134: 読み全体を覆う辞書の長い語（故事成語・慣用句）を、短い語の組み合わせより選びやすくする
                    if PARTICLE_BONUS and w == sub and len(sub) == 1 and sub in PARTICLES:
                        w_cost -= PARTICLE_BONUS
                    if zh and w in zh:
                        if i == 0 and j == n and w == zh and not getattr(self, "_hint_partial", False):
                            w_cost -= 1800
                        elif len(w) >= 2 or (w in zh and len(sub) >= 2):
                            w_cost -= 2400
                        elif len(w) == 1 and w != sub:
                            w_cost -= 1400

                    best_tot = INF_COST
                    best_prid = -1
                    for prid, (pcost, _pi, _pp, _pw, _pl, _ps) in prev_states.items():
                        cc = conn_cost(prid, lid) if use_conn else (0 if prid == 0 else 200)
                        tot = pcost + cc + w_cost
                        if self.TWO_SPLIT_PEN and len(w) == 1 and len(_pw) == 1 and _KJ1_RE.match(w) and _KJ1_RE.match(_pw) and self._two_jukugo_exists(_ps + sub, _pw + w):
                            tot += self.TWO_SPLIT_PEN   # R-185: 単漢字＋単漢字の並びに、同じ読みの別の二字熟語があるとき、並びの側に足す
                        if tot < best_tot:
                            best_tot = tot
                            best_prid = prid

                    cur_best = dst.get(rid)
                    if cur_best is None or best_tot < cur_best[0]:
                        dst[rid] = (best_tot, i, best_prid, w, lid, sub)

            if not any_added:
                je = i + 1
                while je < n and yomi[je] in SMALL_KANA:
                    je += 1          # 未知語でも、小書き仮名は直前の仮名と一緒に取る
                sub1 = yomi[i:je]
                best_prid, (pcost, _, _, _, _, _) = min(prev_states.items(), key=lambda kv: kv[1][0])
                dp[je][DEFAULT_NOUN_ID] = (pcost + 8500, i, best_prid, sub1, DEFAULT_NOUN_ID, sub1)

        end_states = dp[n]
        if not end_states:
            return [Segment(annotation=SEG_UNDERLINE, value=yomi, key=yomi, lid=0, rid=0)]

        best_end_rid = -1
        best_end_cost = INF_COST
        for rid, (pcost, _, _, _, _, _) in end_states.items():
            ec = conn_cost(rid, getattr(self, "_right_lid", None) or 0) if use_conn else 0   # v11: 右に文字があれば、その頭の品詞との接続
            if pcost + ec < best_end_cost:
                best_end_cost = pcost + ec
                best_end_rid = rid

        raw_segs: List[Segment] = []
        pos = n
        rid = best_end_rid
        while pos > 0 and rid in dp[pos]:
            _, prev_pos, prev_rid, w, lid, key = dp[pos][rid]
            raw_segs.append(Segment(annotation=SEG_UNDERLINE, value=w, key=key, lid=lid, rid=rid))
            pos = prev_pos
            rid = prev_rid
        raw_segs.reverse()
        return raw_segs if raw_segs else [Segment(annotation=SEG_UNDERLINE, value=yomi, key=yomi, lid=0, rid=0)]

    def _long_word_cands(self, seg: Segment, tail_yomi: str) -> List[Tuple[int, str, int, int, str]]:
        """R-116（案B）: 焦点の節の先頭から始まる、節より長い辞書の語（続きの節をまたぐ）。長さごとに上位 EXT_PER_LEN 件、全体で費用の低い順に EXT_MAX 件。
        戻り: [(費用, 表記, lid, rid, 読み)]。格子の費用・1位は変えない。"""
        out: List[Tuple[int, str, int, int, str]] = []
        n = len(seg.key)
        if not tail_yomi.startswith(seg.key) or len(tail_yomi) <= n:
            return out
        seen = set()
        for j in range(n + 1, len(tail_yomi) + 1):
            if j < len(tail_yomi) and tail_yomi[j] in SMALL_KANA:
                continue   # 語は小書き仮名の直前では終われない
            sub = tail_yomi[:j]
            k = 0
            for w, lid, rid, c in self._lookup_nodes(sub, limit=8):
                if w == sub or _kana_only(w) or w in seen:
                    continue
                seen.add(w)
                out.append((c, w, lid, rid, sub))
                k += 1
                if k >= self.EXT_PER_LEN:
                    break
        out.sort(key=lambda t: t[0])
        return out[:self.EXT_MAX]

    def _moshika_cands(self, seg: Segment, tail_yomi: str) -> List[Tuple[str, int, int, str]]:
        """R-126（もしかして候補）: 焦点の節から続く節の並び（格子の1位）と、記号（コロン・波ダッシュ・中黒・空白）を除くと一致する辞書の題名を返す。
        表記は、日本語の文字にはさまれた半角コロンを全角に直す。最大2件。戻り: [(表記, lid, rid, 読み)]。個別の語の登録はしない。"""
        segs = self._segments
        idx = next((i for i, sg in enumerate(segs) if sg is seg), None)
        if idx is None or not tail_yomi.startswith(seg.key):
            return []
        sym = self._MOSHIKA_SYM
        spans = {}
        ak = av = ""
        for sg in segs[idx:]:
            ak += sg.key
            av += sg.value
            spans[ak] = av
        out: List[Tuple[str, int, int, str]] = []
        for sub, v in spans.items():
            if len(sub) < 3:
                continue
            base = sym.sub("", v)
            for w, lid, rid, c in self._lookup_nodes(sub, limit=8):
                if w == v or not self._MOSHIKA_INNER.search(w) or sym.sub("", w) != base:
                    continue
                w2 = re.sub(r"(?<=[^\x00-\x7f]):(?=[^\x00-\x7f])", "：", w)
                out.append((w2, lid, rid, sub))
        return out[:2]

    def _build_candidates_for_segment(
        self, seg: Segment, prev_rid: int, next_lid: int, pinned_word: Optional[str] = None, tail_yomi: str = "",
    ) -> List[Candidate]:
        yomi = seg.key
        cands: List[Candidate] = []
        seen = set()

        def _add(val: str, lid: int, rid: int, desc: str = "") -> None:
            if not val or val in seen:
                return
            seen.add(val)
            cands.append(Candidate(index=len(cands), value=val, cand_id=len(cands), key=yomi, description=desc, lid=lid, rid=rid))

        _add(seg.value, seg.lid, seg.rid)
        if pinned_word:
            _add(pinned_word, DEFAULT_PROPER_ID, DEFAULT_PROPER_ID, "固定")

        nodes = self._lookup_nodes(yomi, limit=45)
        use_conn = self._conn_mat.ready
        scored = []
        for w, lid, rid, c in nodes:
            cc = (self._conn_mat.cost(prev_rid, lid) + self._conn_mat.cost(rid, next_lid)) if use_conn else 0
            scored.append((c + cc + self._user_boost.get((yomi, w), 0) + (self._ctx_adj(w, lid, c) if self.ctx_kanji else 0), w, lid, rid))
        scored.sort(key=lambda x: x[0])

        for _, w, lid, rid in scored:
            _add(w, lid, rid)
            if len(cands) >= 42:
                break

        if self.MOSHIKA and tail_yomi:   # R-126
            try:
                mo = self._moshika_cands(seg, tail_yomi)
            except Exception:
                mo = []
            add_m = []
            for w, lid, rid, sub in mo:
                if w in seen:
                    continue
                seen.add(w)
                add_m.append(Candidate(index=0, value=w, cand_id=0, key=sub, description="", lid=lid, rid=rid))
            cands[min(len(cands), 1):min(len(cands), 1)] = add_m
            for i_, c_ in enumerate(cands):
                c_.index = i_
                c_.cand_id = i_

        if self.EXT_LONG and tail_yomi:
            try:
                ext = self._long_word_cands(seg, tail_yomi)
            except Exception:
                ext = []
            at = min(len(cands), self.EXT_AFTER)
            add_c = []
            for _c, w, lid, rid, sub in ext:
                if w in seen:
                    continue
                seen.add(w)
                add_c.append(Candidate(index=0, value=w, cand_id=0, key=sub, description="続き", lid=lid, rid=rid))
            cands[at:at] = add_c
            for i_, c_ in enumerate(cands):
                c_.index = i_
                c_.cand_id = i_

        _add(yomi, DEFAULT_NOUN_ID, DEFAULT_NOUN_ID)
        _add(hira_to_kata(yomi), DEFAULT_NOUN_ID, DEFAULT_NOUN_ID)
        _add(to_hankata(yomi), DEFAULT_NOUN_ID, DEFAULT_NOUN_ID, "半角")
        if self.EN_SECOND and cands and _KATA_ONLY.fullmatch(cands[0].value or ""):
            # R-143（英語表記を2番目に）: 1位がカタカナ語のとき、辞書にある英字の表記（費用の最も低い1つ）を、窓の2番目に置く
            try:
                en = None
                for w, lid, rid, c in self._lookup_nodes(yomi, limit=200):
                    if _EN_WORD.fullmatch(w) and len(w) >= 2:
                        if en is None:
                            en = (w, lid, rid)
                        if w != w.upper():          # 全部大文字（AAPL など）より、ふつうの綴りを先に
                            en = (w, lid, rid)
                            break
                if en:
                    pos = next((i_ for i_, c_ in enumerate(cands) if c_.value == en[0]), None)
                    cand_en = cands.pop(pos) if pos is not None else Candidate(index=0, value=en[0], cand_id=0, key=yomi, description="", lid=en[1], rid=en[2])
                    cands.insert(min(1, len(cands)), cand_en)
                    for i_, c_ in enumerate(cands):
                        c_.index = i_
                        c_.cand_id = i_
            except Exception:
                pass
        return cands

    def _make_output(self, consumed: bool = True, result_value: str = "", result_key: str = "", result_rid: int = 0) -> BackendOutput:
        segs_out: List[Segment] = []
        ur_ = self.unit_range() if self._segments else (0, 0)
        for i, sg in enumerate(self._segments):
            ann = SEG_HIGHLIGHT if (self._in_conv and ur_[0] <= i < ur_[1]) else SEG_UNDERLINE
            segs_out.append(Segment(annotation=ann, value=sg.value, key=sg.key, lid=sg.lid, rid=sg.rid))

        page_cands: List[Candidate] = []
        all_cands: List[Candidate] = []
        if self._in_conv and self._seg_cands:
            start = (self._cand_focus // PAGE_SIZE) * PAGE_SIZE
            page_cands = self._seg_cands[start:start + PAGE_SIZE]
            all_cands = self._seg_cands
        elif len(self._segments) == 1:
            all_cands = self._build_candidates_for_segment(self._segments[0], self._cur_bos_rid, 0)[:12]

        return BackendOutput(
            consumed=consumed, activated=self._ime_open,
            result_value=result_value, result_key=result_key, result_rid=result_rid,
            segments=segs_out, has_cand_window=self._in_conv and bool(page_cands),
            cand_focused_index=self._cand_focus if self._in_conv else None,
            cand_total_size=len(self._seg_cands) if self._in_conv else len(all_cands),
            cand_page_size=PAGE_SIZE, candidates=page_cands, all_candidates=all_cands,
        )

    @classmethod
    def _kana_words(cls):
        if cls._KANA_WORDS is None:
            w = set()
            try:
                p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "overlay", "chaski_kana_words.txt")
                with open(p, "r", encoding="utf-8") as f:
                    for ln in f:
                        ln = ln.strip()
                        if ln and not ln.startswith("#"):
                            w.add(ln)
            except OSError:
                pass
            cls._KANA_WORDS = w
        return cls._KANA_WORDS

    @classmethod
    def _variant_groups(cls):
        if cls._VARIANT_GROUPS is None:
            d = {}
            try:
                p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "overlay", "chaski_variant_groups.tsv")
                with open(p, "r", encoding="utf-8") as f:
                    for ln in f:
                        if not ln.strip() or ln.startswith("#"):
                            continue
                        r_, _, fs = ln.rstrip("\r\n").partition("\t")
                        g_ = frozenset(x for x in fs.split("|") if x)
                        if r_ and len(g_) >= 2:
                            for x in g_:
                                d[(r_, x)] = g_
            except OSError:
                pass
            cls._VARIANT_GROUPS = d
        return cls._VARIANT_GROUPS

    def inertia_apply(self, gap_fn, threshold: float) -> Optional[List[Segment]]:
        """R-208: 打っている間（変換中でない）の表示で、T2 の語の表記が、直前に出ていた表記と入れ替わるのは、
        差（gap_fn(読み, 新しい表記, 出ていた表記)。大きいほど確か。None・失敗は無限大）が境（threshold）より大きいときだけにする。
        変換中（選び直し）・固定した語・学習した語（学習の減算がある）には掛けない。値を替えたら、替えたあとの節の列（Segment）を返す。無ければ None。
        確定で出る文字は、この節の列（画面と同じ）から作られる。"""
        with self._lock:
            if not self.INERTIA or self._in_conv or not self._segments or not self._cur_yomi:
                return None
            y = self._cur_yomi
            ly = getattr(self, "_inertia_y", "")
            if len(y) < 2 or y[:2] != ly[:2]:
                self._inertia_shown = {}
            self._inertia_y = y
            shown = getattr(self, "_inertia_shown", None)
            if shown is None:
                shown = self._inertia_shown = {}
            kw = self._kana_words()
            vg = self._variant_groups() if self.INERTIA_VARIANT else {}
            hp = getattr(self, "hard_pin", None) or {}
            changed = False
            p = 0
            for sg in self._segments:
                k, v = sg.key, sg.value
                if (k in kw and k and len(k) <= 8 and re.fullmatch(r"[ぁ-ゖー]+", k)
                        and (v == k or (re.search(r"[一-龥々]", v) and not re.search(r"[ァ-ヺ]", v)))):
                    pinned = any(pk == k and pp[1] == p for pk, pp in hp.items() if isinstance(pp, tuple) and len(pp) > 1)
                    pv = shown.get((p, k))
                    if pv is not None and pv != v and not pinned and self._user_boost.get((k, v), 0) >= 0:
                        try:
                            g = gap_fn(k, v, pv)
                        except Exception:
                            g = None
                        if g is not None and g < threshold:
                            sg.value = pv
                            v = pv
                            changed = True
                    shown[(p, k)] = v
                elif self.INERTIA_VARIANT and k:
                    grp = vg.get((k, v))
                    if grp is not None:
                        pinned = any(pk == k and pp[1] == p for pk, pp in hp.items() if isinstance(pp, tuple) and len(pp) > 1)
                        pv = shown.get((p, k, "v"))
                        if pv is not None and pv != v and pv in grp and not pinned and self._user_boost.get((k, v), 0) >= 0:
                            try:
                                g = gap_fn(k, v, pv)
                            except Exception:
                                g = None
                            if g is not None and g < threshold:
                                sg.value = pv
                                v = pv
                                changed = True
                        shown[(p, k, "v")] = v
                p += len(k)
            if not changed:
                return None
            return [Segment(annotation=SEG_UNDERLINE, value=g_.value, key=g_.key, lid=g_.lid, rid=g_.rid) for g_ in self._segments]

    def _is_variant_pair(self, key: str, value: str, lid: int) -> bool:
        """R-176: （読み, 表記）が、同じ読みの別の表記（仮名書き⇔漢字書き）と、辞書で同じ品詞（lid）のとき True。一方は読みと同じ仮名書き。"""
        if not key or not value:
            return False
        kana_is_value = (value == key)
        if not kana_is_value and not _KANJI_ANY_RE.search(value):
            return False
        if len(key) < 3:
            return False   # 1〜2字の読みは、同音の別語が多い（友／とも、園／その など）ので、対象にしない
        for w, l2, _r2, _c in self._lookup_nodes(key, limit=28):
            if w == value:
                continue
            if kana_is_value:
                if _KANJI_ANY_RE.search(w) and l2 == lid:
                    return True
            else:
                if w == key and l2 == lid:
                    return True
        return False

    def convert_yomi(self, yomi: str, bos_rid: int = 0, pinned_map: Optional[Dict[str, str]] = None, zenz_hint: str = "", zenz_partial: bool = False, right_lid: Optional[int] = None) -> BackendOutput:
        with self._lock:
            self._hint_partial = bool(zenz_partial)
            self._right_lid = right_lid
            new_y = _to_hiragana(yomi or "")
            old_y = getattr(self, "_cur_yomi", "") or ""
            self._sticky = {}
            if self.STICKY_BONUS and old_y and len(new_y) > len(old_y) and new_y.startswith(old_y) and not self._in_conv:
                # R-142（熟語の粘り）: 読みを延ばす打鍵のとき、直前に表示していた熟語（漢字2字以上・仮名なし）を、費用の値引きで維持する
                try:
                    self._sticky = {(sg.key, sg.value): self.STICKY_BONUS for sg in self._segments
                                    if len(_KANJI_RE.findall(sg.value)) >= 2 and not _HIRA_RE.search(sg.value) and sg.key != sg.value}
                except Exception:
                    self._sticky = {}
            if self.STICKY_BONUS and self.STICKY_VARIANT and old_y and len(new_y) > len(old_y) and new_y.startswith(old_y) and not self._in_conv:
                # R-176（表記ゆれの粘り、旦那様 2026-12-18「最初に出たほうを保つ」）: 同じ読みに、仮名書きと漢字書きがあり、辞書で同じ品詞（lid）のとき、
                # どちらでもよい組とみなし、直前に表示した表記を保つ（費用が僅差のときだけ。差が粘りの値引きより大きければ入れ替わる）。語の個別の登録はしない
                try:
                    for sg in self._segments:
                        if sg.key and (sg.key, sg.value) not in self._sticky and self._is_variant_pair(sg.key, sg.value, sg.lid):
                            self._sticky[(sg.key, sg.value)] = self.STICKY_BONUS
                except Exception:
                    pass
            self._cur_yomi = new_y
            self._cur_bos_rid = bos_rid
            self._in_conv = False
            self._focus_seg = 0
            self._seg_cands = []
            self._cand_focus = 0
            self._zenz_hint_text = zenz_hint
            self._pre_zenz_segments = None
            self._light_cands_yomi = ""
            self._light_cands = []
            self._segments = self._viterbi_decode(self._cur_yomi, bos_rid=bos_rid, zenz_hint=zenz_hint, pinned_map=pinned_map)
            return self._make_output(consumed=True)


    def _align_hint(self, yomi: str, zh: str, bos_rid: int = 0, pinned_map: Optional[Dict[str, str]] = None) -> Optional[List[Segment]]:
        """v11（2026-12-03、案1）: Zenz の出力 zh を、読み yomi の節に割り付ける。
        まず、節の切れ目は、格子（辞書と接続の最良の割り方）で決め、Zenz は、各節の表記だけを替える（`_align_hint_fixed`）。
        割れなければ（Zenz が、格子の節をまたぐ語を出したとき）、切れ目も自由にする（`_align_hint_flex`。仮名のままの節は、長さに応じてコストを上げる）。
        旧: 仮名のままの節が、長さに関わらず一律のコストで、助詞を取り込んで1語になっていた（「かなづかいは」）。"""
        segs = self._align_hint_fixed(yomi, zh, bos_rid, pinned_map)
        if segs:
            self._align_mode = "fixed"
            return segs
        segs = self._align_hint_flex(yomi, zh, bos_rid)
        self._align_mode = "flex" if segs else "none"
        return segs

    def _align_hint_fixed(self, yomi: str, zh: str, bos_rid: int = 0, pinned_map: Optional[Dict[str, str]] = None) -> Optional[List[Segment]]:
        if not yomi or not zh:
            return None
        base = self._base_decode(yomi, bos_rid, pinned_map)
        keys = [s.key for s in base]
        if not keys or "".join(keys) != yomi:
            return None
        cc = self._conn_mat.cost if self._conn_mat.ready else (lambda a, b: 0)
        states = [dict() for _ in range(len(keys) + 1)]
        states[0][0] = [(0, bos_rid, None)]
        for idx, key in enumerate(keys):
            cands = list(self._lookup_nodes(key, limit=18))
            cands.append((key, DEFAULT_NOUN_ID, DEFAULT_NOUN_ID, 3500))                  # 仮名のまま
            ks = "".join(chr(ord(c) + 0x60) if "ぁ" <= c <= "ゖ" else c for c in key)
            if ks != key:
                cands.append((ks, DEFAULT_NOUN_ID, DEFAULT_NOUN_ID, 3500))               # カタカナ
            for t, hyps in list(states[idx].items()):
                hyps.sort(key=lambda h: h[0])
                del hyps[5:]
                seen = set()
                for w, lid, rid, c in cands:
                    if (w, rid) in seen or not zh.startswith(w, t):
                        continue
                    seen.add((w, rid))
                    hi, best = min(((k, h[0] + cc(h[1], lid)) for k, h in enumerate(hyps)), key=lambda x: x[1])
                    states[idx + 1].setdefault(t + len(w), []).append((best + c, rid, (idx, t, hi, w, lid, key)))
        end = states[len(keys)].get(len(zh))
        if not end:
            return None
        end.sort(key=lambda h: h[0])
        segs: List[Segment] = []
        cost, rid, back = end[0]
        while back is not None:
            idx, t, hi, w, lid, key = back
            segs.append(Segment(annotation=SEG_UNDERLINE, value=w, key=key, lid=lid, rid=rid))
            prev = states[idx][t][hi]
            rid, back = prev[1], prev[2]
        segs.reverse()
        return segs

    def _align_hint_flex(self, yomi: str, zh: str, bos_rid: int = 0) -> Optional[List[Segment]]:
        """v11: Zenz の出力 zh を、読み yomi の上の語の並びに割り付ける（表層が zh と一致する語だけを使う）。
        全体を1つの語にしてしまうと、文節の移動や伸縮ができない。辞書の語で割れるところは細かく割る。割れなければ None。"""
        n, m = len(yomi), len(zh)
        if n == 0 or m == 0:
            return None
        ready = self._conn_mat.ready
        cc = self._conn_mat.cost if ready else (lambda a, b: 0)
        states = [dict() for _ in range(n + 1)]
        states[0][0] = [(0, bos_rid, None)]
        for i in range(n):
            if yomi[i] in SMALL_KANA and i > 0:
                continue
            for t, hyps in list(states[i].items()):
                hyps.sort(key=lambda h: h[0])
                del hyps[5:]
                for j in range(i + 1, min(n, i + MAX_WORD_LEN) + 1):
                    if j < n and yomi[j] in SMALL_KANA:
                        continue
                    sub = yomi[i:j]
                    cands = list(self._lookup_nodes(sub, limit=18))
                    kana_c = 3500 + 2500 * (len(sub) - 1)   # 仮名のままの節は、長さに応じて、コストを上げる（一律だと、助詞を取り込んで1語になる）
                    cands.append((sub, DEFAULT_NOUN_ID, DEFAULT_NOUN_ID, kana_c))              # 仮名のまま
                    ks = "".join(chr(ord(c) + 0x60) if "ぁ" <= c <= "ゖ" else c for c in sub)
                    if ks != sub:
                        cands.append((ks, DEFAULT_NOUN_ID, DEFAULT_NOUN_ID, kana_c))           # カタカナ
                    seen = set()
                    for w, lid, rid, c in cands:
                        if (w, rid) in seen or not zh.startswith(w, t):
                            continue
                        seen.add((w, rid))
                        hi, best = min(((k, h[0] + cc(h[1], lid)) for k, h in enumerate(hyps)), key=lambda x: x[1])
                        states[j].setdefault(t + len(w), []).append((best + c, rid, (i, t, hi, w, lid, sub)))
        end = states[n].get(m)
        if not end:
            return None
        end.sort(key=lambda h: h[0])
        segs: List[Segment] = []
        cost, rid, back = end[0]
        while back is not None:
            i, t, hi, w, lid, sub = back
            segs.append(Segment(annotation=SEG_UNDERLINE, value=w, key=sub, lid=lid, rid=rid))
            prev = states[i][t][hi]
            rid, back = prev[1], prev[2]
        segs.reverse()
        return segs

    _PROT_NUM_RE = re.compile(r"^[0-9０-９][0-9０-９.,:/%+\-]*$")

    def _is_protected_seg(self, g) -> bool:
        """R-196: 守る節＝打った数字（桁・小数点・記号つき）、またはユーザー辞書の表記（格子が選んだとき）。"""
        if self._PROT_NUM_RE.match(g.key) and g.value == g.key:
            return True
        ud = self._user_dict.get(g.key)
        if ud and any(w == g.value for w, _l, _r, _c in ud):
            return True
        return False

    def _protect_hint(self, new_segs, base):
        """R-196・R-197（MozKey の ZenzAdoptionPolicy の考え方を、書き直した物）。
        返り値: (節の列, 理由)。節の列が None なら不採用。理由は診断用（None＝変更なし）。"""
        y = self._cur_yomi
        def spans(segs):
            out, p = [], 0
            for g in segs:
                out.append((p, p + len(g.key), g))
                p += len(g.key)
            return out, p
        ns, pn = spans(new_segs)
        bs, pb = spans(base)
        if pn != len(y) or pb != len(y):
            return new_segs, None   # 位置が合わないので、判断しない
        have = {(s, e, g.value) for s, e, g in ns}
        fix = {}
        for s, e, g in bs:
            if e <= s or not self._is_protected_seg(g) or (s, e, g.value) in have:
                continue
            inside = [i for i, (a, b, _g) in enumerate(ns) if a >= s and b <= e]
            if sum(ns[i][1] - ns[i][0] for i in inside) != e - s:
                return None, "境界をまたぐ"   # 区切りが動くので直せない
            fix[min(inside)] = (g, set(inside))
        if not fix:
            return new_segs, None
        if not self.ZENZ_REPAIR:
            return None, "棄却"
        import dataclasses
        out, skip = [], set()
        for i, g in enumerate(new_segs):
            if i in skip:
                continue
            if i in fix:
                bg, idx = fix[i]
                out.append(dataclasses.replace(bg))
                skip |= idx
            else:
                out.append(g)
        return out, "修理 %d" % len(fix)

    DEDUP_BASE = True   # R-206: apply_zenz_hint の中で、同じ引数の格子の復号（5回）を1回にして使い回す（結果は変えない。ロックを持つ時間を、約 1/3 に）

    def _base_decode(self, yomi: str, bos_rid: int, pinned_map: Optional[Dict[str, str]]) -> List[Segment]:
        """apply_zenz_hint の中だけ、同じ（読み, bos, 固定）の復号を使い回す。外から呼ばれたときは、いつもどおり復号する。"""
        c = getattr(self, "_base_cache", None)
        if c is None or not self.DEDUP_BASE:
            return self._viterbi_decode(yomi, bos_rid=bos_rid, pinned_map=pinned_map)
        key = (yomi, bos_rid, tuple(sorted(pinned_map.items())) if pinned_map else None)
        hit = c.get(key)
        if hit is None:
            hit = self._viterbi_decode(yomi, bos_rid=bos_rid, pinned_map=pinned_map)
            c[key] = hit
        return list(hit)

    def apply_zenz_hint(self, zenz_text: str, pinned_map: Optional[Dict[str, str]] = None) -> Tuple[BackendOutput, bool]:
        with self._lock:
            self._base_cache = {}
            try:
                return self._apply_zenz_hint_locked(zenz_text, pinned_map)
            finally:
                self._base_cache = None

    def _apply_zenz_hint_locked(self, zenz_text: str, pinned_map: Optional[Dict[str, str]] = None) -> Tuple[BackendOutput, bool]:
        with self._lock:
            if not self._cur_yomi or self._in_conv or not zenz_text:
                return self._make_output(consumed=False), False
            prev_surf = "".join(s.value for s in self._segments)
            self._pre_zenz_segments = list(self._segments)
            self._zenz_hint_text = zenz_text
            self._hint_partial = False
            self._align_mode = "none"
            new_segs = self._align_hint(self._cur_yomi, zenz_text, self._cur_bos_rid, pinned_map)   # 語に割り付ける（節の切れ目は格子で決める）
            # 診断（[ALIGN]）: 脳が、1行にして、chaski_align.log に残す
            self.last_align = {"y": self._cur_yomi, "zh": zenz_text, "mode": self._align_mode,
                               "segs": [(sg.key, sg.value) for sg in (new_segs or [])], "result": "no_align"}
            if not new_segs and self.ZENZ_STRICT:
                self._pre_zenz_segments = None
                return self._make_output(consumed=False), False   # 読みを保てない（語に割り付けられない）出力は、採用しない
            if not new_segs:
                new_segs = self._viterbi_decode(self._cur_yomi, bos_rid=self._cur_bos_rid, zenz_hint=zenz_text, pinned_map=pinned_map)
                self.last_align["mode"] = "viterbi"
                self.last_align["segs"] = [(sg.key, sg.value) for sg in new_segs]
            if new_segs and self.ZENZ_PROTECT:
                try:
                    _pb = self._base_decode(self._cur_yomi, self._cur_bos_rid, pinned_map)
                    _ps, _pr = self._protect_hint(new_segs, _pb)
                except Exception:
                    _ps, _pr = new_segs, None
                if _ps is None:
                    self._pre_zenz_segments = None
                    self.last_align["result"] = "gated"
                    self.last_align["gate"] = "R-196 打った数字・登録語を壊す（%s）" % _pr
                    return self._make_output(consumed=False), False
                if _pr:
                    self.last_align["protect"] = _pr
                    new_segs = _ps
                    self.last_align["segs"] = [(sg.key, sg.value) for sg in new_segs]
            if new_segs and self.ZENZ_GATE:
                try:
                    base_ = self._base_decode(self._cur_yomi, self._cur_bos_rid, pinned_map)
                    why = zenz_gate_reason([(g.key, g.value) for g in base_], [(g.key, g.value) for g in new_segs], self.GATE_MIN_LEN, self.GATE_MODE)
                except Exception:
                    why = None
                if why:
                    self._pre_zenz_segments = None
                    self.last_align["result"] = "gated"
                    self.last_align["gate"] = why
                    return self._make_output(consumed=False), False   # R-101: 格子の長い漢字語を、仮名に戻す補正は採用しない（見えている表記は変えない）
            if new_segs and self.GATE_LONG_KANJI:
                try:
                    base2_ = self._base_decode(self._cur_yomi, self._cur_bos_rid, pinned_map)
                    surf_ = "".join(g.value for g in new_segs)
                    lost_ = [g.value for g in base2_ if _LONG_KANJI_RE.match(g.value) and g.value not in surf_]
                    if self.LONG_DICT_BONUS:   # R-134: 読み全体を覆う辞書の長い語（江東の虎・邯鄲の枕など。費用9000以上・読み6拍以上・漢字を含む）も同じ
                        for g in base2_:
                            if (g.value not in surf_ and g.value != g.key and mora_len(g.key) >= self.LONG_DICT_MORA and _KANJI_ANY_RE.search(g.value)
                                    and any(n[0] == g.value and n[3] >= self.LONG_DICT_MINCOST for n in self._lookup_nodes(g.key))):
                                lost_.append(g.value)
                except Exception:
                    lost_ = []
                if lost_:
                    self._pre_zenz_segments = None
                    self.last_align["result"] = "gated"
                    self.last_align["gate"] = "R-127 格子の長い漢字語 %s を替える" % lost_[0]
                    return self._make_output(consumed=False), False   # R-127: 格子の漢字4字以上の語（四字熟語など）を神経が割る・替えるときは採用しない
            hp = getattr(self, "hard_pin", None) or {}
            if hp:
                have = {(sg.key, sg.value) for sg in new_segs}
                if any((k, (w[0] if isinstance(w, tuple) else w)) not in have for k, w in hp.items()
                       if (isinstance(w, tuple) and self._cur_yomi[w[1]:w[1] + len(k)] == k) or (not isinstance(w, tuple) and k in self._cur_yomi)):
                    self._pre_zenz_segments = None
                    self.last_align["result"] = "pin_blocked"
                    return self._make_output(consumed=False), False   # 固定した語が動くので、この補正は採用しない
            if new_segs and self.GATE_SPLIT_KANJI:
                try:
                    base3_ = [(g.key, g.value) for g in self._base_decode(self._cur_yomi, self._cur_bos_rid, pinned_map)]
                    split_ = None
                    maxn_ = 4 if self.GATE_SPLIT_WIDE else 2
                    for i_ in range(len(new_segs)):
                        for j_ in range(i_ + 1, min(len(new_segs), i_ + maxn_)):
                            sub_ = new_segs[i_:j_ + 1]
                            if self.GATE_SPLIT_WIDE:
                                if not any(len(g.value) == 1 and _KANJI1_RE.match(g.value) for g in sub_):
                                    continue
                            elif not all(len(g.value) == 1 and _KANJI1_RE.match(g.value) for g in sub_):
                                continue
                            if self.GATE_SPLIT_ATTACH_OK and self.GATE_SPLIT_WIDE:
                                _bc = self._bun_classes()
                                if len(sub_[0].value) == 1 and _KANJI1_RE.match(sub_[0].value) and _bc.get(sub_[0].lid) == "V" and all(_bc.get(g.lid) == "A" for g in sub_[1:]):
                                    continue   # R-219: 動詞・形容詞の単漢字＋付属語だけ（着たい・来たい）は、辞書に1語で無くても止めない
                            kk_, vv_ = "".join(g.key for g in sub_), "".join(g.value for g in sub_)
                            if vv_ == kk_:
                                continue
                            if any(k == kk_ and _KANJI2_RE.match(v) and v != vv_ for k, v in base3_) and not any(n[0] == vv_ for n in self._lookup_nodes(kk_)):
                                split_ = vv_
                                break
                        if split_:
                            break
                except Exception:
                    split_ = None
                if split_:
                    self._pre_zenz_segments = None
                    self.last_align["result"] = "gated"
                    self.last_align["gate"] = "R-129 辞書にない単漢字の連続 %s" % split_
                    return self._make_output(consumed=False), False
            if "".join(s.value for s in new_segs) == prev_surf:
                self.last_align["result"] = "same"
                return self._make_output(consumed=False), False
            self._segments = new_segs
            self.last_align["result"] = "adopted"
            return self._make_output(consumed=False), True

    def apply_hint_keep_learned(self, zenz_text: str, pinned_map: Optional[Dict[str, str]] = None, gate: bool = True) -> Tuple[BackendOutput, bool]:
        """R-203: 履歴を持たない神経（shunti）の出力を重ねる。門をオンにして apply_zenz_hint を通し、
        さらに、格子の表示にあった「学習した語」（学習の減算がある（読み, 表記））が消えるなら、採用しない（格子のまま）。"""
        with self._lock:
            base = list(self._segments)
            old_gate = self.ZENZ_GATE
            self.ZENZ_GATE = bool(gate)
            try:
                out, ad = self.apply_zenz_hint(zenz_text, pinned_map=pinned_map)
            finally:
                self.ZENZ_GATE = old_gate
            if not ad:
                return out, False
            new = {(g.key, g.value) for g in self._segments}
            lost = [(g.key, g.value) for g in base
                    if ((g.key, g.value) not in new)
                    and (self._user_boost.get((g.key, g.value), 0) < 0 or (g.key, g.value) in self._ctx_boost)]
            if lost and self.KEEP_LEARNED_GUARD:
                self._segments = base
                self._pre_zenz_segments = None
                self._zenz_hint_text = ""
                try:
                    self.last_align["result"] = "learned_kept"
                except Exception:
                    pass
                return self._make_output(consumed=False), False
            return out, True

    def revert_zenz_hint(self) -> Optional[BackendOutput]:
        with self._lock:
            if not self._pre_zenz_segments:
                return None
            self._segments = list(self._pre_zenz_segments)
            self._pre_zenz_segments = None
            self._zenz_hint_text = ""
            return self._make_output(consumed=True)

    def set_light_cands(self, yomi: str, cands: List[str]) -> None:
        """軽量神経モデル（Setsuna / Diphylleia）が返した上位候補を保持する（変換候補窓のみで補完し、予測枠には混ぜない）。"""
        with self._lock:
            self._light_cands_yomi = _to_hiragana(yomi or "")
            self._light_cands = [c for c in (cands or [])[:5] if isinstance(c, str) and c]

    def _merge_light_cands(self, f: int, e: int) -> None:
        lc = getattr(self, "_light_cands", None)
        if not lc or not self._segments or f < 0 or e > len(self._segments) or f >= e:
            return
        unit_yomi = "".join(sg_.key for sg_ in self._segments[f:e])
        if not unit_yomi or unit_yomi != getattr(self, "_light_cands_yomi", ""):
            return
        cur = list(self._seg_cands)
        have = {c.value for c in cur}
        lid0 = self._segments[f].lid
        rid_last = self._segments[e - 1].rid
        extras = []
        for w in lc:
            if w in have:
                continue
            have.add(w)
            pth = [(unit_yomi, w, lid0, rid_last)] if self._ub is not None else None
            extras.append(Candidate(index=0, value=w, cand_id=0, key=unit_yomi, description="", lid=lid0, rid=rid_last, path=pth))
            if len(extras) >= 3:
                break
        if not extras:
            return
        shown = self._unit_surface()
        ins_at = next((i + 1 for i, c in enumerate(cur) if c.value == shown), 1)
        ins_at = min(ins_at, len(cur))
        merged = cur[:ins_at] + extras + cur[ins_at:]
        self._seg_cands = [
            Candidate(
                index=i_,
                value=c.value,
                cand_id=i_,
                key=c.key,
                description=c.description,
                lid=c.lid,
                rid=c.rid,
                path=getattr(c, "path", None),
            )
            for i_, c in enumerate(merged)
        ]

    def _refresh_focus_cands(self, pinned_word: Optional[str] = None) -> None:
        if not self._segments:
            self._seg_cands = []
            self._cand_focus = 0
            return
        self._focus_seg = max(0, min(len(self._segments) - 1, self._focus_seg))
        if self.bunsetsu_focus:
            self._focus_seg = self.bun_head_of(self._focus_seg)
        f, e = self.unit_range()
        prev_rid = self._segments[f - 1].rid if f > 0 else self._cur_bos_rid
        next_lid = self._segments[e].lid if (e < len(self._segments)) else 0
        self._ext_base = None   # R-116: 候補を作り直したら、続きの語の適用前の節の列は捨てる
        self._ub = [Segment(annotation=g.annotation, value=g.value, key=g.key, lid=g.lid, rid=g.rid, bhead=g.bhead) for g in self._segments] if self.bunsetsu_focus else None
        tail_yomi = "".join(sg_.key for sg_ in self._segments[f:])
        if self.bunsetsu_focus and e - f > 1:
            if getattr(self, "unit_unified", True) and self.kbest_cands:
                self._seg_cands = self._build_unit_candidates_uni(f, e, prev_rid, next_lid, pinned_word, tail_yomi)
            else:
                self._seg_cands = self._build_unit_candidates(f, e, prev_rid, next_lid, pinned_word, tail_yomi)
        else:
            self._seg_cands = self._build_candidates_for_segment(self._segments[f], prev_rid, next_lid, pinned_word=pinned_word, tail_yomi=tail_yomi)
        if self.bunsetsu_focus and self.kbest_cands and getattr(self, "verb_unit_cands", True):
            self._add_verb_paths(f, e, prev_rid, next_lid)
        if getattr(self, "_alt_readings", None) and self._ub is not None and len(self._segments) == 1 and f == 0:
            try:
                self._merge_alt_readings(prev_rid, next_lid)
            except Exception:
                pass
        try:
            self._merge_light_cands(f, e)
        except Exception:
            pass
        # 見えている表記が候補の何番目か。次に押すと、見えている表記は飛ばして、その次になる。
        shown = self._unit_surface()
        self._cand_focus = next((i for i, c in enumerate(self._seg_cands) if c.value == shown), 0)
        self._focus_orig = (self._focus_seg, shown)   # 焦点を置いたときの表記（Esc で、この節だけ、ここへ戻す）

    def _merge_alt_readings(self, prev_rid: int, next_lid: int) -> None:
        """再変換: 選択が1つの節のとき、別の読みの候補（読みの費用差を足した費用）を、いまの読みの候補と、費用の順に並べる。
        費用の決まりは、変換の候補と同じ（辞書の費用＋連接費用＋学習）。費用の分からない候補（固定・もしかして）は、もとの位置のまま。"""
        seg0 = self._segments[0]
        use_conn = self._conn_mat.ready

        def _scored(yomi: str, delta: int):
            out = {}
            for w, lid, rid, c in self._lookup_nodes(yomi, limit=45):
                cc = (self._conn_mat.cost(prev_rid, lid) + self._conn_mat.cost(rid, next_lid)) if use_conn else 0
                sc = c + cc + self._user_boost.get((yomi, w), 0) + (self._ctx_adj(w, lid, c) if self.ctx_kanji else 0) + delta
                if w not in out or sc < out[w][0]:
                    out[w] = (sc, lid, rid)
            return out

        main = _scored(seg0.key, 0)
        cur = list(self._seg_cands)
        have = {c.value for c in cur}
        known = []
        pos_unknown = {}
        for i_, c in enumerate(cur):
            if c.value in main and not getattr(c, "path", None):
                known.append((main[c.value][0], c))
            else:
                pos_unknown[i_] = c
        for yomi, delta in self._alt_readings:
            if not yomi or yomi == seg0.key:
                continue
            for w, (sc, lid, rid) in sorted(_scored(yomi, int(delta)).items(), key=lambda x: x[1][0])[:6]:
                if w in have:
                    continue
                have.add(w)
                known.append((sc, Candidate(index=0, value=w, cand_id=0, key=yomi, description="altyomi", lid=lid, rid=rid, path=[(yomi, w, lid, rid)])))
        known.sort(key=lambda x: x[0])
        total = len(cur) + (len(known) - sum(1 for c in cur if c.value in main and not getattr(c, "path", None)))
        final = []
        it = iter(c for _, c in known)
        for i_ in range(total):
            if i_ in pos_unknown:
                final.append(pos_unknown[i_])
            else:
                nx = next(it, None)
                if nx is not None:
                    final.append(nx)
        final.extend(it)
        final = final[:48]
        for i_, c_ in enumerate(final):
            c_.index = i_
            c_.cand_id = i_
        self._seg_cands = final

    @classmethod
    def _verb_tail_ids(cls):
        """動詞・形容詞のあとに付く付属語の品詞番号→（語の原形, ）と、自立語（動詞・形容詞）の品詞番号→活用形。名詞の接尾・非自立名詞は含めない。"""
        if getattr(cls, "_VT_IDS", None) is None:
            tail, form = {}, {}
            try:
                with open(os.path.join(BASE_DIR, "overlay", "mozc_id.def"), "r", encoding="utf-8") as f:
                    for ln in f:
                        a = ln.rstrip("\r\n").split(" ", 1)
                        if len(a) != 2 or not a[0].isdigit():
                            continue
                        pos = a[1].split(",")
                        p0 = pos[0]
                        p1 = pos[1] if len(pos) > 1 else ""
                        if p0 in ("助詞", "助動詞") or (p0 in ("動詞", "形容詞") and p1 == "非自立"):
                            tail[int(a[0])] = pos[6] if len(pos) > 6 else ""
                        elif p0 in ("動詞", "形容詞") and p1 == "自立":
                            form[int(a[0])] = (pos[5] if len(pos) > 5 else "") + "/" + (pos[4] if len(pos) > 4 else "")
            except OSError:
                pass
            cls._VT_IDS = (tail, form)
        return cls._VT_IDS

    _FORM_NEED = {"たい": ("連用形",), "ます": ("連用形",), "ながら": ("連用形",), "そう": ("連用形", "語幹"), "つつ": ("連用形",), "たがる": ("連用形",), "ない": ("未然",), "れる": ("未然",), "られる": ("未然",), "せる": ("未然",), "させる": ("未然",), "ぬ": ("未然",), "ず": ("未然",), "て": ("連用タ接続", "連用形"), "た": ("連用タ接続", "連用形"), "で": ("連用タ接続", "連用形")}

    def _verb_unit_paths(self, key: str, prev_rid: int, next_lid: int, limit: int = 3, head_limit: int = 60):
        """文節 key（仮名）を「動詞・形容詞の自立語（漢字の表記）＋付属語（助動詞・助詞・補助動詞）」で組む道。動詞ごとに一番安い1つ、費用順に limit 個。
        名詞＋接尾などの新しい組み合わせは足さない（語の登録なし。辞書の語と連接費用だけ）。返り値: [(費用, [(読み, 表記, lid, rid), …])]"""
        if len(key) < 2 or any("\u3400" <= ch <= "\u9fff" for ch in key):
            return []
        cls = self._bun_classes()
        vt, vform = self._verb_tail_ids()
        use_conn = self._conn_mat.ready
        cc = self._conn_mat.cost
        res = {}
        n = len(key)
        for i in range(1, n):
            head, tail = key[:i], key[i:]
            if tail[0] in SMALL_KANA:
                continue
            heads = {}
            for (w, lid, rid, c) in self._lookup_nodes(head, limit=head_limit):
                if cls.get(lid) != "V" or w == head or not any("\u3400" <= ch <= "\u9fff" for ch in w):
                    continue
                if all("\u3400" <= ch <= "\u9fff" for ch in w):   # 漢字だけの語幹は、一段・カ変・サ変だけ（着・来・見 など。五段は送り仮名がつく）
                    if not any(k in vform.get(lid, "").split("/")[-1] for k in ("一段", "カ変", "サ変")):
                        continue
                else:
                    kt = ""
                    for ch in reversed(w):
                        if "\u3400" <= ch <= "\u9fff":
                            break
                        kt = ch + kt
                    if not head.endswith(kt):
                        continue
                tc = c + self._user_boost.get((head, w), 0) + (cc(prev_rid, lid) if use_conn else 0)
                hk = (w, vform.get(lid, "").split("/")[0])   # 活用形が違うものは別（着 の未然形と連用形）
                if hk not in heads or tc < heads[hk][0]:
                    heads[hk] = (tc, lid, rid)
            for (w, _hf), (hc, hl, hr) in heads.items():
                # 付属語だけで tail を覆う最安の道
                best = {0: (0, hr, [])}
                for j in range(1, len(tail) + 1):
                    cand = None
                    for k in range(0, j):
                        if k not in best or (j < len(tail) and tail[j] in SMALL_KANA):
                            continue
                        sub = tail[k:j]
                        if sub[0] in SMALL_KANA:
                            continue
                        bc, brid, bp = best[k]
                        for (w2, lid2, rid2, c2) in self._lookup_nodes(sub, limit=12):
                            if lid2 not in vt or w2 != sub:   # 付属語は、仮名の表記のもの（無い・為る などの漢字書きは除く）
                                continue
                            if k == 0:   # 動詞の活用形と、続く付属語の取り合わせ（たい←連用形、ない←未然形 など）
                                need = self._FORM_NEED.get(vt.get(lid2, ""), ("基本形", "仮定形"))
                                if need and not any(vform.get(hl, "").split("/")[0].startswith(nd) for nd in need):
                                    continue
                            tcost = bc + c2 + (cc(brid, lid2) if use_conn else 0)
                            if cand is None or tcost < cand[0]:
                                cand = (tcost, rid2, bp + [(sub, w2, lid2, rid2)])
                    if cand is not None:
                        best[j] = cand
                if len(tail) in best:
                    tcost, lastr, tp = best[len(tail)]
                    total = hc + tcost + (cc(lastr, next_lid) if (use_conn and next_lid) else 0)
                    path = [(head, w, hl, hr)] + tp
                    if w not in res or total < res[w][0]:
                        res[w] = (total, path)
        return sorted(res.values(), key=lambda x: x[0])[:limit]

    def _add_verb_paths(self, f: int, e: int, prev_rid: int, next_lid: int) -> None:
        """1語の文節の候補に、動詞＋付属語の道（きたい → 着たい・来たい）を、現在の候補の直後に足す。"""
        try:
            key = "".join(g.key for g in self._segments[f:e])
            have = {c.value for c in self._seg_cands}
            add = []
            paths = self._verb_unit_paths(key, prev_rid, next_lid)
            top3 = {c.value for c in self._seg_cands[:3]}
            if paths and "".join(x[1] for x in paths[0][1]) in top3:
                return   # 一番安い動詞の道が、すでに上位に出ている
            for _c, pp in paths:
                val = "".join(x[1] for x in pp)
                if val in have:
                    continue
                have.add(val)
                c = Candidate(index=0, value=val, cand_id=0, key=key, description="", lid=pp[0][2], rid=pp[-1][3])
                c.path = [tuple(x) for x in pp]
                add.append(c)
            if add:
                self._seg_cands = self._seg_cands[:1] + add + self._seg_cands[1:]
                for i, c in enumerate(self._seg_cands):
                    c.index = i
                    c.cand_id = i
        except Exception:
            pass

    def _build_unit_candidates_uni(self, f: int, e: int, prev_rid: int, next_lid: int, pinned_word: Optional[str], tail_yomi: str) -> List[Candidate]:
        """2語以上の文節の候補を、出どころで分けず、同じ費用（語の費用＋接続費用＋学習の加減）で一列に並べる（Mozc の candidate_filter の考えを借りた。コードは写さない）。
        先頭は、いま見えている表記。つづいて、格子の道（単漢字＋付属語も、2語の道も、動詞の道も同じ式）を費用の低い順に。同じ表記は安い方1つ。
        付属語の部分が、いま見えている表記と同じなら、そのまま残す。違うときは、費用の差・接続費用の差がそれぞれの境を超えるものを出さない。
        格子に費用の無い形（仮名・片仮名などの変形）と、続きの長い語・もしかして候補は、最後に足す（候補が消えない）。"""
        segs = self._segments[f:e]
        key = "".join(g.key for g in segs)
        cands: List[Candidate] = []
        seen = set()

        def add(val, lid, rid, path, desc=""):
            if not val or val in seen:
                return
            seen.add(val)
            c = Candidate(index=len(cands), value=val, cand_id=len(cands), key=key, description=desc, lid=lid, rid=rid)
            c.path = path
            cands.append(c)

        cur_path = [(g.key, g.value, g.lid, g.rid) for g in segs]
        rest_val = "".join(g.value for g in segs[1:])
        add("".join(g.value for g in segs), segs[0].lid, segs[-1].rid, cur_path)
        if pinned_word:
            add(pinned_word + rest_val, DEFAULT_PROPER_ID, segs[-1].rid, [(segs[0].key, pinned_word, DEFAULT_PROPER_ID, DEFAULT_PROPER_ID)] + cur_path[1:], "固定")
        use_conn = self._conn_mat.ready
        cc = self._conn_mat.cost

        def struct(pp):
            if not use_conn:
                return 0
            t = cc(prev_rid, pp[0][2]) if prev_rid else 0
            for i in range(1, len(pp)):
                t += cc(pp[i - 1][3], pp[i][2])
            if next_lid:
                t += cc(pp[-1][3], next_lid)
            return t

        try:
            paths = self._kbest_unit(key, prev_rid, next_lid, k=self.ucand_k, per_sub=self.ucand_per)
        except Exception:
            paths = []
        if paths:
            b_cost = paths[0][0]
            b_struct = min(struct(pp) for _c, pp in paths[:1])
            for tc, pp in paths:
                val = "".join(x[1] for x in pp)
                tail = "".join(x[1] for x in pp[1:])
                if tail != rest_val:
                    if tc - b_cost > self.ucand_cost_gap or struct(pp) - b_struct > self.ucand_struct_gap:
                        continue
                add(val, pp[0][2], pp[-1][3], [tuple(x) for x in pp])
        head = segs[0]
        rest_path = cur_path[1:]
        legacy = self._build_candidates_for_segment(head, prev_rid, segs[1].lid, pinned_word=None, tail_yomi=tail_yomi)
        extra = []
        for c in legacy:
            if len(c.key) == len(head.key) and c.key == head.key:
                add(c.value + rest_val, c.lid, segs[-1].rid, [(head.key, c.value, c.lid, c.rid)] + rest_path)
            else:
                extra.append(c)
        for c in extra:
            if c.value in seen:
                continue
            seen.add(c.value)
            c.index = len(cands)
            c.cand_id = len(cands)
            cands.append(c)
        return cands

    def _build_unit_candidates(self, f: int, e: int, prev_rid: int, next_lid: int, pinned_word: Optional[str], tail_yomi: str) -> List[Candidate]:
        """写し: 2語以上の文節の候補。表記は文節全体（付属語つき）。現在の文節 → 格子の上位の道 → 先頭の語だけを替えた1語の候補（付属語はそのまま）→ 仮名の形。"""
        segs = self._segments[f:e]
        key = "".join(g.key for g in segs)
        cands: List[Candidate] = []
        seen = set()

        def add(val, lid, rid, path, desc=""):
            if not val or val in seen:
                return
            seen.add(val)
            c = Candidate(index=len(cands), value=val, cand_id=len(cands), key=key, description=desc, lid=lid, rid=rid)
            c.path = path
            cands.append(c)

        cur_path = [(g.key, g.value, g.lid, g.rid) for g in segs]
        add("".join(g.value for g in segs), segs[0].lid, segs[-1].rid, cur_path)
        if pinned_word:
            add(pinned_word + "".join(g.value for g in segs[1:]), DEFAULT_PROPER_ID, segs[-1].rid, [(segs[0].key, pinned_word, DEFAULT_PROPER_ID, DEFAULT_PROPER_ID)] + cur_path[1:], "固定")
        head = segs[0]
        rest_path = cur_path[1:]
        rest_val = "".join(g.value for g in segs[1:])
        legacy = self._build_candidates_for_segment(head, prev_rid, segs[1].lid, pinned_word=None, tail_yomi=tail_yomi)
        extra = []
        for c in legacy:
            if len(c.key) == len(head.key) and c.key == head.key:
                add(c.value + rest_val, c.lid, segs[-1].rid, [(head.key, c.value, c.lid, c.rid)] + rest_path)
            else:
                extra.append(c)
        if self.kbest_cands:   # 格子の上位の道は、先頭の語だけを替えた1語の候補（単漢字＋付属語）の後ろに置く（前に出ていた候補を押し出さない）
            try:
                _cls = self._bun_classes()
                for _c, pp in self._kbest_unit(key, prev_rid, next_lid):
                    if getattr(self, "kbest_keep_tail", True) and any(_cls.get(x[2]) == "A" and x[1] != x[0] for x in pp[1:]):
                        continue   # 付属語（助詞・助動詞など。品詞で決める）は、打った読みのまま保つ（を→ヲ・小・緒 のような化けた候補を作らない）
                    add("".join(x[1] for x in pp), pp[0][2], pp[-1][3], [tuple(x) for x in pp])
            except Exception:
                pass
        for c in extra:   # 続きの長い語・もしかして候補は、そのまま残す（従来の入り方で適用される）
            if c.value in seen:
                continue
            seen.add(c.value)
            c.index = len(cands)
            c.cand_id = len(cands)
            cands.append(c)
        return cands

    def restore_focus_original(self) -> bool:
        """焦点の節の候補の巡回だけを取り消す（焦点を置いたときの表記へ戻す。ほかの節には触れない）。戻したら True。"""
        with self._lock:
            o = getattr(self, "_focus_orig", None)
            if not self._in_conv or not o or o[0] != self._focus_seg or not (0 <= self._focus_seg < len(self._segments)):
                return False
            if self._unit_surface() == o[1]:
                return False
            i = next((k for k, c in enumerate(self._seg_cands) if c.value == o[1]), None)
            if i is None:
                return False
            self._cand_focus = i
            self._apply_focused_cand()
            return True

    def _apply_focused_cand(self) -> None:
        if 0 <= self._focus_seg < len(self._segments) and 0 <= self._cand_focus < len(self._seg_cands):
            c = self._seg_cands[self._cand_focus]
            f = self._focus_seg
            ub = getattr(self, "_ub", None)
            if ub is not None:
                self._segments = [Segment(annotation=g.annotation, value=g.value, key=g.key, lid=g.lid, rid=g.rid, bhead=g.bhead) for g in ub]
                self._ext_base = None
                pth = getattr(c, "path", None)
                if pth and getattr(c, "description", "") == "altyomi" and f == 0:
                    # 再変換: 別の読みの候補（選択全体が1つの節のときだけ作る）。節をその読みに置き換える
                    self._segments = [Segment(annotation=SEG_UNDERLINE, value=w_, key=k_, lid=l_, rid=r_, bhead=True) for (k_, w_, l_, r_) in pth]
                    self._focus_seg = 0
                    return
                if pth:
                    acc, j = 0, f
                    while j < len(self._segments) and acc < len(c.key):
                        acc += len(self._segments[j].key)
                        j += 1
                    if acc == len(c.key):
                        news = [Segment(annotation=SEG_UNDERLINE, value=w_, key=k_, lid=l_, rid=r_, bhead=(i_ == 0)) for i_, (k_, w_, l_, r_) in enumerate(pth)]
                        self._segments = self._segments[:f] + news + self._segments[j:]
                        self._focus_seg = f
                    return
            base = getattr(self, "_ext_base", None)
            cur_key = self._segments[f].key
            if base is not None and f < len(base):
                cur_key_base = base[f].key
            else:
                cur_key_base = cur_key
            if base is None and len(c.key) > len(cur_key) and c.key.startswith(cur_key):
                # R-116: 続きの語（節をまたぐ）を選んだ。適用前の節の列を取っておく（別の候補に戻すとき、復元する）
                self._ext_base = base = [Segment(annotation=s_.annotation, value=s_.value, key=s_.key, lid=s_.lid, rid=s_.rid, bhead=s_.bhead) for s_ in self._segments]
                cur_key_base = base[f].key
            if base is not None and len(c.key) > len(cur_key_base) and "".join(s_.key for s_ in base[f:]).startswith(c.key):
                tail = "".join(s_.key for s_ in base[f:])
                new_seg = Segment(annotation=base[f].annotation, value=c.value, key=c.key, lid=c.lid, rid=c.rid, bhead=base[f].bhead)
                rest = tail[len(c.key):]
                suffix = self._viterbi_decode(rest, bos_rid=c.rid) if rest else []
                self._segments = [Segment(annotation=s_.annotation, value=s_.value, key=s_.key, lid=s_.lid, rid=s_.rid, bhead=s_.bhead) for s_ in base[:f]] + [new_seg] + suffix
                self._focus_seg = f
                return
            if base is not None:
                # 続きの語から、ふつうの候補へ戻る: 節の列を、適用前に戻す
                self._segments = [Segment(annotation=s_.annotation, value=s_.value, key=s_.key, lid=s_.lid, rid=s_.rid, bhead=s_.bhead) for s_ in base]
                self._ext_base = None
            sg = self._segments[self._focus_seg]
            sg.value, sg.lid, sg.rid = c.value, c.lid, c.rid

    def start_or_next_conversion(self, skip_trailing_particle: bool = True, pinned_map: Optional[Dict[str, str]] = None, focus_index: Optional[int] = None, advance: bool = True) -> BackendOutput:
        """変換の開始（最初の焦点を決めて、第二候補にする）、または、変換中の、次の候補。
        最初の焦点は、呼び出し側（脳）が決める（focus_index。最後の読点より後ろの、最も左の自動の節）。与えられなければ、左端。
        （skip_trailing_particle は、互換のために残した引数で、使わない。旧: 末尾の助詞1字を飛ばす。2026-12-02 に廃止）"""
        with self._lock:
            if not self._segments:
                return self._make_output(consumed=False)
            if not self._in_conv:
                self._reconv_skip = None
                self._resize_snap = None
                self._in_conv = True
                self._focus_seg = focus_index if (focus_index is not None and 0 <= focus_index < len(self._segments)) else 0
                pw = pinned_map.get(self._segments[self._focus_seg].key) if pinned_map else None
                self._refresh_focus_cands(pinned_word=pw)
                if advance and len(self._seg_cands) >= 2:   # advance=False: 焦点を置くだけ（表記は変えない。次の押下で、次の候補になる）
                    self._cand_focus = (self._cand_focus + 1) % len(self._seg_cands)   # 見えている表記の、次の候補
                    self._apply_focused_cand()
            else:
                if self._seg_cands:
                    self._cand_focus = (self._cand_focus + 1) % len(self._seg_cands)
                    _sk = getattr(self, "_reconv_skip", None)
                    if _sk and len(self._seg_cands) >= 2 and self._seg_cands[self._cand_focus].value == _sk:
                        self._cand_focus = (self._cand_focus + 1) % len(self._seg_cands)   # R-128: 再変換の選択した文字は、巡回で飛ばす
                    self._apply_focused_cand()
            return self._make_output(consumed=True)

    def start_reconversion(self, sel_text: str, pinned_map: Optional[Dict[str, str]] = None, focus_index: Optional[int] = None) -> BackendOutput:
        """R-128（2026-12-10、旦那様「第2案」）: 再変換の最初の候補。選択した文字を「いまの表記」として扱い、それ以外の候補を順に出す。
        選択した文字が、格子の1位の表記と同じなら、今までどおり第二候補から。違うなら、選択した文字を除いた最初の候補から（格子の1位は飛ばさない）。
        選択した文字が、焦点の節の候補にあれば、巡回でも、その候補は飛ばす。"""
        with self._lock:
            if not self._segments:
                return self._make_output(consumed=False)
            self._in_conv = True
            self._focus_seg = focus_index if (focus_index is not None and 0 <= focus_index < len(self._segments)) else 0
            pw = pinned_map.get(self._segments[self._focus_seg].key) if pinned_map else None
            self._refresh_focus_cands(pinned_word=pw)
            joined = "".join(sg.value for sg in self._segments)
            self._reconv_skip = sel_text if sel_text else None
            if len(self._seg_cands) >= 2:
                if joined == sel_text or not sel_text:
                    self._cand_focus = (self._cand_focus + 1) % len(self._seg_cands)   # 格子の1位が選択した文字と同じ: 次の候補から（従来どおり）
                else:
                    idx = next((i for i, c in enumerate(self._seg_cands) if c.value != sel_text), 0)
                    self._cand_focus = idx   # 選択した文字を除いた最初の候補（格子の1位を飛ばさない）
                if self._segments[self._focus_seg].value != self._seg_cands[self._cand_focus].value:
                    self._apply_focused_cand()
                if any(c.value == sel_text for c in self._seg_cands):
                    self._focus_orig = (self._focus_seg, sel_text)   # Esc は、選択した文字へ戻す
            return self._make_output(consumed=True)

    def focus_segment(self, idx: int) -> None:
        """変換中に、焦点の節だけを移す（表記は変えない）。"""
        with self._lock:
            if self._in_conv and self._segments:
                self._resize_snap = None
                self._focus_seg = max(0, min(len(self._segments) - 1, idx))
                self._refresh_focus_cands()

    # ---------- 写し: 文節の単位（Mozc の id.def の品詞だけで切る） ----------
    @staticmethod
    def _is_bracket_text(t: str) -> bool:
        """括弧だけの文字列か（Unicode の分類で決める。開き・閉じ・引用の括弧。語や括弧の登録表は持たない）。"""
        return bool(t) and all(unicodedata.category(c) in ("Ps", "Pe", "Pi", "Pf") for c in t)

    @staticmethod
    def _is_punct_text(t: str) -> bool:
        return bool(t) and all(unicodedata.category(c) in ("Po", "Pd", "Ps", "Pe", "Pi", "Pf") for c in t)

    def is_bracket_seg(self, i: int) -> bool:
        if not (0 <= i < len(self._segments)):
            return False
        sg = self._segments[i]
        return self._is_bracket_text(sg.key) or self._is_bracket_text(sg.value)

    def _seg_head(self, i: int) -> bool:
        sg = self._segments[i]
        if getattr(self, "bracket_alone", True):   # 括弧は、それだけで独立した文節（前後の語にくっつけない）
            if self.is_bracket_seg(i) or (i > 0 and self.is_bracket_seg(i - 1)) or self._is_punct_text(sg.key):
                return True   # 括弧・句読点・記号は、前の語にくっつけない（変換の対象は語だけ）
        if sg.bhead is not None:
            return sg.bhead
        if i == 0:
            return True
        cls = self._bun_classes()
        if cls.get(sg.lid) == "A":
            return False
        if cls.get(self._segments[i - 1].rid) == "P":
            return False
        return True

    def bun_end(self, i: int) -> int:
        """節 i から始まる文節の終わり（含まない添字）。"""
        n = len(self._segments)
        j = i + 1
        while j < n and not self._seg_head(j):
            j += 1
        return j

    def bun_head_of(self, i: int) -> int:
        i = max(0, min(len(self._segments) - 1, i))
        while i > 0 and not self._seg_head(i):
            i -= 1
        return i

    def unit_range(self) -> Tuple[int, int]:
        f = self._focus_seg
        if self.bunsetsu_focus and self._segments:
            f = self.bun_head_of(f)
            return f, self.bun_end(f)
        return f, f + 1

    def bun_target(self, delta: int) -> Optional[int]:
        """左右の移動の行き先（文節の先頭の節の添字）。端は None。"""
        if not self._segments:
            return None
        f, e = self.unit_range()
        if getattr(self, "bracket_alone", True):   # 括弧だけの文節は飛ばして、中の文節へ入る
            if delta > 0:
                while e < len(self._segments) and self.is_bracket_seg(e):
                    e += 1
                return e if e < len(self._segments) else None
            t = f - 1
            while t >= 0 and self.is_bracket_seg(self.bun_head_of(t)):
                t = self.bun_head_of(t) - 1
            return self.bun_head_of(t) if t >= 0 else None
        if delta > 0:
            return e if e < len(self._segments) else None
        return self.bun_head_of(f - 1) if f > 0 else None

    def _unit_surface(self) -> str:
        f, e = self.unit_range()
        return "".join(g.value for g in self._segments[f:e])

    def prewarm_kbest(self, yomi: str, per_sub: int = 8) -> None:
        """変換キーの前に、k-best が引く辞書の部分読みを、背景で温めておく（初回の変換キーが数十ms遅れるのを避ける。候補は変えない）。"""
        if not (getattr(self, "kbest_cands", False) and yomi) or len(yomi) > 16 or getattr(self, "_kb_warm_busy", False):
            return
        self._kb_warm_busy = True

        def _run():
            try:
                n = len(yomi)
                for j in range(1, n + 1):
                    for i in range(max(0, j - 18), j):
                        if getattr(self, "_kb_warm_stop", False):
                            return
                        self._lookup_nodes(yomi[i:j], limit=per_sub)
            except Exception:
                pass
            finally:
                self._kb_warm_busy = False
        import threading as _th
        _th.Thread(target=_run, daemon=True).start()

    def _kbest_unit(self, key: str, prev_rid: int, next_lid: int, k: int = 8, per_sub: int = 8) -> List[Tuple[int, tuple]]:
        """写し（Mozc の nbest に倣う）: 読み key の全体を、格子の道で上位 k 本。内側の切れ目は作らない（2つ目以降の語は、付属語か、接頭詞の次）。
        返り値: [(費用, ((読み, 表記, lid, rid), …))] 費用の低い順。"""
        n = len(key)
        if n == 0 or n > 16:
            return []
        cls = self._bun_classes()
        use_conn = self._conn_mat.ready
        cc = self._conn_mat.cost
        cache: Dict[Tuple[int, int], list] = {}

        def nodes(i: int, j: int):
            t = cache.get((i, j))
            if t is None:
                sub = key[i:j]
                t = [(w, lid, rid, c + self._user_boost.get((sub, w), 0)) for (w, lid, rid, c) in self._lookup_nodes(sub, limit=per_sub)]
                cache[(i, j)] = t
            return t

        best: List[list] = [[] for _ in range(n + 1)]
        best[0] = [(0, ())]
        for j in range(1, n + 1):
            cand = []
            for i in range(max(0, j - 18), j):
                if not best[i]:
                    continue
                if j < n and key[j] in SMALL_KANA:
                    continue
                if key[i] in SMALL_KANA and i > 0:
                    continue
                ns = nodes(i, j)
                if not ns:
                    continue
                for pc, pp in best[i]:
                    prid = pp[-1][3] if pp else prev_rid
                    for (w, lid, rid, c) in ns:
                        if pp and cls.get(lid) != "A" and cls.get(prid) != "P":
                            continue   # 文節の内側に切れ目を作らない
                        tc = pc + c + (cc(prid, lid) if use_conn else 0)
                        cand.append((tc, pp + ((key[i:j], w, lid, rid),)))
            cand.sort(key=lambda x: x[0])
            seen_ = set()
            keep = []
            for tc, pp in cand:
                kk = ("".join(x[1] for x in pp), pp[-1][3])
                if kk in seen_:
                    continue
                seen_.add(kk)
                keep.append((tc, pp))
                if len(keep) >= k:
                    break
            best[j] = keep
        res = []
        for tc, pp in best[n]:
            res.append((tc + (cc(pp[-1][3], next_lid) if (use_conn and next_lid) else 0), pp))
        res.sort(key=lambda x: x[0])
        return res

    def _snap_len(self, tail: str, cur: int, new: int, delta: int) -> int:
        """縮め伸ばしで、ゃゅょ・小書き・っ・ー を、前の字から離さない。縮められないときは cur を返す（変えない）。"""
        if not self.resize_kana_unit:
            return new
        n = len(tail)
        if delta < 0:
            while new >= 1 and new < n and tail[new] in self._SMALL_TAIL:
                new -= 1
            return new if new >= 1 else cur
        while new < n and tail[new] in self._SMALL_TAIL:
            new += 1
        return new

    def boost_snapshot(self, yomi: str, word: str, left: str = ""):
        y = _to_hiragana(yomi.strip())
        w = word.strip()
        with self._lock:
            lk = _to_hiragana(left.strip())[-4:] if (left and self.learn_ctx) else ""
            if lk:
                return ("c", y, w, lk, self._ctx_boost.get((y, w), {}).get(lk))
            return ("u", y, w, "", self._user_boost.get((y, w)))

    def boost_restore(self, snap) -> None:
        kind, y, w, lk, prev = snap
        with self._lock:
            if kind == "c":
                d = self._ctx_boost.setdefault((y, w), {})
                if prev is None:
                    d.pop(lk, None)
                else:
                    d[lk] = prev
                if not d:
                    self._ctx_boost.pop((y, w), None)
            else:
                if prev is None:
                    self._user_boost.pop((y, w), None)
                else:
                    self._user_boost[(y, w)] = prev

    def _take_resize_snap(self, idx: int) -> None:
        keys = "".join(g.key for g in self._segments)
        sn = self._resize_snap
        if sn is None or sn[0] != idx or sn[1] != keys:
            self._resize_snap = (idx, keys, [Segment(annotation=g.annotation, value=g.value, key=g.key, lid=g.lid, rid=g.rid, bhead=g.bhead) for g in self._segments])

    def restore_resize(self) -> bool:
        """直した幅（伸び縮み）を、この節に焦点を置いたときの区切りへ戻す。戻したら True。"""
        with self._lock:
            sn = self._resize_snap
            if not sn or not self._in_conv:
                return False
            idx, keys, segs = sn
            if self._focus_seg != idx or "".join(g.key for g in self._segments) != keys:
                return False
            self._segments = [Segment(annotation=g.annotation, value=g.value, key=g.key, lid=g.lid, rid=g.rid, bhead=g.bhead) for g in segs]
            self._resize_snap = None
            self._ext_base = None
            self._refresh_focus_cands()
            return True

    def _resize_unit(self, delta: int) -> BackendOutput:
        idx = self.bun_head_of(self._focus_seg)
        end = self.bun_end(idx)
        prefix = self._segments[:idx]
        tail = "".join(s_.key for s_ in self._segments[idx:])
        cur_len = sum(len(s_.key) for s_ in self._segments[idx:end])
        new_len = max(1, min(len(tail), cur_len + delta))
        new_len = self._snap_len(tail, cur_len, new_len, delta)
        if new_len == cur_len:
            return self._make_output(consumed=True)
        self._take_resize_snap(idx)
        new_key, rem = tail[:new_len], tail[new_len:]
        prev_rid = prefix[-1].rid if prefix else self._cur_bos_rid
        poff = sum(len(g.key) for g in prefix)
        piece = self._viterbi_decode(new_key, bos_rid=prev_rid, pin_offset=poff)
        for k_, g in enumerate(piece):
            g.bhead = (k_ == 0)
        suffix = self._viterbi_decode(rem, bos_rid=piece[-1].rid, pin_offset=poff + new_len) if rem else []
        if suffix:
            suffix[0].bhead = True
        self._segments = prefix + piece + suffix
        self._focus_seg = idx
        self._refresh_focus_cands()
        return self._make_output(consumed=True)

    def resize_focus_segment(self, delta: int) -> BackendOutput:
        with self._lock:
            if not self._segments:
                return self._make_output(consumed=False)
            if not self._in_conv:
                self._in_conv = True
                self._focus_seg = len(self._segments) - 1
            if self.bunsetsu_focus:
                return self._resize_unit(delta)
            idx = self._focus_seg
            prefix_segs = self._segments[:idx]
            tail_yomi = "".join(s.key for s in self._segments[idx:])
            cur_len = len(self._segments[idx].key)
            new_len = max(1, min(len(tail_yomi), cur_len + delta))
            new_len = self._snap_len(tail_yomi, cur_len, new_len, delta)
            if new_len == cur_len:
                return self._make_output(consumed=True)
            self._take_resize_snap(idx)
            new_key = tail_yomi[:new_len]
            rem_yomi = tail_yomi[new_len:]
            prev_rid = prefix_segs[-1].rid if prefix_segs else self._cur_bos_rid
            cand_nodes = self._lookup_nodes(new_key, limit=8)
            if cand_nodes:
                best_n = min(cand_nodes, key=lambda nd: nd[3] + (self._conn_mat.cost(prev_rid, nd[1]) if self._conn_mat.ready else 0))
                new_seg = Segment(annotation=SEG_HIGHLIGHT, value=best_n[0], key=new_key, lid=best_n[1], rid=best_n[2])
            else:
                new_seg = Segment(annotation=SEG_HIGHLIGHT, value=new_key, key=new_key, lid=DEFAULT_NOUN_ID, rid=DEFAULT_NOUN_ID)
            # 固定した語（変換キーで選んだ語）は、右側の読みを組み直しても、動かさない（固定の位置は全体の読みでの位置なので、ずらして渡す）
            pin_off = sum(len(sg_.key) for sg_ in prefix_segs) + new_len
            suffix_segs = self._viterbi_decode(rem_yomi, bos_rid=new_seg.rid, pin_offset=pin_off) if rem_yomi else []
            self._segments = prefix_segs + [new_seg] + suffix_segs
            self._focus_seg = idx
            self._refresh_focus_cands()
            return self._make_output(consumed=True)

    def transform_case(self, mode: str) -> BackendOutput:
        with self._lock:
            if not self._segments:
                return self._make_output(consumed=False)
            targets = [self._segments[self._focus_seg]] if self._in_conv else self._segments
            for sg in targets:
                k = sg.key or sg.value
                if mode == "f6": sg.value = _to_hiragana(k)
                elif mode == "f7": sg.value = hira_to_kata(k)
                elif mode == "f8": sg.value = to_hankata(k)
                elif mode == "f9": sg.value = ascii_to_zenkaku(k)
                elif mode == "f10": sg.value = k
            return self._make_output(consumed=True)

    def set_ime_open(self, is_open: bool) -> Optional[BackendOutput]:
        with self._lock:
            self._ime_open = bool(is_open)
            return self._make_output(consumed=True)

    def choose_candidate(self, cand_id: int) -> None:
        """v11: 候補を選んで焦点の節に当てるだけ。確定（submit）はしない。"""
        with self._lock:
            if self._in_conv and 0 <= cand_id < len(self._seg_cands):
                self._cand_focus = cand_id
                self._apply_focused_cand()

    def submit(self) -> Optional[BackendOutput]:
        with self._lock:
            val = "".join(s.value for s in self._segments)
            key = "".join(s.key for s in self._segments)
            last_rid = self._segments[-1].rid if self._segments else 0
            if self._in_conv and 0 <= self._focus_seg < len(self._segments):
                sg = self._segments[self._focus_seg]
                self.boost_user_word(sg.key, sg.value, delta=-600, left="".join(g.key for g in self._segments[:self._focus_seg]))
            self._cur_yomi = ""
            self._segments = []
            self._in_conv = False
            self._seg_cands = []
            self._cand_focus = 0
            self._zenz_hint_text = ""
            self._pre_zenz_segments = None
            return self._make_output(consumed=True, result_value=val, result_key=key, result_rid=last_rid)

    def reset_context(self) -> Optional[BackendOutput]:
        with self._lock:
            self._cur_yomi = ""
            self._cur_bos_rid = 0
            self._segments = []
            self._in_conv = False
            self._focus_seg = 0
            self._seg_cands = []
            self._cand_focus = 0
            self._zenz_hint_text = ""
            self._pre_zenz_segments = None
            return self._make_output(consumed=True)

    def undo(self, preceding_text: Optional[str] = None, following_text: Optional[str] = None) -> Optional[BackendOutput]:
        return self._make_output(consumed=False)

    def select_candidate(self, cand_id: int, preceding_text: Optional[str] = None, following_text: Optional[str] = None) -> Optional[BackendOutput]:
        with self._lock:
            if self._in_conv and 0 <= cand_id < len(self._seg_cands):
                self._cand_focus = cand_id
                self._apply_focused_cand()
            return self.submit()

    def delete_candidate_history(self, cand_id: int, preceding_text: Optional[str] = None, following_text: Optional[str] = None) -> Optional[BackendOutput]:
        with self._lock:
            if self._in_conv and 0 <= cand_id < len(self._seg_cands):
                c = self._seg_cands[cand_id]
                self._user_boost.pop((c.key, c.value), None)
                self._ctx_boost.pop((c.key, c.value), None)   # R-174
                self._refresh_focus_cands()
            return self._make_output(consumed=True)

    def convert_page(self, next_page: bool, preceding_text: Optional[str] = None, following_text: Optional[str] = None) -> Optional[BackendOutput]:
        with self._lock:
            if not self._in_conv or not self._seg_cands:
                return self._make_output(consumed=False)
            n = len(self._seg_cands)
            cur_p = self._cand_focus // PAGE_SIZE
            tot_p = max(1, (n + PAGE_SIZE - 1) // PAGE_SIZE)
            nxt_p = (cur_p + 1) % tot_p if next_page else (cur_p - 1) % tot_p
            self._cand_focus = min(n - 1, nxt_p * PAGE_SIZE)
            self._apply_focused_cand()
            return self._make_output(consumed=True)

    def send_char(self, ch: str, preceding_text: Optional[str] = None, following_text: Optional[str] = None, key_string: Optional[str] = None) -> Optional[BackendOutput]:
        add = key_string if key_string is not None else ch
        return self.convert_yomi(self._cur_yomi + add, bos_rid=self._cur_bos_rid)

    def send_special(self, action: str, preceding_text: Optional[str] = None, following_text: Optional[str] = None, follow_live: bool = False) -> Optional[BackendOutput]:
        with self._lock:
            if action == "henkan": return self.start_or_next_conversion(skip_trailing_particle=True)
            if action == "down": return self.start_or_next_conversion(skip_trailing_particle=False)
            if action == "up":
                if self._in_conv and self._seg_cands:
                    self._cand_focus = (self._cand_focus - 1) % len(self._seg_cands)
                    self._apply_focused_cand()
                    return self._make_output(consumed=True)
                return self._make_output(consumed=False)
            if action == "left":
                if self._in_conv and self._segments:
                    self._focus_seg = max(0, self._focus_seg - 1)
                    self._refresh_focus_cands()
                    return self._make_output(consumed=True)
                return self._make_output(consumed=False)
            if action == "right":
                if self._in_conv and self._segments:
                    self._focus_seg = min(len(self._segments) - 1, self._focus_seg + 1)
                    self._refresh_focus_cands()
                    return self._make_output(consumed=True)
                return self._make_output(consumed=False)
            if action == "shrink": return self.resize_focus_segment(-1)
            if action == "expand": return self.resize_focus_segment(+1)
            if action in ("f6", "f7", "f8", "f9", "f10"): return self.transform_case(action)
            if action == "enter": return self.submit()
            if action == "esc": return self.reset_context()
            if action == "bs":
                if self._cur_yomi:
                    return self.convert_yomi(self._cur_yomi[:-1], bos_rid=self._cur_bos_rid)
                return self._make_output(consumed=False)
            return self._make_output(consumed=False)
