# -*- coding: utf-8 -*-
"""
チャスキ (Chaski) v10.0 — 仮名直結・完全独立 Viterbi・永続FIFO・等流果一体頭脳 (chaski_brain.py)
"""

from __future__ import annotations
from collections import OrderedDict
from dataclasses import dataclass, field, replace as _dc_replace
from chaski_mora import mora_len
import unicodedata
import datetime
import json
import os
import re
import sys
import threading
import time
from typing import Dict, List, Optional, Tuple

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from backends.base import BackendOutput, Candidate, ConversionBackend, Segment, SEG_HIGHLIGHT, SEG_UNDERLINE
from backends.native_backend import DEFAULT_NOUN_ID, NativeBackend
from chaski_input import pending_closers, ChaskiInputEngine, to_hiragana
import chaski_input as chaski_input_mod
import chaski_learn
from chaski_katsubun import INPUT_MODES, INPUT_MODE_LABELS, KatsubunBuffer, convert_for_input_mode
from chaski_pred import (
    PredCandidate, PurifiedPredictor,
)
from zenz_client import ZenzClient, make_neural_client
from shunti_client import ShuntiClient   # R-203
import chaski_slowprobe as _sp   # R-205: 打鍵の遅れの内訳の記録（時間と件数だけ）
import fusion as _fusion
from chaski_pred import PredCandidate as _PredCandidate

PIPE_NAME = r"\\.\pipe\chaski_v10"
STYLE_JSON_PATH = os.path.join(BASE_DIR, "chaski_style.json")
KEYMAP_JSON_PATH = os.path.join(BASE_DIR, "chaski_keymap.json")
import chaski_paths as _paths
DATA_DIR = _paths.data_dir()   # v11: 書き込むデータの置き場（%APPDATA%\Hayuma。試験は CHASKI_DATA_DIR）
DIAG_LOG_PATH = os.path.join(DATA_DIR, "chaski_diag.log")
CRASH_LOG_PATH_GUESS = os.path.join(DATA_DIR, "chaski_crash.log")   # R-183: 不具合の報告で、行数だけ数える

KOCHAKU_OVERFLOW_CHARS = 60
_CJK = re.compile("[㐀-䶿一-鿿豈-﫿]")   # 漢字（漢直で直接入れた字など）
BRACKET_CLOSE_FREEZE = True   # R-155: 最も外側の閉じ括弧を打ったら、いま画面に出ている変換のまま、固定する（読点と同じ経路。設定 bracket_close_freeze）
FREEZE_RID_CARRY = True   # R-160: 固着の塊に、固めた最後の語の品詞番号を持たせる（続きの変換の連接の文脈を切らない）
FREEZE_ON_COMMA = True   # v11: 読点より左は固定する（確定はしない）。画面に出ている変換の結果を、そのまま使う
MAX_SESSIONS = 32

TF_CONVERSIONMODE_ALPHANUMERIC = 0x0000
TF_CONVERSIONMODE_NATIVE       = 0x0001
TF_CONVERSIONMODE_KATAKANA     = 0x0002
TF_CONVERSIONMODE_FULLSHAPE    = 0x0008
TF_CONVERSIONMODE_ROMAN        = 0x0010


ALIGN_LOG_MAX_BYTES = 512 * 1024   # [ALIGN] の記録の上限（これを超えたら、1つ前の写しに回し、古い方を捨てる。合計で、最大 1MB）


ALIGN_LOG_ON = True   # 設定 `align_log`（2026-12-08。false で、chaski_align.log に書かない。入力内容が残る経路を止める）


def _write_align_log(line: str) -> None:
    """補正（Zenz）の割り付けの診断を、データの置き場の chaski_align.log に、1行ずつ残す（旦那様のパソコンの中だけ）。"""
    if not ALIGN_LOG_ON:
        return
    try:
        path = os.path.join(DATA_DIR, "chaski_align.log")
        if os.path.isfile(path) and os.path.getsize(path) > ALIGN_LOG_MAX_BYTES:
            bak = path + ".1"
            if os.path.exists(bak):
                os.remove(bak)
            os.replace(path, bak)
        with open(path, "a", encoding="utf-8", newline="\n") as f:
            f.write(line + "\n")
    except Exception:
        pass


def _mtime_str(path: str) -> str:
    try:
        return datetime.datetime.fromtimestamp(os.path.getmtime(path)).strftime("%m-%d %H:%M")
    except Exception:
        return "?"


def version_text() -> str:
    """動いている版を示す一行（診断ログ・トレイ・DLL の読み込みの記録に使う）。ファイルの更新日時と、脳の起動時刻。"""
    d = os.path.dirname(os.path.abspath(__file__))
    parts = [f"{n} {_mtime_str(os.path.join(d, n))}" for n in ("chaski_brain.py", "chaski_pred.py", "chaski_style.json")]
    return f"起動 {_BRAIN_STARTED}／" + "／".join(parts)


_BRAIN_STARTED = datetime.datetime.now().strftime("%m-%d %H:%M:%S")


class DiagLogger:
    MAX_BYTES = 256 * 1024

    def __init__(self, path: str = DIAG_LOG_PATH):
        self.path = path
        self._lock = threading.Lock()
        self.enabled = True   # R-183: 診断の同意制。False のとき、診断ログに何も書かない

    def write(self, level: str, msg: str) -> None:
        if not self.enabled:
            return
        ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        line = f"[{ts}] [{level}] {msg}\n"
        with self._lock:
            try:
                if os.path.isfile(self.path) and os.path.getsize(self.path) > self.MAX_BYTES:
                    bak = self.path + ".1"
                    try:
                        if os.path.exists(bak):
                            os.remove(bak)
                        os.replace(self.path, bak)
                    except Exception:
                        pass
                with open(self.path, "a", encoding="utf-8") as f:
                    f.write(line)
            except Exception:
                pass


from backends.native_backend import PAGE_SIZE as PAGE   # 候補の窓の1ページの件数（9。変換の窓と予測の窓で共通。R-122/R-166）


def page_start(idx: int) -> int:
    """選択位置 idx があるページの、先頭の位置。"""
    return (idx // PAGE) * PAGE


def page_count(n: int) -> int:
    """n 件を、PAGE 件ずつ出すときのページ数（最小1）。"""
    return max(1, (n + PAGE - 1) // PAGE)


@dataclass
class KochakuChunk:
    surface: str
    yomi: str = ""
    rid: int = DEFAULT_NOUN_ID
    from_pred: bool = False
    explicit: bool = False
    cands: List[Tuple[str, str, Tuple, str]] = field(default_factory=list)
    cand_idx: int = 0
    by_comma: bool = False   # v11: 読点を打って固定した塊（BS で戻すとき、読点も一緒に消す）


@dataclass
class JunkaiState:
    targets: List[int]
    pos: int
    cand_idx: int
    orig_surface: str
    cands: List[str]


@dataclass
class SessionState:
    ctx_id: str
    ime_open: bool = True
    input_mode: str = "hira"
    inp: ChaskiInputEngine = field(default_factory=lambda: ChaskiInputEngine("romaji"))

    zenmyaku: str = ""
    sur_left: str = ""
    sur_right: str = ""
    has_sur_left: bool = False

    kochaku_chunks: List[KochakuChunk] = field(default_factory=list)
    katsubun: KatsubunBuffer = field(default_factory=KatsubunBuffer)
    junkai: Optional[JunkaiState] = None

    last_out: BackendOutput = field(default_factory=lambda: BackendOutput(activated=True))
    cb_gen: int = 0
    pending_zenz: Optional[Tuple[int, str, str, str]] = None
    last_zenz_p_err: Optional[float] = None
    last_zenz_text: str = ""

    tab_idx: int = -1
    tab_cycle_items: List[Tuple[str, str, Tuple, str]] = field(default_factory=list)
    gap_rec: List[Tuple[int, int]] = field(default_factory=list)   # R-144: 打鍵の間（読みの長さ, 直前の打鍵からのミリ秒）
    gap_last: float = 0.0
    gap_len: int = 0
    visible_actions: List[Tuple] = field(default_factory=list)
    visible_cands_disp: List[str] = field(default_factory=list)
    visible_cands_yomi: List[str] = field(default_factory=list)
    ghost_word: str = ""
    locked_ghost: Optional[Tuple[str, str]] = None
    last_kageji_disp: Tuple[str, str] = ("", "none")
    kageji_raw_append: bool = False       # R-180: 影字が、生の変換結果（読みのまま見せる前の表記）の続きになっている予測（追記）か
    # R-177: 表示だけを別に持つ（out.segments・last_out は生の変換結果のまま）
    disp_yomi: str = ""
    disp_cur: Optional[set] = None      # いまの読みの、生の節の（始まり, 終わり）
    disp_prev: Optional[set] = None     # 1つ前の読みの、生の節の（始まり, 終わり）
    disp_ext: bool = False              # いまの読みが、1つ前の読みの伸びか（削る・差し替えは False＝規則を使わない）
    disp_t: float = 0.0                 # いまの読みになった時刻（無入力の計測）
    tail_hidden: bool = False           # いまの表示に、読みのまま見せている節がある
    settled_segs: list = field(default_factory=list)   # R-191: 静止して変換結果を見せた節（読み, 表記）。静止待ちの間、この前半を保つ
    bs_disp: Optional[dict] = None       # 末尾のBS: 末尾の節だけ仮名で見せる（表示だけ）。{'yomi': 読み, 'start': 仮名にする位置}
    bs_pinned: Optional[set] = None      # BS の仕組みが固定した節の鍵（手動の固定と区別する）
    tail_released: bool = False         # 無入力が続いて、末尾を変換結果で出した（次の打鍵で解く）
    pending_idle: int = -1              # 無入力の通知（poll_live）を待っている cb_gen

    focused_cand_id: Optional[int] = None
    focused_cand_word: str = ""

    has_preedit: bool = False
    in_naoshi: bool = False
    has_sakiyomi: bool = False
    bs_revert_state: Optional[Tuple[int, str, str, str]] = None
    commit_undo: Optional[dict] = None   # R-97: 直前の確定（Enter・句点）の取り消しの情報。BS 1打で、確定を未確定に戻す
    nw: Optional[dict] = None   # R-98: 次語予測の候補（確定直後の、0文字の状態で出す）
    nw_prev: str = ""          # R-98: 直前に確定した語（節）
    head_kw: str = ""          # R-140: 手紙の頭語（拝啓など）を確定した後、結語がまだのとき、その頭語
    head_t: float = 0.0
    nw_dismiss: tuple = ()   # R-98: Esc で閉じた次語予測（固着の並び）。同じ並びのあいだは、また出さない
    nw_pairs: list = field(default_factory=list)   # R-98: 直前の確定で記録した（前の語, 次の語）
    learn_pending: list = field(default_factory=list)   # R-97: 前の確定から、いまの確定までに学習した組（取り消しで、学習も戻す）
    last_zenz: Optional[Tuple[str, str]] = None   # v11: 直近の Zenz の結果（読み, 表記）。次の打鍵の最初の変換にも手がかりとして使う
    pins_before_conv: Optional[tuple] = None   # v11: 変換を始める前の固定の状態（Esc で戻す）
    selecting: Optional[Tuple[str, int]] = None   # v11: 「選択中」の節（読み, 読みの中での位置）。変換キーを押している節。まだ決まっていない。離れると固定になる
    pins: Dict[str, str] = field(default_factory=dict)   # v11: 予測で選んだ語の、この入力の間だけの固定（読み→表記）
    pin_pos: Dict[str, int] = field(default_factory=dict)   # v11: 固定した語の、読みの中での位置（同じ読みが別の所にあっても、そこは固定しない）

    @property
    def kochaku_str(self) -> str:
        return "".join(c.surface for c in self.kochaku_chunks)

    @property
    def kochaku_last_rid(self) -> int:
        if not self.kochaku_chunks:
            return 0
        last = self.kochaku_chunks[-1]
        if last.surface.endswith(("。", "？", "！", " ")):
            return 0
        if last.surface.endswith("、"):
            return last.rid or 0   # R-160: 読点で固めた塊は、固めた最後の語の品詞番号を持つ（なければ、文頭と同じ扱い）
        return last.rid or DEFAULT_NOUN_ID


def mode_to_tf_conv(ime_open: bool, input_mode: str, scheme: str) -> int:
    if not ime_open:
        return TF_CONVERSIONMODE_ALPHANUMERIC
    roman_flag = TF_CONVERSIONMODE_ROMAN if scheme == "romaji" else 0
    if input_mode in ("hira", "raw_kana"):
        return TF_CONVERSIONMODE_NATIVE | TF_CONVERSIONMODE_FULLSHAPE | roman_flag
    if input_mode == "kata":
        return TF_CONVERSIONMODE_NATIVE | TF_CONVERSIONMODE_KATAKANA | TF_CONVERSIONMODE_FULLSHAPE | roman_flag
    if input_mode == "hankata":
        return TF_CONVERSIONMODE_NATIVE | TF_CONVERSIONMODE_KATAKANA | roman_flag
    if input_mode == "zen_ascii":
        return TF_CONVERSIONMODE_FULLSHAPE
    return TF_CONVERSIONMODE_NATIVE | TF_CONVERSIONMODE_FULLSHAPE | roman_flag


def tf_conv_to_mode(conv_bits: int) -> str:
    """R-96（2026-12-06）: 入力モードは あ（hira）の1つだけ。IME のオン・オフ（あ／A）は ime_open が持つ。"""
    return "hira"


_EDIT_END = "、。，．！？!?）」』】〕…"   # R-132: この字の直後は、文の切れ目（ジャンプ・読点キルの境界）
_EDIT_OPEN = "（「『【〔"   # この字の直前も、切れ目


def edit_boundaries(text: str) -> List[int]:
    """R-132: 1行の文字列の、切れ目の位置（文字の間の番号）。両端、終わりの記号の直後、開き括弧の直前。"""
    n = len(text)
    out = [0]
    for i in range(1, n):
        if text[i - 1] in _EDIT_END or text[i] in _EDIT_OPEN:
            out.append(i)
    out.append(n)
    return out


def edit_jump(left: str, right: str, direction: int) -> int:
    """R-132: カーソルの動く字数（負＝左）。切れ目に着く。動けなければ 0。"""
    text = left + right
    c = len(left)
    bs = edit_boundaries(text)
    if direction < 0:
        cands = [b for b in bs if b < c]
        return (max(cands) - c) if cands else 0
    cands = [b for b in bs if b > c]
    return (min(cands) - c) if cands else 0


def edit_kill_back(left: str) -> int:
    """R-132: 読点キルで、カーソルの手前から消す字数。直前が切れ目の記号なら、その1字だけ。それ以外は、直前の切れ目まで（記号は残す）。"""
    if not left:
        return 0
    if left[-1] in _EDIT_END:
        return 1
    bs = [b for b in edit_boundaries(left) if b < len(left)]
    return len(left) - (max(bs) if bs else 0)



class ChaskiBrainV10:
    def __init__(
        self,
        backend: Optional[ConversionBackend] = None,
        predictor: Optional[PurifiedPredictor] = None,
        diag: Optional[DiagLogger] = None,
        zenz: Optional[ZenzClient] = None,
        auto_probe_zenz: bool = True,
    ):
        self.diag = diag if diag is not None else DiagLogger()
        # R-183: 診断の同意制。既定は False（使う人が、自分で、設定でオンにしたときだけ、診断ログ・打鍵の間の記録・エンジン診断を書く）
        self.diag_consent: bool = bool(self._read_json_val(STYLE_JSON_PATH, "diag_consent", False))
        self.diag.enabled = self.diag_consent
        self.predictor = predictor if predictor is not None else PurifiedPredictor()
        self.zenz = zenz if zenz is not None else make_neural_client(str(self._read_json_val(STYLE_JSON_PATH, "neural_backend", "zenz")), on_demand=bool(self._read_json_val(STYLE_JSON_PATH, "zenz_on_demand", True)))   # R-102: "zenz"（既定）／"nagamochi"／"nagamochi_zenz"
        self.zenmyaku_max: int = 600
        self.secret_mode: bool = False
        self.last_committed_word: str = ""
        self.word_reg_callback = None

        self.input_scheme: str = "romaji"   # v11: JIS かな入力は、やめた。入力は、ローマ字だけ
        self.backend_pref: str = str(self._read_json_val(STYLE_JSON_PATH, "backend", "auto"))
        self.auto_commit_period: bool = bool(self._read_json_val(STYLE_JSON_PATH, "auto_commit_period", True))
        self.show_live_ruby: bool = bool(self._read_json_val(STYLE_JSON_PATH, "show_live_ruby", False))
        self.zenkaku_space_ja: bool = bool(self._read_json_val(STYLE_JSON_PATH, "zenkaku_space_ja", True))   # 和文のあとの Space を全角にする（R-94。DLL が Space を送るときだけ効く）
        _fusion.WHOLE_FIRST = bool(self._read_json_val(STYLE_JSON_PATH, "pred_whole_first", True))   # R-199
        self._read_pred4(lambda k, d: self._read_json_val(STYLE_JSON_PATH, k, d))   # R-202
        _fusion.PARENT_FIRST = bool(self._read_json_val(STYLE_JSON_PATH, "parent_first", True))   # R-117: 予測の並びで、親（接頭辞になる語）を、その派生より前に
        _fusion.MORA_BOUNDARY = bool(self._read_json_val(STYLE_JSON_PATH, "pred_mora_boundary", True))   # R-150
        _fusion.SAVED_MORA = bool(self._read_json_val(STYLE_JSON_PATH, "pred_saving_mora", True))   # R-151
        import chaski_pred as _cpm
        _cpm.MORA_KEYS = bool(self._read_json_val(STYLE_JSON_PATH, "pred_mora_keys", True))   # R-152: 索引の鍵を拍で（起動時に読む。変更は再起動で反映）
        _fusion.PARTIAL_MATCH = bool(self._read_json_val(STYLE_JSON_PATH, "partial_match", True))   # R-164: 部分一致の予測（後半だけ打って全体の語を出す）
        _fusion.INFIX_SLOT = int(self._read_json_val(STYLE_JSON_PATH, "partial_match_slot", 2) or 0)
        _fusion.NEG_SIBLING = bool(self._read_json_val(STYLE_JSON_PATH, "pred_neg_sibling", True))   # R-125: 一段活用の基本形の候補に、同じ語幹の否定形を併せて出す
        _fusion.VERB_LINE = bool(self._read_json_val(STYLE_JSON_PATH, "pred_verb_line", True))   # 線キ（2026-12-29）: 動詞・形容詞の候補は、言い回しとして1項目に立つ物だけ残す。false で従来
        self.window_long_words: bool = bool(self._read_json_val(STYLE_JSON_PATH, "window_long_words", True))   # R-116（案B）: 変換中の窓に、節の先頭から始まる辞書の長い語を足す
        self.moshika_candidate: bool = bool(self._read_json_val(STYLE_JSON_PATH, "moshika_candidate", True))   # R-126: 記号を除くと一致する題名を、1位の後ろに足す（印なし）
        self.next_word_predict: bool = bool(self._read_json_val(STYLE_JSON_PATH, "next_word_predict", True))   # R-98: 確定直後の次語予測（ATOK の推測変換に倣う）
        self.next_word_show: int = int(self._read_json_val(STYLE_JSON_PATH, "next_word_show", 3))
        self.next_word_max: int = int(self._read_json_val(STYLE_JSON_PATH, "next_word_max", 9))
        self.rephrase_unlearn: bool = bool(self._read_json_val(STYLE_JSON_PATH, "rephrase_unlearn", True))   # R-124
        globals()["ALIGN_LOG_ON"] = bool(self._read_json_val(STYLE_JSON_PATH, "align_log", False))
        setattr(__import__("chaski_learn"), "FRAGMENT_REJECT", bool(self._read_json_val(STYLE_JSON_PATH, "learn_reject_fragments", True)))   # R-124
        self.pred_pages: int = max(1, int(self._read_json_val(STYLE_JSON_PATH, "pred_pages", 10)))   # R-122/R-165: 予測の窓のページ数の上限（1ページ9件）。実際の頁数は、候補の数で自動（足切りは新設しない）。1 で、従来（9件まで）
        self.next_word_min_prev: int = int(self._read_json_val(STYLE_JSON_PATH, "next_word_min_prev", 1))   # 直前の語の記録の合計が、この回数に満たなければ出さない（履歴が貯まったら 2 に）
        self.next_word_min_pair: int = int(self._read_json_val(STYLE_JSON_PATH, "next_word_min_pair", 1))   # 続く語の記録が、この回数に満たなければ出さない
        self.next_word_min_count: int = int(self._read_json_val(STYLE_JSON_PATH, "next_word_min_count", 2))   # R-136
        self.next_word_min_mora: int = int(self._read_json_val(STYLE_JSON_PATH, "next_word_min_mora", 0))   # R-136
        self.predictor.NW_MIN_COUNT = self.next_word_min_count
        self.predictor.NW_MIN_MORA = self.next_word_min_mora
        try:
            self.predictor.NW_MIN_CHARS = max(0, int(self._read_json_val(STYLE_JSON_PATH, "next_word_min_chars", 2)))   # R-112
            self.predictor.NW_FILL = bool(self._read_json_val(STYLE_JSON_PATH, "next_word_backfill", True))   # R-119
            ChaskiInputEngine.AUTO_PAIR = bool(self._read_json_val(STYLE_JSON_PATH, "auto_pair", True))   # R-130
            ChaskiInputEngine.AUTO_PAIR_SHADOW = bool(self._read_json_val(STYLE_JSON_PATH, "auto_pair_shadow", True))   # R-131
            self.bracket_close_freeze = bool(self._read_json_val(STYLE_JSON_PATH, "bracket_close_freeze", True))   # R-155
            self.kochaku_real_rid = bool(self._read_json_val(STYLE_JSON_PATH, "kochaku_real_rid", True))   # R-189
            try:
                _gd = getattr(self.backend, "_guards", None)
                if _gd is not None:
                    for _gn in _gd.NAMES:
                        _gd.enabled[_gn] = bool(self._read_json_val(STYLE_JSON_PATH, "guard_" + _gn, True))   # R-190（既定オフ）
                    if hasattr(self.backend, "_yomi_cache"):
                        self.backend._yomi_cache.clear()
            except Exception:
                pass
            self.zenz_whole_pins = bool(self._read_json_val(STYLE_JSON_PATH, "zenz_whole_pins", True))   # R-168: 既定 true（測定: 青空460で 232/232/226。従来の true 218/219/221）
            self.pred_pin_prefix = bool(self._read_json_val(STYLE_JSON_PATH, "pred_pin_prefix", False))   # R-168: 既定 false（神経を文全体に当てる形とあわせて。R-167 の true は、その前の暫定）
            self._edit_cmds: bool = bool(self._read_json_val(STYLE_JSON_PATH, "edit_cmds", True))   # R-132
        except Exception:
            pass
        self.ja_dash_auto: bool = bool(self._read_json_val(STYLE_JSON_PATH, "ja_dash_auto", True))   # R-99: 直前の字で、長音「ー」・ハイフン、読点「、」・コンマを出し分ける
        self.undo_commit: bool = bool(self._read_json_val(STYLE_JSON_PATH, "undo_commit", True))   # R-97: 確定直後の BS で、確定を取り消す
        self.zenz_gate: bool = bool(self._read_json_val(STYLE_JSON_PATH, "zenz_gate", True))   # R-101: Zenz が格子の長い漢字語を仮名に戻す・替えるとき、採用しない
        self.zenz_gate_min_len: int = int(self._read_json_val(STYLE_JSON_PATH, "zenz_gate_min_len", 5))
        self.learn_ctx: bool = bool(self._read_json_val(STYLE_JSON_PATH, "learn_ctx", True))   # R-174: 学習を、左の読みとセットで覚える
        self.learn_short_cap: int = int(self._read_json_val(STYLE_JSON_PATH, "learn_short_cap", 300))   # R-174: 左の読みが無いときの、短い読みの単独の学習の上限
        self.zenz_gate_mode: str = str(self._read_json_val(STYLE_JSON_PATH, "zenz_gate_mode", "A"))
        self.gate_split_kanji: bool = bool(self._read_json_val(STYLE_JSON_PATH, "gate_split_kanji", True))   # R-129
        self.gate_split_wide: bool = bool(self._read_json_val(STYLE_JSON_PATH, "gate_split_wide", True))   # R-133
        self.resize_esc_undo: bool = bool(self._read_json_val(STYLE_JSON_PATH, "resize_esc_undo", True))   # 幅を変えたあとの Esc は、まず幅の変更を取り消す（写し）
        self.heavy_done_mask: bool = bool(self._read_json_val(STYLE_JSON_PATH, "heavy_done_mask", False))   # (c) 重い神経が見た手前は、続きを打つ間、画面には済みの表記のまま出す
        self.heavy_done_tail: int = max(1, int(self._read_json_val(STYLE_JSON_PATH, "heavy_done_tail", 1)))
        self.heavy_done_unit: str = str(self._read_json_val(STYLE_JSON_PATH, "heavy_done_unit", "seg"))   # "seg"＝末尾の節 / "bun"＝末尾の文節
        self.heavy_done: bool = False
        self.learn_defer: bool = bool(self._read_json_val(STYLE_JSON_PATH, "learn_defer", False))   # 手で選んだ語の学習は、固着・確定まで待つ（Esc で取り消した直しは記録しない）
        self.verb_unit_cands: bool = bool(self._read_json_val(STYLE_JSON_PATH, "verb_unit_cands", True))   # 候補に、動詞＋付属語の道（きたい→着たい・来たい）を足す
        self.bunsetsu_focus: bool = bool(self._read_json_val(STYLE_JSON_PATH, "bunsetsu_focus", True))   # 文節の単位の移動（写し）
        self.resize_from_head: bool = bool(self._read_json_val(STYLE_JSON_PATH, "resize_from_head", True))   # 変換前の Shift+左右は、最も左の文節から（写し）
        self.resize_hide_cands: bool = bool(self._read_json_val(STYLE_JSON_PATH, "resize_hide_cands", True))   # 幅の変更中は候補窓を出さない（写し）
        self.kbest_cands: bool = bool(self._read_json_val(STYLE_JSON_PATH, "kbest_cands", True))   # 候補に2語以上の道（写し）
        self.bracket_close_pin: bool = bool(self._read_json_val(STYLE_JSON_PATH, "bracket_close_pin", False))   # 閉じ括弧では、括弧の中だけを節ごとの固定にし、左の外の語は自動のまま残す（既定 false＝従来の固着）
        self.bracket_stop: bool = bool(self._read_json_val(STYLE_JSON_PATH, "bracket_stop", True))   # 左右キーは、括弧で一度止まる（既定 true）
        self.bracket_wall: bool = bool(self._read_json_val(STYLE_JSON_PATH, "bracket_wall", True))   # 括弧は壁: 変換キーの対象を、括弧の中だけに（既定 true）
        self.bracket_alone: bool = bool(self._read_json_val(STYLE_JSON_PATH, "bracket_alone", True))   # 括弧は独立した文節（変換の対象・候補・左右の移動に含めない）
        self.resize_kana_unit: bool = bool(self._read_json_val(STYLE_JSON_PATH, "resize_kana_unit", True))   # 小書きを離さない（写し）
        self.gate_split_attach_ok: bool = bool(self._read_json_val(STYLE_JSON_PATH, "gate_split_attach_ok", True))   # R-219
        self.shunti_learned_guard: bool = bool(self._read_json_val(STYLE_JSON_PATH, "shunti_learned_guard", False))   # R-217（案）: true＝shunti が学習した語を消すとき採用しない（R-203の従来）
        self.zenz_protect: bool = bool(self._read_json_val(STYLE_JSON_PATH, "zenz_protect", True))   # R-196
        self.zenz_repair: bool = bool(self._read_json_val(STYLE_JSON_PATH, "zenz_repair", True))   # R-197
        self.shunti_on: bool = bool(self._read_json_val(STYLE_JSON_PATH, "shunti", True))   # R-203: 打っている間の表示に、shunti の変換を融合に通す。false で従来のまま
        self.shunti_timeout_ms: int = max(10, int(self._read_json_val(STYLE_JSON_PATH, "shunti_timeout_ms", 80)))
        self.shunti_particle_gap: int = max(0, int(self._read_json_val(STYLE_JSON_PATH, "shunti_particle_gap", 0)))   # R-215: 0＝無効
        self.edit_log_on: bool = bool(self._read_json_val(STYLE_JSON_PATH, "edit_log", True))   # R-212: 手直しの記録（端末の中だけ。内容は手直しした節だけ）
        try:
            import chaski_editlog as _el_mod
            self.editlog = _el_mod.EditLog(os.path.join(DATA_DIR, "chaski_edit_log.jsonl"), int(self._read_json_val(STYLE_JSON_PATH, "edit_log_max_kb", 1000)))
            self.editlog.enabled = self.edit_log_on
        except Exception:
            self.editlog = None
        self.exc_keep_state: bool = bool(self._read_json_val(STYLE_JSON_PATH, "exc_keep_state", True))   # R-210: 例外が出ても、打ちかけの読み・状態を消さない
        self.fix_left_on_edit: bool = bool(self._read_json_val(STYLE_JSON_PATH, "fix_left_on_edit", True))   # R-209: 手直しした節より左を、いまの表示のまま固定にする
        self.inertia_variant: bool = bool(self._read_json_val(STYLE_JSON_PATH, "inertia_variant", True))   # R-211: 同じ語の異表記にも慣性を掛ける
        self.inertia_on: bool = bool(self._read_json_val(STYLE_JSON_PATH, "inertia", True))   # R-208: 表記の慣性（普通は仮名で書く語の表記が、神経で入れ替わるのは、差が大きいときだけ）
        self.inertia_s: float = float(self._read_json_val(STYLE_JSON_PATH, "inertia_s", 2000))   # shunti の経路の費用の差の境（1000＝スコア1）
        self.inertia_n: float = float(self._read_json_val(STYLE_JSON_PATH, "inertia_n", 1.0))   # nagamochi の対数確率の差の境
        # R-216: nagamochi の文と今の表示を、nagamochi 自身の点で比べる。既定はオフ（旦那様の了承まで）。
        self.nag_score: bool = bool(self._read_json_val(STYLE_JSON_PATH, "nag_score", False))
        self.nag_score_margin: float = float(self._read_json_val(STYLE_JSON_PATH, "nag_score_margin", 2.0))
        self.nag_score_ms: int = int(self._read_json_val(STYLE_JSON_PATH, "nag_score_ms", 1500))
        self.shunti = None
        self._sync_shunti()
        self.zenz_idle_ms: int = max(0, int(self._read_json_val(STYLE_JSON_PATH, "zenz_idle_ms", 700)))   # R-198: 神経は、無入力がこの時間続いたあとの1回だけ（MozKey の既定 700ms に倣う）。0 で従来（打鍵ごとに待つ）
        self.fkey_keep_focus: bool = bool(self._read_json_val(STYLE_JSON_PATH, "fkey_keep_focus", True))   # R-146: 機能キーのあとも、焦点の節を保つ
        self.reconv_reverse: bool = bool(self._read_json_val(STYLE_JSON_PATH, "reconv_reverse", True))   # R-145: 長い文の読みを逆引きして再変換する
        self._set_rev_reader()
        self.reconv_v2: bool = bool(self._read_json_val(STYLE_JSON_PATH, "reconv_v2", True))   # 再変換の読みの推定（打った時の読み・費用で選ぶ）
        self._reconv2 = None
        self.diag_timing: bool = self.diag_consent and bool(self._read_json_val(STYLE_JSON_PATH, "diag_timing", True))   # R-144: 打鍵の間隔（ミリ秒）と文節の境目の位置だけを記録する（読み・語は書かない）
        self.en_second: bool = bool(self._read_json_val(STYLE_JSON_PATH, "en_second", False))   # R-143: カタカナ語の英字表記を窓の2番目に
        self.sticky_juku: int = int(self._read_json_val(STYLE_JSON_PATH, "sticky_juku", 1500))   # R-142: 打鍵の途中で出た熟語を維持する値引き（0で無効）
        self.sticky_variant: bool = bool(self._read_json_val(STYLE_JSON_PATH, "sticky_variant", True))   # R-176: 表記ゆれ（仮名書き⇔漢字書き）は最初に出たほうを保つ
        self.kansuji_over_arabic_cost: int = int(self._read_json_val(STYLE_JSON_PATH, "kansuji_over_arabic_cost", 3000))   # R-182: 仮名の読みから出る算用数字だけの表記に足す費用（0で無効）
        self.bs_tail_kana: bool = bool(self._read_json_val(STYLE_JSON_PATH, "bs_tail_kana", True))   # 末尾でBS: 消した所を含む末尾の節だけ仮名で見せ、左の節の表記は変えない（表示だけ。重い神経の無入力のあとに戻る）
        self.tail_reading: bool = bool(self._read_json_val(STYLE_JSON_PATH, "tail_reading", False))   # R-177/R-188: オフ固定
        self.settle_wait: bool = bool(self._read_json_val(STYLE_JSON_PATH, "settle_wait", False))   # R-191/R-201: オフ固定
        self.settle_wait_ms: int = int(self._read_json_val(STYLE_JSON_PATH, "settle_wait_ms", 228))   # R-191
        self.settle_ghost_release: bool = bool(self._read_json_val(STYLE_JSON_PATH, "settle_ghost_release", True))   # R-191: 影字（差し替え）が出ていても、静止したら変換結果を出す（false で R-180 と同じ＝差し替えの影字の間は出さない）
        self.tail_idle_ms: int = int(self._read_json_val(STYLE_JSON_PATH, "tail_idle_ms", 600))   # R-177/R-178: 無入力がこの時間続いたら、末尾も変換結果で出す（0で出さない）。影字が出ている間は出さない
        self.long_dict_bonus: int = int(self._read_json_val(STYLE_JSON_PATH, "long_dict_bonus", 2500))   # R-134（R-184: 3500→2500）
        self.kanji_index_prewarm: bool = bool(self._read_json_val(STYLE_JSON_PATH, "kanji_index_prewarm", False))   # R-186（起動時に読む）
        self.two_char_split_pen: int = int(self._read_json_val(STYLE_JSON_PATH, "two_char_split_pen", 1500))   # R-185
        self.long_dict_mora: int = int(self._read_json_val(STYLE_JSON_PATH, "long_dict_mora", 6))   # R-184: 7→6拍
        self.teikei_dict: bool = bool(self._read_json_val(STYLE_JSON_PATH, "teikei_dict", True))   # R-137
        self.jmdict_dict: bool = bool(self._read_json_val(STYLE_JSON_PATH, "jmdict_dict", True))   # R-138
        self.idiom_layer: bool = bool(self._read_json_val(STYLE_JSON_PATH, "idiom_layer", True))   # R-200
        self.works_layer: bool = bool(self._read_json_val(STYLE_JSON_PATH, "works_layer", True))   # 作品名の層（chaski_dict_works.tsv があるときだけ働く）
        self.works_margin: int = max(0, int(self._read_json_val(STYLE_JSON_PATH, "works_margin", 300)))
        self.name_tier: bool = bool(self._read_json_val(STYLE_JSON_PATH, "name_tier", True))   # R-214
        self.ketsugo_pair: bool = bool(self._read_json_val(STYLE_JSON_PATH, "ketsugo_pair", True))   # R-140
        self.diag_engine: bool = self.diag_consent and bool(self._read_json_val(STYLE_JSON_PATH, "diag_engine", True))   # R-141: どのエンジンが答え、採否はどうだったか（型・拍数・遅延だけ）
        self.label_by_origin: bool = bool(self._read_json_val(STYLE_JSON_PATH, "label_by_origin", True))   # R-139
        self.teikei_in_prediction: bool = bool(self._read_json_val(STYLE_JSON_PATH, "teikei_in_prediction", True))   # R-137 追補
        self.gate_long_kanji: bool = bool(self._read_json_val(STYLE_JSON_PATH, "gate_long_kanji", True))   # R-127
        self.reconv_current_first: bool = bool(self._read_json_val(STYLE_JSON_PATH, "reconv_current_first", True))   # R-128
        self.undo_commit_ms: int = int(self._read_json_val(STYLE_JSON_PATH, "undo_commit_ms", 5000))
        self.space_inserts_blank: bool = bool(self._read_json_val(STYLE_JSON_PATH, "space_inserts_blank", True))   # R-95: Space は空白の入力だけ（変換には使わない）
        self.pred_min_delta_mora: int = int(self._read_json_val(STYLE_JSON_PATH, "pred_min_delta_mora", 2))
        self.pred_min_full_yomi: int = int(self._read_json_val(STYLE_JSON_PATH, "pred_min_full_yomi", 5))
        self.mora_bs: bool = bool(self._read_json_val(STYLE_JSON_PATH, "mora_bs", True))
        self.enable_q_english: bool = bool(self._read_json_val(KEYMAP_JSON_PATH, "enable_q_english", True))
        # 漢直の表（chaski_kanchoku.tsv）は読み込まない（2026-12-30 旦那様ご本人の「漢直を外してよい」。使わない・重いため）。
        # 表のファイルは、控えの場所へ移した。受け皿のコード（load_kanchoku・KANCHOKU_PREFIX）は、表が空なので何もしない形で残してある。
        self.kanchoku_count = 0
        # 診断用: キーの vk/scan/shift と結果だけを記録（入力文字そのものは記録しない）。chaski_style.json の debug_keys で切替
        self.debug_keys: bool = bool(self._read_json_val(STYLE_JSON_PATH, "debug_keys", False))
        self.ZENZ_SYNC = bool(self._read_json_val(STYLE_JSON_PATH, "zenz_sync", False))   # 700ms 静止後実行に一本化のためオフ固定
        self.ZENZ_SYNC_MS = int(self._read_json_val(STYLE_JSON_PATH, "zenz_sync_ms", 80))

        self.backend = backend if backend is not None else self._init_default_backend()
        try:   # R-103: 学習の、助詞の例外（辞書が語として持つ形）
            import chaski_learn as _cl
            _he = getattr(self.backend, "has_entry", None)
            _cl.DICT_HAS = _he if callable(_he) else None
        except Exception:
            pass
        try:   # R-109: 文脈の語彙ボーナス。設定 ctx_bonus（既定 true）
            if hasattr(self.backend, "ctx_bonus_enabled"):
                self.backend.ctx_bonus_enabled = bool(self._read_json_val(STYLE_JSON_PATH, "ctx_bonus", True))
        except Exception:
            pass
        try:   # R-108: ユーザー辞書（chaski_userdict.tsv）。設定 user_dict（既定 true）。診断は [UDICT]
            if hasattr(self.backend, "user_dict_enabled"):
                self.backend.user_dict_enabled = bool(self._read_json_val(STYLE_JSON_PATH, "user_dict", True))
                self.backend.ud_log = lambda msg: self.diag.write("UDICT", msg)
        except Exception:
            pass

        self._sessions: "OrderedDict[str, SessionState]" = OrderedDict()
        self._active_ctx_id: str = "default"
        self._get_session("default")

        self.last_log: str = f"チャスキ v10.0 ({self.input_scheme} / {self.backend.name})"
        self.slow2_ms = max(0, int(self._read_json_val(STYLE_JSON_PATH, "slow2_ms", 300)))   # R-205（0で無効）
        self.fusion_hist_async = bool(self._read_json_val(STYLE_JSON_PATH, "fusion_hist_async", True))   # R-207
        self._fh_lock = threading.Lock()
        self._fh_busy = False
        self._fh_gen = 0
        self._lock = _sp.TimedRLock(on_long=self._on_long_hold, hold_log_ms=250.0)   # R-205: 持ち主と待ち時間を測る（RLock と同じに使える）
        self._seq_lock = threading.Lock()
        self._fusion_tail: Dict[Tuple[str, str], str] = {}
        self._zenz_rej: Dict[Tuple[str, str], int] = {}
        self._zenz_acc: Dict[Tuple[str, str], int] = {}
        self._seq_seen: "OrderedDict[str, list]" = OrderedDict()

        ok = self.backend.ensure_ready()
        self._load_zenz_blocks()
        if self.backend.is_native and isinstance(self.backend, NativeBackend):
            try:
                import chaski_learn
                self.backend.learn_ctx = bool(self.learn_ctx)   # R-174: 学習の設定を、先に渡す
                self.backend.learn_short_cap = max(0, int(self.learn_short_cap))
                for (y_, w_, ly_), d_ in chaski_learn.load_boosts().items():
                    self.backend.boost_user_word(y_, w_, delta=d_, left=ly_)   # v11: 再起動後も補正を戻す（R-174: 左の読みつき）
            except Exception as ex:
                self.diag.write("WARN", f"learn load error: {ex}")
        if self.debug_keys:
            chaski_input_mod.DIAG_HOOK = lambda kind, info: self.diag.write("COMMIT" if "呼び出し元=_commit_active_all" in info else "LOSS", f"{kind}: {info}")   # 確定の掃除は COMMIT（正常）。それ以外が、消失の候補
        self.diag.write(
            "INFO",
            f"ChaskiBrain v10.0 started (scheme={self.input_scheme}, backend={self.backend.name}, ready={ok}, L1={self.predictor.total_entries}, L2={self.predictor.l2_entries})"
        )
        self.diag.write("VER", f"脳: {version_text()}")
        self.async_warm_up: bool = bool(self._read_json_val(STYLE_JSON_PATH, "async_warm_up", True))
        self._warm_up_started: bool = False
        self._dll_ver_seen = set()
        if auto_probe_zenz and self.zenz.enabled:
            threading.Thread(target=self._bg_init_zenz, daemon=True, name="ChaskiZenzInit").start()
        if auto_probe_zenz and self.fusion_hist_async:   # R-207: 最初の予測（起動後の最初の1打）で、履歴を作らない。背景で先に作る
            threading.Thread(target=self._fusion_hist, daemon=True, name="ChaskiFusionHistInit").start()
        if not (auto_probe_zenz and self.async_warm_up):
            self._warm_up_started = True
            self._warm_up(bg=False)

    def start_async_warm_up(self) -> None:
        """パイプを開いた直後に、低優先度の背景スレッドで _warm_up を走らせる（起動直後のパイプ待ちをなくす）。"""
        if self._warm_up_started or not self.async_warm_up:
            return
        self._warm_up_started = True
        def _run():
            try:
                if os.name == "nt":
                    import ctypes as _ct
                    from ctypes import wintypes as _wt
                    # THREAD_PRIORITY_BELOW_NORMAL (-1) で打鍵スレッドに CPU を譲る
                    k32 = _ct.windll.kernel32
                    k32.GetCurrentThread.restype = _wt.HANDLE
                    k32.SetThreadPriority.argtypes = [_wt.HANDLE, _ct.c_int]
                    k32.SetThreadPriority(k32.GetCurrentThread(), -1)
            except Exception:
                pass
            self._warm_up(bg=True)
        threading.Thread(target=_run, daemon=True, name="ChaskiWarmUp").start()

    def _warm_up(self, bg: bool = False) -> None:
        """v11: 再起動の直後の最初の打鍵が遅く（辞書・接続表・履歴の読み込み）、アプリ側の待ちが切れて表示が乱れるのを避けるため、
        先に、変換と予測を何度か動かして、辞書・接続表・履歴を読み込んでおく。bg=True のときは打鍵入力を妨げないよう短くロックを取り、入力中なら中断する。"""
        t0 = time.perf_counter()
        def _user_typing() -> bool:
            return any(bool(ss.inp.yomi) for ss in self._sessions.values())
        try:   # v11: 前に学習してしまった文（長い読み・句読点を含む表記）を、履歴から外す。固定（pinned）した語は残す
            from chaski_learn import is_unit as _is_unit
            with self._lock:
                pinned = getattr(self.predictor, "pinned", {}) or {}
                dropped = 0
                for y_ in list(self.predictor.words_hist.keys()):
                    mp_ = self.predictor.words_hist[y_]
                    for w_ in list(mp_.keys()):
                        if pinned.get(y_) != w_ and not _is_unit(y_, w_):
                            del mp_[w_]
                            dropped += 1
                    if not mp_:
                        del self.predictor.words_hist[y_]
                if dropped:
                    self.diag.write("INFO", f"履歴から文を外した: {dropped}件")
                    self.predictor._schedule_save()
        except Exception as ex:
            self.diag.write("WARN", f"履歴の掃除 error: {ex!r}")
        done = 0
        samples = ("きょうのてんきははれです", "このほんはためになる", "こうしゃのための", "あめがふっていた",
                   "おはようございます", "ありがとうございました", "わたしはがっこうにいく", "ほんじつはせいてんなり")
        try:
            if self.backend.is_native and isinstance(self.backend, NativeBackend) and self.backend._db is not None:
                nb = self.backend
                hist = self._fusion_hist()
                class _Mat:
                    def cost(_, a, b): return nb._conn_mat.cost(a, b) if nb._conn_mat.ready else 0
                class _Dic:
                    db = nb._db
                    gen = property(lambda _: nb._nodes_gen)
                    def nodes(_, y, limit=30): return nb._lookup_nodes(y, limit=limit)
                for y in samples:
                    if bg:
                        with self._lock:
                            if _user_typing():
                                break
                            nb._viterbi_decode(y)
                            _fusion.predict(y[:max(3, len(y) // 2)], _Mat(), _Dic(), hist, k=3, min_word=5)
                            nb.reset_context()
                        done += 1
                        time.sleep(0.02)
                    else:
                        nb._viterbi_decode(y)
                        _fusion.predict(y[:max(3, len(y) // 2)], _Mat(), _Dic(), hist, k=3, min_word=5)
                        done += 1
                if not bg:
                    nb.reset_context()
        except Exception as ex:
            self.diag.write("WARN", f"warm_up error: {ex!r}")
        self.diag.write("INFO", f"warm_up {1000.0 * (time.perf_counter() - t0):.0f}ms (bg={bg}, done={done}/{len(samples)})")
        # 交ぜ書き用の、よく使う漢字の索引を、背景で先に作る（初回の走査で、打鍵が引っかからないように）
        # R-186: 先読みは、設定 kanji_index_prewarm（既定 false）がオンのときだけ（止めると常駐 421→132MB。漢字の索引は、使うときに背景で作る）
        if self.kanji_index_prewarm and self.backend.is_native and isinstance(self.backend, NativeBackend):
            COMMON = "日一国会人年大十二本中長出三同時政事自行社見月分議後前"   # よく使う24字（1字あたり約4MB のメモリ）
            def _bg():
                try:
                    t1 = time.perf_counter()
                    n = self.backend.prewarm_kanji(COMMON, pause=0.05)   # R-118: 1字ごとに間を置く
                    self.diag.write("INFO", f"漢字の索引を先に作った: {n}字 {1000.0 * (time.perf_counter() - t1):.0f}ms")
                except Exception as ex:
                    self.diag.write("WARN", f"漢字の索引の先読み error: {ex!r}")
            threading.Thread(target=_bg, daemon=True, name="ChaskiKanjiWarm").start()

    def _init_default_backend(self) -> ConversionBackend:
        """v11: 変換エンジンは、自前の NativeViterbi だけ（Mozc のバックエンドは、やめた）。辞書が使えないときは、仮名のまま出る。"""
        return NativeBackend()
    def switch_backend(self, pref: str) -> str:
        with self._lock:
            self.backend_pref = pref
            self._write_style_val("backend", pref)
            try:
                self.backend.close()
            except Exception:
                pass
            self.backend = self._init_default_backend()
            self.backend.ensure_ready()
            self.last_log = f"エンジン切替:{self.backend.name}"
            self.diag.write("INFO", self.last_log)
            return self.backend.name

    def set_input_scheme(self, scheme: str) -> None:
        """v11: 入力方式は、ローマ字だけ（JIS かな直結は、やめた）。呼ばれても、ローマ字のまま、各窓の入力を整える。"""
        with self._lock:
            self.input_scheme = "romaji"
            for sess in self._sessions.values():
                sess.inp.scheme = "romaji"
                sess.inp.pending_roma = ""
            self.last_log = "入力方式:ローマ字"
    def _bg_init_zenz(self) -> None:
        try:
            ok_z = self.zenz.ensure_ready(allow_launch=True)
            self.diag.write("INFO", f"Zenzai init: connected={ok_z}, url={self.zenz.active_url}, neural_backend={self._read_json_val(STYLE_JSON_PATH, 'neural_backend', 'zenz')}, client={type(self.zenz).__name__}")
            if ok_z:
                # v11: 再起動の直後の最初の数回の Zenz の呼び出しは遅い。先に、何度か呼んで、温めておく
                t0 = time.perf_counter()
                for y_, c_ in (("きょうのてんきは", ""), ("このほんはためになる", "ここまでの文。"), ("こうしゃのための", "")):
                    try:
                        self.zenz.convert(y_, left_ctx=c_, use_cache=False, timeout_ms=4000)
                    except Exception:
                        pass
                self.diag.write("INFO", f"zenz warm_up {1000.0 * (time.perf_counter() - t0):.0f}ms")
        except Exception as ex:
            self.diag.write("WARN", f"Zenzai init error: {ex}")

    @property
    def _sess(self) -> SessionState:
        return self._get_session(self._active_ctx_id)

    @property
    def ime_open(self) -> bool:
        return self._sess.ime_open

    @property
    def kochaku_str(self) -> str:
        return self._sess.kochaku_str

    @staticmethod
    def _canon_ctx(ctx_id: str) -> str:
        """v11: 窓の識別は「プロセス番号_ポインタ」。1つのアプリが、複数の入力の文脈（TSF の context）を、入れ替わりに使う（Chromium 系で、数ミリ秒おきに切り替わる）。
        そのたびに、打っている途中の状態を消したり、別の文脈の状態を返したりしていた。プロセス番号だけで、状態を分ける（アプリの中の入力欄の切替は、DLL が確定して終わらせる）。"""
        m = re.match(r"^(\d+)_[0-9A-Fa-f]+$", ctx_id or "")
        return m.group(1) if m else (ctx_id or "")

    def _get_session(self, ctx_id: str) -> SessionState:
        cid = self._canon_ctx(ctx_id) or "default"
        sess = self._sessions.get(cid)
        if sess is None:
            sess = SessionState(ctx_id=cid, inp=ChaskiInputEngine(self.input_scheme))
            self._sessions[cid] = sess
            while len(self._sessions) > MAX_SESSIONS:
                self._sessions.popitem(last=False)
        else:
            sess.inp.scheme = self.input_scheme
            self._sessions.move_to_end(cid)
        return sess

    def _switch_active_ctx(self, ctx_id: str) -> SessionState:
        # v11: 窓の識別が空（ポインタが 0）の要求は、窓の切替として扱わない。いまの窓のまま処理する（打っている途中の未確定を消さない）
        if ctx_id and re.search(r"_0+$", ctx_id):
            ctx_id = ""
        ctx_id = self._canon_ctx(ctx_id)
        cid = ctx_id or self._active_ctx_id or "default"
        changed = (cid != self._active_ctx_id)
        sess = self._get_session(cid)
        if changed:
            if self.debug_keys:
                self.diag.write("CTX", f"窓の切替 {str(self._active_ctx_id)[-14:]} -> {cid[-14:]}（前の窓の状態は残す。新しい窓に、最初のキーが来たら、前の窓の未確定を捨てる）")
            # v11: 前の窓の未確定は、ここでは消さない。背景のアプリが、一瞬だけ窓を奪って、すぐ戻ることがある（旦那様は、窓を移っていない）。
            # 窓ごとの状態は、別々に持っているので、残しても、混ざらない。捨てるのは、新しい窓で、実際に、字が打たれたとき（_drop_other_sessions）。
            prev = self._sessions.get(self._active_ctx_id)
            if prev is not None:
                prev.pending_zenz = None
            self._active_ctx_id = cid
            if self.backend.connected:
                self.backend.reset_context()
                self.backend.set_ime_open(sess.ime_open)
                # 戻ってきた窓に、未確定が残っているなら、変換エンジンの状態を、その読みで作り直す
                if sess.inp.yomi and sess.junkai is None:
                    try:
                        sess.in_naoshi = False
                        sess.tab_idx = -1
                        sess.tab_cycle_items = []
                        sess.last_zenz = None
                        sess.last_out = self._convert_yomi_via_backend(sess, sess.inp.yomi)
                    except Exception as ex:
                        self.diag.write("WARN", f"窓に戻ったときの復元 error: {ex!r}")
        return sess

    def _drop_other_sessions(self, keep: "SessionState") -> None:
        """新しい窓で、字が打たれた。ほかの窓の未確定（前の窓に残っていたもの）は、もう戻らないので、捨てる。"""
        for cid_, other in list(self._sessions.items()):
            if other is keep:
                continue
            if other.inp.is_empty() and not other.kochaku_chunks and not other.has_preedit:
                continue
            if self.debug_keys:
                self.diag.write("CTX", f"新しい窓で字が打たれたので、前の窓（{str(cid_)[-14:]}）の未確定を捨てた（読み{len(other.inp.yomi)}字）")
            other.kochaku_chunks.clear()
            other.inp.clear()
            other.junkai = None
            other.tab_idx = -1
            other.tab_cycle_items = []
            other.pending_zenz = None
            other.has_preedit = False
            other.in_naoshi = False
            other.has_sakiyomi = False
            other.pins.clear()
            other.pin_pos.clear()
            other.selecting = None
            other.last_out = BackendOutput(activated=other.ime_open)

    def close(self) -> None:
        with self._lock:
            try:
                self.predictor.flush_history(stop_worker=True)
            except Exception as ex:
                self.diag.write("WARN", f"flush_history error: {ex}")
            try:
                self.zenz.shutdown_launched()
            except Exception as ex:
                self.diag.write("WARN", f"zenz.shutdown error: {ex}")
            try:
                if self.shunti is not None:
                    self.shunti.close()   # R-203
            except Exception as ex:
                self.diag.write("WARN", f"shunti.close error: {ex}")
            try:
                self.backend.close()
            except Exception as ex:
                self.diag.write("WARN", f"backend.close error: {ex}")
            self.diag.write("INFO", "ChaskiBrain v10.0 closed cleanly")

    def _read_json_val(self, path: str, key: str, default):
        try:
            if os.path.isfile(path):
                with open(path, "r", encoding="utf-8") as f:
                    d = json.load(f)
                    if key in d:
                        return d[key]
        except Exception:
            pass
        return default

    def _write_style_val(self, key: str, val) -> None:
        try:
            d = {}
            if os.path.isfile(STYLE_JSON_PATH):
                with open(STYLE_JSON_PATH, "r", encoding="utf-8") as f:
                    d = json.load(f)
            d[key] = val
            tmp = STYLE_JSON_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                json.dump(d, f, ensure_ascii=False, indent=2)
            os.replace(tmp, STYLE_JSON_PATH)
        except Exception as ex:
            self.diag.write("WARN", f"style save({key}) error: {ex}")

    def set_auto_commit_period(self, enabled: bool) -> None:
        self.auto_commit_period = bool(enabled)
        self._write_style_val("auto_commit_period", self.auto_commit_period)

    def set_show_live_ruby(self, enabled: bool) -> None:
        self.show_live_ruby = bool(enabled)
        self._write_style_val("show_live_ruby", self.show_live_ruby)

    def _bump_cb_gen(self, s: SessionState) -> int:
        s.cb_gen += 1
        s.pending_zenz = None
        return s.cb_gen

    def _sync_surrounding(self, s: SessionState, ev: dict) -> None:
        if "sur_left" in ev:
            s.sur_left = str(ev.get("sur_left") or "")[-600:]
            s.has_sur_left = True
        if "sur_right" in ev:
            s.sur_right = str(ev.get("sur_right") or "")[:40]

    def _effective_left_ctx(self, s: SessionState) -> Optional[str]:
        base = s.zenmyaku if len(s.zenmyaku) > len(s.sur_left) else (s.sur_left or s.zenmyaku)   # v11: 長いほう（DLL の周辺テキストは短い）
        combined = (base + s.kochaku_str)[-self.zenmyaku_max:]
        return combined or None

    def _dash_comma_ascii(self, s: SessionState, ch: str) -> str:
        """R-99: 直前の字で、「-」「,」を半角にするか。直前が半角の数字なら、ハイフン・コンマ。「-」は、半角の英字のあとも。それ以外は、空（和文: 「ー」「、」）。"""
        if s.inp.cursor > 0:
            prev = s.inp.yomi[s.inp.cursor - 1:s.inp.cursor]
        elif s.kochaku_str:
            prev = s.kochaku_str[-1:]
        elif s.has_sur_left:
            prev = s.sur_left[-1:]
        else:
            prev = (s.zenmyaku or "")[-1:]
        if not prev or not prev.isascii():
            return ""
        if prev.isdigit():
            return ch
        if ch == "-" and prev.isalpha():
            return ch
        return ""

    def _space_blank_only(self, s: SessionState) -> bool:
        """R-95: Space を空白の入力だけにするか（設定 space_inserts_blank、IME オン、ql・qz の途中でない）。"""
        return bool(self.space_inserts_blank and s.ime_open and not s.inp.np_en_pending)

    def _space_should_be_full_width(self, s: SessionState) -> bool:
        """IME オンの間の空白は全角（R-94、直前の字は見ない）。ql・qz の空白は別の道で半角。"""
        if not self.zenkaku_space_ja or not s.ime_open:
            return False
        if s.inp.np_en_pending or s.inp.pending_roma or s.inp.yomi:
            return False
        return True

    def _effective_right_ctx(self, s: SessionState) -> Optional[str]:
        return s.sur_right or None

    def _update_zenmyaku(self, s: SessionState, committed: str, back_delete: int = 0) -> None:
        if committed:
            self._note_zenz_acceptance(s, committed)
        if back_delete > 0:
            if s.zenmyaku:
                s.zenmyaku = s.zenmyaku[:-back_delete] if back_delete < len(s.zenmyaku) else ""
            if s.sur_left:
                s.sur_left = s.sur_left[:-back_delete] if back_delete < len(s.sur_left) else ""
        if committed:
            self._ketsugo_note(s, committed)
            if not self.secret_mode:
                clean_c = committed.strip("。、！？ \u3000\r\n")
                if 1 <= len(clean_c) <= 24:
                    self.last_committed_word = clean_c
            s.zenmyaku = (s.zenmyaku + committed)[-self.zenmyaku_max:]
            if s.has_sur_left:
                s.sur_left = (s.sur_left + committed)[-600:]

    def _convert_yomi_via_backend(self, s: SessionState, yomi: str) -> BackendOutput:
        if not yomi:
            s.last_zenz = None   # 入力が空になった。前の入力の Zenz の結果を、次の入力に持ち越さない
            self.backend.reset_context()
            return BackendOutput(activated=s.ime_open, consumed=True)
        if self.backend.is_native:
            assert isinstance(self.backend, NativeBackend)
            try:   # R-109: 直近の確定文の漢字を、文脈の語彙ボーナスに渡す（設定 ctx_bonus、既定 true）
                if getattr(self.backend, "ctx_bonus_enabled", False):
                    _zm = (s.zenmyaku or "")[-200:]
                    self.backend.ctx_kanji = frozenset(ch for ch in _zm if chr(0x4e00) <= ch <= chr(0x9fff))
                else:
                    self.backend.ctx_kanji = frozenset()
            except Exception:
                pass
            hint = ""
            lz = s.last_zenz
            # 持ち越すのは、いまの表示（前の打鍵の結果）が、その Zenz の読みで始まるときだけ。Esc・確定・窓の切替のあと（表示が空）は、持ち越さない。
            lo_keys = "".join(g.key for g in (s.last_out.segments or []))
            if self.CARRY_ZENZ and lz and len(lz[0]) >= 2 and yomi.startswith(lz[0]) and lo_keys.startswith(lz[0]) and not any(k in yomi for k in s.pins):
                # 打ち足したときも、すでに Zenz が決めた部分は、格子の最初の表示から効かせる。
                # ただし、いま打っている途中の最後の語は外す（「後者の他」の「他」に、打ち足した「め」が離れて付き、「ため」にならない）。
                segs_prev = s.last_out.segments or []
                if not self.CARRY_TRIM:
                    hint = lz[1]
                elif segs_prev and "".join(g.value for g in segs_prev) == lz[1] and "".join(g.key for g in segs_prev) == lz[0]:
                    hint = "".join(g.value for g in segs_prev[:-1])
                else:
                    hint = ""
            _out = self.backend.convert_yomi(
                yomi,
                bos_rid=s.kochaku_last_rid,
                pinned_map=self._pins(s, yomi),
                zenz_hint=hint,
                zenz_partial=bool(hint),
                right_lid=self._right_lid(s),
            )
            return self._shunti_apply(s, yomi, _out)   # R-203
        lctx = self._effective_left_ctx(s)
        rctx = self._effective_right_ctx(s)
        self.backend.reset_context()
        out = self.backend.send_char("", preceding_text=lctx, following_text=rctx, key_string=yomi)
        return out if out is not None else BackendOutput(activated=s.ime_open, consumed=True, segments=[Segment(SEG_UNDERLINE, yomi, yomi)])

    def _compute_caret_pos(self, s: SessionState, kassei_s: str, roma: str) -> int:
        if s.in_naoshi or s.junkai is not None or s.tab_idx >= 0:
            return -1
        ylen = len(s.inp.yomi)
        if ylen == 0 or s.inp.cursor >= ylen:
            return -1
        ko_len = len(s.kochaku_str)
        if s.last_out.segments and "".join(sg.value for sg in s.last_out.segments) == kassei_s:
            acc_y = 0
            acc_v = 0
            for sg in s.last_out.segments:
                kl = len(sg.key)
                vl = len(sg.value)
                if s.inp.cursor <= acc_y + kl:
                    frac = (s.inp.cursor - acc_y) / max(1, kl)
                    return ko_len + acc_v + int(round(vl * frac))
                acc_y += kl
                acc_v += vl
        return ko_len + min(len(kassei_s), s.inp.cursor)

    def _homophones_for_yomi(self, yomi: str, current_surface: str, mozc_pool=None) -> List[str]:
        y = to_hiragana(yomi.strip())
        cands: List[str] = []
        if current_surface:
            cands.append(current_surface)
        if not y:
            return cands
        pin_w = self.predictor.get_pinned(y)
        if pin_w and pin_w not in cands:
            cands.append(pin_w)
        if mozc_pool:
            for mc in mozc_pool[:12]:
                if mc.value and mc.value not in cands and mc.value not in self.predictor.blocked_words:
                    cands.append(mc.value)
                if len(cands) >= 9:
                    return cands
        if self.backend.is_native and isinstance(self.backend, NativeBackend):
            for w, _, _, _ in self.backend._lookup_nodes(y, limit=12):
                if w and w not in cands and w not in self.predictor.blocked_words:
                    cands.append(w)
                if len(cands) >= 9:
                    return cands
        for _, w in self.predictor._exact.get(y, ())[:9]:
            if w and w not in cands and w not in self.predictor.blocked_words:
                cands.append(w)
            if len(cands) >= 9:
                return cands
        if y not in cands and len(cands) < 9:
            cands.append(y)
        return cands

    def _record_chunk_to_katsubun(self, s: SessionState, chunk: KochakuChunk) -> None:
        if not chunk.surface:
            return
        cl = self._homophones_for_yomi(chunk.yomi, chunk.surface) if chunk.yomi else [it[0] for it in chunk.cands if it[0]]
        s.katsubun.append(
            surface=chunk.surface, yomi=chunk.yomi, cands=cl,
            explicit=chunk.explicit or chunk.from_pred,
            from_live=not (chunk.explicit or chunk.from_pred),
        )

    def _record_segments_to_katsubun(self, s: SessionState, segs: List[Segment], explicit: bool = False) -> None:
        if not segs:
            return
        np_err = s.last_zenz_p_err
        single = (len(segs) == 1)
        for sg in segs:
            y = to_hiragana(sg.key)
            cands = self._homophones_for_yomi(y, sg.value)
            s.katsubun.append(
                surface=sg.value, yomi=y, cands=cands,
                explicit=explicit, from_live=not explicit,
                neural_p_err=(np_err if single else None),
            )
        s.last_zenz_p_err = None
        s.last_zenz_text = ""

    def _overflow_kochaku_if_needed(self, s: SessionState) -> str:
        overflow = []
        while len(s.kochaku_chunks) > 1 and len(s.kochaku_str) > KOCHAKU_OVERFLOW_CHARS:
            head = s.kochaku_chunks.pop(0)
            self._record_chunk_to_katsubun(s, head)
            overflow.append(head.surface)
        return "".join(overflow)

    def _push_kochaku(self, s: SessionState, chunk: KochakuChunk) -> str:
        self._learn_defer_flush(s)
        self._el_chunk_end(s, "読点" if getattr(chunk, "by_comma", False) else ("予測" if getattr(chunk, "from_pred", False) else "固着"))   # R-212
        if chunk.surface:
            if (
                s.kochaku_chunks
                and chunk.surface.isascii()
                and not chunk.from_pred
                and s.kochaku_chunks[-1].surface.isascii()
                and not s.kochaku_chunks[-1].from_pred
                and len(s.kochaku_chunks[-1].surface) < 28
            ):
                s.kochaku_chunks[-1].surface += chunk.surface
            else:
                s.kochaku_chunks.append(chunk)
        return self._overflow_kochaku_if_needed(s)

    def _flush_kochaku(self, s: SessionState, to_katsubun: bool = True) -> str:
        chunks = list(s.kochaku_chunks)
        s.kochaku_chunks.clear()
        if to_katsubun:
            for ch in chunks:
                self._record_chunk_to_katsubun(s, ch)
        return "".join(ch.surface for ch in chunks)

    def _clear_all_ephemeral_state(self, s: SessionState, clear_katsubun: bool = True) -> None:
        self._bump_cb_gen(s)
        s.inp.clear()
        s.zenmyaku = ""
        s.sur_left = ""
        s.sur_right = ""
        s.has_sur_left = False
        s.kochaku_chunks.clear()
        if clear_katsubun:
            s.katsubun.clear()
        s.junkai = None
        s.commit_undo = None
        s.nw = None
        s.nw_prev = ""
        s.head_kw = ""
        s.last_zenz_p_err = None
        s.last_zenz_text = ""
        s.last_zenz = None   # 前の入力の Zenz の結果を、次の入力に持ち越さない
        s.visible_actions = []
        s.visible_cands_disp = []
        s.visible_cands_yomi = []
        s.tab_idx = -1
        s.tab_cycle_items = []
        s.focused_cand_id = None
        s.focused_cand_word = ""
        s.ghost_word = ""
        s.locked_ghost = None
        s.last_kageji_disp = ("", "none")
        s.has_preedit = False
        s.in_naoshi = False
        s.has_sakiyomi = False
        s.bs_revert_state = None
        s.last_out = BackendOutput(activated=s.ime_open)

    def _display_segments(self, s: SessionState, out: BackendOutput):
        """R-177: 画面に出す節。末尾の節は読みのまま、1つ前の読みにも同じ（始まり, 終わり）の節があった節だけ変換結果。
        生の節（out.segments・last_out）は変えない。返すのは（表示の節, 読みのまま見せている節があるか）。
        規則を使わない場合（設定オフ・削る／差し替え・変換窓・Tab・巡改・カーソルが途中・固定の語・漢直の字・無入力で解いた後）は、生の節のまま。"""
        segs = list(out.segments or [])
        y = s.inp.yomi
        s.disp_last = None
        try:
            if not segs or not y:
                s.disp_yomi, s.disp_cur, s.disp_prev, s.disp_ext, s.tail_released = "", None, None, False, False
                s.settled_segs = []
                return segs, False
            spans, acc = set(), 0
            for sg in segs:
                spans.add((acc, acc + len(sg.key)))
                acc += len(sg.key)
            if y != s.disp_yomi:
                old = s.disp_yomi
                if len(y) > len(old) and y.startswith(old):
                    s.disp_prev = set(s.disp_cur) if (old and s.disp_cur is not None) else set()
                    s.disp_ext = True
                else:
                    s.disp_prev, s.disp_ext = None, False
                s.disp_yomi = y
                s.tail_released = False
                s.disp_t = time.monotonic()
            s.disp_cur = spans
            _m = self._hd_mask_segs(s, segs, y)
            if _m is not segs:
                segs = _m
            _bsd = self._bs_display(s, segs, y) if s.bs_disp else None
            if _bsd is not None:
                s.disp_last = _bsd
                return _bsd, False
            s.disp_vis = [(g.key, g.value) for g in segs]
            if self.settle_wait:
                return self._settle_display(s, out, segs, y)
            if (not self.tail_reading or not s.disp_ext or s.disp_prev is None or s.tail_released
                    or s.input_mode != "hira" or not s.ime_open or s.tab_idx >= 0 or s.junkai is not None
                    or (out.has_cand_window and out.cand_focused_index is not None)
                    or s.inp.cursor < len(y)):
                return segs, False
            pins = self._pins(s)
            res, hidden, acc = [], False, 0
            for j, sg in enumerate(segs):
                a, b = acc, acc + len(sg.key)
                acc = b
                last = (j == len(segs) - 1)
                if ((last or (a, b) not in s.disp_prev) and sg.value and sg.key and sg.value != sg.key
                        and not (pins.get(sg.key) == sg.value) and not _CJK.search(sg.key)):
                    res.append(Segment(sg.annotation, sg.key, sg.key, sg.lid, sg.rid))
                    hidden = True
                else:
                    res.append(sg)
            s.disp_last = res   # 試験・診断用（表示の節）
            return res, hidden
        except Exception:
            return segs, False

    def _settle_display(self, s: SessionState, out: BackendOutput, segs, y: str):
        """R-191 静止待ち（MozKey の考え方を書き直した物）。静止（settle_wait_ms）するまで、前に静止して変換結果を見せた節のうち、
        読みの先頭と一致する範囲（読みと表記の対応が分かっている範囲）を保ち、新しい分は読みのまま見せる。静止したら（tail_idle）全体を変換結果で出し、
        その節を「静止して見せた節」にする。生の節（out.segments・last_out）は変えない。固定の語・漢直の字は、読みのままにしない。"""
        if (s.input_mode != "hira" or not s.ime_open or s.tab_idx >= 0 or s.junkai is not None
                or (out.has_cand_window and out.cand_focused_index is not None)
                or s.inp.cursor < len(y) or s.tail_released):
            s.settled_segs = [(sg.key, sg.value) for sg in segs]
            return segs, False
        pins = self._pins(s)
        res, pos = [], 0
        for k, v in s.settled_segs:
            if k and y[pos:pos + len(k)] == k:
                res.append(Segment(SEG_UNDERLINE, v, k, 0, 0))
                pos += len(k)
            else:
                break
        hidden, acc = False, 0
        for sg in segs:
            a, b = acc, acc + len(sg.key)
            acc = b
            if b <= pos:
                continue
            if a >= pos and (not sg.value or sg.value == sg.key or pins.get(sg.key) == sg.value or _CJK.search(sg.key)):
                res.append(sg)
            else:
                part = y[max(a, pos):b]
                res.append(Segment(sg.annotation, part, part, sg.lid, sg.rid))
                if sg.value != sg.key:
                    hidden = True
        s.disp_last = res
        return res, hidden

    def _split_preedit(self, out: BackendOutput, segs=None) -> Tuple[str, str, str]:
        if segs is None:
            segs = out.segments
        if not out.segments:
            return ("", "", "")
        if out.has_cand_window and out.cand_focused_index is not None:
            hi_idx = -1
            for i, seg in enumerate(out.segments):
                if seg.annotation == SEG_HIGHLIGHT:
                    hi_idx = i
                    break
            if hi_idx >= 0:
                hi_end = hi_idx + 1
                while hi_end < len(out.segments) and out.segments[hi_end].annotation == SEG_HIGHLIGHT:
                    hi_end += 1   # 文節の単位（節が続いて強調されるとき）は、続きも強調に含める
                pre = "".join(sg.value for sg in out.segments[:hi_idx])
                cur = "".join(sg.value for sg in out.segments[hi_idx:hi_end])
                post = "".join(sg.value for sg in out.segments[hi_end:])
                return (pre, cur, post)
        return ("", "".join(sg.value for sg in segs), "")



    def _pins(self, s: SessionState, yomi: Optional[str] = None) -> Dict[str, str]:
        """全体の固定（先頭固定）に、いまの入力の間だけの固定を足す。入力が空になれば捨てる。"""
        y = s.inp.yomi if yomi is None else yomi
        self._bcp_expire(s)
        if not s.inp.yomi:
            s.pins.clear()
            s.pin_pos.clear()
            s.selecting = None
            s.bs_pinned = None
            s.bs_disp = None
        # v11: この入力の間の固定は、位置も表記も動かさない（バックエンドの読み取り専用の固定）。
        # 固定した位置にある語だけ。同じ読みが別の所にあっても、そこは固定しない（「た」を「他」に固定したら「ため」が割れる）。
        try:
            self.backend.hard_pin = {k: (w, s.pin_pos[k]) for k, w in s.pins.items()
                                     if k in s.pin_pos and y[s.pin_pos[k]:s.pin_pos[k] + len(k)] == k}
        except Exception:
            pass
        if not s.pins:
            return self.predictor.pinned
        m = dict(self.predictor.pinned)
        for k, w in s.pins.items():
            if k in y:
                m[k] = w
        return m



    def _kochaku_rid_for(self, reading: str, word: str) -> int:
        """R-189: 予測・Tab で選んで固着する語の、左端へ渡す品詞番号。辞書に（読み, 表記）があればその本来の rid、なければ名詞の既定。"""
        if not getattr(self, "kochaku_real_rid", True) or not reading or not word:
            return DEFAULT_NOUN_ID
        try:
            nb = self.backend
            if isinstance(nb, NativeBackend):
                for w_, l_, r_, c_ in nb._lookup_nodes(reading, limit=18):
                    if w_ == word and r_:
                        return int(r_)
        except Exception:
            pass
        return DEFAULT_NOUN_ID

    _PARTICLE_CH = set("はがをにでとのもへやか")
    RIGHT_LID = False   # 右の文字の頭が助詞のとき、その品詞との接続を使う。試験では「あめ｜が咲く」が「編め」になり悪化したので、既定は切る

    def _right_lid(self, s: SessionState) -> Optional[int]:
        """カーソルの右の文字の頭が助詞なら、その品詞の左 ID（変換の末尾の接続コストに使う）。なければ None。"""
        nb = self.backend
        if not self.RIGHT_LID:
            return None
        r = s.sur_right.lstrip() if s.sur_right else ""
        if not r or r[0] not in self._PARTICLE_CH or not (nb.is_native and isinstance(nb, NativeBackend)):
            return None
        cache = getattr(self, "_rl_cache", None)
        if cache is None:
            cache = self._rl_cache = {}
        ch = r[0]
        if ch not in cache:
            lid = None
            for w, l_, r_, c in nb._lookup_nodes(ch, limit=12):
                if w == ch:
                    lid = l_
                    break
            cache[ch] = lid
        return cache[ch]


    ZENZ_REJECT_LIMIT = 1       # 拒否がこの回数以上で
    ZENZ_REJECT_RATIO = 0.5     # 拒否 ÷（拒否＋受け入れ）がこの比率以上なら、その補正は出さない（モズッキー君の既定に倣う）

    def _load_zenz_blocks(self) -> None:
        self._zenz_rej = {}
        self._zenz_acc = {}
        try:
            import chaski_learn
            for r in chaski_learn.read_records():
                k = (r.get("y"), r.get("w"))
                if r.get("rej"):
                    self._zenz_rej[k] = self._zenz_rej.get(k, 0) + 1
                elif r.get("acc"):
                    self._zenz_acc[k] = self._zenz_acc.get(k, 0) + 1
        except Exception as ex:
            self.diag.write("WARN", f"zenz block load error: {ex}")

    def _zenz_is_blocked(self, k) -> bool:
        rj = self._zenz_rej.get(k, 0)
        if rj < self.ZENZ_REJECT_LIMIT:
            return False
        return rj / float(rj + self._zenz_acc.get(k, 0)) >= self.ZENZ_REJECT_RATIO

    def _note_zenz_rejection(self, s: SessionState) -> None:
        """Zenz の補正を、旦那様が元に戻した。記録する（シークレットでは記録しない）。受け入れの回数と合わせた比率で、出さなくする。"""
        lz = s.last_zenz
        if not lz or self.secret_mode or not hasattr(self, "_zenz_rej"):
            return
        k = (lz[0], lz[1])
        try:
            import chaski_learn
            chaski_learn.append(lz[0], lz[1], self._effective_left_ctx(s) or "", False, rej=True)
        except Exception:
            pass
        self._zenz_rej[k] = self._zenz_rej.get(k, 0) + 1
        s.last_zenz = None
        if self._zenz_is_blocked(k):
            self.last_log = "この補正は出さないことにしました"

    def _note_zenz_acceptance(self, s: SessionState, committed: str) -> None:
        """Zenz の補正が、そのまま確定された（表示でなく、確定した時点）。受け入れとして数える。"""
        lz = s.last_zenz
        if not lz or self.secret_mode or not lz[1] or lz[1] not in committed or not hasattr(self, "_zenz_acc"):
            if committed:
                s.last_zenz = None   # 確定したら、この入力の Zenz の結果は終わり
            return
        k = (lz[0], lz[1])
        try:
            import chaski_learn
            if (not chaski_learn.is_unit(lz[0], lz[1]) or chaski_learn.is_purged(lz[0], lz[1])
                    or chaski_learn.normalize_unit(lz[0], lz[1], 0) != (lz[0], lz[1])
                    or chaski_learn.fragment_reason(lz[0], lz[1], False)):   # R-124
                s.last_zenz = None   # 文は、学習の対象にしない（補正の受け入れも、同じ単位の検査を通す）
                return
        except Exception:
            pass
        self._zenz_acc[k] = self._zenz_acc.get(k, 0) + 1
        try:
            import chaski_learn
            rec = {"t": int(time.time()), "y": lz[0], "w": lz[1], "l": "", "x": False, "acc": True}
            with chaski_learn._lock:
                with open(chaski_learn.LOG_PATH, "a", encoding="utf-8", newline="\n") as f:
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception:
            pass
        s.last_zenz = None

    def _seg_is_fixed(self, s: SessionState, key: str, pos: int) -> bool:
        return bool(key) and key in s.pins and s.pin_pos.get(key) == pos

    def _auto_flags(self, s: SessionState) -> List[bool]:
        """各節が、自動か（固定でないか）。選択中の節は、まだ固定でないので、自動に数える。"""
        nb = self.backend
        segs = nb._segments if (nb.is_native and isinstance(nb, NativeBackend)) else []
        flags, pos = [], 0
        for sg in segs:
            flags.append(not self._seg_is_fixed(s, sg.key, pos))
            pos += len(sg.key)
        return flags

    def _on_bracket_stop(self) -> bool:
        """変換中で、焦点が括弧の節に乗っている（括弧の手前で止まっている）か。設定 bracket_stop（既定 true）。"""
        nb = self.backend
        try:
            return bool(getattr(self, "bracket_stop", True) and nb.is_native and isinstance(nb, NativeBackend) and nb._in_conv and nb._segments
                        and getattr(nb, "bracket_alone", True) and nb.is_bracket_seg(nb._focus_seg))
        except Exception:
            return False

    def _wall_lo(self, nb) -> Optional[int]:
        """括弧は壁（2026-12-29、旦那様ご本人の「変換キーや左右キーを使った時に、括弧をまたいで動く」）: 変換キーの対象を探す範囲の、左端の節の番号。
        閉じていない開き括弧があれば、いちばん後ろのその開き括弧の次から。読みの終わりが閉じ括弧なら、その対応する開き括弧の次から。
        どちらでもなければ（括弧が無い・括弧の後ろに外の語が続く）、None（従来どおり、壁なし）。設定 bracket_wall（既定 true）。"""
        if not getattr(self, "bracket_wall", True) or not getattr(nb, "bracket_alone", True):
            return None
        segs = nb._segments
        if not segs:
            return None
        stack = []   # 開き括弧の節の番号
        match = {}
        last_closer = -1
        for i, sg in enumerate(segs):
            if not nb.is_bracket_seg(i):
                continue
            c0 = (sg.key or sg.value or "")[:1]
            cat = unicodedata.category(c0) if c0 else ""
            if cat in ("Ps", "Pi"):
                stack.append(i)
            elif cat in ("Pe", "Pf"):
                last_closer = i
                if stack:
                    match[i] = stack.pop()
        if stack:
            return stack[-1] + 1
        if last_closer == len(segs) - 1 and last_closer in match:
            return match[last_closer] + 1
        if getattr(self, "bracket_close_pin", False) and last_closer in match and last_closer < len(segs) - 1:
            return last_closer + 1   # 閉じた括弧のあとに続きがある: 変換キーの最初の対象は、続き（左の外の語や括弧の中へは飛ばない）
        return None

    def _initial_focus_index(self, s: SessionState, walled: bool = True) -> Optional[int]:
        """v11（状態の仕様・2026-12-02 の簡略化）: 変換キーの最初の焦点。最後の読点より後ろ（いまの読みの全体。読点より前は固着で、読みの外）の、
        最も左の自動の節。固定した節は、飛ばす（固定は、変換されてしまう不安を消すための状態）。
        自動の節が無ければ -1（何も起きない）。バックエンドが違う・節が無いときは None。
        （キャレットの位置では決めない。2026-12-02 に廃止。旧: キャレット直前の節。）"""
        nb = self.backend
        if not (nb.is_native and isinstance(nb, NativeBackend)) or not nb._segments:
            return None
        lo_ = self._wall_lo(nb) if walled else None
        if (walled and lo_ is not None and getattr(self, "bracket_close_pin", False) and s.__dict__.get("bcp")
                and getattr(nb, "bracket_alone", True) and nb.is_bracket_seg(len(nb._segments) - 1)):
            # 閉じ括弧の直後（続きを打つ前）: 変換キーは、括弧の中を対象にする（固定してあっても。読点の直後に変換キーで戻れるのと揃える）
            for i in range(lo_, len(nb._segments)):
                if not nb.is_bracket_seg(i) and (not getattr(nb, "bunsetsu_focus", False) or nb._seg_head(i)):
                    return i
        for i, a_ in enumerate(self._auto_flags(s)):
            if lo_ is not None and i < lo_:
                continue   # 括弧は壁: 括弧の外（左）の節は、変換の対象にしない
            if getattr(nb, "bracket_alone", True) and nb.is_bracket_seg(i):
                continue   # 括弧は、変換の対象にしない
            if a_ and (not getattr(nb, "bunsetsu_focus", False) or nb._seg_head(i)):
                return i
        if lo_ is not None and lo_ >= 1:
            # 括弧の中に、変えられる節が無い（開き括弧を打った直後など）: 何も起きないのではなく、括弧の外へ出て、開き括弧のすぐ左の節を対象にする（入れ子でも、外へ順に）。
            # 括弧そのものは対象にしない（記号ごとの例外は作らない）。（2026-12-29、旦那様ご本人の「彼はを変換できないとダメじゃない？」）
            flags_ = self._auto_flags(s)
            for i in range(min(lo_ - 2, len(flags_) - 1), -1, -1):
                if nb.is_bracket_seg(i) or not flags_[i]:
                    continue
                h_ = i
                if getattr(nb, "bunsetsu_focus", False) and not nb._seg_head(i):
                    try:
                        h_ = nb.bun_head_of(i)
                    except Exception:
                        h_ = i
                if 0 <= h_ < len(flags_) and flags_[h_] and not nb.is_bracket_seg(h_):
                    return h_
        return -1

    def _hide_cands(self, resp: dict) -> dict:
        """幅を変えている間は、候補窓を出さない（候補を選ぶ操作ではないため）。状態は変えず、応答の候補だけを空にする。"""
        try:
            resp.update({"cands": [], "cand_descs": [], "cand_nums": [], "cand_total": 0, "cand_mode": "none",
                         "show_nums": False, "sel_idx": -1, "page_cur": 1, "page_total": 1})
        except Exception:
            pass
        return resp

    def _move_focus(self, s: SessionState, direction: int):
        """変換中の左右キー・Ctrl+左右: 隣の節へ動く（読点より後ろの、自動の節も固定の節も。2026-12-03 の再進入）。
        離れる節は、見えている表記のまま固定（固定の節を、直さずに離れれば、そのまま固定）。端なら、動かない。
        固定の節に焦点が置かれても、続きの入力・ライブ変換・変換キーの1回目に対する保護は変わらない。変換を終えると、通常の固定に戻る。"""
        nb = self.backend
        if getattr(nb, "bunsetsu_focus", False) and nb._segments and getattr(self, "bracket_stop", True) and getattr(nb, "bracket_alone", True):
            # 括弧は壁・括弧で一度止まる（2026-12-29、旦那様ご本人の「変換キーや左右キーを使った時に、括弧をまたいで動く」）:
            #   括弧は、それ自体が1つの文節。括弧の手前で一度止まり（焦点が括弧に乗る）、もう一度押すと、括弧（の並び）を越えて向こうの節へ進む。
            n_ = len(nb._segments)
            cur_ = nb._focus_seg
            if nb.is_bracket_seg(cur_):
                if direction > 0:
                    j_ = cur_
                    while j_ + 1 < n_ and nb.is_bracket_seg(j_ + 1):
                        j_ += 1
                    i = j_ + 1 if j_ + 1 < n_ else None
                else:
                    j_ = cur_
                    while j_ - 1 >= 0 and nb.is_bracket_seg(j_ - 1):
                        j_ -= 1
                    i = nb.bun_head_of(j_ - 1) if j_ - 1 >= 0 else None
            else:
                f_, e_ = nb.unit_range()
                if direction > 0:
                    i = e_ if e_ < n_ else None
                else:
                    i = nb.bun_head_of(f_ - 1) if f_ > 0 else None
        elif getattr(nb, "bunsetsu_focus", False) and nb._segments:
            i = nb.bun_target(direction)   # 文節の単位で動く（自立語＋付属語）
        else:
            i = nb._focus_seg + direction
            if getattr(nb, "bracket_alone", True) and nb._segments:   # 括弧は飛ばす
                while 0 <= i < len(nb._segments) and nb.is_bracket_seg(i):
                    i += direction
        if i is not None and 0 <= i < len(nb._segments):
            self._fix_focus_leaving(s)
            nb.focus_segment(i)
        return nb._make_output(consumed=True)

    def _pred_learn_unit(self, act, full_val: str):
        """v11: 予測を選んだとき、学習するのは、選んだ語の部分だけ（読み, 表記）。手前の、すでにあった部分は含めない。
        全体が、そのまま語（Mozc 候補・日付など）なら、全体。語の部分の読みが、分からないとき（融合予測でない、手前付きの予測）は、None。"""
        try:
            if act[0] != "pred" or len(act) < 4:
                return None
            _, fv, py, pw = act[0], act[1], act[2], act[3]
            if not py or not pw:
                return None
            if full_val == pw:
                return (py, pw)
            tail = self._fusion_tail.get((py, pw))
            if tail:
                return (tail, pw)
        except Exception:
            pass
        return None

    def _sync_shunti(self) -> None:
        """R-203: 設定 shunti に合わせて、shunti の変換プロセスを、起こす（背景。打鍵は待たない）か、止める。"""
        try:
            if self.shunti_on:
                if self.shunti is None:
                    self.shunti = ShuntiClient(log=lambda k, m: self.diag.write(k, m))
                self.shunti.start_async()
            elif self.shunti is not None:
                self.shunti.close()
                self.shunti = None
        except Exception as ex:
            self.shunti = None
            try:
                self.diag.write("WARN", f"shunti sync error: {type(ex).__name__}")
            except Exception:
                pass

    def _shunti_apply(self, s: SessionState, yomi: str, out: BackendOutput) -> BackendOutput:
        """R-208: shunti の融合（R-203）のあと、表記の慣性をかける。慣性は表示（と確定）の節の列にだけ効く。"""
        sc = self.shunti
        if sc is not None:
            sc.last_extra = None
        out = self._shunti_apply0(s, yomi, out)
        try:
            ex = sc.last_extra if sc is not None else None
            return self._inertia_post(out, self._shunti_gap_fn(ex), self.inertia_s)
        except Exception:
            return out

    @staticmethod
    def _shunti_gap_fn(extra):
        """R-208: shunti の上位の経路から、語 old と new の入れ替えの費用の差（経路の組のうち、その1語だけが違うもの）。見つからなければ None（＝差が大きい扱い）。"""
        if not extra:
            return lambda k, new, old: None
        _, costs, texts = extra
        def gap(k, new, old):
            best = None
            for i in range(len(texts)):
                for j in range(len(texts)):
                    if i == j or len(texts[i]) != len(texts[j]) or i >= len(costs) or j >= len(costs):
                        continue
                    d = [(a, b) for a, b in zip(texts[i], texts[j]) if a != b]
                    if len(d) == 1 and d[0] in ((old, new), (new, old)):
                        g = abs(costs[j] - costs[i])
                        best = g if best is None else min(best, g)
            return best
        return gap

    @staticmethod
    def _nag_gap_fn(zr, shown_text: str, offset: int = 0):
        """R-208: nagamochi の対数確率の差。画面に出ている文字列 shown_text と神経の出力 zr.text が最初に違う位置のトークンで、
        神経の選びと、画面側の字から始まる別のトークンの差。取れない（上位に無い）ときは None（＝差が大きい扱い）。"""
        def gap(k, new, old):
            try:
                probs = getattr(zr, "probs", None)
                if not probs:
                    return None
                n_txt = zr.text[offset:] if offset else zr.text
                d_txt = shown_text[offset:] if offset else shown_text
                idx = 0
                while idx < min(len(n_txt), len(d_txt)) and n_txt[idx] == d_txt[idx]:
                    idx += 1
                if idx >= len(d_txt):
                    return None
                pos = 0
                for tok, lp, tops in probs:
                    if pos <= idx < pos + max(1, len(tok)):
                        alts = [z_lp for z_tok, z_lp in tops if z_tok[:1] == d_txt[idx:idx + 1] and z_tok != tok]
                        return (lp - alts[0]) if alts else None
                    pos += len(tok)
                return None
            except Exception:
                return None
        return gap

    def _inertia_post(self, out: BackendOutput, gap_fn, threshold: float) -> BackendOutput:
        """R-208: 表記の慣性。設定 inertia が false・変換中・固定した語・学習した語には、何もしない。"""
        try:
            nb = self.backend
            if not self.inertia_on or not (nb.is_native and isinstance(nb, NativeBackend)):
                return out
            nb.INERTIA = True
            nb.INERTIA_S = float(self.inertia_s)
            nb.INERTIA_N = float(self.inertia_n)
            nb.INERTIA_VARIANT = bool(self.inertia_variant)
            segs = nb.inertia_apply(gap_fn, float(threshold))
            return out if segs is None else _dc_replace(out, segments=segs)
        except Exception:
            return out

    def _shunti_apply0(self, s: SessionState, yomi: str, out: BackendOutput) -> BackendOutput:
        """R-203: 格子の結果に、shunti の出力を、既存の融合（apply_zenz_hint）で重ねる。割り付けられない部分・固定した語・
        学習した語（門・保護）は、格子のまま。使えない・遅い・失敗のときは、何もしない（格子の表示のまま）。"""
        sc = self.shunti
        if sc is None or not self.shunti_on or len(yomi) < 2 or not (self.backend.is_native and isinstance(self.backend, NativeBackend)):
            return out
        if not all(("ぁ" <= ch <= "ゖ") or ch == "ー" for ch in yomi):
            return out   # 漢字や記号を含む読み（交ぜ書き・数字など）は、shunti に渡さない（仮名だけ）
        try:
            text = sc.convert(yomi, left_ctx=(self._effective_left_ctx(s) or "")[-60:], timeout_ms=self.shunti_timeout_ms)
            if not text or text == "".join(g.value for g in (out.segments or [])):
                return out
            if self.shunti_particle_gap > 0:
                text = self._shunti_particle_pick(yomi, out, text, getattr(sc, "last_extra", None))
                if not text or text == "".join(g.value for g in (out.segments or [])):
                    return out
            out2, adopted = self.backend.apply_hint_keep_learned(text, pinned_map=self._pins(s, yomi), gate=True)   # 門オン（学習した語が出なくなる数が 0）＋学習した語が消えるなら採らない
            return out2 if adopted else out
        except Exception as ex:
            try:
                self.diag.write("WARN", f"shunti apply error: {type(ex).__name__}")
            except Exception:
                pass
            return out

    @staticmethod
    def _lit_positions(yomi: str, s: str) -> set:
        """R-215: 読み yomi のうち、表示 s に、そのまま仮名で残っている位置。"""
        import difflib
        P = set()
        for a, _b, n in difflib.SequenceMatcher(None, yomi, s, autojunk=False).get_matching_blocks():
            P.update(range(a, a + n))
        return P

    def _shunti_particle_pick(self, yomi: str, out: BackendOutput, text: str, extra) -> str:
        """R-215（案Y）: 格子の1位が助詞（品詞 260〜440・仮名のまま）と切った所を、shunti だけが語に取ったとき、
        その取り方と、助詞を残す次点の経路の費用の差が、境（shunti_particle_gap）以上でなければ、助詞を残す経路を使う。
        格子と shunti が揃って語に取ったときは、そのまま。失敗・経路が無いときは、何もしない（text をそのまま返す）。"""
        try:
            if not extra or len(extra) < 3 or len(yomi) < 3:
                return text
            _g, costs, texts = extra
            watch = set(); p = 0
            for g in (out.segments or []):
                k = g.key or ""
                if 260 <= int(g.lid) <= 440 and g.value == k and k:
                    watch.update(range(p, p + len(k)))
                p += len(k)
            if not watch:
                return text
            m0 = self._lit_positions(yomi, text)
            if all(q in m0 for q in watch if q < len(yomi)):
                return text
            best = None
            for j in range(1, min(len(texts), len(costs))):
                tj = "".join(texts[j])
                if all(q in self._lit_positions(yomi, tj) for q in watch if q < len(yomi)):
                    gp = costs[j] - costs[0]
                    if best is None or gp < best[0]:
                        best = (gp, tj)
            if best is not None and best[0] < self.shunti_particle_gap:
                return best[1]
        except Exception:
            pass
        return text

    def _sync_gate(self) -> None:
        """R-101: 設定（zenz_gate・zenz_gate_min_len・zenz_gate_mode）を、変換エンジンへ渡す。"""
        nb = self.backend
        if nb.is_native and isinstance(nb, NativeBackend):
            nb.ZENZ_GATE = bool(self.zenz_gate) and not getattr(self.zenz, "supports_history", False)   # R-102: nagamochi（履歴つき）では、門を使わない（測定で、門が誤差の範囲で、わずかに悪化）
            nb.GATE_MIN_LEN = max(2, int(self.zenz_gate_min_len))
            nb.learn_ctx = bool(getattr(self, "learn_ctx", True))   # R-174
            nb.learn_short_cap = max(0, int(getattr(self, "learn_short_cap", 300)))
            nb.EXT_LONG = bool(getattr(self, "window_long_words", True))   # R-116
            nb.MOSHIKA = bool(getattr(self, "moshika_candidate", True))   # R-126
            nb.GATE_MODE = self.zenz_gate_mode if self.zenz_gate_mode in ("A", "B", "C") else "A"
            nb.GATE_LONG_KANJI = bool(getattr(self, "gate_long_kanji", True))   # R-127
            nb.GATE_SPLIT_KANJI = bool(getattr(self, "gate_split_kanji", True))   # R-129
            nb.GATE_SPLIT_WIDE = bool(getattr(self, "gate_split_wide", True))   # R-133
            nb.bunsetsu_focus = bool(getattr(self, "bunsetsu_focus", True))
            nb.kbest_cands = bool(getattr(self, "kbest_cands", True))
            nb.bracket_alone = bool(getattr(self, "bracket_alone", True))
            nb.verb_unit_cands = bool(getattr(self, "verb_unit_cands", True))
            nb.resize_kana_unit = bool(getattr(self, "resize_kana_unit", True))
            nb.GATE_SPLIT_ATTACH_OK = bool(getattr(self, "gate_split_attach_ok", True))
            nb.KEEP_LEARNED_GUARD = bool(getattr(self, "shunti_learned_guard", False))   # R-217
            nb.ZENZ_PROTECT = bool(getattr(self, "zenz_protect", True))   # R-196
            nb.ZENZ_REPAIR = bool(getattr(self, "zenz_repair", True))   # R-197
            nb.EN_SECOND = bool(getattr(self, "en_second", False))   # R-143
            nb.STICKY_BONUS = max(0, int(getattr(self, "sticky_juku", 1500)))   # R-142
            nb.STICKY_VARIANT = bool(getattr(self, "sticky_variant", True))   # R-176
            nb.NUMERAL_KANJI_PEN = max(0, int(getattr(self, "kansuji_over_arabic_cost", 3000)))   # R-182
            nb.LONG_DICT_BONUS = int(getattr(self, "long_dict_bonus", 2500))   # R-134
            nb.TWO_SPLIT_PEN = max(0, int(getattr(self, "two_char_split_pen", 1500)))   # R-185
            nb.LONG_DICT_MORA = max(2, int(getattr(self, "long_dict_mora", 6)))   # R-184
            _lay0 = (nb.teikei_enabled, nb.jmdict_enabled, getattr(nb, "idiom_enabled", False), nb.name_tier_enabled, nb.works_enabled, nb.works_margin)
            nb.teikei_enabled = bool(getattr(self, "teikei_dict", True))   # R-137
            nb.jmdict_enabled = bool(getattr(self, "jmdict_dict", True))   # R-138
            nb.idiom_enabled = bool(getattr(self, "idiom_layer", True))   # R-200
            nb.name_tier_enabled = bool(getattr(self, "name_tier", True))   # R-214
            nb.works_enabled = bool(getattr(self, "works_layer", True))
            nb.works_margin = max(0, int(getattr(self, "works_margin", 300)))
            _fusion.WORKS_ON = nb.works_enabled
            if _lay0 != (nb.teikei_enabled, nb.jmdict_enabled, nb.idiom_enabled, nb.name_tier_enabled, nb.works_enabled, nb.works_margin):
                nb._nodes_gen += 1   # R-218: 辞書の層の入切が変わった。予測の覚えた状態を使わない
                try:
                    nb._yomi_cache.clear()
                except Exception:
                    pass

    def _dict_missing(self) -> bool:
        """R-183: 本体の辞書が使えないか。初回の案内・不具合の報告に使う。"""
        try:
            bk = self.backend
            return bool(getattr(bk, "is_native", False)) and getattr(bk, "_db", None) is None
        except Exception:
            return False

    def _bug_report_text(self) -> str:
        """R-183: 不具合の報告の文面。版・環境・件数だけ。入力した文字・語・文は、含めない。"""
        import platform
        L = []
        L.append("【はゆま 不具合の報告】（下の「起きたこと」を書いてから、自分で送ってください。送る前に、全文を読んで、消したい行は消せます）")
        L.append("")
        L.append("■ 起きたこと（自分で書く）:")
        L.append("■ 期待したこと（自分で書く）:")
        L.append("■ 毎回起きるか（毎回／ときどき／1回だけ／分からない）:")
        L.append("■ 使っていたアプリの名前:")
        L.append("")
        L.append("■ 版: " + version_text())
        L.append("■ OS: " + platform.platform() + "／Python " + platform.python_version())
        try:
            L.append("■ 辞書: " + ("見つかりません（変換されず、仮名のままになります）" if self._dict_missing() else "あり"))
        except Exception:
            pass
        try:
            _ic = getattr(self.zenz, "is_connected", False)
            _ic = _ic() if callable(_ic) else _ic
            L.append("■ 神経モデル: " + ("接続あり" if _ic else "なし（格子のみで動いています）"))
        except Exception:
            pass
        L.append("")
        if not self.diag_consent:
            L.append("■ 診断: オフです。設定の「診断の記録を取る」をオンにして、現象を再現してから、もう一度この報告を作ると、件数が付きます。")
        else:
            lv = {}
            slow = 0
            slow_max = 0.0
            for pth in (DIAG_LOG_PATH + ".1", DIAG_LOG_PATH):
                try:
                    with open(pth, "r", encoding="utf-8", errors="replace") as f:
                        for ln in f:
                            m = re.match(r"\[[^\]]*\] \[([A-Z]+)\]", ln)
                            if not m:
                                continue
                            k = m.group(1)
                            lv[k] = lv.get(k, 0) + 1
                            if k == "SLOW":
                                slow += 1
                                mm = re.search(r"took ([0-9.]+)ms", ln)
                                if mm:
                                    slow_max = max(slow_max, float(mm.group(1)))
                except OSError:
                    pass
            L.append("■ 診断（件数だけ。文字・語は含みません）: " + ("、".join(f"{k} {v}件" for k, v in sorted(lv.items())) or "記録なし"))
            if slow:
                L.append(f"■ 遅い処理（500ms 超の目安）: {slow}件、最大 {slow_max:.0f}ms")
        try:
            n = 0
            for pth in (CRASH_LOG_PATH_GUESS,):
                if os.path.isfile(pth):
                    with open(pth, "r", encoding="utf-8", errors="replace") as f:
                        n += sum(1 for _ in f)
            L.append(f"■ 落ちた記録: {n}行（中身は含めません。必要なら、別に、自分の判断で添付）")
        except Exception:
            pass
        return "\n".join(L)

    def _log_engine(self, yomi: str, zr, chg=None, can_zenz: bool = True) -> None:
        """R-141: 変換のたびに、どのエンジンが答え、格子の1位がどうなったかを、診断ログに1行で残す。
        書くのは、エンジン名・読みの拍数・採否の型・遅延だけ（読み・語は書かない）。設定 diag_engine で止める。"""
        if not getattr(self, "diag_engine", True):
            return
        try:
            nb = self.backend
            cur = self.zenz
            if hasattr(cur, "_cur"):
                cur = cur._cur()
            eng = {"NagamochiClient": "nagamochi", "ZenzClient": "Zenz"}.get(type(cur).__name__, type(cur).__name__)
            mora = mora_len(yomi or "")
            if zr is None:
                self.diag.write("ENG", f"エンジン=格子のみ 拍={mora} 型={'神経の出力なし' if can_zenz else '神経に聞かず'} ")
                return
            la = getattr(nb, "last_align", None) or {}
            res = la.get("result", "")
            if chg:
                kind = "採用（格子の1位と違う）"
            elif res == "gated":
                g = la.get("gate", "") or ""
                kind = "門で棄却（" + ("R-127" if "R-127" in g else "R-129/133" if "R-129" in g else "門A") + "）"
            elif res == "no_align":
                kind = "割り付け不能で不採用"
            elif res == "pin_blocked":
                kind = "固定で不採用"
            else:
                surf = "".join(sg.value for sg in (getattr(nb, "_segments", None) or []))
                kind = "格子と同じ" if surf == zr.text else "不採用（その他）"
            hist = 1 if (type(cur).__name__ == "NagamochiClient" and getattr(cur, "_hist", None)) else 0
            self.diag.write("ENG", f"エンジン={eng} 拍={mora} 型={kind} 遅延={zr.latency_ms:.0f}ms キャッシュ={1 if zr.from_cache else 0} 履歴あり={hist}")
        except Exception:
            pass

    def _log_align(self) -> None:
        """補正（Zenz）を割り付けた結果を、1行で残す: 時刻・読み・Zenz の出力・割り付け（節の列）・結果・融合の疑いの数。"""
        nb = self.backend
        la = getattr(nb, "last_align", None) if (nb.is_native and isinstance(nb, NativeBackend)) else None
        if not la:
            return
        try:
            from backends.native_backend import fused_kana_segments
            segs = la.get("segs", [])
            fused = fused_kana_segments(segs)
            cut = lambda t, n_: (t if len(t) <= n_ else t[:n_] + "…")
            body = "|".join((k if k == v else f"{k}>{v}") for k, v in segs)
            ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            if la.get("result") == "gated":
                self.diag.write("GATE", f"Zenz の補正を止めた: 読み{len(la.get('y', ''))}字 Zenz{len(la.get('zh', ''))}字 理由={la.get('gate', '')}")   # 語は書かない（2026-12-14）
            _write_align_log(f"{ts}\t{la.get('result')}\t{la.get('mode')}\tfused={len(fused)}\t{cut(la.get('y', ''), 40)}\t{cut(la.get('zh', ''), 40)}\t{cut(body, 200)}" + (f"\t疑い={','.join(fused)}" if fused else ""))
        except Exception:
            pass

    def _snapshot_pins(self, s: SessionState) -> None:
        """変換を始める前の固定の状態を覚える（Esc で、直した分をすべて戻すため）。"""
        s.pins_before_conv = (dict(s.pins), dict(s.pin_pos))
        try:   # R-212: 変換を始める前の、節ごとの表記（直す前の表記。手直しの記録の材料。字は記録の直前まで持つだけ）
            nb_ = self.backend
            if self.edit_log_on and nb_.is_native and isinstance(nb_, NativeBackend):
                snap_, p_ = {}, 0
                for g_ in nb_._segments:
                    snap_[(p_, g_.key)] = g_.value
                    p_ += len(g_.key)
                s.__dict__["el_snap"] = snap_
        except Exception:
            pass

    def _seg_at_selecting(self, s: SessionState):
        """選択中の節を、いまの節の並びから探す（読みと位置が合うもの）。"""
        nb = self.backend
        sel = s.selecting
        if sel is None or not (nb.is_native and isinstance(nb, NativeBackend)):
            return None
        pos = 0
        for sg in nb._segments:
            if pos == sel[1] and sg.key == sel[0]:
                return sg
            pos += len(sg.key)
        return None

    def _mark_selecting(self, s: SessionState) -> None:
        """変換キーを押した節を「選択中」にする。まだ固定ではない（離れると固定になる）。"""
        nb = self.backend
        s.selecting = None
        if not (nb.is_native and isinstance(nb, NativeBackend)) or not nb._segments or not nb._in_conv or not s.inp.yomi:
            return
        fi = nb._focus_seg
        if not (0 <= fi < len(nb._segments)):
            return
        sg = nb._segments[fi]
        if not sg.key or _CJK.search(sg.key) or not sg.value:
            return
        s.selecting = (sg.key, sum(len(g.key) for g in nb._segments[:fi]))

    def _el_note_op(self, s: SessionState, op: str) -> None:
        """R-212: 手直しの記録の材料（操作名・件数・時刻だけ。字は持たない）。"""
        try:
            if not self.edit_log_on:
                return
            d = s.__dict__
            if op == "char":
                d["el_last_char"] = time.monotonic()
                d["el_chars"] = d.get("el_chars", 0) + 1
            elif op == "bs":
                d["el_bs"] = d.get("el_bs", 0) + 1
            if op in ("ikkai", "tab", "page_next", "page_prev", "move_left", "move_right", "esc"):
                d["el_how"] = op   # 候補を動かした操作の名前だけ
        except Exception:
            pass

    def _el_edit(self, s: SessionState, key: str, before: str, after: str) -> None:
        """R-212: 手直しした節: 読み・直す前の表記・直した後の表記・直し方・最後の字からの間隔。"""
        try:
            if not self.edit_log_on or self.secret_mode or getattr(self, "editlog", None) is None:
                return
            d = s.__dict__
            d["el_edits"] = d.get("el_edits", 0) + 1
            lc = d.get("el_last_char")
            gap = int((time.monotonic() - lc) * 1000) if lc else -1
            self.editlog.write({"t": int(time.time()), "ev": "edit", "y": key, "b": before, "a": after,
                                "how": d.get("el_how", "?"), "gap_ms": gap, "n": d["el_edits"]})
        except Exception:
            pass

    def _el_chunk_end(self, s: SessionState, kind: str) -> None:
        """R-212: 読点・確定などで塊が終わるとき: 手直しの回数・BS の回数・直さず通ったか。中身（読み・字）は書かない。"""
        try:
            d = s.__dict__
            chars = d.get("el_chars", 0)
            n, bs = d.get("el_edits", 0), d.get("el_bs", 0)
            d["el_chars"] = 0; d["el_edits"] = 0; d["el_bs"] = 0; d["el_how"] = "?"
            if not self.edit_log_on or self.secret_mode or getattr(self, "editlog", None) is None or chars <= 0:
                return
            self.editlog.write({"t": int(time.time()), "ev": "chunk", "end": kind, "chars": chars,
                                "edits": n, "bs": bs, "clean": (n == 0 and bs == 0)})
        except Exception:
            pass

    def _forget_all(self, word: str) -> bool:
        """「忘れる」の1つの操作: 語・左右の組（前の語になる側も）・次語・変換側の学習・再起動後の学習ログからの復活（忘れた印）を、まとめて外す。ログは消さない。"""
        ok = self.predictor.forget_word(word)
        try:
            nb = self.backend
            if nb.is_native and isinstance(nb, NativeBackend):
                nb.forget_learned(word)
            self._fh = None; self._fh_gen = getattr(self, "_fh_gen", 0) + 1   # 予測の履歴の写しを作り直す
        except Exception:
            pass
        return ok

    _BS_BRACKETS = "「」『』（）()[]{}｛｝【】［］〈〉《》"

    def _bs_tail_plan(self, s: SessionState):
        """末尾でBS（ライブ変換の表示中）。読みを1拍消し、消した所を含む末尾の節だけを仮名で見せる。左の節は、いま見えている表記のまま固定する。
        使うのは、ふつうのライブ変換中だけ（選択中・固定・括弧・ローマ字の打ちかけ・神経なしは、今までどおり）。計画は（消す前の節の一覧, 消す前の読み）。"""
        try:
            if not self.bs_tail_kana or not getattr(self, "heavy_done_mask", False):
                return None   # 左の表記を画面に保つ道（形(c)の預かり）が要る
            nb = self.backend
            if not (nb.is_native and isinstance(nb, NativeBackend)):
                return None
            if s.tab_idx >= 0 or s.in_naoshi or s.junkai is not None or s.selecting is not None or s.inp.pending_roma:
                return None
            y = s.inp.yomi or ""
            if not y or s.inp.cursor != len(y) or s.input_mode != "hira" or not s.ime_open:
                return None
            if not (self.zenz.is_connected and self.zenz.enable_context_conversion):
                return None   # 仮名に戻した所を直す道（重い神経）が無いときは、今までどおり
            segs = list(nb._segments or [])
            if not segs or "".join(g.key for g in segs) != y:
                return None
            if any(any(c in self._BS_BRACKETS for c in (g.value or "")) for g in segs) or any(_CJK.search(g.key) for g in segs):
                return None
            if s.pins:
                return None   # 手で固定した節がある
            return (segs, y)
        except Exception:
            return None

    def _bs_tail_apply(self, s: SessionState, plan):
        """BS のあと（読みが1拍減ったあと）: 仮名にする位置を決め、それより左の節を固定し、表示の指示を置く。"""
        try:
            segs, old_y = plan
            y = s.inp.yomi or ""
            if not y or not old_y.startswith(y) or len(y) >= len(old_y):
                return None
            pos, start = 0, None
            for g in segs:
                a, b = pos, pos + len(g.key)
                pos = b
                if a < len(y) < b:
                    start = a   # 消した所が、この節の中。この節の残りを仮名で見せる
                    break
            upto = start if start is not None else len(y)
            keep, pos2 = [], 0
            for g in segs:
                if pos2 + len(g.key) > upto:
                    break
                keep.append(Segment(g.annotation, g.value, g.key, g.lid, g.rid))
                pos2 += len(g.key)
            if pos2 != upto:
                return None
            # 左の節は、固定にも学習にも入れない。画面に見える表記を、続きを打つ間だけ預かる（形(c)と同じ道。重い神経が見たら、BSなしと同じ決め方に戻る）
            s.__dict__["hd"] = ("".join(g.key for g in keep), "".join(g.value for g in keep), s.zenmyaku or "", keep) if keep else None
            s.__dict__["bs_hd"] = bool(keep)
            if start is not None:
                s.bs_disp = {"yomi": y, "start": start}
            try:
                self.diag.write("BSK", f"末尾BS: 左を預かる {len(keep)}節 仮名にする節 {1 if start is not None else 0}")
            except Exception:
                pass
            return True
        except Exception:
            return None

    def _bs_display(self, s: SessionState, segs, y: str):
        """末尾BS直後の表示: 預かった左の節（s.hd）＋ 末尾は読みのまま1つの節。生の節は変えない。"""
        d = s.bs_disp
        if not d or d.get("yomi") != y or s.tail_released or s.tab_idx >= 0 or s.junkai is not None:
            return None
        st = int(d.get("start", 0))
        hd = self._hd_get(s, y)
        left = list(s.__dict__["hd"][3]) if hd else []
        if sum(len(g.key) for g in left) != st:
            if st != 0 or left:
                return None   # 預かりが無い・合わないときは、仮名にしない（今までの表示）
        part = y[st:]
        if not part:
            return None
        return left + [Segment(SEG_UNDERLINE, part, part, 0, 0)]

    def _bcp_expire(self, s: SessionState) -> None:
        """閉じ括弧で付けた固定は、その閉じ括弧が読みから消えたら（BS）、解く。本人が選び直して表記が変わった固定は、残す（読点を消すと変換状態に戻る、と同じ扱い）。"""
        lst = s.__dict__.get("bcp")
        if not lst:
            return
        y = s.inp.yomi or ""
        keep = []
        for e in lst:
            cp = e["close_pos"]
            if len(y) > cp and unicodedata.category(y[cp]) in ("Pe", "Pf"):
                keep.append(e)
                continue
            for key, pos, val in e["pins"]:
                if s.pins.get(key) == val and s.pin_pos.get(key) == pos:
                    del s.pins[key]
                    s.pin_pos.pop(key, None)
        s.__dict__["bcp"] = keep

    def _bracket_close_pin(self, s: SessionState, body_yomi: str) -> bool:
        """閉じ括弧を打った時点で、最も外側の開き括弧から閉じ括弧までを、いま見えている表記のまま、節ごとの固定にする（新しい状態は作らない。
        2026-12-15 の旦那様の決め「開き括弧から閉じ括弧までの間を、読点のように固定」の範囲どおり）。左の外の語は固定せず、自動のまま。学習には数えない。
        成功したら True（固着にしない）。画面の変換が読みと合わないときなどは False（従来の固着へ）。"""
        prev_o = s.last_out
        nb = self.backend
        if not (nb.is_native and isinstance(nb, NativeBackend)) or not prev_o.segments:
            return False
        if "".join(g.key for g in prev_o.segments) != body_yomi:
            return False
        stack = []
        for i, ch in enumerate(body_yomi):
            cat = unicodedata.category(ch)
            if cat in ("Ps", "Pi"):
                stack.append(i)
            elif cat in ("Pe", "Pf") and stack:
                stack.pop()
        if not stack:
            return False
        start = stack[0]
        pos, n_pin, n_dup = 0, 0, 0
        added = []
        for sg in prev_o.segments:
            p = pos
            pos += len(sg.key)
            if p < start or not sg.key or not sg.value or _CJK.search(sg.key):
                continue
            if self._seg_is_fixed(s, sg.key, p):
                continue
            if sg.key in s.pins and s.pin_pos.get(sg.key) != p:
                n_dup += 1
                continue
            s.pins[sg.key] = sg.value
            s.pin_pos[sg.key] = p
            added.append((sg.key, p, sg.value))
            n_pin += 1
        if added:
            s.__dict__.setdefault("bcp", []).append({"close_pos": len(body_yomi), "pins": added})
        if n_pin or n_dup:
            try:
                self.diag.write("BCP", f"括弧の中を固定: {n_pin}節 重複で見送り{n_dup}節")
            except Exception:
                pass
        return True

    def _pin_left_of(self, s: SessionState, upto: int) -> None:
        """R-209（旦那様「直したところより左はもう動かさない」「直した所より左を固定にする変更を、はゆま本体に入れてよい」）:
        手直しした節（読みの位置 upto から始まる節）より左の節を、いま見えている表記のまま固定にする。学習には数えない（通り過ぎただけ）。
        固定は読みの鍵なので、同じ読みが別の位置にすでに固定されているときは、そこは固定しない（件数だけ数える）。設定 fix_left_on_edit。"""
        if not getattr(self, "fix_left_on_edit", True):
            return
        nb = self.backend
        if not (nb.is_native and isinstance(nb, NativeBackend)) or not nb._segments:
            return
        pos, n_pin, n_dup = 0, 0, 0
        for sg in nb._segments:
            p = pos
            pos += len(sg.key)
            if pos > upto:
                break
            if not sg.key or not sg.value or _CJK.search(sg.key):
                continue
            if self._seg_is_fixed(s, sg.key, p):
                continue
            if sg.key in s.pins and s.pin_pos.get(sg.key) != p:
                n_dup += 1   # 同じ読みが別の位置で固定済み。鍵が読みなので、重ねて固定できない
                continue
            s.pins[sg.key] = sg.value
            s.pin_pos[sg.key] = p
            n_pin += 1
        if n_pin or n_dup:
            try:
                self.diag.write("LFX", f"左を固定: 新しく{n_pin}節 重複で見送り{n_dup}節")   # 件数だけ（読み・語は書かない）
            except Exception:
                pass

    def _fix_selecting(self, s: SessionState, learn: bool = True) -> None:
        """選択中の節を、いま見えている表記（仮名に戻したときは仮名）で、固定にする。選択中の節が無ければ、何もしない。
        固定になる契機: 左右キー・Ctrl+左右で別の節へ動く／次の字を打つ／数字キーで選ぶ／Tab・F6〜F10・BS／読点・句点・Enter。"""
        sg = self._seg_at_selecting(s)
        sel = s.selecting
        s.selecting = None
        if sg is None or sel is None or not sg.value:
            return
        try:
            _b = (s.__dict__.get("el_snap") or {}).get((sel[1], sg.key))   # 変換を始める前の表記
            if _b is not None and _b != sg.value:
                self._el_edit(s, sg.key, _b, sg.value)   # R-212
        except Exception:
            pass
        self._pin_left_of(s, sel[1])   # R-209: 直した節より左は、いまの表示のまま固定（学習には数えない）
        s.pins[sg.key] = sg.value
        s.pin_pos[sg.key] = sel[1]
        if learn and sg.value != sg.key:
            nb = self.backend
            left_rd = (s.inp.yomi or "")[:sel[1]] if sel else ""   # R-174: この節の左の読み（同じ入力の中）
            if getattr(self, "learn_defer", False):
                # 学習は、固着（読点・閉じ括弧）か確定（Enter・句点）まで待つ。Esc で取り消した直しは、最初から記録しない
                ld = s.__dict__.setdefault("learn_defer", [])
                ld[:] = [e for e in ld if not (e[0] == sg.key and e[2] == left_rd)]
                ld.append((sg.key, sg.value, left_rd, self._effective_left_ctx(s) or ""))
            else:
                self._rc(s, sg.key, sg.value, left_ctx=(self._effective_left_ctx(s) or ""), right_ctx="", explicit=True, seg_count=1, left_reading=left_rd)
                nb.boost_user_word(sg.key, sg.value, delta=-600, left=left_rd)
        self._pins(s)   # バックエンドの固定（hard_pin）を更新する（節の幅を変えたとき、固定した語が動かないように）

    def _learn_defer_flush(self, s: SessionState, discard: bool = False) -> None:
        """待たせていた学習（手で選んだ語）を、固着・確定のときに入れる。discard=True（Esc・取り消し）なら、入れずに捨てる。
        いまも固定として残っている語だけ（直しを取り消して固定が外れたものは、学習しない）。"""
        ld = s.__dict__.get("learn_defer")
        if not ld:
            return
        s.__dict__["learn_defer"] = []
        if discard:
            return
        nb = self.backend
        for key, value, left_rd, lctx in ld:
            if s.pins.get(key) != value:
                continue
            self._rc(s, key, value, left_ctx=lctx, right_ctx="", explicit=True, seg_count=1, left_reading=left_rd)
            nb.boost_user_word(key, value, delta=-600, left=left_rd)

    def _fix_focus_leaving(self, s: SessionState) -> None:
        """変換中に、焦点が節を離れるとき（左右キーで、別の節へ動く）: その節を、見えている表記のまま、固定にする
        （2026-12-03、旦那様「変換しなかった（飛ばした）節は、正しかったから見逃した。固定してほしい」）。
        選択中の節なら、選んだ候補で固定（学習にも記録）。焦点だけ（候補を送っていない）の節も、見えている表記のまま固定（学習はしない）。"""
        nb = self.backend
        if not (nb.is_native and isinstance(nb, NativeBackend)) or not nb._segments or not nb._in_conv:
            return
        if s.selecting is not None:
            self._fix_selecting(s, learn=True)
        fi = nb._focus_seg
        if not (0 <= fi < len(nb._segments)):
            return
        u0, u1 = nb.unit_range() if getattr(nb, "bunsetsu_focus", False) else (fi, fi + 1)
        changed = False
        for k_ in range(u0, u1):   # 文節の単位では、離れる文節の節をすべて、見えている表記のまま固定（従来の節ごとの移動と同じ結果）
            sg = nb._segments[k_]
            if not sg.key or not sg.value or _CJK.search(sg.key):
                continue
            if getattr(self, "bracket_stop", True) and nb.is_bracket_seg(k_):
                continue   # 括弧に止まった焦点を離れても、括弧を固定にはしない
            pos = sum(len(g.key) for g in nb._segments[:k_])
            if not self._seg_is_fixed(s, sg.key, pos):
                s.pins[sg.key] = sg.value
                s.pin_pos[sg.key] = pos
                changed = True
        if changed:
            self._pins(s)

    def _pin_conversion(self, s: SessionState) -> bool:
        """変換の状態から出る。選択中の節は、固定にする（学習にも記録）。ほかの節（自動）は、そのまま、続きの入力で組み直される。
        確定するのは、Enter・。など、確定の動作をしたときだけ。"""
        nb = self.backend
        if not (nb.is_native and isinstance(nb, NativeBackend)) or not nb._segments or not s.inp.yomi:
            return False
        self._fix_selecting(s, learn=True)
        s.tab_idx = -1
        s.tab_cycle_items = []
        s.bs_revert_state = None
        s.last_zenz = None
        s.last_out = self._convert_yomi_via_backend(s, s.inp.yomi)   # 固定を効かせて、変換の状態から出る
        self.last_log = "選択を固定（確定はしていない）"
        return True

    def _read_pred4(self, rv) -> None:
        """R-202（旦那様「予測の4つを作れ」）: 予測の4つの設定。それぞれ別に切れる。"""
        self.pred_keep_top = bool(rv("pred_keep_top", True))                # 1 先頭に出た候補を、入力が合う間は動かさない
        _fusion.SAVE_BONUS = int(rv("pred_save_bonus", 0))                  # 2 長い語ほど得をする割引（既定0＝なし。従来は450）
        _fusion.INCREMENTAL = bool(rv("pred_inc_states", True))             # R-218 末尾の状態を位置ごとに覚える（False で従来の計算）
        _fusion.CHOON_LOOSE = bool(rv("pred_loose_choon", True))            # 3 ー の抜き差しを拾う
        _fusion.YAKU_LOOSE = bool(rv("pred_loose_yaku", True))              # 3 約物の有無・違いを同じとみなす
        self.pred_count_log = bool(rv("pred_count_log", True))              # 4 予測の件数だけを記録（読み・表記は書かない）

    def _pred_stat(self, ev: str, **kw) -> None:
        """R-202: 予測の件数の記録。出た件数・選ばれた順位・選ばれた時の拍数・日時だけ（読み・表記は書かない）。上限 2MB で1世代。"""
        if not getattr(self, "pred_count_log", True) or not getattr(self, "diag_consent", False):
            return
        try:
            path = os.path.join(DATA_DIR, "chaski_pred_stats.jsonl")
            try:
                if os.path.getsize(path) > 2 * 1024 * 1024:
                    os.replace(path, path + ".1")
            except OSError:
                pass
            rec = {"t": int(time.time()), "ev": ev}
            rec.update(kw)
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception:
            pass

    def _apply_fusion_pick(self, s: SessionState, full_yomi: str, word: str) -> bool:
        """融合予測を選んだとき: 選んだ語の部分(tail)だけを固定する。手前の仮名は未確定のまま変換を続ける。"""
        tail = self._fusion_tail.get((full_yomi, word))
        if tail is None:
            return False
        try:
            _rank = next((i + 1 for i, it_ in enumerate(s.tab_cycle_items) if len(it_[2]) >= 4 and it_[2][2] == full_yomi and it_[2][3] == word), 0)
            self._pred_stat("pick", rank=_rank, mora=mora_len(to_hiragana(s.inp.yomi)), shown=len(s.tab_cycle_items))
        except Exception:
            pass
        lctx = self._effective_left_ctx(s) or ""
        self._rc(s, tail, word, left_ctx=lctx, right_ctx="", explicit=True, seg_count=1)
        split_ = len(full_yomi) - len(tail)
        # 予測を選んだら、手前の部分（いま画面に出ている変換）は、そのまま固定する。選んだ語の範囲だけが、変換の対象。
        # （固定しないと、再変換で、手前の「文を」が「分を」に変わる）
        try:
            acc_ = 0
            for sg in ((s.last_out.segments or []) if getattr(self, "pred_pin_prefix", False) else []):   # R-156: 設定 pred_pin_prefix（false で、手前の節は固定しない）
                if acc_ >= split_ or acc_ + len(sg.key) > split_:
                    break
                if sg.key and not _CJK.search(sg.key) and full_yomi[acc_:acc_ + len(sg.key)] == sg.key:
                    s.pins[sg.key] = sg.value
                    s.pin_pos[sg.key] = acc_
                acc_ += len(sg.key)
        except Exception:
            pass
        s.pins[tail] = word
        s.pin_pos[tail] = split_
        s.inp.set_yomi(full_yomi)            # 読みを、予測が補った分まで延ばす
        s.tab_idx = -1
        s.tab_cycle_items = []
        s.bs_revert_state = None
        s.last_out = self._convert_yomi_via_backend(s, s.inp.yomi)
        self.last_log = f"予測固定:{word}（手前の仮名は未確定のまま）"
        return True

    # ---- v11: 融合予測（ライブ変換と同じ格子の、語の途中で終わる節）----
    FUSION_ENABLED = True
    LIST_TOP3 = True      # 候補は、枠のない薄い縦並びで、上位3本を常に出す（Tab・↓で9本）
    SHOW_GHOST = True     # 影字は、カーソルの右に、常に出す（下に文字があるときは、DLL が背景色の板で隠す）
    CARRY_ZENZ = True
    CARRY_TRIM = False   # True にすると、いま打っている最後の語の Zenz 結果を持ち越さない。打つたびに表示が入れ替わる（チカチカ）ので、既定は False

    def _fusion_ok(self, s: SessionState) -> bool:
        return (self.FUSION_ENABLED and self.backend.is_native and isinstance(self.backend, NativeBackend)
                and bool(s.inp.yomi) and s.inp.cursor >= len(s.inp.yomi))

    def _load_purge(self):
        """学習から外す（読み, 表記）の組。learn_purge.tsv（データの置き場。1行に「読み<タブ>表記」）。chaski_learn.purged() と同じ表。"""
        import chaski_learn
        return set(chaski_learn.purged())

    def _fh_words_snapshot(self) -> dict:
        """R-207: 予測の履歴を背景で作り直すとき、手元の履歴（words_hist）の写しを、先に取る（打鍵の処理の中で、数ミリ秒）。"""
        with self._lock:
            return {y: {w: dict(meta) for w, meta in mp.items()} for y, mp in self.predictor.words_hist.items()}

    def _build_fusion_hist(self, words_snap: dict):
        """予測の履歴（fusion.History）を作る。学習の記録・定型表・JMdict の層を読むので、約 0.7 秒かかる（R-207: 打鍵の処理の外で作れる）。"""
        h = _fusion.History()
        try:
            # 自己強化を防ぐ重み: 旦那様が選んだ・直した語は強く、機械の出力をそのまま確定しただけの語は
            # 2回以上出たときだけ弱く入れる。古い記録(90日超)は入れない。
            now = time.time()
            from chaski_learn import is_unit as _learn_is_unit
            purge = self._load_purge()
            for y, mp in words_snap.items():
                for w, meta in mp.items():
                    if (y, w) in purge or not _learn_is_unit(y, w):
                        continue
                    if now - float(meta.get("ts", now)) > 90 * 86400:
                        continue
                    if int(meta.get("cnt", 1)) >= 2:
                        h.add(y, w, 1)
            import chaski_learn
            for r in chaski_learn.read_records():
                if now - float(r.get("t", now)) > 90 * 86400:
                    continue
                if (r["y"], r["w"]) in purge:
                    continue
                h.add(r["y"], r["w"], 3 if r.get("x") else 0)   # 明示の選択だけを強く。自動確定は learn_log からは入れない
            # v11: 定型句の表（app\chaski_phrases.tsv。1行に「読み<タブ>表記」）。1字から予測に出る。句読点を含んでもよい
            if getattr(self, "teikei_dict", True) and getattr(self, "teikei_in_prediction", True):   # R-137: 同梱の定型表を予測にも出す（既定は出さない。R-137 追補）
                tp_ = os.path.join(os.path.dirname(os.path.abspath(__file__)), "overlay", "chaski_teikei.tsv")
                if os.path.isfile(tp_):
                    with open(tp_, encoding="utf-8") as f:
                        for ln in f:
                            ln = ln.rstrip("\r\n")
                            if ln and not ln.startswith("#") and "\t" in ln:
                                ps_ = ln.split("\t")
                                if len(ps_) >= 2:
                                    h.add_phrase(to_hiragana(ps_[0].strip()), ps_[1].strip())
            if getattr(self, "jmdict_dict", True):   # R-138: JMdict の語も、変換と同じく予測に出す（変換と予測を分けない）
                jp_ = os.path.join(DATA_DIR, "chaski_dict_jmdict.tsv")
                if os.path.isfile(jp_):
                    with open(jp_, encoding="utf-8") as f:
                        for ln in f:
                            ln = ln.rstrip("\r\n")
                            if ln and not ln.startswith("#") and "\t" in ln:
                                ps_ = ln.split("\t")
                                if len(ps_) >= 2:
                                    h.add_phrase(to_hiragana(ps_[0].strip()), ps_[1].strip())
            if getattr(self, "idiom_layer", True):   # R-200: JMdict の連語は、辞書語と同じ費用で予測に出す（履歴の強さにしない）
                ip_ = os.path.join(DATA_DIR, "chaski_dict_jmdict_exp.tsv")
                if os.path.isfile(ip_):
                    with open(ip_, encoding="utf-8") as f:
                        for ln in f:
                            ln = ln.rstrip("\r\n")
                            if ln and not ln.startswith("#") and "\t" in ln:
                                ps_ = ln.split("\t")
                                if len(ps_) >= 4 and ps_[3].strip().isdigit():
                                    h.add_dict_extra(to_hiragana(ps_[0].strip()), ps_[1].strip(), int(ps_[3]))
            pp = os.path.join(DATA_DIR, "chaski_phrases.tsv")
            if os.path.isfile(pp):
                with open(pp, encoding="utf-8") as f:
                    for ln in f:
                        ln = ln.rstrip("\r\n")
                        if ln and not ln.startswith("#") and "\t" in ln:
                            y_, w_ = ln.split("\t", 1)
                            h.add_phrase(to_hiragana(y_.strip()), w_.strip())
        except Exception as ex:
            self.diag.write("WARN", f"fusion history error: {ex}")
        return h

    def _fusion_hist(self):
        h = getattr(self, "_fh", None)
        force = False
        try:   # 記録が増えたら(5秒おきに確認)読み直す。選んだ語が、その場で次の予測に効く
            import chaski_learn
            t_ = time.monotonic()
            if h is not None and t_ - getattr(self, "_fh_chk", 0.0) > 5.0:
                self._fh_chk = t_
                m_ = os.path.getmtime(chaski_learn.LOG_PATH) if os.path.isfile(chaski_learn.LOG_PATH) else 0.0
                _pp = os.path.join(DATA_DIR, "chaski_phrases.tsv")
                m_ += os.path.getmtime(_pp) if os.path.isfile(_pp) else 0.0   # 定型句の表を直したときも、読み直す
                if m_ != getattr(self, "_fh_mtime", 0.0):
                    if getattr(self, "fusion_hist_async", False):
                        # R-207: 作り直しは背景で。できるまでは、いまの履歴で予測する（打鍵の処理の中で 0.7〜1 秒かけない）
                        if self._fh_rebuild_async():
                            self._fh_mtime = m_
                    else:
                        self._fh_mtime = m_
                        h = None
                        force = True
        except Exception:
            pass
        if h is None:
            snap = self._fh_words_snapshot()   # _fh_lock の外で先に写しを取る（self._lock -> _fh_lock の順を守りデッドロックを防ぐ）
            with self._fh_lock:
                cur = None if force else getattr(self, "_fh", None)
                if cur is None:
                    cur = self._build_fusion_hist(snap)
                    self._fh = cur
                h = cur
        return h

    def _fh_rebuild_async(self) -> bool:
        """R-207: 予測の履歴の作り直しを、背景のスレッドで1本だけ走らせる。始めたら True（すでに走っているときは False。次の確認でやり直す）。"""
        if getattr(self, "_fh_busy", False):
            return False
        self._fh_busy = True
        gen = getattr(self, "_fh_gen", 0)
        snap = self._fh_words_snapshot()

        def _run():
            new = None
            try:
                new = self._build_fusion_hist(snap)
            except Exception as ex:
                self.diag.write("WARN", f"fusion history async error: {ex!r}")
            finally:
                self._fh_busy = False
            if new is not None and gen == getattr(self, "_fh_gen", 0):   # 学習の消去が間にあったら、捨てる
                self._fh = new
        threading.Thread(target=_run, daemon=True, name="ChaskiFusionHist").start()
        return True

    def _fusion_preds(self, s: SessionState, out: BackendOutput, dsegs=None, tail_hidden: bool = False):
        nb = self.backend
        dsegs = out.segments if dsegs is None else dsegs   # R-177: 画面に出ている節（手前の表記・重複の除外は、これに合わせる）
        class _Mat:
            def cost(_, a, b): return nb._conn_mat.cost(a, b) if nb._conn_mat.ready else 0
        class _Dic:
            db = nb._db
            gen = property(lambda _: nb._nodes_gen)   # R-218
            def nodes(_, y, limit=30): return nb._lookup_nodes(y, limit=limit)
        pending = to_hiragana(s.inp.yomi)
        if nb._db is None or mora_len(pending) < 1 or (mora_len(pending) < 2 and not getattr(self._fusion_hist(), "phrases", None)):
            return []
        bset, acc = set(), 0
        for sg in out.segments:
            acc += len(sg.key)
            bset.add(acc)   # いまのライブ変換の、節の切れ目
        _fh_ = self._fusion_hist()
        try:
            import chaski_works
            _fh_.works_src = chaski_works.get(os.path.join(DATA_DIR, "chaski_dict_works.tsv")) if getattr(self, "works_layer", True) else None   # 作品名の層
        except Exception:
            _fh_.works_src = None
        if _fusion.VERB_LINE:   # 線キ: 辞書に行の無い候補の品詞は、格子の分解で見る
            _fusion.POS_DECODE = lambda ty_: any(_fusion._id_class(sg_.lid) == "V" for sg_ in nb._viterbi_decode(ty_, bos_rid=0, pinned_map={}) if sg_.lid)
        raw = _fusion.predict(pending, _Mat(), _Dic(), _fh_, k=3, min_word=5, boundaries=bset, pages=self.pred_pages)   # 4拍までの語（二字熟語）は、ライブ変換の領分
        live_tail = out.segments[-1].value if out.segments else ""
        res = []
        # 末尾が、変換の上で助詞になっている（「…オーの」の の）ときは、手前の語はもう終わっている。
        # その助詞を含んだ途中の仮名から始まる予測（「おーの」から始まる語）は、出さない。全体の読みからの予測は残す。
        last_is_particle = bool(out.segments and len(out.segments[-1].key) == 1 and out.segments[-1].value == out.segments[-1].key
                                and out.segments[-1].key in self._PARTICLE_CH)
        kata_ranges, acc2 = [], 0   # カタカナの語（外来語・名前）の中から始まる予測も、出さない（「イオー・ジマ」）
        for sg in out.segments:
            if sg.value and all("ァ" <= ch <= "ー" for ch in sg.value):
                kata_ranges.append((acc2, acc2 + len(sg.key)))
            acc2 += len(sg.key)
        for sc, full_y, word, from_h, split in raw:
            if split > 0 and last_is_particle:
                continue
            if split > 0 and any(a < split < b for a, b in kata_ranges):
                continue
            # 予測や変換で選んで固定した語の中からは、新しい予測を始めない
            if split > 0 and any((pa := s.pin_pos.get(pk, -1)) >= 0 and pending[pa:pa + len(pk)] == pk and pa < split < pa + len(pk)
                                 for pk in s.pins if pk):
                continue
            prefix = pending[:split]
            if prefix:
                # 手前の部分は、いま画面に出ている変換（Zenz の補正を含む）のまま。格子だけで作り直すと、「文を」が「分を」に変わる。
                pre_surf, acc_ = "", 0
                for sg in dsegs:
                    if acc_ >= split:
                        break
                    pre_surf += sg.value
                    acc_ += len(sg.key)
                if acc_ != split:
                    segs = nb._viterbi_decode(prefix, bos_rid=s.kochaku_last_rid, pinned_map=self._pins(s))
                    pre_surf = "".join(sg.value for sg in segs)
            else:
                pre_surf = ""
            saved = len(full_y) - len(pending)
            self._fusion_tail[(full_y, word)] = full_y[split:]
            if word == live_tail or (pre_surf + word) == "".join(sg.value for sg in dsegs):
                continue   # ライブ変換と同じ表記は予測として出さない（R-178: 末尾が読みのままの間も、この除外は外さない。変換と予測は混ぜない）
            res.append(_PredCandidate(
                origin_yomi_offset=split, full_yomi=full_y, word=word, full_commit=pre_surf + word,
                base_surf=live_tail, delta_mora=saved, prob=0.5, gain=-sc / 1000.0,
                source=("融合" if (self.label_by_origin and from_h and (full_y[split:], word) in getattr(self._fusion_hist(), "phrase_only", ())) else ("履歴" if from_h else "融合")), description=("" if (self.label_by_origin and from_h and (full_y[split:], word) in getattr(self._fusion_hist(), "phrase_only", ())) else ("履歴" if from_h else ""))))   # R-139 改: 表だけから来た語は、辞書語と同じ表示（ラベルなし）
        # R-202(1): 先頭に出た候補は、入力が合う間は動かさない。ずれて拾った候補（ー の抜き差し・約物の違い）が先頭だったときは、
        #   打ったとおりに合う語が現れたら、居座らせない。
        try:
            if getattr(self, "pred_keep_top", True) and res:
                pt = getattr(s, "pred_top", None)
                if pt and pending.startswith(pt[0]) and len(pending) >= len(pt[0]):
                    j = next((i for i, c in enumerate(res) if c.full_yomi == pt[1] and c.word == pt[2]), -1)
                    loose = _fusion.LAST_LOOSE
                    exact_exists = any((c.full_yomi, c.word) not in loose for c in res)
                    if j > 0 and not ((pt[1], pt[2]) in loose and exact_exists):
                        res.insert(0, res.pop(j))
            s.pred_top = (pending, res[0].full_yomi, res[0].word) if res else None
        except Exception:
            pass
        if res:
            self._pred_stat("show", n=min(len(res), 9 * self.pred_pages), mora=mora_len(pending))
        return res[:9 * self.pred_pages]


    def _spans_for(self, s: SessionState, out: BackendOutput, kassei_s: str, dsegs=None) -> str:
        """未確定の仮名を、固定済み(p)と未固定(l)に分けた並び。例 "2p3l"（UTF-16 の字数）。表示用。R-177: 画面に出している節（dsegs）に合わせる。"""
        try:
            dsegs = out.segments if dsegs is None else dsegs
            if not dsegs or "".join(sg.value for sg in dsegs) != kassei_s:
                return ""
            pins = self._pins(s)
            parts = []
            for sg in dsegs:
                n = len(sg.value.encode("utf-16-le")) // 2
                kind = "p" if ((pins.get(sg.key) == sg.value and sg.value != sg.key) or _CJK.search(sg.key)) else "l"   # 漢直で入れた字（読みの中の漢字）も、固定
                if parts and parts[-1][1] == kind:
                    parts[-1][0] += n
                else:
                    parts.append([n, kind])
            if all(k == "l" for _, k in parts):
                return ""
            return "".join(f"{n}{k}" for n, k in parts)
        except Exception:
            return ""

    def _closer_shadow(self, s: SessionState) -> str:
        """R-131: 影字の閉じ括弧（未確定の読み全体の、閉じていない開き括弧に対する閉じ括弧）。組み立て中だけ。"""
        try:
            if not (ChaskiInputEngine.AUTO_PAIR and ChaskiInputEngine.AUTO_PAIR_SHADOW and s.ime_open):
                return ""
            txt = "".join((c.yomi or c.surface) for c in s.kochaku_chunks) + s.inp.yomi
            return pending_closers(txt) if txt else ""
        except Exception:
            return ""

    def _base_resp(self, s: SessionState) -> dict:
        r = {
            "eaten": False,
            "stale": False,
            "ime_open": s.ime_open,
            "input_mode": s.input_mode,
            "input_scheme": self.input_scheme,
            "conversion_mode": mode_to_tf_conv(s.ime_open, s.input_mode, self.input_scheme),
            "mode_badge": INPUT_MODE_LABELS.get(s.input_mode, "あ") if s.ime_open else "A",
            "has_preedit": s.has_preedit,
            "in_naoshi": s.in_naoshi,
            "in_junkai": s.junkai is not None,
            "has_sakiyomi": s.has_sakiyomi,
            "can_bs_revert": s.bs_revert_state is not None or s.commit_undo is not None,
            "mode_changed": False,
            "replace_selection": False,
            "back_delete": 0,
            "caret_pos": -1,
            "commit": "",
            "kochaku": s.kochaku_str,
            "kassei": "",
            "kassei_pre": "",
            "kassei_cur": "",
            "kassei_post": "",
            "roma": s.inp.pending_roma,
            "kageji": "",
            "kageji_kind": "none",
            "closer_shadow": self._closer_shadow(s),   # R-131
            "ruby_text": "",
            "cand_mode": "none",
            "show_nums": False,
            "cands": [],
            "cand_descs": [],
            "cand_nums": [],
            "cand_total": 0,
            "page_cur": 1,
            "page_total": 1,
            "expanded": False,
            "sel_idx": -1,
            "pending_cb_ms": 0,
            "cb_gen": s.cb_gen,
            "junkai_cmd": "",
            "junkai_back_offset": 0,
            "junkai_orig_len": 0,
            "junkai_expected": "",
            "junkai_prev_commit": "",
            "junkai_badge": "",
            "katsubun_len": s.katsubun.total_len(),
            "log": self.last_log,
        }
        nw = s.nw
        if nw is None:
            nw = self._nw_fixed_make(s)   # R-98 訂正: 固着（予測で選んで固定・読点で固着）の直後で、活性帯が空のとき
            if nw:
                s.nw = nw
        fixed_ok = bool(nw and nw.get("fixed") and s.kochaku_chunks and not (s.inp.pending_roma or s.inp.yomi))
        if nw and nw["cands"] and self.next_word_predict and s.ime_open and (fixed_ok or not (s.has_preedit or s.kochaku_chunks or s.inp.pending_roma or s.inp.yomi)):
            pn = max(1, self.next_word_max)   # 1ページの件数
            if nw["expanded"]:
                n_all = len(nw["cands"])
                p_start = (nw["sel"] // pn) * pn if nw["sel"] >= 0 else 0   # R-122: 選択のあるページを出す
                cs = list(nw["cands"][p_start:p_start + pn])
                sel_rel = nw["sel"] - p_start if nw["sel"] >= 0 else -1
                r.update({"page_cur": p_start // pn + 1, "page_total": max(1, (n_all + pn - 1) // pn)})
            else:
                n_all, sel_rel = len(nw["cands"]), -1
                cs = list(nw["cands"][:max(1, self.next_word_show)])
            r.update({"next_word": True, "cand_mode": "next_word", "show_nums": True, "cands": cs, "cand_descs": [""] * len(cs),
                      "cand_nums": list(range(1, len(cs) + 1)), "cand_total": n_all, "sel_idx": sel_rel})
        return r

    # ---- R-98: 次語予測（確定した語に続く語の候補を、確定の直後に自動で出す。ATOK の推測変換に倣う） ----
    def _nw_record(self, s: SessionState, units: list) -> None:
        prev, pairs = s.nw_prev, []
        for u in units:
            ok = self.predictor._nw_unit_ok(u)
            if prev and ok:
                self.predictor.record_next(prev, u)
                pairs.append((prev, u))
            prev = u if ok else ""
        s.nw_prev = prev
        s.nw_pairs = pairs

    def _nw_fixed_make(self, s: SessionState):
        """R-98 訂正（2026-12-06）: 次語予測の契機は、確定（Enter・句点）だけでなく、固着（予測で選んで固定した語・読点で固着した語）の直後。
        活性帯（読み）が空で、直前が固着した語のとき。ライブ変換は確定までずっと組み立て中なので、確定の直後だけでは、文末でしか出ない。"""
        if not (self.next_word_predict and s.ime_open and s.kochaku_chunks) or s.inp.yomi or s.inp.pending_roma or s.junkai is not None or s.in_naoshi:
            return None
        sig = tuple(c.surface for c in s.kochaku_chunks)
        if s.nw_dismiss == sig:
            return None
        prev = s.kochaku_chunks[-1].surface.rstrip("、。，．,.")   # 読点で固着した塊の字面は、末尾に読点がつく
        if not self.predictor._nw_unit_ok(prev):
            return None
        c = self.predictor.predict_next(prev, max(1, self.next_word_max) * self.pred_pages, self.next_word_min_prev, self.next_word_min_pair)
        if not c:
            return None
        return {"cands": c, "expanded": False, "sel": -1, "prev": prev, "fixed": True}

    # ---- R-140: 頭語→結語（拝啓→敬具など）。左文脈の頭語から、結びのとき、次語予測の先頭に結語を出す ----
    KETSUGO_PREFACE = ("お願い申し上げます。", "お願いいたします。", "お願いします。", "祈り申し上げます。", "祈りいたします。", "ください。", "くださいませ。", "待ちしております。", "上げます。", "以上です。")
    _ketsugo_tab = None

    def _ketsugo_table(self):
        if ChaskiBrainV10._ketsugo_tab is None:
            tab = {}
            try:
                p_ = os.path.join(os.path.dirname(os.path.abspath(__file__)), "overlay", "chaski_ketsugo.tsv")
                with open(p_, encoding="utf-8") as f:
                    for ln in f:
                        ln = ln.rstrip("\r\n")
                        if ln and not ln.startswith("#") and "\t" in ln:
                            h_, k_ = ln.split("\t")[:2]
                            tab[h_.strip()] = [x.strip() for x in k_.split(",") if x.strip()]
            except Exception:
                tab = {}
            ChaskiBrainV10._ketsugo_tab = tab
        return ChaskiBrainV10._ketsugo_tab

    def _ketsugo_note(self, s: SessionState, committed: str) -> None:
        if not getattr(self, "ketsugo_pair", True):
            return
        tab = self._ketsugo_table()
        if s.head_kw and any(k in committed for k in tab.get(s.head_kw, ())):
            s.head_kw = ""
            return
        for h_ in tab:
            if h_ in committed:
                s.head_kw, s.head_t = h_, time.monotonic()

    def _ketsugo_cands(self, s: SessionState) -> list:
        if not (getattr(self, "ketsugo_pair", True) and s.head_kw and time.monotonic() - s.head_t < 6 * 3600):
            return []
        zm = (s.zenmyaku or "").rstrip("\r\n")
        if len(zm) < 20 or not zm.endswith(self.KETSUGO_PREFACE):
            return []
        return list(self._ketsugo_table().get(s.head_kw, ()))

    def _nw_make(self, s: SessionState) -> None:
        s.nw = None
        kc_ = self._ketsugo_cands(s) if (self.next_word_predict and s.ime_open) else []
        if kc_:
            c_ = self.predictor.predict_next(s.nw_prev, max(1, self.next_word_max) * self.pred_pages, self.next_word_min_prev, self.next_word_min_pair) if s.nw_prev else []
            c_ = kc_ + [x for x in c_ if x not in kc_]
            s.nw = {"cands": c_, "expanded": False, "sel": -1, "prev": s.nw_prev or s.head_kw}
            self.diag.write("NW", f"次語予測: 結語を先頭に出した（頭語の対、{len(kc_)}件）")
            return
        if not (self.next_word_predict and s.ime_open and s.nw_prev):
            if self.next_word_predict and s.ime_open:
                self.diag.write("NW", "次語は出さない: 直前の語が、記録に向かない（記号・数字・空白を含む、13字以上、など）")
            return
        c = self.predictor.predict_next(s.nw_prev, max(1, self.next_word_max) * self.pred_pages, self.next_word_min_prev, self.next_word_min_pair)
        if c:
            s.nw = {"cands": c, "expanded": False, "sel": -1, "prev": s.nw_prev}
            self.diag.write("NW", f"次語を出した: 直前{len(s.nw_prev)}字 候補{len(c)}件")
        else:
            mp_ = self.predictor.next_hist.get(s.nw_prev, {})
            self.diag.write("NW", f"次語は出さない: 直前{len(s.nw_prev)}字 記録の合計={sum(mp_.values())}回・語{len(mp_)}種（しきい: 合計{self.next_word_min_prev}回以上、各語{self.next_word_min_pair}回以上。ほかに、二字の熟語・除外した語は出さない）")

    def _make_empty_resp(
        self,
        s: SessionState,
        eaten: bool = False,
        mode_changed: bool = False,
        extra_commit: str = "",
        extra_back_delete: int = 0,
        log: str = "",
        stale: bool = False,
        junkai_cmd: str = "",
    ) -> dict:
        ko = s.kochaku_str
        roma = s.inp.pending_roma
        has_pre = bool(ko or roma)
        s.has_preedit = has_pre
        s.in_naoshi = False
        s.has_sakiyomi = has_pre
        s.ghost_word = ""
        r = self._base_resp(s)
        r.update({
            "eaten": eaten,
            "stale": stale,
            "has_preedit": has_pre,
            "has_sakiyomi": has_pre,
            "mode_changed": mode_changed,
            "back_delete": extra_back_delete,
            "commit": extra_commit,
            "kochaku": ko,
            "kassei": "",
            "kassei_cur": "",
            "roma": roma,
            "junkai_cmd": junkai_cmd,
            "log": log or self.last_log,
        })
        return r

    # R-96（2026-12-06）: 以下の junkai の名の部品は、巡改（起動・Zenz の順直し）を削ったあと、再変換（Ctrl+BS・変換キー）の専用。
    # 確定済みの直近1語を、組み立て中に戻す仕組みで、名前は旧いまま（改名は DLL との応答の名前 junkai_cmd に及ぶため、しない）。
    def _build_junkai_resp(self, s: SessionState, cmd: str, prev_commit: str = "") -> dict:
        jk = s.junkai
        assert jk is not None
        node_idx = jk.targets[jk.pos]
        node = s.katsubun.nodes[node_idx]
        cur_word = jk.cands[jk.cand_idx]
        bo, ol = s.katsubun.get_node_back_offset(node_idx)
        badge = f"巡改 {jk.pos + 1}/{len(jk.targets)}"
        descs = [("元の語" if cw == jk.orig_surface else "") for cw in jk.cands]

        s.has_preedit = True
        s.in_naoshi = True
        s.has_sakiyomi = True
        s.visible_cands_disp = list(jk.cands)
        s.visible_cands_yomi = [node.yomi] * len(jk.cands)
        s.visible_actions = [("junkai", ci) for ci in range(len(jk.cands))]

        self.last_log = f"{badge}: {jk.orig_surface}→{cur_word}"
        r = self._base_resp(s)
        r.update({
            "eaten": True,
            "has_preedit": True,
            "in_naoshi": True,
            "in_junkai": True,
            "has_sakiyomi": True,
            "kochaku": "",
            "kassei": cur_word,
            "kassei_cur": cur_word,
            "roma": "",
            "cand_mode": "conv",
            "show_nums": True,
            "cands": list(jk.cands),
            "cand_descs": descs,
            "cand_nums": list(range(1, len(jk.cands) + 1)),
            "cand_total": len(jk.cands),
            "expanded": True,
            "sel_idx": jk.cand_idx,
            "junkai_cmd": cmd,
            "junkai_back_offset": bo,
            "junkai_orig_len": ol,
            "junkai_expected": jk.orig_surface,
            "junkai_prev_commit": prev_commit,
            "junkai_badge": badge,
            "log": self.last_log,
        })
        return r

    def _enter_junkai_on_targets(self, s: SessionState, targets: List[int]) -> Optional[dict]:
        if not targets:
            return None
        node = s.katsubun.nodes[targets[0]]
        cands = self._homophones_for_yomi(node.yomi, node.surface) if node.yomi else list(node.cands)
        if len(cands) < 2:
            return None
        start_ci = 1 if (cands[0] == node.surface and len(cands) >= 2) else 0
        s.junkai = JunkaiState(targets=targets, pos=0, cand_idx=start_ci, orig_surface=node.surface, cands=cands)
        return self._build_junkai_resp(s, cmd="start")

    def _finish_junkai(self, s: SessionState, commit_current: bool) -> dict:
        jk = s.junkai
        assert jk is not None
        node_idx = jk.targets[jk.pos]
        node = s.katsubun.nodes[node_idx]
        chosen = jk.cands[jk.cand_idx] if commit_current else jk.orig_surface
        if commit_current:
            s.katsubun.replace_node_surface(node_idx, chosen)
            if node.yomi and chosen != jk.orig_surface:
                self._rc(s, node.yomi, chosen, explicit=True, seg_count=1)
                if self.backend.is_native and isinstance(self.backend, NativeBackend):
                    self.backend.boost_user_word(node.yomi, chosen, delta=-800)
            self.last_log = f"巡改完了:{chosen}"
            cmd = "finish_commit"
        else:
            self.last_log = f"巡改取消:{chosen}"
            cmd = "finish_cancel"
        s.junkai = None
        s.visible_actions = []
        s.visible_cands_disp = []
        return self._make_empty_resp(s, eaten=True, extra_commit=chosen, log=self.last_log, junkai_cmd=cmd)

    def _commit_junkai_and_advance(self, s: SessionState, override_cand_idx: Optional[int] = None) -> dict:
        jk = s.junkai
        assert jk is not None
        if override_cand_idx is not None and 0 <= override_cand_idx < len(jk.cands):
            jk.cand_idx = override_cand_idx
        node_idx = jk.targets[jk.pos]
        node = s.katsubun.nodes[node_idx]
        chosen = jk.cands[jk.cand_idx]
        s.katsubun.replace_node_surface(node_idx, chosen)
        if node.yomi and chosen != jk.orig_surface:
            self._rc(s, node.yomi, chosen, explicit=True, seg_count=1)
            if self.backend.is_native and isinstance(self.backend, NativeBackend):
                self.backend.boost_user_word(node.yomi, chosen, delta=-800)

        if jk.pos + 1 < len(jk.targets):
            jk.pos += 1
            nxt_idx = jk.targets[jk.pos]
            nxt_node = s.katsubun.nodes[nxt_idx]
            nxt_cands = self._homophones_for_yomi(nxt_node.yomi, nxt_node.surface) if nxt_node.yomi else list(nxt_node.cands)
            jk.orig_surface = nxt_node.surface
            jk.cands = nxt_cands
            jk.cand_idx = 1 if (nxt_cands and nxt_cands[0] == nxt_node.surface and len(nxt_cands) >= 2) else 0
            return self._build_junkai_resp(s, cmd="commit_and_next", prev_commit=chosen)

        s.junkai = None
        s.visible_actions = []
        s.visible_cands_disp = []
        self.last_log = f"巡改全完了:{chosen}"
        return self._make_empty_resp(s, eaten=True, extra_commit=chosen, log=self.last_log, junkai_cmd="finish_commit")

    def _render_tab_cycle_resp(self, s: SessionState) -> dict:
        disp, full_val, _, _ = s.tab_cycle_items[s.tab_idx]
        n_all = len(s.tab_cycle_items)
        p_start = page_start(s.tab_idx)   # R-122: 9件ずつのページ。いまの選択があるページを出す
        page_items = s.tab_cycle_items[p_start:p_start + PAGE]
        cands_out = [it[0] for it in page_items]
        descs_out = [it[3] for it in page_items]
        s.visible_actions = [it[2] for it in page_items]
        s.visible_cands_disp = cands_out
        s.visible_cands_yomi = [
            it[2][2] if (it[2][0] == "pred" and it[2][2]) else s.inp.yomi
            for it in page_items
        ]
        s.ghost_word = ""
        s.has_preedit = True
        s.in_naoshi = False
        s.has_sakiyomi = True
        self.last_log = f"Tab候補送り({s.tab_idx + 1}/{n_all}):{disp}"
        # 予測が置き換える部分（語の部分）だけを強調する。手前（そのまま残る部分）は、通常の未確定の表示。
        act0 = s.tab_cycle_items[s.tab_idx][2]
        word0 = act0[3] if (act0[0] == "pred" and len(act0) >= 4 and act0[3]) else ""
        if word0 and len(word0) < len(full_val) and full_val.endswith(word0):
            pre_part, cur_part = full_val[:-len(word0)], word0
        else:
            pre_part, cur_part = "", full_val
        r = self._base_resp(s)
        r.update({
            "eaten": True,
            "has_preedit": True,
            "in_naoshi": True,
            "has_sakiyomi": True,
            "kassei": full_val,
            "kassei_pre": pre_part,
            "kassei_cur": cur_part,
            "roma": "",
            "cand_mode": "saki",
            "show_nums": True,
            "cands": cands_out,
            "cand_descs": descs_out,
            "cand_nums": list(range(1, len(cands_out) + 1)),
            "cand_total": n_all,
            "page_cur": p_start // PAGE + 1,
            "page_total": page_count(n_all),
            "expanded": True,
            "sel_idx": s.tab_idx - p_start,
            "log": self.last_log,
        })
        return r

    def _build_from_backend(
        self,
        s: SessionState,
        out: Optional[BackendOutput],
        eaten: Optional[bool] = None,
        mode_changed: bool = False,
        extra_commit_prefix: str = "",
        extra_commit_suffix: str = "",
        extra_back_delete: int = 0,
        explicit_commit: bool = False,
        replace_selection: bool = False,
        allow_async_zenz: bool = True,
        run_zenz_rerank: bool = False,
        zenz_live_text: str = "",
    ) -> dict:
        if out is None:
            return self._make_empty_resp(
                s, eaten=False, mode_changed=mode_changed,
                extra_commit=extra_commit_prefix + extra_commit_suffix,
                extra_back_delete=extra_back_delete,
                log="バックエンド未接続",
            )

        prev_segs = list(s.last_out.segments) if s.last_out else []
        s.last_out = out

        result_val = out.result_value

        ko_auto_flush = ""
        if result_val and s.kochaku_chunks:
            ko_auto_flush = self._flush_kochaku(s, to_katsubun=True)

        back_delete = extra_back_delete + (abs(out.deletion_length) if out.deletion_length else 0)
        commit = extra_commit_prefix + ko_auto_flush + result_val + extra_commit_suffix

        if result_val:
            # v11（2026-12-02）: バックエンドが返した確定の結果の全体は、学習の単位にしない（学習は、変換の節だけ）
            self._record_segments_to_katsubun(
                s, prev_segs if (prev_segs and "".join(sg.value for sg in prev_segs) == result_val) else [Segment(SEG_UNDERLINE, result_val, out.result_key)],
                explicit=explicit_commit,
            )

        if back_delete > 0 or commit:
            self._update_zenmyaku(s, commit, back_delete)

        dsegs, tail_hidden = self._display_segments(s, out)   # R-177: 画面に出す節（末尾は読みのまま）。out・last_out は生の変換結果のまま
        s.tail_hidden = tail_hidden
        kassei_pre, kassei_cur, kassei_post = self._split_preedit(out, dsegs)

        kassei_s = kassei_pre + kassei_cur + kassei_post
        roma = s.inp.pending_roma
        ko = s.kochaku_str
        has_active = bool(kassei_s or roma)
        has_preedit = bool(ko or has_active)

        if not has_active:
            s.tab_idx = -1
            s.tab_cycle_items = []
            s.locked_ghost = None
            s.last_kageji_disp = ("", "none")

        cand_mode = "none"
        show_nums = False
        kageji = ""
        kageji_kind = "none"
        ruby_text = ""
        cands_out: List[str] = []
        descs_out: List[str] = []
        cand_nums: List[int] = []
        actions: List[Tuple] = []
        cands_yomi: List[str] = []
        sel_idx = -1
        page_cur = 1
        page_total = 1
        cand_total = out.cand_total_size
        pending_cb_ms = 0
        s.focused_cand_id = None
        s.focused_cand_word = ""
        s.ghost_word = ""

        in_naoshi = False
        if out.has_cand_window and out.candidates and out.cand_focused_index is not None:
            s.tab_idx = -1
            s.tab_cycle_items = []
            in_naoshi = True
            cand_mode = "conv"
            show_nums = True
            focus_yomi = next((sg.key for sg in out.segments if sg.annotation == SEG_HIGHLIGHT), s.inp.yomi)
            pin_w = self.predictor.get_pinned(focus_yomi)
            page_size = max(1, out.cand_page_size)
            page_cur = (out.cand_focused_index // page_size) + 1
            page_total = max(1, (max(cand_total, len(out.candidates)) + page_size - 1) // page_size)
            for row_i, c in enumerate(out.candidates[:9]):
                cands_out.append(c.value)
                d_str = c.description
                if pin_w and c.value == pin_w and "固定" not in d_str:
                    d_str = "固定" if not d_str else f"固定・{d_str}"
                descs_out.append(d_str)
                cand_nums.append(row_i + 1)
                actions.append(("backend", c.cand_id))
                cands_yomi.append(c.key or focus_yomi)   # R-116: 続きの語は、長い読み（c.key）で
                if c.index == out.cand_focused_index:
                    sel_idx = row_i
                    s.focused_cand_id = c.cand_id
                    s.focused_cand_word = c.value
            if sel_idx < 0 and out.candidates:
                sel_idx = out.cand_focused_index % len(out.candidates)
                if 0 <= sel_idx < len(actions):
                    s.focused_cand_id = actions[sel_idx][1]
                    s.focused_cand_word = cands_out[sel_idx]
        elif has_active and s.input_mode == "hira":
            s.tab_idx = -1
            full_key = to_hiragana("".join(sg.key for sg in out.segments)) if out.segments else s.inp.yomi
            if full_key and kassei_s and full_key != kassei_s:
                ruby_text = full_key

            lctx = self._effective_left_ctx(s) or ""
            rctx = self._effective_right_ctx(s) or ""
            mozc_pool = out.candidates if (out.has_cand_window and out.candidates) else out.all_candidates

            preds: List[PredCandidate] = []
            if not roma and out.segments and self._fusion_ok(s):
                preds = self._fusion_preds(s, out, dsegs, tail_hidden)
            elif not roma and out.segments:
                preds = self.predictor.predict_unified(
                    out.segments, mozc_cands=mozc_pool,
                    left_ctx=lctx, right_ctx=rctx, max_n=9 * self.pred_pages,
                    min_delta_mora=self.pred_min_delta_mora,
                    min_full_yomi=self.pred_min_full_yomi,
                    locked_ghost=s.locked_ghost,
                )
                if preds and not self._fusion_ok(s) and self.zenz.enabled and self.zenz.enable_pred_rerank:
                    z_hint = zenz_live_text or s.last_zenz_text
                    preds, _ = self.zenz.rerank_predictions(
                        preds, left_ctx=lctx, zenz_live_text=z_hint,
                        cache_only=(not run_zenz_rerank), max_queries=2,
                    )

            if (
                allow_async_zenz
                and not run_zenz_rerank
                and self.zenz.is_connected
                and (self.zenz.enable_context_conversion or self.zenz.enable_pred_rerank)
                and not roma
                and full_key
                and len(full_key) >= self.zenz.min_yomi_len_conv
            ):
                s.pending_zenz = (s.cb_gen, full_key, lctx, kassei_s)
                pending_cb_ms = max(self.zenz.debounce_ms, self.zenz_idle_ms) if getattr(self, "zenz_idle_ms", 0) > 0 else self.zenz.debounce_ms   # R-198
            else:
                s.pending_zenz = None

            cycle_items: List[Tuple[str, str, Tuple, str]] = []
            seen_cycle = {kassei_s}
            for pc in preds:
                if pc.word in seen_cycle or pc.full_commit in seen_cycle:
                    continue
                seen_cycle.add(pc.word)
                seen_cycle.add(pc.full_commit)
                act = ("pred", pc.full_commit, pc.full_yomi, pc.word)
                cycle_items.append((pc.word, pc.full_commit, act, pc.description))
                if len(cycle_items) >= 9 * self.pred_pages:
                    break

            if mozc_pool and len(out.segments) == 1 and len(cycle_items) < 9:
                pin_w = self.predictor.get_pinned(full_key)
                for c in mozc_pool:
                    if not c.value or c.value in seen_cycle or c.value in self.predictor.blocked_words:
                        continue
                    seen_cycle.add(c.value)
                    d_str = "固定" if (pin_w and c.value == pin_w) else c.description
                    cycle_items.append((c.value, c.value, ("pred", c.value, full_key, c.value), d_str))
                    if len(cycle_items) >= 9:
                        break

            if not roma and preds is not None and len(cycle_items) < 9 and _fusion.LAST_WORKS_TAIL and self._fusion_ok(s) and out.segments:   # 作品名の層: 本当に空いた所だけ（普通の候補・変換の候補のあと）
                for y_, w_ in list(_fusion.LAST_WORKS_TAIL):
                    if w_ in seen_cycle or len(cycle_items) >= 9:
                        continue
                    seen_cycle.add(w_)
                    self._fusion_tail[(y_, w_)] = y_
                    cycle_items.append((w_, w_, ("pred", w_, y_, w_), ""))
            if not roma:
                s.tab_cycle_items = cycle_items

            if preds:
                top = preds[0]
                s.ghost_word = top.word
                if top.full_yomi and top.word and top.delta_mora > 0:
                    s.locked_ghost = (top.full_yomi, top.word)
                if top.full_commit.startswith(kassei_s) and len(top.full_commit) > len(kassei_s):
                    kageji = top.full_commit[len(kassei_s):]
                    kageji_kind = "append"
                elif top.base_surf and top.word.startswith(top.base_surf) and len(top.word) > len(top.base_surf):
                    kageji = top.word[len(top.base_surf):]
                    kageji_kind = "append"
                else:
                    kageji = top.word
                    kageji_kind = "replace"
                s.last_kageji_disp = (kageji, kageji_kind)
                # R-180: 追記か差し替えかは、生の変換結果に対して判定する（表示は末尾が仮名のため、予測が常に差し替えに見える）
                try:
                    raw_k = kassei_s
                    if tail_hidden and dsegs and out.segments:
                        _tk = dsegs[-1].key
                        if _tk and kassei_s.endswith(_tk):
                            raw_k = kassei_s[:-len(_tk)] + out.segments[-1].value
                    s.kageji_raw_append = bool(
                        (top.full_commit.startswith(raw_k) and len(top.full_commit) > len(raw_k))
                        or (top.base_surf and top.word.startswith(top.base_surf) and len(top.word) > len(top.base_surf)))
                except Exception:
                    s.kageji_raw_append = False
            elif roma and s.last_kageji_disp[0] and s.tab_cycle_items:
                kageji, kageji_kind = s.last_kageji_disp
                s.ghost_word = s.tab_cycle_items[0][0]
            else:
                s.locked_ghost = None
                s.last_kageji_disp = ("", "none")
                s.kageji_raw_append = False

            start_i = 0 if self.LIST_TOP3 else (1 if preds else 0)   # v11: 上位3本を常に並べる（影字の1本目も含める）
            for disp, _, act, d_str in cycle_items[start_i:start_i + 3]:
                cands_out.append(disp)
                descs_out.append(d_str)
                cand_nums.append(len(cands_out))
                actions.append(act)
                cands_yomi.append(act[2] if (act[0] == "pred" and act[2]) else full_key)

            if cands_out or kageji:
                cand_mode = "saki"
                cand_total = len(cycle_items)

        s.visible_actions = actions
        s.visible_cands_disp = cands_out
        s.visible_cands_yomi = cands_yomi
        s.has_preedit = has_preedit
        s.in_naoshi = in_naoshi
        s.has_sakiyomi = bool(s.tab_cycle_items or kageji or cands_out or has_preedit)

        r = self._base_resp(s)
        r.update({
            "eaten": out.consumed if eaten is None else eaten,
            "has_preedit": s.has_preedit,
            "in_naoshi": s.in_naoshi,
            "has_sakiyomi": s.has_sakiyomi,
            "mode_changed": mode_changed,
            "replace_selection": replace_selection,
            "back_delete": back_delete,
            "caret_pos": self._compute_caret_pos(s, kassei_s, roma),
            "commit": commit,
            "kochaku": ko,
            "kassei": kassei_s,
            "kassei_pre": kassei_pre,
            "kassei_cur": kassei_cur,
            "kassei_post": kassei_post,
            "spans": ("" if in_naoshi else self._spans_for(s, out, kassei_s, dsegs)),
            "roma": roma,
            "kageji": ("" if not self.SHOW_GHOST else kageji),
            "kageji_kind": ("none" if not self.SHOW_GHOST else kageji_kind),
            "kageji_over": bool(s.sur_right.strip()),   # 影字の下に、すでにある文字がある
            "kageji_right": (s.sur_right.lstrip("\r\n").split("\n")[0].split("\r")[0][:40] if s.sur_right.strip() else ""),   # R-169: 板の幅の概算用（1行目、40字まで）
            "ruby_text": ruby_text,
            "cand_mode": cand_mode,
            "show_nums": show_nums,
            "cands": cands_out,
            "cand_descs": descs_out,
            "cand_nums": cand_nums,
            "cand_total": cand_total,
            "page_cur": page_cur,
            "page_total": page_total,
            "expanded": in_naoshi,
            "sel_idx": sel_idx,
            "pending_cb_ms": pending_cb_ms,
            "idle_cb_ms": ((self.settle_wait_ms if self.settle_wait else self.tail_idle_ms) if (tail_hidden and (self.settle_wait_ms if self.settle_wait else self.tail_idle_ms) > 0 and (not kageji or s.kageji_raw_append or (self.settle_wait and self.settle_ghost_release)) and not roma and not in_naoshi) else 0),   # R-177: 無入力がこの時間続いたら、末尾を変換結果で出す（影字が出ている間は出さない）
            "cb_gen": s.cb_gen,
            "log": self.last_log,
        })
        return r

    def _move_tab_selection_to_kochaku(self, s: SessionState, idx: int) -> str:
        disp, full_val, act, _ = s.tab_cycle_items[idx]
        if act[0] == "pred" and len(act) >= 4 and self._apply_fusion_pick(s, act[2], act[3]):
            return ""   # 融合予測は、選んだ語の部分だけを固定する（手前の仮名は未確定のまま）
        pred_yomi = act[2] if (act[0] == "pred" and act[2]) else s.inp.yomi
        lctx = self._effective_left_ctx(s) or ""
        rctx = self._effective_right_ctx(s) or ""
        unit_ = self._pred_learn_unit(act, full_val) if act[0] == "pred" else ((pred_yomi, disp) if pred_yomi else None)
        if unit_:
            self._rc(s, unit_[0], unit_[1], left_ctx=lctx, right_ctx=rctx, explicit=True, seg_count=1)   # 学習するのは、選んだ語の部分だけ（手前を含めた全体は、学習しない）
        chunk = KochakuChunk(
            surface=full_val, yomi=s.inp.yomi,
            rid=(self._kochaku_rid_for(act[2], act[3]) if (act[0] == "pred" and len(act) >= 4) else DEFAULT_NOUN_ID),   # R-189
            from_pred=bool(pred_yomi), explicit=True,
            cands=list(s.tab_cycle_items), cand_idx=idx,
        )
        s.inp.clear()
        s.tab_idx = -1
        s.tab_cycle_items = []
        s.bs_revert_state = None
        s.last_out = BackendOutput(activated=s.ime_open)
        self.backend.reset_context()
        self.last_log = f"固着:{full_val}"
        return self._push_kochaku(s, chunk)

    def _reconv_get(self):
        if self._reconv2 is None:
            try:
                import chaski_reconv as _crc
                p = os.environ.get("HAYUMA_REV2") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "dicts", "chaski_rev2.db")
                self._reconv2 = _crc.Reconv(p)
            except Exception:
                self._reconv2 = False
        return self._reconv2 or None

    def _reconv_readings(self, s: SessionState, sel: str, left: str = "", right: str = ""):
        """再変換の読み。[(読み, 最良との費用差)]。1) 直近に確定した記録（打った時の読み。選択が記録の一部なら読みを切り出す）、2) 自分で打った読み（履歴・ピン）、3) 表記から読みを逆に引く（費用の順）。
        記録は、メモリの中だけ（窓ごと・400字・100節・20分）。設定 reconv_v2=false で従来。"""
        if not self.reconv_v2 or not sel:
            return []
        rc = self._reconv_get()
        if rc is None or not rc.ready():
            return []
        out = []
        try:
            now = time.monotonic()
            nodes = [(w, y) for (w, y, t) in s.katsubun.ring if y and now - t <= s.katsubun.RING_SEC]
            r0 = rc.from_record(nodes, sel, left, right, reader=rc)
            if r0:
                out.append((r0, 0))
            th = self.predictor.lookup_typed_reading(sel)
            if th and all(th != y for y, _ in out):
                out.append((th, 0))
            dp = rc.readings(sel, 3)
            if dp:
                top = dp[0][1]
                for y, c in dp:
                    if all(y != y2 for y2, _ in out):
                        out.append((y, ((c - top) + 1500) if out else 0))
            self.diag.write("RCV2", f"再変換の読み 記録={'有' if r0 else '無'} 履歴={'有' if th else '無'} 候補={len(out)}")
        except Exception as ex:
            self.diag.write("ERROR", f"再変換の読み 例外 型={type(ex).__name__}")
            return []
        return out[:3]

    def _rc(self, s: SessionState, yomi: str, word: str, **kw) -> None:
        """predictor.record_commit の呼び出し口。学習した組を覚えておき、確定の取り消し（R-97）で戻せるようにする。"""
        rec = self.predictor.record_commit(yomi, word, **kw)
        if rec is None:
            return   # 学習しなかった（文・助詞だけ・除外）。取り消しで戻すものも、無い
        yomi, word = rec   # R-103: 助詞を剥いだ形で学習したときは、その形を覚える（取り消しで、同じ形を戻す）
        try:
            self._note_rephrase(yomi, word, bool(kw.get("explicit")))
        except Exception:
            pass
        try:
            s.learn_pending.append((yomi, word))
            del s.learn_pending[:-30]
        except Exception:
            pass

    REPHRASE_SEC = 60.0

    def _note_rephrase(self, yomi: str, word: str, explicit: bool) -> None:
        """R-124: 言い直し。自動の確定のあと、60秒以内に、同じ読みを別の表記で、自分で選び直したら、先の表記の学習を1回分引く（誤変換を学習し続けない）。"""
        d = self.__dict__.setdefault("_recent_rc", {})
        now = time.monotonic()
        prev = d.get(yomi)
        if self.rephrase_unlearn and explicit and prev and prev[0] != word and not prev[2] and now - prev[1] <= self.REPHRASE_SEC:
            self.predictor.unrecord_commit(yomi, prev[0])
            self.diag.write("LEARN", f"言い直し: 先の表記の学習を1回分引いた（読み{len(yomi)}字）")
        d[yomi] = (word, now, explicit)
        if len(d) > 40:
            for k_ in sorted(d, key=lambda k: d[k][1])[:len(d) - 40]:
                d.pop(k_, None)

    def _set_rev_reader(self) -> None:
        """R-145: 再変換の読みの逆引き（長い文）。設定 reconv_reverse。索引 dicts/chaski_rev.db が無ければ、従来どおり。"""
        try:
            if getattr(self, "reconv_reverse", True):
                if getattr(self.predictor, "rev_reader", None) is None:
                    import chaski_rev as _cr
                    self.predictor.rev_reader = _cr.ReverseReader(os.path.join(os.path.dirname(os.path.abspath(__file__)), "dicts", "chaski_rev.db"))
            else:
                self.predictor.rev_reader = None
        except Exception:
            self.predictor.rev_reader = None

    def _gap_note(self, s: SessionState, before: int, after: int) -> None:
        """R-144（打鍵の間の記録）: 仮名が増えた受信時刻の間隔だけを覚える。読み・語・入力内容は覚えない。設定 diag_timing。"""
        if not getattr(self, "diag_timing", True):
            return
        try:
            now = time.monotonic()
            if before != s.gap_len:      # 削る・差し替えなどで、読みの長さが続かなくなった
                s.gap_rec = []
                s.gap_last = 0.0
            if after > before:
                gap = int((now - s.gap_last) * 1000) if s.gap_last else -1
                s.gap_last = now
                if before >= 1 and gap >= 0:
                    s.gap_rec.append((before, min(gap, 60000)))
                if len(s.gap_rec) > 400:
                    s.gap_rec = s.gap_rec[-400:]
            s.gap_len = after
        except Exception:
            pass

    def _gap_flush(self, s: SessionState, bounds_len: List[int], n_yomi: int) -> None:
        """確定のとき、間隔の並びと、文節の境目の位置（読みの長さの累計）だけを、1行で書く。上限 5MB（超えたら古い方を1つだけ残す）。"""
        rec, s.gap_rec, s.gap_last, s.gap_len = s.gap_rec, [], 0.0, 0
        if not getattr(self, "diag_timing", True) or len(rec) < 2 or n_yomi < 3:
            return
        try:
            b, acc = [], 0
            for k in bounds_len[:-1]:
                acc += k
                b.append(acc)
            path = os.path.join(DATA_DIR, "chaski_timing.jsonl")
            try:
                if os.path.getsize(path) > 5 * 1024 * 1024:
                    os.replace(path, path + ".1")
            except OSError:
                pass
            line = json.dumps({"t": int(time.time()), "n": n_yomi, "g": [[a, g] for a, g in rec], "b": b}, ensure_ascii=False)
            with open(path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass

    def _commit_active_all(self, s: SessionState, explicit: bool = False, undo: bool = False, closer: bool = True) -> Tuple[str, BackendOutput]:
        if getattr(self, "learn_defer", False):
            self._learn_defer_flush(s)
        self._hd_flush(s)   # (c) 見えているとおりに確定する
        self._el_chunk_end(s, "確定")   # R-212
        """確定。undo=True（Enter・句点）のときは、確定の前の状態を覚え、直後の BS 1打で戻せるようにする（R-97）。"""
        snap = None
        if undo and self.undo_commit and s.inp.yomi and s.ime_open:
            snap = {"yomi": s.inp.yomi, "chunks": list(s.kochaku_chunks), "pins": dict(s.pins), "pin_pos": dict(s.pin_pos), "units": list(s.learn_pending)}
        prev_before = s.nw_prev
        s.nw_pairs = []
        try:
            _bl = [len(sg.key) for sg in (s.last_out.segments or [])]
            _ny = len(s.inp.yomi)
            if _bl and sum(_bl) == _ny and s.ime_open:
                self._gap_flush(s, _bl, _ny)
            else:
                s.gap_rec, s.gap_last, s.gap_len = [], 0.0, 0
        except Exception:
            pass
        cl_ = self._closer_shadow(s) if closer else ""   # R-131: 影字の閉じ括弧は、確定のとき、本物にして末尾に付ける（R-135: IME の切替による確定は付けない。括弧の後付のキー列が、切替で確定する）
        res = self._commit_active_all_impl(s, explicit)
        if cl_ and res[0]:
            res = (res[0] + cl_, res[1])
            self._update_zenmyaku(s, cl_)
        hist_n = 0
        try:
            if getattr(self.zenz, "supports_history", False) and res[0] and s.ime_open:
                hist_n = self.zenz.advance_commit(res[0], list(s.learn_pending))   # R-102: 確定を、履歴（nagamochi の文脈）へ。訂正（明示の選択）は、読みと表記の組で
        except Exception:
            hist_n = 0
        s.learn_pending = []
        s.commit_undo = None
        if undo:
            self._nw_make(s)
        if snap is not None and res[0] and s.bs_revert_state is None and 0 < len(res[0]) <= 400:
            snap["n"] = len(res[0])
            snap["hist_n"] = hist_n
            snap["nw_pairs"] = list(s.nw_pairs)
            snap["nw_prev"] = prev_before
            snap["t"] = time.monotonic()
            s.commit_undo = snap
        return res

    def _undo_commit(self, s: SessionState) -> dict:
        """R-97: 確定の直後（undo_commit_ms 以内）の BS 1打。確定した字を消し、読み・固定・固着・学習を、確定の前に戻す。"""
        cu = s.commit_undo
        s.commit_undo = None
        if cu is None or not self.undo_commit or (time.monotonic() - cu["t"]) * 1000.0 > self.undo_commit_ms:
            return self._make_empty_resp(s, eaten=False)
        self._bump_cb_gen(s)
        n = cu["n"]
        try:
            self.zenz.rollback_context(int(cu.get("hist_n", 0)))   # R-102: 確定アンドゥで、履歴も戻す
        except Exception:
            pass
        for y_, w_ in cu["units"]:
            self.predictor.unrecord_commit(y_, w_)
            self.__dict__.setdefault("_recent_rc", {}).pop(y_, None)   # R-124: 取り消した確定は、言い直しの対象にしない
        for a_, b_ in cu.get("nw_pairs", []):
            self.predictor.unrecord_next(a_, b_)
        s.nw_prev = cu.get("nw_prev", "")
        s.nw = None
        s.katsubun.sync_backspace(n)
        self._update_zenmyaku(s, "", back_delete=n)
        s.kochaku_chunks = list(cu["chunks"])
        s.pins = dict(cu["pins"])
        s.pin_pos = dict(cu["pin_pos"])
        s.selecting = None
        s.inp.set_yomi(cu["yomi"])
        out = self._convert_yomi_via_backend(s, s.inp.yomi)
        self.last_log = f"確定を取り消し({n}字)"
        return self._build_from_backend(s, out, eaten=True, extra_back_delete=n, allow_async_zenz=False)

    def _commit_active_all_impl(self, s: SessionState, explicit: bool = False) -> Tuple[str, BackendOutput]:
        s.inp.flush_pending_n()
        chunk_units = [c.surface for c in s.kochaku_chunks]
        ko_prefix = self._flush_kochaku(s, to_katsubun=True)
        if s.tab_idx >= 0 and s.tab_idx < len(s.tab_cycle_items):
            disp, full_val, act, _ = s.tab_cycle_items[s.tab_idx]
            py = act[2] if (act[0] == "pred" and act[2]) else s.inp.yomi
            unit_ = self._pred_learn_unit(act, full_val) if act[0] == "pred" else ((py, disp) if py else None)
            if unit_:
                self._rc(s, unit_[0], unit_[1], left_ctx=(self._effective_left_ctx(s) or ""), right_ctx=(self._effective_right_ctx(s) or ""), explicit=True, seg_count=1)
            s.katsubun.append(full_val, yomi=py, cands=[it[0] for it in s.tab_cycle_items], explicit=True, from_live=False)
            s.bs_revert_state = (len(full_val), s.inp.yomi, py, disp)
            s.inp.clear()
            s.tab_idx = -1
            s.tab_cycle_items = []
            s.last_out = BackendOutput(activated=s.ime_open)
            self.backend.reset_context()
            self._update_zenmyaku(s, ko_prefix + full_val)
            self._nw_record(s, chunk_units + [full_val])
            return ko_prefix + full_val, BackendOutput(activated=s.ime_open, consumed=True)
        if s.last_out.segments:
            segs_snap = list(s.last_out.segments)
            out = self.backend.submit()
            s.inp.clear()
            s.last_out = BackendOutput(activated=s.ime_open)
            if out and out.result_value:
                rv = out.result_value
                # v11（2026-12-02）: 確定（Enter・句点）で、画面の文字列全体を、学習の単位にしない。学習するのは、変換の節
                # （選択中から固定にした節・予測で選んだ語・巡改で直した節）だけ。確定は、機械の出力をそのまま確定したことも表すため。
                self._record_segments_to_katsubun(s, segs_snap if "".join(sg.value for sg in segs_snap) == rv else [Segment(SEG_UNDERLINE, rv, out.result_key)], explicit=explicit)
                self._update_zenmyaku(s, ko_prefix + rv)
                self._nw_record(s, chunk_units + ([sg.value for sg in segs_snap] if "".join(sg.value for sg in segs_snap) == rv else [rv]))
                return ko_prefix + rv, BackendOutput(activated=s.ime_open, consumed=True)
        if ko_prefix:
            self._update_zenmyaku(s, ko_prefix)
            self._nw_record(s, chunk_units)
        return ko_prefix, BackendOutput(activated=s.ime_open, consumed=True)

    def _pop_last_kochaku_to_active(self, s: SessionState, for_ikkai: bool = False, drop_comma: bool = False) -> dict:
        self._bump_cb_gen(s)
        chunk = s.kochaku_chunks.pop()
        if chunk.from_pred and chunk.yomi:
            self.predictor.unrecord_commit(chunk.yomi, chunk.surface)
        y_back = chunk.yomi or chunk.surface
        if drop_comma and chunk.by_comma and y_back.endswith("、"):
            y_back = y_back[:-1]   # 読点で固定したものは、BS 1回で、固定を戻して、読点も消す
        s.inp.set_yomi(y_back)
        out = self._convert_yomi_via_backend(s, s.inp.yomi)
        if for_ikkai and chunk.cands:
            s.last_out = out
            s.tab_cycle_items = chunk.cands
            s.tab_idx = (chunk.cand_idx + 1) % len(chunk.cands)
            self.last_log = f"固着遡り一改:{chunk.surface}"
            return self._render_tab_cycle_resp(s)
        if for_ikkai and out.segments and self.backend.is_native and isinstance(self.backend, NativeBackend) and self._wall_lo(self.backend) is not None:
            fi_w = self._initial_focus_index(s)   # 括弧は壁: 閉じ括弧の中だけを対象に（括弧の外の節を変えない）
            self.last_log = f"固着遡り一改:{chunk.surface}"
            if fi_w is None or fi_w < 0:
                return self._build_from_backend(s, out, eaten=True, allow_async_zenz=False)
            out_w = self.backend.start_or_next_conversion(skip_trailing_particle=False, pinned_map=self._pins(s), focus_index=fi_w, advance=True)
            return self._build_from_backend(s, out_w or out, eaten=True, allow_async_zenz=False)
        if for_ikkai and out.segments:
            out_cv = self.backend.send_special("henkan", preceding_text=self._effective_left_ctx(s), following_text=self._effective_right_ctx(s))
            self.last_log = f"固着遡り一改:{chunk.surface}"
            return self._build_from_backend(s, out_cv or out, eaten=True, allow_async_zenz=False)
        self.last_log = f"固着吐き戻し:{chunk.surface}→元の読み"
        return self._build_from_backend(s, out, eaten=True)

    def _revert_committed_pred(self, s: SessionState) -> dict:
        assert s.bs_revert_state is not None
        self._bump_cb_gen(s)
        del_len, orig_yomi, pred_yomi, word = s.bs_revert_state
        s.bs_revert_state = None
        if pred_yomi:
            self.predictor.unrecord_commit(pred_yomi, word)
        s.katsubun.sync_backspace(del_len)
        s.inp.set_yomi(orig_yomi)
        out = self._convert_yomi_via_backend(s, s.inp.yomi)
        self.last_log = f"確定吐き戻し:{word}"
        return self._build_from_backend(s, out, eaten=True, extra_back_delete=del_len)

    def handle_event(self, ev: dict) -> dict:
        seq = str(ev.get("seq", ""))
        if not seq:
            return self._handle_event_inner(ev)
        # v11: DLL の再送(同じ seq)を二重に処理しない。最初の処理が終わるのを待って、同じ応答を返す。
        # 再送は、同じ内容を、数百ミリ秒のうちに送り直したものだけ。seq が同じでも、内容が違う、または時間が経っているものは、別の要求として処理する
        # （DLL の古い版は、スレッドや呼び出しごとに seq を 1 から数え直していて、同じ seq が何度も届き、古い応答が返り続けた）。
        sig = json.dumps({k: v for k, v in ev.items() if k != "seq"}, sort_keys=True, ensure_ascii=False, default=str)
        now = time.monotonic()
        with self._seq_lock:
            ent = self._seq_seen.get(seq)
            if ent is not None and (ent[2] != sig or now - ent[3] > 2.0):
                ent = None
            if ent is None:
                ent = [threading.Event(), None, sig, now]
                self._seq_seen[seq] = ent
                self._seq_seen.move_to_end(seq)
                while len(self._seq_seen) > 512:
                    self._seq_seen.popitem(last=False)
                first = True
            else:
                first = False
        if first:
            try:
                ent[1] = self._handle_event_inner(ev)
            finally:
                ent[0].set()
            return ent[1]
        ent[0].wait(5.0)
        return ent[1] if ent[1] is not None else {"eaten": False, "stale": True}

    ZENZ_SYNC = True
    ZENZ_SYNC_MS = 80
    ZENZ_SYNC_MIN_YOMI = 4   # 読みが短いうちは、Zenz を待たない（待っても得が小さい）

    def _handle_event_inner(self, ev: dict) -> dict:
        resp = self._handle_event_inner2(ev)
        # v11: 打鍵の応答を返す前に、Zenz の結果を待つ（ゆっくり打つ前提）。格子だけの表示（助詞を外しやすい）を見せない。
        # 待つのはロックの外。時間切れなら格子の表示のまま。待つ間に次の打鍵が来た場合は、結果を捨てる。
        try:
            if (self.ZENZ_SYNC and not getattr(self, "zenz_idle_ms", 0) > 0 and str(ev.get("op", "")) == "char" and resp.get("pending_cb_ms", 0) > 0   # R-198: 静止後の1回にするときは、打鍵ごとに待たない
                    and len(self._sess.inp.yomi) >= self.ZENZ_SYNC_MIN_YOMI
                    and not resp.get("commit") and not resp.get("back_delete") and not resp.get("in_junkai")):
                ctx = str(ev.get("ctx_id", "")) or self._active_ctx_id
                r2 = self._poll_live_unlocked({"gen": resp.get("cb_gen", -1)}, "poll_live", ctx, zenz_timeout_ms=self.ZENZ_SYNC_MS)
                if not r2.get("stale"):
                    r2["eaten"] = resp.get("eaten", True)
                    return r2
        except Exception as ex:
            self.diag.write("WARN", f"zenz sync error: {ex!r}")
        return resp

    def _on_long_hold(self, name: str, ms: float) -> None:
        """R-205: 脳のロックを 250ms 以上持った処理を、関数名と時間だけ記録する（打鍵の遅れの原因の特定用）。"""
        if self.slow2_ms > 0:
            self.diag.write("LOCK", f"持ち主={name} 保持={ms:.0f}ms")

    def _handle_event_inner2(self, ev: dict) -> dict:
        t0 = time.perf_counter()
        _p2 = self.slow2_ms > 0
        if _p2:
            _sp.reset_op()
            _pf0 = _sp.page_faults()
        op = str(ev.get("op", ""))
        ctx_id = str(ev.get("ctx_id", "")) or self._active_ctx_id
        try:
            if op == "poll_live":
                resp = self._poll_live_unlocked(ev, op, ctx_id)
            elif op == "tail_idle":
                resp = self._tail_idle_unlocked(ev, ctx_id)
            else:
                resp = self._handle_event_locked(ev, op, ctx_id)
            if self.debug_keys and op in ("set_open", "toggle_open", "cycle_mode", "ikkai", "enter", "bs"):
                self.diag.write("KEY", f"op={op} open={ev.get('open')} from_ext={ev.get('from_ext')} -> ime_open={resp.get('ime_open')} eaten={resp.get('eaten')}")
            if self.debug_keys and op == "char":
                self.diag.write(
                    "KEY",
                    f"vk={ev.get('vk')} scan={ev.get('scan')} shift={ev.get('shift')} "
                    f"packet={ev.get('packet')} chlen={len(str(ev.get('ch', '')))} "
                    f"eaten={resp.get('eaten')} preedit_len={len(resp.get('kochaku', '')) + len(resp.get('kassei', ''))} "
                    f"commit_len={len(resp.get('commit', ''))}")
        except Exception as ex:
            resp = self._on_handler_exception(op, ev, ex, ctx_id)
        dt_ms = (time.perf_counter() - t0) * 1000.0
        if dt_ms >= 80.0 and op not in ("get_status", "danmyaku", "focus_ctx", "poll_live", "idle_bs", "tail_idle"):
            self.diag.write("SLOW", f"op={op} took {dt_ms:.1f}ms")
        if _p2 and dt_ms >= self.slow2_ms and op not in ("get_status", "focus_ctx", "poll_live", "idle_bs", "tail_idle"):
            try:
                self.diag.write("SLOW2", _sp.format_line(op, dt_ms, t0, time.perf_counter(), _pf0, _sp.page_faults()))   # R-205（秒数と件数だけ。入力の中身は書かない）
            except Exception:
                pass
        return resp


    _EXC_BACKGROUND_OPS = ("poll_live", "tail_idle", "get_status", "danmyaku", "focus_ctx", "idle_bs")

    def _on_handler_exception(self, op: str, ev: dict, ex: BaseException, ctx_id: str) -> dict:
        """R-210（2026-12-25、字が消える件。旦那様「入力した文字消える」）: handle_event の例外の受け口。
        従来は、例外のたびに、組み立て中の読み・未確定・固定・固着をすべて空にして、空の答えを返していた（打ちかけの字が消えた）。
        いまは、設定 exc_keep_state（既定 true）のとき、状態を消さず、その回の答えだけを捨てる。
        背景の問い合わせ（poll_live・tail_idle など）は stale の答え（DLL は無視。画面は変わらない）。
        打鍵の操作は、いまの読みで組み直した答えを返す（その打鍵は取り込まれない）。組み直しも失敗するときは、画面を変えず、キーだけ食う。
        診断ログに書くのは、例外の型・場所（ファイル:行:関数）・操作名・回数だけ（読み・字は書かない）。例外が短時間に続くときは、組み直しをやめて、打鍵を詰まらせない。"""
        import traceback as _tb
        try:
            fr = _tb.extract_tb(ex.__traceback__)[-1]
            loc = f"{os.path.basename(fr.filename)}:{fr.lineno}:{fr.name}"
        except Exception:
            loc = "?"
        key = (type(ex).__name__, loc, op)
        cnt = getattr(self, "_exc_counts", None)
        if cnt is None:
            cnt = self._exc_counts = {}
        cnt[key] = cnt.get(key, 0) + 1
        n = cnt[key]
        if n in (1, 2, 3, 5, 10, 20, 50) or n % 100 == 0:
            self.diag.write("ERROR", f"handle_event({op}) 例外 型={type(ex).__name__} 場所={loc} 回数={n}")
        now = time.monotonic()
        recent = getattr(self, "_exc_recent", None)
        if recent is None:
            recent = self._exc_recent = []
        recent.append(now)
        del recent[:-20]
        s = self._get_session(ctx_id)
        if not getattr(self, "exc_keep_state", True):
            self._clear_all_ephemeral_state(s, clear_katsubun=True)
            return self._make_empty_resp(s, eaten=False, log=f"例外復帰:{op}")
        stale = {"eaten": False, "stale": True, "ime_open": s.ime_open, "has_preedit": s.has_preedit}
        if op in self._EXC_BACKGROUND_OPS:
            return stale
        # 打鍵の操作: キーは取り込めなかったが、読み・状態は残す
        burst = sum(1 for t in recent if now - t < 5.0) >= 5   # 5秒に5回以上続くときは、組み直しをしない（詰まらせない）
        try:
            self._bump_cb_gen(s)   # 遅れて届く神経の答えが、壊れた途中の状態に当たらないように
            if not burst and s.inp.yomi:
                out = self._convert_yomi_via_backend(s, s.inp.yomi)
                s.last_out = out
                return self._build_from_backend(s, out, eaten=True, allow_async_zenz=False)
        except Exception:
            pass
        stale["eaten"] = True   # 画面は変えず、キーだけ食う（生のキーがアプリに漏れない）
        return stale

    def _tail_idle_unlocked(self, ev: dict, ctx_id: str) -> dict:
        """R-177: 無入力が続いたとき、末尾の節も変換結果で出す。影字が出ている間・変換中の窓・Tab・巡改の間は出さない。確定・固着・学習は、もともと生の変換結果なので、変わらない。"""
        stale = lambda s: {"eaten": False, "stale": True, "ime_open": s.ime_open, "has_preedit": s.has_preedit}
        with self._lock:
            s = self._switch_active_ctx(ctx_id)
            if (int(ev.get("gen", -1)) != s.cb_gen or not s.tail_hidden or s.tab_idx >= 0 or s.in_naoshi or s.junkai is not None
                    or not s.has_preedit or (s.last_kageji_disp[0] and not s.kageji_raw_append and not (self.settle_wait and self.settle_ghost_release)) or (self.settle_wait_ms if self.settle_wait else self.tail_idle_ms) <= 0):
                return stale(s)
            s.tail_released = True
            try:
                self.diag.write("IDLE", f"[TAIL] 無入力で末尾を変換結果に 読み={len(s.inp.yomi)}字")   # 字数だけ（語は書かない）
            except Exception:
                pass
            resp = self._build_from_backend(s, s.last_out, eaten=False, allow_async_zenz=False, run_zenz_rerank=False)
            resp["eaten"] = False
            return resp

    def _poll_live_unlocked(self, ev: dict, op: str, ctx_id: str, zenz_timeout_ms: Optional[int] = None) -> dict:
        """v11: Zenz の HTTP をロックの外で待つ。待つ間も他のキーが通る。結果は cb_gen が同じときだけ反映。"""
        stale = lambda s: {"eaten": False, "stale": True, "ime_open": s.ime_open, "has_preedit": s.has_preedit}
        with self._lock:
            s = self._switch_active_ctx(ctx_id)
            want_gen = int(ev.get("gen", -1))
            if (want_gen != s.cb_gen or not s.pending_zenz or s.pending_zenz[0] != want_gen
                    or s.tab_idx >= 0 or s.in_naoshi or s.junkai is not None or not s.has_preedit):
                return stale(s)
            _, z_yomi, z_lctx, _ = s.pending_zenz
            s.pending_zenz = None
            # v11: 読みの中に、漢字（漢直で直接入れた字）があるときは、最後の漢字より後ろの仮名の塊だけを Zenz に渡す。
            # 手前（漢字を含む部分）は、いまの表示のまま、左の文脈にする。
            prefix_text, sub_yomi, split_ok = "", z_yomi, True
            cut = self._zenz_cut(s, z_yomi)
            if cut > 0:
                if cut >= len(z_yomi):
                    split_ok = False   # 末尾が漢字。Zenz に聞くことが無い
                else:
                    acc, txt = 0, ""
                    for sg in (s.last_out.segments or []):
                        if acc >= cut:
                            break
                        txt += sg.value
                        acc += len(sg.key)
                    if acc == cut:
                        prefix_text, sub_yomi = txt, z_yomi[cut:]
                        z_lctx = (z_lctx + prefix_text)[-48:]
                    else:
                        split_ok = False
            can_zenz = split_ok and (self.zenz.is_connected and self.zenz.enable_context_conversion and z_yomi
                        and len(sub_yomi) >= self.zenz.min_yomi_len_conv and not self.predictor.get_pinned(z_yomi))
        zr = None
        if can_zenz:
            zr = self.zenz.convert(sub_yomi, left_ctx=z_lctx, cache_only=False, timeout_ms=zenz_timeout_ms)   # ロックの外
            if zr is not None and prefix_text:
                zr.text = prefix_text + zr.text   # 手前（漢字を含む部分）を付けて、読み全体の表記にする
            if zr is not None and self._zenz_is_blocked((z_yomi, zr.text)):
                zr = None   # 何度も元に戻された補正は、出さない
            if zr is None:
                self._log_engine(z_yomi, None, None, can_zenz=True)
        score_job = None   # R-216: (shown, cand, z_yomi, z_lctx)。ロックの外で採点する
        with self._lock:
            s = self._switch_active_ctx(ctx_id)
            if want_gen != s.cb_gen or s.tab_idx >= 0 or s.in_naoshi or s.junkai is not None or not s.has_preedit:
                return stale(s)   # 待つ間に次のキーが来ていた
            out_cur = s.last_out
            zenz_changed = False
            hint = ""
            if zr is not None:
                s.last_zenz_p_err = zr.neural_p_err
                s.last_zenz_text = zr.text
                hint = zr.text
                s.last_zenz = (z_yomi, zr.text)
                if self.backend.is_native and isinstance(self.backend, NativeBackend):
                    _shown = "".join(g_.value for g_ in (out_cur.segments or []))   # R-208
                    self._sync_gate(); out_new, chg = self.backend.apply_zenz_hint(zr.text, pinned_map=self._pins(s))
                    if chg and self._nag_score_ok(zr, prefix_text, out_new, _shown):
                        # R-216: 表記が替わるとき、替える前に、nagamochi 自身の点で比べる。状態を戻して、ロックの外で採点する
                        _cand = "".join(g_.value for g_ in (out_new.segments or []))
                        if self.backend.revert_zenz_hint() is not None:
                            score_job = (_shown, _cand, z_yomi, z_lctx)
                    if score_job is None:
                        self._log_align()
                        self._log_engine(z_yomi, zr, chg)
                        if chg:
                            out_new = self._inertia_post(out_new, self._nag_gap_fn(zr, _shown, len(prefix_text)), self.inertia_n)   # R-208
                            out_cur, zenz_changed = out_new, True
                            self.last_log = f"Zenz統合({zr.latency_ms:.0f}ms):{zr.text}"
            if score_job is None:
                return self._poll_live_finish(s, out_cur, zenz_changed, hint, stale)
        # --- R-216: 採点（ロックの外。打鍵の処理を待たせない）。次のキーが来たら、すぐやめる ---
        _shown, _cand, _y, _lc = score_job
        t_sc = time.perf_counter()
        sres = None
        try:
            sres = self.zenz.score_pair(_y, _lc, _shown, _cand, cand_probs=zr.probs, cand_is_generated=(zr.text == _cand),
                                        abort=lambda: s.cb_gen != want_gen, budget_ms=self.nag_score_ms)
        except Exception:
            sres = None
        sc_ms = (time.perf_counter() - t_sc) * 1000.0
        with self._lock:
            s = self._switch_active_ctx(ctx_id)
            if want_gen != s.cb_gen or s.tab_idx >= 0 or s.in_naoshi or s.junkai is not None or not s.has_preedit:
                self._log_nag_score("中断", None, sc_ms, 0)
                return stale(s)   # 採点の間に次のキーが来ていた。表示は動かさない
            out_cur = s.last_out
            if sres is None:
                self._log_nag_score("失敗", None, sc_ms, 0)
                return self._poll_live_finish(s, out_cur, False, zr.text, stale)   # 失敗は、今の表示を残す
            s_shown, s_cand, nq, reused = sres
            diff = s_cand - s_shown
            if diff <= self.nag_score_margin:
                self._log_nag_score("不採用", diff, sc_ms, nq, reused)
                return self._poll_live_finish(s, out_cur, False, zr.text, stale)
            self._log_nag_score("採用", diff, sc_ms, nq, reused)
            self._sync_gate(); out_new, chg = self.backend.apply_zenz_hint(zr.text, pinned_map=self._pins(s))
            self._log_align()
            self._log_engine(z_yomi, zr, chg)
            zenz_changed = False
            if chg:
                out_new = self._inertia_post(out_new, self._nag_gap_fn(zr, _shown, len(prefix_text)), self.inertia_n)
                out_cur, zenz_changed = out_new, True
                self.last_log = f"Zenz統合({zr.latency_ms:.0f}ms):{zr.text}"
            return self._poll_live_finish(s, out_cur, zenz_changed, zr.text, stale)

    def _nag_score_ok(self, zr, prefix_text: str, out_new, shown: str) -> bool:
        """R-216: 採点してよい場面か。設定オン・nagamochi が使われている・手前の固定の文字が無い・表記が実際に違う。"""
        try:
            if not getattr(self, "nag_score", False) or prefix_text:
                return False
            cur = getattr(self.zenz, "_cur", None)
            cl = cur() if callable(cur) else self.zenz
            if not getattr(cl, "supports_history", False):
                return False
            return "".join(g_.value for g_ in (out_new.segments or [])) != shown
        except Exception:
            return False

    def _log_nag_score(self, result: str, diff, ms: float, nq: int, reused=False) -> None:
        """R-216: 診断行。結果・点差・時間・問い合わせ回数だけ（読み・語は書かない）。"""
        try:
            self.diag.write("NSC", "採点: %s 差=%s %dms 問い合わせ=%d 使い回し=%d" % (result, ("%.2f" % diff) if diff is not None else "-", int(ms), int(nq), 1 if reused else 0))
        except Exception:
            pass

    def _hd_set(self, s, out_cur) -> None:
        """重い神経が見て決めた（認めた）表示の、末尾 N 節を除く手前を「済み」として覚える（設定 heavy_done、写し）。"""
        try:
            if not (getattr(self, "heavy_done", False) or getattr(self, "heavy_done_mask", False)):
                return
            s.__dict__["bs_hd"] = False   # 重い神経の答えが「済み」を作り直す（BS で預かった左は、ここで手放される）
            segs = list(out_cur.segments or [])
            if "".join(g.key for g in segs) != s.inp.yomi or any(_CJK.search(g.key) for g in segs):
                return
            n = max(1, int(getattr(self, "heavy_done_tail", 1)))
            nb_ = self.backend
            if getattr(self, "heavy_done_unit", "seg") == "bun" and getattr(nb_, "bunsetsu_focus", False) and nb_.is_native and nb_._segments and len(nb_._segments) == len(segs):
                n = max(1, len(segs) - nb_.bun_head_of(len(segs) - 1))   # 末尾の1文節
            if len(segs) <= n:
                s.__dict__["hd"] = None
                return
            keep = segs[:-n]
            s.__dict__["hd"] = ("".join(g.key for g in keep), "".join(g.value for g in keep), s.zenmyaku or "", [Segment(g.annotation, g.value, g.key, g.lid, g.rid) for g in keep])
        except Exception:
            pass

    def _hd_get(self, s, yomi: str):
        """いまの読みに対して有効な「済み」の（読み, 表記）。読みが手前で変わったら、その節より右を外す。無ければ None。"""
        try:
            if not (getattr(self, "heavy_done", False) or getattr(self, "heavy_done_mask", False)):
                return None
            hd = s.__dict__.get("hd")
            if not hd or hd[2] != (s.zenmyaku or ""):
                return None
            py, pt, zm = hd[0], hd[1], hd[2]
            if not yomi.startswith(py):
                c = 0
                while c < min(len(py), len(yomi)) and py[c] == yomi[c]:
                    c += 1
                # 手直しの位置より右を外す（表記は読みとの対応が取れないので、ここでは丸ごと外す）
                s.__dict__["hd"] = None
                return None
            return (py, pt)
        except Exception:
            return None

    def _hd_mask_segs(self, s, segs, y: str):
        """(c) 見せるのを待つ: 重い神経が見た手前（末尾を除く）は、続きを打つ間、画面には済みの表記のまま出す。
        内側の節の切れ目が済みと食い違うときも、済みの末尾の位置に切れ目があれば、済みの表記を使う。
        切れ目が済みの内側でつながったとき（きょう＋と → 京都 など）は、つながる手前の切れ目までだけを済みにし、その右は変換結果を見せる。"""
        if not getattr(self, "heavy_done_mask", False):
            return segs
        hd = self._hd_get(s, y)
        if not hd:
            return segs
        saved = s.__dict__["hd"][3]
        sb, acc = [], 0
        for g in saved:
            acc += len(g.key); sb.append(acc)
        ib, acc = {}, 0
        for j, g in enumerate(segs):
            acc += len(g.key); ib[acc] = j + 1
        best = None
        for k, bpos in enumerate(sb):
            if bpos in ib:
                best = (k + 1, ib[bpos])
        if best is None:
            return segs
        ns, ni = best
        new = list(saved[:ns]) + list(segs[ni:])
        if "".join(g.key for g in new) != "".join(g.key for g in segs):
            return segs
        return new

    def _hd_flush(self, s) -> None:
        """(c) 確定・固着・変換キー・Esc などの前に、画面に見えている手前の表記を、内側の状態にも写す（見えているとおりに確定する）。"""
        try:
            if not getattr(self, "heavy_done_mask", False) or not s.__dict__.get("hd"):
                return
            nb = self.backend
            if not (nb.is_native and isinstance(nb, NativeBackend)) or not nb._segments or not s.inp.yomi:
                s.__dict__["hd"] = None
                return
            cur = list(nb._segments)
            new = self._hd_mask_segs(s, cur, s.inp.yomi)
            s.__dict__["hd"] = None
            if new is cur or [(g.key, g.value) for g in new] == [(g.key, g.value) for g in cur]:
                return
            with nb._lock:
                nb._segments = list(new)
            if s.last_out is not None:
                s.last_out.segments = list(new)
            self.hd_flushed = getattr(self, "hd_flushed", 0) + 1
        except Exception:
            pass

    def _poll_live_finish(self, s, out_cur, zenz_changed: bool, hint: str, stale):
        _ov = list(s.__dict__.get("disp_vis") or [])
        try:
            nb_w = self.backend
            if nb_w.is_native and isinstance(nb_w, NativeBackend) and s.inp.yomi:
                nb_w.prewarm_kbest(s.inp.yomi)   # 止まったら、変換キーの前に、k-best が引く辞書を温めておく
        except Exception:
            pass
        if hint:
            self._hd_set(s, out_cur)
        prev_ghost, prev_cands = s.ghost_word, list(s.visible_cands_disp)
        resp = self._build_from_backend(s, out_cur, eaten=False, allow_async_zenz=False,
                                        run_zenz_rerank=False, zenz_live_text=hint)   # rerank は cache_only（HTTPはロック内に置かない）
        _vis_chg = bool(getattr(self, "heavy_done_mask", False)) and list(s.__dict__.get("disp_vis") or []) != _ov   # (c) 止まったとき、見えていた表記が内側の答えに替わる
        if not (zenz_changed or _vis_chg or (s.ghost_word != prev_ghost) or (s.visible_cands_disp != prev_cands)):
            return stale(s)
        return resp

    def _zenz_cut(self, s, z_yomi: str) -> int:
        """神経に聞く範囲の始まり（これより手前は、いまの表示のまま左文脈）。R-168。
        漢直で入れた漢字の末尾までは、いつも手前。固定した語（pins）は、設定 zenz_whole_pins が false のとき、その末尾までを手前にする
        （従来）。true のときは、固定語を手前にせず、文全体に神経を当てて、固定語は pinned_map で動かさない。"""
        mk = list(_CJK.finditer(z_yomi))
        cut = mk[-1].end() if mk else 0
        if not getattr(self, "zenz_whole_pins", True):
            for pk in s.pins:   # 固定した語（変換して、確定はしていない語）も、動かさずに、右側の変換の文脈にする
                pa = s.pin_pos.get(pk, -1)
                if pa >= 0 and z_yomi[pa:pa + len(pk)] == pk:
                    cut = max(cut, pa + len(pk))
        return cut

    def _handle_event_locked(self, ev: dict, op: str, ctx_id: str) -> dict:
        with self._lock:
            # v11: 診断・状態の問い合わせ・外部からの IME 状態の通知は、打っている窓を切り替えない。
            # 背景のアプリの DLL が、定期的に、これらを送る。窓の切替として扱うと、いま打っている窓の未確定を、毎回、消してしまう
            # （ログで、読み1字が `_switch_active_ctx` で捨てられていた。「たまに仮名が消える」の原因の1つ）。
            passive = op in ("get_status", "key_seen", "perf", "dll_event", "reload_style", "clear_learning") or (op == "set_open" and bool(ev.get("from_ext", False)))
            if passive:
                s = self._get_session(ctx_id or self._active_ctx_id)
                if op == "set_open" and self._canon_ctx(ctx_id or self._active_ctx_id) != self._active_ctx_id:
                    s.ime_open = bool(ev.get("open", True))   # 別の窓の通知は、その窓の状態だけ更新（共有の変換エンジンには触らない）
                    return self._make_empty_resp(s, eaten=False)
            else:
                s = self._switch_active_ctx(ctx_id)
            self._sync_surrounding(s, ev)
            self._el_note_op(s, op)   # R-212
            if getattr(self, "heavy_done_mask", False) and op not in ("char", "bs", "poll_live", "tail_idle", "idle_bs", "focus_ctx", "get_status", "key_seen", "perf", "dll_event", "reload_style", "clear_learning", "dll_ver") and not op.startswith("nw_"):
                self._hd_flush(s)   # (c) 変換キー・Esc・矢印など: 見えている表記から始める
            elif getattr(self, "heavy_done_mask", False) and op == "char" and str(ev.get("ch", "")) in ",.!?)]}、。，．！？）」』】］｝":
                self._hd_flush(s)   # (c) 読点・閉じ括弧などで固めるときも、見えている表記のまま
            if op not in ("bs", "get_status", "key_seen", "perf", "dll_event", "reload_style", "clear_learning", "poll_live", "focus_ctx", "idle_bs", "tail_idle"):
                s.commit_undo = None   # R-97: BS 以外の操作（字・変換キー・矢印・マウス移動など）のあとは、取り消しの対象にしない
            if op not in ("get_status", "key_seen", "perf", "dll_event", "reload_style", "clear_learning", "poll_live", "focus_ctx", "idle_bs", "tail_idle") and not op.startswith("nw_"):
                s.nw = None   # R-98: 次語の候補は、次の操作（BS・字・変換キーなど）で消える。選ぶ操作（nw_*）を除く

            if op == "reload_style":   # v11: 設定のウィンドウで直した値を、再起動なしで反映する（読むのは、動作の設定だけ。見た目は、DLL が自分で読み直す）
                rv = lambda k, d: self._read_json_val(STYLE_JSON_PATH, k, d)
                self.auto_commit_period = bool(rv("auto_commit_period", True))
                self.zenkaku_space_ja = bool(rv("zenkaku_space_ja", True))
                self.space_inserts_blank = bool(rv("space_inserts_blank", True))
                self.undo_commit = bool(rv("undo_commit", True))
                self.zenz_gate = bool(rv("zenz_gate", True))
                self.zenz_gate_min_len = int(rv("zenz_gate_min_len", 5))
                self.learn_ctx = bool(rv("learn_ctx", True))
                self.learn_short_cap = int(rv("learn_short_cap", 300))
                self.zenz_gate_mode = str(rv("zenz_gate_mode", "A"))
                self.gate_long_kanji = bool(rv("gate_long_kanji", True))
                self.gate_split_kanji = bool(rv("gate_split_kanji", True))   # R-129
                self.gate_split_wide = bool(rv("gate_split_wide", True))   # R-133
                self.bunsetsu_focus = bool(rv("bunsetsu_focus", True))
                self.learn_defer = bool(rv("learn_defer", False))
                self.heavy_done_mask = bool(rv("heavy_done_mask", False))
                self.heavy_done_tail = max(1, int(rv("heavy_done_tail", 1)))
                self.heavy_done_unit = str(rv("heavy_done_unit", "seg"))
                self.resize_esc_undo = bool(rv("resize_esc_undo", True))
                self.resize_from_head = bool(rv("resize_from_head", True))
                self.resize_hide_cands = bool(rv("resize_hide_cands", True))
                self.kbest_cands = bool(rv("kbest_cands", True))
                self.bracket_alone = bool(rv("bracket_alone", True))
                self.bracket_wall = bool(rv("bracket_wall", True))
                self.bracket_stop = bool(rv("bracket_stop", True))
                self.bracket_close_pin = bool(rv("bracket_close_pin", False))
                self.verb_unit_cands = bool(rv("verb_unit_cands", True))
                self.resize_kana_unit = bool(rv("resize_kana_unit", True))
                self.gate_split_attach_ok = bool(rv("gate_split_attach_ok", True))   # R-219
                self.shunti_learned_guard = bool(rv("shunti_learned_guard", False))   # R-217
                self.zenz_protect = bool(rv("zenz_protect", True))   # R-196
                self.zenz_repair = bool(rv("zenz_repair", True))   # R-197
                self.shunti_on = bool(rv("shunti", True))   # R-203
                self.slow2_ms = max(0, int(rv("slow2_ms", 300)))   # R-205
                self.fusion_hist_async = bool(rv("fusion_hist_async", True))   # R-207
                self.shunti_timeout_ms = max(10, int(rv("shunti_timeout_ms", 80)))
                self.shunti_particle_gap = max(0, int(rv("shunti_particle_gap", 0)))   # R-215
                self.fix_left_on_edit = bool(rv("fix_left_on_edit", True))   # R-209
                self.exc_keep_state = bool(rv("exc_keep_state", True))   # R-210
                self.edit_log_on = bool(rv("edit_log", True))   # R-212
                if getattr(self, "editlog", None) is not None:
                    self.editlog.enabled = self.edit_log_on
                    self.editlog.set_cap_kb(int(rv("edit_log_max_kb", 1000)))
                self.inertia_on = bool(rv("inertia", True))   # R-208
                self.inertia_variant = bool(rv("inertia_variant", True))   # R-211
                self.inertia_s = float(rv("inertia_s", 2000))
                self.inertia_n = float(rv("inertia_n", 1.0))
                self.nag_score = bool(rv("nag_score", False))   # R-216
                self.nag_score_margin = float(rv("nag_score_margin", 2.0))
                self.nag_score_ms = int(rv("nag_score_ms", 1500))
                self._sync_shunti()
                self.zenz_idle_ms = max(0, int(rv("zenz_idle_ms", 700)))   # R-198
                self.en_second = bool(rv("en_second", False))   # R-143
                self.diag_consent = bool(rv("diag_consent", False))   # R-183
                self.diag.enabled = self.diag_consent
                self.diag_timing = self.diag_consent and bool(rv("diag_timing", True))   # R-144
                self.reconv_reverse = bool(rv("reconv_reverse", True))   # R-145
                self.fkey_keep_focus = bool(rv("fkey_keep_focus", True))   # R-146
                self._set_rev_reader()
                self.reconv_v2 = bool(rv("reconv_v2", True))
                self.sticky_juku = int(rv("sticky_juku", 1500))   # R-142
                self.sticky_variant = bool(rv("sticky_variant", True))   # R-176
                self.kansuji_over_arabic_cost = int(rv("kansuji_over_arabic_cost", 3000))   # R-182
                self.bs_tail_kana = bool(rv("bs_tail_kana", True))
                self.tail_reading = bool(rv("tail_reading", False))   # R-177/R-188
                self.tail_idle_ms = int(rv("tail_idle_ms", 600))   # R-177
                self.settle_wait = bool(rv("settle_wait", False))   # R-191/R-201
                self.settle_wait_ms = int(rv("settle_wait_ms", 228))   # R-191
                self.settle_ghost_release = bool(rv("settle_ghost_release", True))   # R-191
                self.long_dict_bonus = int(rv("long_dict_bonus", 2500))   # R-134
                self.long_dict_mora = int(rv("long_dict_mora", 6))   # R-184
                self.two_char_split_pen = int(rv("two_char_split_pen", 1500))   # R-185
                self.teikei_dict = bool(rv("teikei_dict", True))   # R-137
                self.jmdict_dict = bool(rv("jmdict_dict", True))   # R-138
                self.idiom_layer = bool(rv("idiom_layer", True))   # R-200
                self.works_layer = bool(rv("works_layer", True))
                self.works_margin = max(0, int(rv("works_margin", 300)))
                self.name_tier = bool(rv("name_tier", True))   # R-214
                self.ketsugo_pair = bool(rv("ketsugo_pair", True))   # R-140
                self.diag_engine = self.diag_consent and bool(rv("diag_engine", True))   # R-141
                self.label_by_origin = bool(rv("label_by_origin", True))   # R-139
                self.teikei_in_prediction = bool(rv("teikei_in_prediction", True))   # R-137 追補
                self.reconv_current_first = bool(rv("reconv_current_first", True))
                self.ja_dash_auto = bool(rv("ja_dash_auto", True))
                self.next_word_predict = bool(rv("next_word_predict", True))
                self.window_long_words = bool(rv("window_long_words", True))   # R-116
                self.moshika_candidate = bool(rv("moshika_candidate", True))   # R-126
                _fusion.WHOLE_FIRST = bool(rv("pred_whole_first", True))   # R-199
                self._read_pred4(rv)   # R-202
                _fusion.PARENT_FIRST = bool(rv("parent_first", True))   # R-117
                _fusion.MORA_BOUNDARY = bool(rv("pred_mora_boundary", True))   # R-150
                _fusion.SAVED_MORA = bool(rv("pred_saving_mora", True))   # R-151
                _fusion.PARTIAL_MATCH = bool(rv("partial_match", True))   # R-164
                _fusion.INFIX_SLOT = int(rv("partial_match_slot", 2) or 0)
                _fusion.NEG_SIBLING = bool(rv("pred_neg_sibling", True))   # R-125
                _fusion.VERB_LINE = bool(rv("pred_verb_line", True))   # 線キ
                self.next_word_show = int(rv("next_word_show", 3))
                self.next_word_max = int(rv("next_word_max", 9))
                self.pred_pages = max(1, int(rv("pred_pages", 10)))   # R-122/R-165
                self.rephrase_unlearn = bool(rv("rephrase_unlearn", True))   # R-124
                globals()["ALIGN_LOG_ON"] = bool(rv("align_log", False))
                setattr(__import__("chaski_learn"), "FRAGMENT_REJECT", bool(rv("learn_reject_fragments", True)))   # R-124
                self.next_word_min_prev = int(rv("next_word_min_prev", 1))
                self.next_word_min_pair = int(rv("next_word_min_pair", 1))
                self.next_word_min_count = int(rv("next_word_min_count", 2))   # R-136
                self.next_word_min_mora = int(rv("next_word_min_mora", 0))
                self.predictor.NW_MIN_COUNT = self.next_word_min_count
                self.predictor.NW_MIN_MORA = self.next_word_min_mora
                try:
                    self.predictor.NW_MIN_CHARS = max(0, int(rv("next_word_min_chars", 2)))   # R-112
                    self.predictor.NW_FILL = bool(rv("next_word_backfill", True))   # R-119
                    ChaskiInputEngine.AUTO_PAIR = bool(rv("auto_pair", True))   # R-130
                    ChaskiInputEngine.AUTO_PAIR_SHADOW = bool(rv("auto_pair_shadow", True))   # R-131
                    self.bracket_close_freeze = bool(rv("bracket_close_freeze", True))   # R-155
                    self.zenz_whole_pins = bool(rv("zenz_whole_pins", True))
                    self.pred_pin_prefix = bool(rv("pred_pin_prefix", False))   # R-168: 既定 false（神経を文全体に当てる形とあわせて。R-167 の true は、その前の暫定）
                    self._edit_cmds = bool(rv("edit_cmds", True))   # R-132
                except Exception:
                    pass
                self.undo_commit_ms = int(rv("undo_commit_ms", 5000))
                self.show_live_ruby = bool(rv("show_live_ruby", False))
                self.pred_min_delta_mora = int(rv("pred_min_delta_mora", 2))
                self.pred_min_full_yomi = int(rv("pred_min_full_yomi", 5))
                self.mora_bs = bool(rv("mora_bs", True))
                self.ZENZ_SYNC = bool(rv("zenz_sync", False))
                self.ZENZ_SYNC_MS = int(rv("zenz_sync_ms", 80))
                self.debug_keys = bool(rv("debug_keys", False))
                chaski_input_mod.DIAG_HOOK = ((lambda kind, info: self.diag.write("COMMIT" if "呼び出し元=_commit_active_all" in info else "LOSS", f"{kind}: {info}")) if self.debug_keys else None)
                self.diag.write("INFO", "設定を再読み込みした（動作の設定）")
                r = self._make_empty_resp(s, eaten=False, log="設定を反映")
                r.update(ok=True, message="動作の設定を反映しました（見た目は、すぐ反映されます）")
                return r

            if op == "clear_learning":   # v11: 学習（履歴・学習ログ・補正の記録）を消す。消す前に、日付つきで、写しを残す
                import shutil
                stamp = time.strftime("%Y%m%d_%H%M%S")
                saved = []
                try:
                    self.predictor.flush_history(stop_worker=False)
                except Exception:
                    pass
                for pth in (self.predictor.hist_path if hasattr(self.predictor, "hist_path") else None, chaski_learn.LOG_PATH, chaski_learn.LOG_PATH + ".1"):
                    try:
                        if pth and os.path.isfile(pth):
                            dst = f"{pth}.消去前_{stamp}"
                            shutil.copy2(pth, dst)
                            saved.append(os.path.basename(dst))
                    except OSError:
                        pass
                n_words = sum(len(v) for v in self.predictor.words_hist.values())
                self.predictor.words_hist.clear()
                self.predictor.recent_hist.clear()
                self.predictor.bigrams_left.clear()
                self.predictor.bigrams_right.clear()
                self._fh = None
                self._fh_gen = getattr(self, "_fh_gen", 0) + 1   # R-207: 背景の作り直しが終わっても、捨てる
                self._zenz_rej.clear()
                self._zenz_acc.clear()
                try:
                    if self.backend.is_native and isinstance(self.backend, NativeBackend):
                        self.backend._user_boost.clear()
                        self.backend._ctx_boost.clear()
                except Exception:
                    pass
                for pth in (chaski_learn.LOG_PATH, chaski_learn.LOG_PATH + ".1"):
                    try:
                        if os.path.isfile(pth):
                            os.remove(pth)
                    except OSError:
                        pass
                self.predictor._schedule_save()
                self.diag.write("INFO", f"学習を消した（履歴の語 {n_words}件）。写し: {saved}")
                r = self._make_empty_resp(s, eaten=False, log="学習を消した")
                r.update(ok=True, message=f"学習を消しました（履歴の語 {n_words}件）。消す前の写し: {', '.join(saved) or 'なし'}")
                return r

            if op == "bug_report":   # R-183: 不具合の報告の文面。件数・版・環境だけ（入力した文字・語は含めない）。送らない。使う人が読んで、自分で送る
                return {"eaten": False, "ok": True, "text": self._bug_report_text()}
            if op == "get_status":
                ok = self.backend.ensure_ready()
                sc_lbl = "ローマ字"
                return {
                    "eaten": False,
                    "ime_open": s.ime_open,
                    "input_mode": s.input_mode,
                    "input_scheme": self.input_scheme,
                    "conversion_mode": mode_to_tf_conv(s.ime_open, s.input_mode, self.input_scheme),
                    "mode_badge": INPUT_MODE_LABELS.get(s.input_mode, "あ") if s.ime_open else "A",
                    "has_preedit": s.has_preedit,
                    "in_naoshi": s.in_naoshi,
                    "in_junkai": s.junkai is not None,
                    "has_sakiyomi": s.has_sakiyomi,
                    "can_bs_revert": s.bs_revert_state is not None or s.commit_undo is not None,
                    "auto_commit_period": self.auto_commit_period,
                    "show_live_ruby": self.show_live_ruby,
                    "secret_mode": self.secret_mode,
                    "dict_missing": self._dict_missing(),   # R-183: 辞書が見つからない（変換されず、仮名のままになる）
                    "last_committed": self.last_committed_word,
                    "zenz_connected": self.zenz.is_connected,
                    "zenz_enabled": self.zenz.enabled,
                    "backend_name": self.backend.name,
                    "is_native": self.backend.is_native,
                    "katsubun_len": s.katsubun.total_len(),
                    "vocab": (
                        f"v10.0 [{sc_lbl}] {'[秘] ' if self.secret_mode else ''}"
                        f"{'Zenz接続' if self.zenz.is_connected else 'Zenz待機'} | {self.backend.name}"
                    ) if ok else "バックエンド未接続",
                    "log": self.last_log,
                }

            if op == "dll_ver":   # DLL が読み込まれたとき、自分のビルド日時を知らせる（同じプロセス・同じ版は、一度だけ記録）
                key_ = (ev.get("pid"), ev.get("build"))
                if key_ not in self._dll_ver_seen:
                    self._dll_ver_seen.add(key_)
                    self.diag.write("VER", f"DLL: build={ev.get('build')} pid={ev.get('pid')}")
                return {"eaten": False, "stale": True, "ime_open": s.ime_open, "has_preedit": s.has_preedit}

            if op == "dll_event":   # v11 診断: DLL が表示を消した・止めた理由
                if ev.get("what") == "ctx_disabled":   # R-107 診断: 入力欄を無効と判定した理由が変わったとき（欄の中身は含まない）
                    self.diag.write("DLL", f"ctx_disabled 理由={ev.get('a')}（0=有効に戻った・1=キーボード無効の区画・2=空のコンテキスト・3=パスワード欄）pid={ev.get('b')}")
                elif ev.get("what") in ("ovl_pos", "ovl_font"):   # R-172 診断: 位置が取れない理由／本文の字の大きさが取れるか（アプリ名と数だけ。欄の中身は含まない。状態が変わったときだけ）
                    self.diag.write("DLL", f"{ev.get('what')} アプリ={ev.get('app')} 値={ev.get('a')} 補={ev.get('b')}（ovl_pos 値: 0=取れた・1=GetTextExt 失敗〔補=エラー下位16bit〕・2=画面外扱い・3=予備も失敗で表示を消した／ovl_font 値: 0=属性なし・1=値なし・2=取れた〔補=型×1000＋pt〕）")
                elif ev.get("what") in ("key_fail", "held_flushed", "held_drop"):   # R-123: 件数だけ（キーの中身は含まない）。debug_keys に関係なく残す
                    self.diag.write("DLL", f"{ev.get('what')} a={ev.get('a')} b={ev.get('b')}（key_fail: a=パイプなし・b=時間切れの回数、held_flushed: a=再送した件数・b=待った ms、held_drop: a=捨てた件数）")
                elif self.debug_keys:
                    self.diag.write("DLL", f"{ev.get('what')} a={ev.get('a')} b={ev.get('b')} (脳の状態: 未確定={s.has_preedit}, 読み{len(s.inp.yomi)}字, 固着={len(s.kochaku_chunks)})")
                return {"eaten": False, "stale": True, "ime_open": s.ime_open, "has_preedit": s.has_preedit}

            if op == "perf":   # v11 計測: DLL が測った、1打鍵の内訳
                if self.debug_keys:
                    self.diag.write("PERF", f"1打鍵 脳との往復={ev.get('pipe_ms')}ms 画面への反映={ev.get('apply_ms')}ms")
                return {"eaten": False, "stale": True, "ime_open": s.ime_open, "has_preedit": s.has_preedit}

            if op == "key_seen":   # v11 診断: 処理されなかった IME 関連のキー
                if self.debug_keys:
                    self.diag.write("KEY", f"key_seen vk={ev.get('vk')} (0x{int(ev.get('vk', 0)):X}) scan={ev.get('scan')} ext={ev.get('ext')} ime_open={s.ime_open}")
                return {"eaten": False, "stale": True, "ime_open": s.ime_open, "has_preedit": s.has_preedit}

            if op in ("set_secret", "toggle_secret"):
                want_sec = (not self.secret_mode) if op == "toggle_secret" else bool(ev.get("secret", False))
                self.secret_mode = want_sec
                self.predictor.secret_mode = want_sec
                if want_sec:
                    self.last_committed_word = ""
                self.last_log = "シークレットON(学習停止)" if want_sec else "シークレットOFF"
                r = self._make_empty_resp(s, eaten=True, log=self.last_log)
                r["secret_mode"] = self.secret_mode
                return r

            if op == "register_word":
                ok_reg, msg_reg = self.predictor.register_word_live(
                    str(ev.get("yomi", "")), str(ev.get("word", "")),
                    kind=int(ev.get("kind", 1)), cost=int(ev.get("cost", 2400)), pin=bool(ev.get("pin", False)),
                )
                if ok_reg and self.backend.is_native and isinstance(self.backend, NativeBackend):
                    self.backend.register_runtime_word(str(ev.get("yomi", "")), str(ev.get("word", "")), cost=int(ev.get("cost", 2400)))
                r = self._make_empty_resp(s, eaten=False, log=msg_reg)
                r["ok"] = ok_reg
                r["message"] = msg_reg
                return r

            if op == "focus_ctx":
                self._bump_cb_gen(s)
                s.kochaku_chunks.clear()
                s.inp.clear()
                s.junkai = None
                s.tab_idx = -1
                s.tab_cycle_items = []
                s.bs_revert_state = None
                s.last_out = BackendOutput(activated=s.ime_open)
                self.backend.reset_context()
                self.backend.set_ime_open(s.ime_open)
                return self._make_empty_resp(s, eaten=False, mode_changed=True, log=f"窓切替({s.ctx_id[-6:]})")

            if op == "idle_bs":
                s.katsubun.sync_backspace(1)
                self._update_zenmyaku(s, "", back_delete=1)
                return self._make_empty_resp(s, eaten=False)

            if op == "poll_live":
                want_gen = int(ev.get("gen", -1))
                if (
                    want_gen != s.cb_gen
                    or not s.pending_zenz
                    or s.pending_zenz[0] != want_gen
                    or s.tab_idx >= 0
                    or s.in_naoshi
                    or s.junkai is not None
                    or not s.has_preedit
                ):
                    return {"eaten": False, "stale": True, "ime_open": s.ime_open, "has_preedit": s.has_preedit}

                _, z_yomi, z_lctx, _ = s.pending_zenz
                s.pending_zenz = None
                s.bs_disp = None   # 無入力が続いた（重い神経の番）: 仮名に戻した所を、変換結果で見せる
                if s.__dict__.get('hd') and s.__dict__.get('bs_hd'):
                    s.__dict__['hd'] = None   # BS で預かった左も、重い神経が見るときは手放す（BSなしと同じ読み全体・同じ文脈で決める）
                    s.__dict__['bs_hd'] = False
                out_cur = s.last_out
                zenz_changed = False
                zenz_text_hint = ""

                if self.zenz.is_connected and self.zenz.enable_context_conversion and z_yomi and len(z_yomi) >= self.zenz.min_yomi_len_conv:
                    if not self.predictor.get_pinned(z_yomi):
                        zr = self.zenz.convert(z_yomi, left_ctx=z_lctx, cache_only=False)
                        if zr is not None:
                            s.last_zenz_p_err = zr.neural_p_err
                            s.last_zenz_text = zr.text
                            zenz_text_hint = zr.text
                            if self.backend.is_native and isinstance(self.backend, NativeBackend):
                                _shown = "".join(g_.value for g_ in (out_cur.segments or []))   # R-208
                                self._sync_gate(); out_new, chg = self.backend.apply_zenz_hint(zr.text, pinned_map=self._pins(s))
                                self._log_align()
                                self._log_engine(z_yomi, zr, chg)
                                if chg:
                                    out_new = self._inertia_post(out_new, self._nag_gap_fn(zr, _shown, 0), self.inertia_n)   # R-208
                                    out_cur = out_new
                                    zenz_changed = True
                                    self.last_log = f"Zenz統合({zr.latency_ms:.0f}ms):{zr.text}"

                prev_ghost = s.ghost_word
                prev_cands = list(s.visible_cands_disp)
                resp = self._build_from_backend(
                    s, out_cur, eaten=False,
                    allow_async_zenz=False, run_zenz_rerank=True, zenz_live_text=zenz_text_hint,
                )
                pred_changed = (s.ghost_word != prev_ghost) or (s.visible_cands_disp != prev_cands)
                if not (zenz_changed or pred_changed):
                    return {"eaten": False, "stale": True, "ime_open": s.ime_open, "has_preedit": s.has_preedit}
                return resp

            if op == "set_conv_mode":
                # あ / A の 2モードのみ。外部からのカタカナ・全角英数等への切替同期は受けない
                return self._make_empty_resp(s, eaten=False)

            if op == "toggle_open":
                self._bump_cb_gen(s)
                s.bs_revert_state = None
                if s.junkai is not None:
                    return self._finish_junkai(s, commit_current=True)
                commit_s, _ = self._commit_active_all(s, explicit=False, closer=False)
                s.ime_open = not s.ime_open
                self.backend.set_ime_open(s.ime_open)
                self.last_log = f"和文({INPUT_MODE_LABELS.get(s.input_mode, 'あ')})" if s.ime_open else "英数(A)"
                return self._make_empty_resp(s, eaten=True, mode_changed=True, extra_commit=commit_s, log=self.last_log)

            if op == "set_open":
                self._bump_cb_gen(s)
                want = bool(ev.get("open", True))
                from_ext = bool(ev.get("from_ext", False))
                changed = (s.ime_open != want)
                if from_ext and not changed:
                    return self._make_empty_resp(s, eaten=False)
                if want and not changed:
                    # v11: すでにオンのときに「オン」が届いても（ファームの IME オンのキーを、かな面に入るたびに送る、など）、未確定を消さない。
                    # 空の応答を返すと、DLL が、画面の未確定の文字を消し、脳は、読みを持ったまま、食い違う（今回の「消えた」の原因）。いまの表示を、そのまま返す。
                    if s.has_preedit and s.last_out is not None and s.last_out.segments:
                        return self._build_from_backend(s, s.last_out, eaten=True, allow_async_zenz=False)
                    return self._make_empty_resp(s, eaten=True, log="すでに和文")
                s.bs_revert_state = None
                commit_s = ""
                if not want:
                    if s.junkai is not None:
                        return self._finish_junkai(s, commit_current=True)
                    commit_s, _ = self._commit_active_all(s, explicit=False, closer=False)
                s.ime_open = want
                self.backend.set_ime_open(want)
                self.last_log = f"和文({INPUT_MODE_LABELS.get(s.input_mode, 'あ')})" if s.ime_open else "英数(A)"
                return self._make_empty_resp(s, eaten=not from_ext, mode_changed=changed, extra_commit=commit_s, log=self.last_log)

            if op == "danmyaku":
                reason = str(ev.get("reason", ""))
                self._clear_all_ephemeral_state(s, clear_katsubun=True)
                self.backend.reset_context()
                return self._make_empty_resp(s, eaten=False, log=f"断脈({reason})" if reason else "断脈")

            if not s.ime_open:
                if op == "ikkai":
                    s.ime_open = True
                    self.backend.set_ime_open(True)
                    return self._make_empty_resp(s, eaten=True, mode_changed=True, log="変換キー→和文(あ)")
                return self._make_empty_resp(s, eaten=False)

            if op in ("jump_prev", "jump_next", "kill_back") and self._edit_cmds and not s.has_preedit and s.inp.is_empty() and not s.kochaku_chunks:
                # R-132（2026-12-13、旦那様ご本人の「4（文節ジャンプ）と2の読点キル」）: 組み立て中でないとき、DLL が読んだ周辺テキストの、切れ目へ飛ぶ・読点まで消す
                left_, right_ = s.sur_left[-40:], s.sur_right[:30]
                if op == "kill_back":
                    n_ = min(edit_kill_back(left_), 400)
                    if n_ <= 0:
                        return self._make_empty_resp(s, eaten=False)
                    s.katsubun.sync_backspace(n_)
                    self._update_zenmyaku(s, "", back_delete=n_)
                    r_ = self._make_empty_resp(s, eaten=True, extra_back_delete=n_, log=f"読点キル({n_}字)")
                    return r_
                mv_ = edit_jump(left_, right_, -1 if op == "jump_prev" else +1)
                if mv_ == 0:
                    return self._make_empty_resp(s, eaten=False)
                self._clear_all_ephemeral_state(s, clear_katsubun=True)   # カーソルが動くので、文脈は切る（断脈と同じ）
                self.backend.reset_context()
                r_ = self._make_empty_resp(s, eaten=True, log=f"ジャンプ({mv_:+d}字)")
                r_["move_caret"] = mv_
                return r_

            if s.junkai is not None:
                jk = s.junkai
                if op in ("junkai", "next_target", "sakiyomi"):
                    return self._commit_junkai_and_advance(s)
                if op in ("next_cand", "toggle9", "ikkai"):
                    jk.cand_idx = (jk.cand_idx + 1) % len(jk.cands)
                    return self._build_junkai_resp(s, cmd="update")
                if op in ("sakiyomi_prev", "prev_cand"):
                    jk.cand_idx = (jk.cand_idx - 1) % len(jk.cands)
                    return self._build_junkai_resp(s, cmd="update")
                if op == "enter":
                    return self._finish_junkai(s, commit_current=True)
                if op in ("esc", "bs"):
                    return self._finish_junkai(s, commit_current=False)
                if op == "pick_cand":
                    row_i = int(ev.get("index", -1))
                    if 0 <= row_i < len(jk.cands):
                        return self._commit_junkai_and_advance(s, override_cand_idx=row_i)
                if op == "char":
                    ch = str(ev.get("ch", ""))
                    if ch == " ":
                        if self.space_inserts_blank and not ev.get("packet"):   # R-95: Space は、ほかの字と同じ。巡改を、いまの候補で確定して終える（候補は変換キー・↓・Tab で進める）
                            return self._finish_junkai(s, commit_current=True)
                        jk.cand_idx = (jk.cand_idx + 1) % len(jk.cands)
                        return self._build_junkai_resp(s, cmd="update")
                    if ch in "123456789":
                        idx = int(ch) - 1
                        if 0 <= idx < len(jk.cands):
                            return self._commit_junkai_and_advance(s, override_cand_idx=idx)
                    return self._finish_junkai(s, commit_current=True)
                return self._build_junkai_resp(s, cmd="update")

            if op == "raw_revert":
                if s.has_preedit and self.backend.is_native and isinstance(self.backend, NativeBackend):
                    rev = self.backend.revert_zenz_hint()
                    if rev is not None:
                        self._note_zenz_rejection(s)
                        self._bump_cb_gen(s)
                        self.last_log = "Zenzaiブースト素戻し"
                        return self._build_from_backend(s, rev, eaten=True, allow_async_zenz=False)
                return self._make_empty_resp(s, eaten=False)

            if op == "reconvert_selection":
                sel_text = str(ev.get("text", "")).strip()
                rds_ = self._reconv_readings(s, sel_text, str(ev.get("sur_left", "")), str(ev.get("sur_right", "")))
                yomi = rds_[0][0] if rds_ else self.predictor.lookup_yomi_for_reconvert(sel_text)
                if not yomi:
                    return self._make_empty_resp(s, eaten=False, log="再変換不可")
                self._bump_cb_gen(s)
                s.kochaku_chunks.clear()
                s.inp.set_yomi(yomi)
                out = self._convert_yomi_via_backend(s, yomi)
                if self.backend.is_native and isinstance(self.backend, NativeBackend):
                    # 選択した範囲そのものが、変換の対象（読みの全体）。最初の焦点は、通常の規則（最も左の自動の節）
                    self._snapshot_pins(s)
                    fi_sel = self._initial_focus_index(s, walled=False)
                    fi_use = fi_sel if (fi_sel is not None and fi_sel >= 0) else 0
                    # R-128（2026-12-10、旦那様「第2案」）: 選択した文字を「いまの表記」として扱い、それ以外の候補から始める
                    if len(rds_) > 1:
                        self.backend._alt_readings = list(rds_[1:])   # 別の読みの候補を、同じ一覧に（費用の順）
                    if bool(getattr(self, "reconv_current_first", True)):
                        out = self.backend.start_reconversion(sel_text, pinned_map=self._pins(s), focus_index=fi_use)
                    else:
                        self.backend.start_or_next_conversion(pinned_map=self._pins(s), focus_index=fi_use, advance=False)
                        out = self.backend.start_or_next_conversion(pinned_map=self._pins(s))   # 選択範囲の再変換は、すぐ、次の候補を見せる
                    self.backend._alt_readings = None
                    self._mark_selecting(s)
                else:
                    out = self.backend.send_special("henkan") or out
                self.last_log = f"選択再変換:{sel_text}({yomi})"
                return self._build_from_backend(s, out, eaten=True, replace_selection=True, allow_async_zenz=False)

            if op in ("pin_cand", "unpin_cand", "forget_cand"):
                row_i = int(ev.get("index", -1))
                if 0 <= row_i < len(s.visible_cands_disp):
                    word = s.visible_cands_disp[row_i]
                    yomi = s.visible_cands_yomi[row_i] if row_i < len(s.visible_cands_yomi) else s.inp.yomi
                    if op == "pin_cand":
                        self.predictor.pin_word(yomi, word)
                        if self.backend.is_native and isinstance(self.backend, NativeBackend):
                            self.backend.register_runtime_word(yomi, word, cost=900)
                        self.last_log = f"先頭固定:{word}"
                    elif op == "unpin_cand":
                        self.predictor.unpin_word(yomi=yomi, word=word)
                        self.last_log = f"固定解除:{word}"
                    else:
                        self._forget_all(word)
                        self.last_log = f"候補削除:{word}"
                    if s.tab_idx >= 0:
                        s.tab_idx = -1
                    return self._build_from_backend(s, s.last_out, eaten=True, allow_async_zenz=False)
                return self._build_from_backend(s, s.last_out, eaten=False, allow_async_zenz=False)

            if op == "pick_cand":
                self._bump_cb_gen(s)
                row_i = int(ev.get("index", -1))
                if s.in_naoshi and 0 <= row_i < len(s.visible_actions) and self.backend.is_native:
                    self.backend.choose_candidate(s.visible_actions[row_i][1])
                    self._mark_selecting(s)
                    if self._pin_conversion(s):
                        return self._build_from_backend(s, s.last_out, eaten=True, allow_async_zenz=False)
                if s.in_naoshi and 0 <= row_i < len(s.visible_actions):
                    act = s.visible_actions[row_i]
                    ko_p = self._flush_kochaku(s, to_katsubun=True)
                    out = self.backend.select_candidate(act[1])
                    s.inp.clear()
                    return self._build_from_backend(s, out, eaten=True, extra_commit_prefix=ko_p, explicit_commit=True, allow_async_zenz=False)
                if 0 <= row_i < len(s.visible_actions):
                    act = s.visible_actions[row_i]
                    if act[0] == "pred":
                        _, full_val, py, pw = act
                        if self._apply_fusion_pick(s, py, pw):
                            return self._build_from_backend(s, s.last_out, eaten=True, allow_async_zenz=False)
                        unit_ = self._pred_learn_unit(act, full_val)
                        if unit_:
                            self._rc(s, unit_[0], unit_[1], left_ctx=(self._effective_left_ctx(s) or ""), right_ctx=(self._effective_right_ctx(s) or ""), explicit=True)
                        ov = self._push_kochaku(s, KochakuChunk(surface=full_val, yomi=s.inp.yomi, rid=self._kochaku_rid_for(py, pw), from_pred=True, explicit=True))   # R-189
                        s.inp.clear()
                        s.last_out = BackendOutput(activated=s.ime_open)
                        self.backend.reset_context()
                        return self._make_empty_resp(s, eaten=True, extra_commit=ov, log=f"予測固着:{full_val}")
                return self._build_from_backend(s, s.last_out, eaten=False, allow_async_zenz=False)

            if op in ("sakiyomi", "sakiyomi_prev") and s.in_naoshi and s.junkai is None and s.tab_idx < 0 and s.inp.yomi:
                # v11: 変換キーで選んだ語は固定扱い。固定を待たずに、そのまま予測へ移れる（変換の状態から出て、予測の一覧を作る）
                self._bump_cb_gen(s)
                if self._pin_conversion(s):
                    self._build_from_backend(s, s.last_out, eaten=True, allow_async_zenz=False)

            if op == "sakiyomi":
                self._bump_cb_gen(s)
                if not s.in_naoshi and s.tab_cycle_items:
                    s.tab_idx = 0 if s.tab_idx < 0 else (s.tab_idx + 1) % len(s.tab_cycle_items)
                    return self._render_tab_cycle_resp(s)
                if (not s.in_naoshi) and s.inp.yomi:   # R-162: 予測の候補が無いとき、Tab は何もしない（組み立て中の文を消さず、Tab もアプリへ通さない）
                    return self._build_from_backend(s, s.last_out, eaten=True, allow_async_zenz=False)
                return self._make_empty_resp(s, eaten=False)

            if op == "sakiyomi_prev":
                self._bump_cb_gen(s)
                if not s.in_naoshi and s.tab_cycle_items:
                    s.tab_idx = (len(s.tab_cycle_items) - 1) if s.tab_idx <= 0 else (s.tab_idx - 1)
                    return self._render_tab_cycle_resp(s)
                if (not s.in_naoshi) and s.inp.yomi:   # R-162
                    return self._build_from_backend(s, s.last_out, eaten=True, allow_async_zenz=False)
                return self._make_empty_resp(s, eaten=False)

            if op in ("next_cand", "toggle9"):
                self._bump_cb_gen(s)
                if not s.in_naoshi and s.tab_cycle_items:
                    s.tab_idx = (1 if len(s.tab_cycle_items) >= 2 else 0) if s.tab_idx < 0 else (s.tab_idx + 1) % len(s.tab_cycle_items)
                    return self._render_tab_cycle_resp(s)
                out = self.backend.send_special("down")
                return self._build_from_backend(s, out, eaten=True if s.has_preedit else False, allow_async_zenz=False)

            if op == "prev_cand":
                self._bump_cb_gen(s)
                if not s.in_naoshi and s.tab_idx >= 0 and s.tab_cycle_items:
                    if s.tab_idx == 0:
                        s.tab_idx = -1
                        return self._build_from_backend(s, s.last_out, eaten=True, allow_async_zenz=False)
                    s.tab_idx -= 1
                    return self._render_tab_cycle_resp(s)
                out = self.backend.send_special("up")
                return self._build_from_backend(s, out, eaten=True if s.has_preedit else False, allow_async_zenz=False)

            if op == "bs":
                self._bump_cb_gen(s)
                if s.tab_idx >= 0:
                    s.tab_idx = -1
                    return self._build_from_backend(s, s.last_out, eaten=True, allow_async_zenz=False)
                if s.in_naoshi:
                    self._fix_selecting(s)
                    out = self._convert_yomi_via_backend(s, s.inp.yomi)
                    return self._build_from_backend(s, out, eaten=True, allow_async_zenz=False)
                if not s.inp.is_empty():
                    use_mora_bs = self.mora_bs and (self.input_scheme == "romaji")
                    _bs_plan = self._bs_tail_plan(s)   # 末尾の節だけ仮名に戻す計画（使えないときは None）
                    s.inp.backspace(mora_bs=use_mora_bs)
                    s.bs_disp = None
                    if _bs_plan is not None:
                        _bs_plan = self._bs_tail_apply(s, _bs_plan)
                    out = self._convert_yomi_via_backend(s, s.inp.yomi)
                    return self._build_from_backend(s, out, eaten=True, allow_async_zenz=True)
                if s.kochaku_chunks:
                    last_ch = s.kochaku_chunks[-1]
                    if last_ch.surface and last_ch.surface.isascii() and not last_ch.from_pred:
                        if len(last_ch.surface) > 1:
                            last_ch.surface = last_ch.surface[:-1]
                        else:
                            s.kochaku_chunks.pop()
                        return self._make_empty_resp(s, eaten=True, log="NP英文1字消し")
                    return self._pop_last_kochaku_to_active(s, for_ikkai=False, drop_comma=True)
                if s.commit_undo is not None:
                    return self._undo_commit(s)
                if s.bs_revert_state is not None:
                    return self._revert_committed_pred(s)
                return self._make_empty_resp(s, eaten=False)

            if op in ("nw_tab", "nw_tab_prev", "nw_accept", "nw_dismiss", "nw_page_next", "nw_page_prev", "nw_forget"):
                nw = s.nw
                if nw and nw.get("fixed"):
                    bad_ = not (s.kochaku_chunks and not (s.inp.yomi or s.inp.pending_roma))
                else:
                    bad_ = bool(s.has_preedit or s.kochaku_chunks or s.inp.yomi)
                if not nw or not nw["cands"] or not self.next_word_predict or bad_:
                    s.nw = None
                    return self._make_empty_resp(s, eaten=False)
                shown = len(nw["cands"]) if nw["expanded"] else min(len(nw["cands"]), max(1, self.next_word_show))   # R-122: 開いたあとは、全ページ分を巡る
                if op == "nw_dismiss":
                    if nw.get("fixed"):
                        s.nw_dismiss = tuple(c.surface for c in s.kochaku_chunks)
                    s.nw = None
                    self.diag.write("NW", "次語予測: 閉じた（Esc）")   # R-136: 件数だけ。語は書かない
                    return self._make_empty_resp(s, eaten=True, log="次語予測を閉じた")
                if op == "nw_forget":   # R-124: 次語予測の候補を、Ctrl+Delete で消す（ほかの窓の forget と同じ。その語を、履歴から消して、出さない語にする）
                    if nw["sel"] < 0 or nw["sel"] >= len(nw["cands"]):
                        return self._make_empty_resp(s, eaten=False)
                    word_ = nw["cands"].pop(nw["sel"])
                    self.diag.write("NW", "次語予測: 候補を消した")
                    self._forget_all(word_)
                    if not nw["cands"]:
                        s.nw = None
                    else:
                        nw["sel"] = min(nw["sel"], len(nw["cands"]) - 1)
                    return self._make_empty_resp(s, eaten=True, log=f"次語予測の候補を消した:{word_}")
                if op in ("nw_page_next", "nw_page_prev"):
                    pn = max(1, self.next_word_max)   # R-122: 次語予測のページ送り（変換の窓と、同じキー）
                    n_all = len(nw["cands"])
                    if n_all <= pn:
                        return self._make_empty_resp(s, eaten=False)
                    tot_p = (n_all + pn - 1) // pn
                    cur_p = (nw["sel"] // pn) if (nw["expanded"] and nw["sel"] >= 0) else 0
                    nw["expanded"] = True
                    nw["sel"] = (((cur_p + 1) if op == "nw_page_next" else (cur_p - 1)) % tot_p) * pn
                    return self._make_empty_resp(s, eaten=True, log=f"次語予測 ページ {nw['sel'] // pn + 1}/{tot_p}")
                if op == "nw_tab":
                    if not nw["expanded"]:
                        nw["expanded"] = True
                        nw["sel"] = 0
                    else:
                        nw["sel"] = (nw["sel"] + 1) % shown
                    return self._make_empty_resp(s, eaten=True, log=f"次語予測 {nw['sel'] + 1}/{shown}")
                if op == "nw_tab_prev":
                    nw["expanded"] = True
                    nw["sel"] = (nw["sel"] - 1) % shown if nw["sel"] >= 0 else shown - 1
                    return self._make_empty_resp(s, eaten=True, log=f"次語予測 {nw['sel'] + 1}/{shown}")
                if nw["sel"] < 0 or nw["sel"] >= shown:
                    return self._make_empty_resp(s, eaten=False)
                word = nw["cands"][nw["sel"]]
                self.diag.write("NW", f"次語予測: 採用（{nw['sel'] + 1}番目／{len(nw['cands'])}件）")   # R-136: 件数と順位だけ。語は書かない
                self._bump_cb_gen(s)
                if nw.get("fixed"):   # 組み立て中: 選んだ語を、固着として足す（確定はしない。確定のときに、次語の履歴へ記録される）
                    ov_nw = self._push_kochaku(s, KochakuChunk(surface=word, rid=DEFAULT_NOUN_ID, explicit=True))
                    s.nw = None
                    return self._make_empty_resp(s, eaten=True, extra_commit=ov_nw, log=f"次語予測で固着:{word}")
                s.katsubun.append(word, explicit=True, from_live=False)
                self._update_zenmyaku(s, word)
                self._nw_record(s, [word])
                self._nw_make(s)
                return self._make_empty_resp(s, eaten=True, extra_commit=word, log=f"次語予測で確定:{word}")

            if op == "enter":
                self._bump_cb_gen(s)
                if not s.has_preedit:
                    return self._make_empty_resp(s, eaten=False)
                commit_s, _ = self._commit_active_all(s, explicit=s.in_naoshi, undo=True)
                return self._make_empty_resp(s, eaten=True, extra_commit=commit_s, log=f"確定:{commit_s}")

            if op == "esc":
                self._bump_cb_gen(s)
                if s.tab_idx >= 0:
                    s.tab_idx = -1
                    return self._build_from_backend(s, s.last_out, eaten=True, allow_async_zenz=False)
                if s.in_naoshi:
                    # 1回目の Esc: 焦点の節の候補の巡回だけを取り消す（焦点を置いたときの表記へ。ほかの節の直しは、残る）。
                    # 巡回していない（焦点だけの）ときの Esc は、変換を始める前に戻す。
                    nb_e = self.backend
                    if getattr(self, "resize_esc_undo", True) and nb_e.is_native and isinstance(nb_e, NativeBackend) and nb_e.restore_resize():
                        # 幅を変えたあとの最初の Esc は、幅の変更を取り消す（変換を始めたときの区切りへ）。ほかの節の直しは、残る
                        s.selecting = None
                        self.last_log = "幅の変更を取り消し"
                        return self._build_from_backend(s, nb_e._make_output(consumed=True), eaten=True, allow_async_zenz=False)
                    undone = nb_e.restore_focus_original() if (nb_e.is_native and isinstance(nb_e, NativeBackend)) else False
                    if undone or s.selecting is not None:
                        s.selecting = None
                        self.last_log = "この節の選択を取り消し"
                        return self._build_from_backend(s, nb_e._make_output(consumed=True), eaten=True, allow_async_zenz=False)
                    self._learn_defer_flush(s, discard=True)   # Esc で取り消した直しは、記録しない
                    snap = getattr(s, "pins_before_conv", None)
                    if snap is not None:   # 変換を始める前の固定に戻す（直した分を、すべて取り消す）
                        s.pins, s.pin_pos = dict(snap[0]), dict(snap[1])
                        s.pins_before_conv = None
                    s.selecting = None
                    out = self._convert_yomi_via_backend(s, s.inp.yomi)
                    return self._build_from_backend(s, out, eaten=True, allow_async_zenz=False)
                if not s.inp.is_empty():
                    self._learn_defer_flush(s, discard=True)
                    s.inp.clear()
                    s.last_zenz = None
                    s.last_out = BackendOutput(activated=s.ime_open)
                    self.backend.reset_context()
                    return self._make_empty_resp(s, eaten=True, log="活性取消")
                if s.kochaku_chunks:
                    s.kochaku_chunks.clear()
                    return self._make_empty_resp(s, eaten=True, log="固着取消")
                return self._make_empty_resp(s, eaten=False)

            if op == "forget":
                self._bump_cb_gen(s)
                if s.in_naoshi and s.focused_cand_word:
                    self._forget_all(s.focused_cand_word)
                    out = self.backend.delete_candidate_history(s.focused_cand_id or 0)
                    return self._build_from_backend(s, out, eaten=True, allow_async_zenz=False)
                if s.tab_idx >= 0 and s.tab_idx < len(s.tab_cycle_items):
                    disp, _, _, _ = s.tab_cycle_items.pop(s.tab_idx)
                    self._forget_all(disp)
                    if not s.tab_cycle_items:
                        s.tab_idx = -1
                        return self._build_from_backend(s, s.last_out, eaten=True, allow_async_zenz=False)
                    s.tab_idx = min(s.tab_idx, len(s.tab_cycle_items) - 1)
                    return self._render_tab_cycle_resp(s)
                if s.ghost_word:
                    self._forget_all(s.ghost_word)
                    return self._build_from_backend(s, s.last_out, eaten=True, allow_async_zenz=False)
                return self._make_empty_resp(s, eaten=False)

            if op == "reconvert":
                self._bump_cb_gen(s)
                if s.inp.is_empty() and s.kochaku_chunks:
                    return self._pop_last_kochaku_to_active(s, for_ikkai=False)
                if not s.has_preedit and s.bs_revert_state is not None:
                    return self._revert_committed_pred(s)
                rec_idx = s.katsubun.find_recent_revisable_target()
                if rec_idx is not None:
                    resp_jk = self._enter_junkai_on_targets(s, [rec_idx])
                    if resp_jk is not None:
                        return resp_jk
                return self._make_empty_resp(s, eaten=False)

            if op == "zenkaku_space":
                self._bump_cb_gen(s)
                commit_s, _ = self._commit_active_all(s, explicit=False)
                s.katsubun.append("\u3000", explicit=True, from_live=False)
                self._update_zenmyaku(s, "\u3000")
                return self._make_empty_resp(s, eaten=True, extra_commit=commit_s + "\u3000")

            if op == "caret_set":
                # 2026-12-02 に廃止した連携。17:18 に入れた DLL は、組み立ての範囲内でキャレットが動くと、これを送ってくる。
                # 何もしない（状態を変えない。_make_empty_resp は、変換中の状態を消すので、使わない）。
                r = self._base_resp(s)
                r.update({"eaten": False, "ok": True})
                return r

            if op == "ikkai":
                self._bump_cb_gen(s)
                if s.tab_idx >= 0:
                    s.tab_idx = -1
                if s.inp.yomi or s.inp.pending_roma:
                    if s.inp.flush_pending_n():
                        self._convert_yomi_via_backend(s, s.inp.yomi)
                    if not s.in_naoshi:
                        self._snapshot_pins(s)
                    if self.backend.is_native and isinstance(self.backend, NativeBackend):
                        if s.in_naoshi and self._on_bracket_stop():   # 括弧に止まっている間は、何も起きない
                            return self._hide_cands(self._build_from_backend(s, s.last_out, eaten=True, allow_async_zenz=False))
                        fi0 = None if s.in_naoshi else self._initial_focus_index(s)
                        if fi0 == -1:   # 自動の節が無い（全部固定）: 何も起きない
                            return self._build_from_backend(s, s.last_out, eaten=True, allow_async_zenz=False)
                        was_conv = s.in_naoshi   # 変換の開始（1回目）は、焦点を置くだけ。変換中の押下で、次の候補になり、選択中になる
                        out = self.backend.start_or_next_conversion(skip_trailing_particle=False, pinned_map=self._pins(s), focus_index=fi0, advance=was_conv)
                        if was_conv:
                            self._mark_selecting(s)
                    else:
                        out = self.backend.send_special("henkan")
                    return self._build_from_backend(s, out, eaten=True, allow_async_zenz=False)
                if s.kochaku_chunks:
                    return self._pop_last_kochaku_to_active(s, for_ikkai=True)
                rec_idx = s.katsubun.find_recent_revisable_target()
                if rec_idx is not None:
                    resp_jk = self._enter_junkai_on_targets(s, [rec_idx])
                    if resp_jk is not None:
                        return resp_jk
                if s.bs_revert_state is not None:
                    return self._revert_committed_pred(s)
                return self._make_empty_resp(s, eaten=True)

            if op in ("move_left", "move_right", "home", "end", "del", "shrink", "expand"):
                self._bump_cb_gen(s)
                s.tab_idx = -1
                if s.in_naoshi:
                    if op in ("shrink", "expand") and self._on_bracket_stop():   # 括弧に止まっている間は、何も起きない
                        return self._hide_cands(self._build_from_backend(s, s.last_out, eaten=True, allow_async_zenz=False))
                    act_map = {"move_left": "left", "move_right": "right", "shrink": "shrink", "expand": "expand"}
                    if op in act_map:
                        if op in ("shrink", "expand"):
                            self._pins(s)
                        if op in ("move_left", "move_right") and self.backend.is_native and isinstance(self.backend, NativeBackend):
                            out = self._move_focus(s, -1 if op == "move_left" else +1)
                        else:
                            out = self.backend.send_special(act_map[op])
                        if op in ("shrink", "expand"):
                            self._mark_selecting(s)
                        _r = self._build_from_backend(s, out, eaten=True, allow_async_zenz=False)
                        if op in ("move_left", "move_right") and self._on_bracket_stop():
                            return self._hide_cands(_r)   # 括弧に止まっているときは、候補窓を出さない
                        return self._hide_cands(_r) if (op in ("shrink", "expand") and getattr(self, "resize_hide_cands", True)) else _r
                if not s.inp.is_empty():
                    if op == "move_left": s.inp.move_left()
                    elif op == "move_right": s.inp.move_right()
                    elif op == "home": s.inp.move_home()
                    elif op == "end": s.inp.move_end()
                    elif op == "del": s.inp.delete_forward()
                    elif op in ("shrink", "expand") and self.backend.is_native and isinstance(self.backend, NativeBackend):
                        if getattr(self, "resize_from_head", True) and not self.backend._in_conv:
                            # 変換前の Shift+左右: 変換キーと同じ起点（最も左の自動の文節）から始める（末尾の節から始まって、何も起きないように見えるのを避ける）
                            if s.inp.flush_pending_n():
                                self._convert_yomi_via_backend(s, s.inp.yomi)
                            self._snapshot_pins(s)
                            fi0 = self._initial_focus_index(s)
                            if fi0 == -1:
                                return self._build_from_backend(s, s.last_out, eaten=True, allow_async_zenz=False)
                            self.backend.start_or_next_conversion(skip_trailing_particle=False, pinned_map=self._pins(s), focus_index=fi0, advance=False)
                        self._pins(s)
                        out = self.backend.resize_focus_segment(-1 if op == "shrink" else +1)
                        self._mark_selecting(s)
                        _r = self._build_from_backend(s, out, eaten=True, allow_async_zenz=False)
                        return self._hide_cands(_r) if getattr(self, "resize_hide_cands", True) else _r
                    out = self._convert_yomi_via_backend(s, s.inp.yomi)
                    return self._build_from_backend(s, out, eaten=True, allow_async_zenz=False)
                return self._make_empty_resp(s, eaten=False)

            if op in ("f6", "f7", "f8", "f9", "f10"):
                self._bump_cb_gen(s)
                s.tab_idx = -1
                try:   # R-146: 機能キーの押下時の節の状態を、診断ログに1行（件数・状態だけ。読み・語は書かない）
                    if getattr(self, "diag_engine", True) and self.backend.is_native:
                        _n0 = self.backend
                        self.diag.write("FK", f"キー={op} 変換中={int(bool(_n0._in_conv))} 節数={len(_n0._segments or [])} 焦点={_n0._focus_seg if _n0._in_conv else -1} 対象={'焦点の節だけ' if _n0._in_conv else '全体（変換中でない）'}")
                except Exception:
                    pass
                out = self.backend.send_special(op)
                # v11: 機能キーで変えた節は、固定にする。固定しないと、次の打鍵の再変換（や Zenz の補正）で、もとに戻る。
                nb = self.backend
                s.selecting = None   # 機能キーで決めた節は、すぐ固定になる
                if s.has_preedit and s.inp.yomi and nb.is_native and isinstance(nb, NativeBackend) and nb._segments:
                    pos_acc, changed = 0, False
                    focus = nb._focus_seg if nb._in_conv else -1
                    for i_, sg in enumerate(list(nb._segments)):
                        seg_pos, pos_acc = pos_acc, pos_acc + len(sg.key)
                        if focus >= 0 and i_ != focus:
                            continue
                        if _CJK.search(sg.key):
                            continue   # 漢直で直接入れた漢字を含む節は、変えない
                        s.pins[sg.key] = sg.value
                        s.pin_pos[sg.key] = seg_pos
                        changed = True
                    if changed:
                        s.last_zenz = None
                        s.last_out = self._convert_yomi_via_backend(s, s.inp.yomi)   # 固定を効かせて、再描画
                        out = s.last_out
                        # R-146: 再描画で、変換中の状態と焦点の節が失われ、次の機能キー（F6→F7 など）が、全体に効いていた。戻す
                        if focus >= 0 and self.fkey_keep_focus and nb._segments:
                            try:
                                with nb._lock:
                                    nb._in_conv = True
                                    nb._focus_seg = max(0, min(len(nb._segments) - 1, focus))
                                    nb._refresh_focus_cands()
                                    out = nb._make_output(consumed=True)
                                s.last_out = out
                            except Exception:
                                pass
                return self._build_from_backend(s, out, eaten=True if s.has_preedit else False, allow_async_zenz=False)

            if op in ("page_next", "page_prev"):
                self._bump_cb_gen(s)
                if not s.in_naoshi and s.junkai is None and len(s.tab_cycle_items) > PAGE:
                    # R-122: 予測の窓のページ送り（変換の窓と、同じキー）。ページの先頭を選ぶ
                    tot_p = page_count(len(s.tab_cycle_items)) if s.tab_cycle_items else 0
                    cur_p = (s.tab_idx // PAGE) if s.tab_idx >= 0 else 0
                    s.tab_idx = (((cur_p + 1) if op == "page_next" else (cur_p - 1)) % tot_p) * 9
                    return self._render_tab_cycle_resp(s)
                out = self.backend.convert_page(op == "page_next")
                return self._build_from_backend(s, out, eaten=True if s.has_preedit else False, allow_async_zenz=False)

            if op == "char":
                ch = str(ev.get("ch", ""))
                vk = int(ev.get("vk", 0))
                scan = int(ev.get("scan", 0))
                shift = bool(ev.get("shift", False))
                is_packet = bool(ev.get("packet", False))

                if ch == " " and not is_packet and self._space_blank_only(s):
                    # R-95: Space は空白の入力だけ。変換には使わない（変換キー・↓・Tab が受け持つ。R-96 で Shift+変換キーは空けた）
                    if (s.in_naoshi or s.inp.yomi or s.inp.pending_roma) and s.inp.pending_roma[:2] not in chaski_input_mod.KANCHOKU_PREFIX:
                        # 通常の文字と同じに扱う（変換前は読みの一部、変換中は、ほかの字と同じく、固定のまま読みの末尾へ）
                        ch = "\u3000"   # 変換前の Space は、読みの一部として、全角空白を入れる（確定しない）
                        is_packet = True

                self._bump_cb_gen(s)
                # v11: 新しい入力の最初の1打では、前の入力の固定・Zenz の結果を、すべて捨てる。
                # 前の入力の固定（機能キー・Space・予測で選んだもの）が、確定のあとも残り、次の入力の同じ読み・同じ位置に、効いていた（「ひんど」→「ヒンド」「非ンド」）。
                self._drop_other_sessions(s)
                if s.inp.is_empty() and (s.pins or s.pin_pos or s.selecting or s.last_zenz):
                    s.pins.clear()
                    s.pin_pos.clear()
                    s.selecting = None
                    s.last_zenz = None

                overflow_commit = ""
                if s.tab_idx >= 0 and ch in "123456789" and not is_packet and self.input_scheme == "romaji":
                    idx = int(ch) - 1 + page_start(s.tab_idx)   # R-122: 数字は、いまのページの中の番号
                    if 0 <= idx < len(s.tab_cycle_items):
                        ov = self._move_tab_selection_to_kochaku(s, idx)
                        return self._make_empty_resp(s, eaten=True, extra_commit=ov)
                if s.tab_idx >= 0 and s.tab_idx < len(s.tab_cycle_items):
                    overflow_commit = self._move_tab_selection_to_kochaku(s, s.tab_idx)
                    if overflow_commit:
                        self._update_zenmyaku(s, overflow_commit)

                if s.in_naoshi:
                    if ch == " ":
                        out = self.backend.send_special("henkan")
                        self._mark_selecting(s)
                        return self._build_from_backend(s, out, eaten=True, allow_async_zenz=False)
                    if ch in "123456789" and self.input_scheme == "romaji":
                        idx = int(ch) - 1
                        if 0 <= idx < len(s.visible_actions) and self.backend.is_native:
                            self.backend.choose_candidate(s.visible_actions[idx][1])
                            self._mark_selecting(s)
                            if self._pin_conversion(s):
                                return self._build_from_backend(s, s.last_out, eaten=True, allow_async_zenz=False)
                        elif 0 <= idx < len(s.visible_actions):
                            ko_p = self._flush_kochaku(s, to_katsubun=True)
                            out = self.backend.select_candidate(s.visible_actions[idx][1])
                            s.inp.clear()
                            return self._build_from_backend(s, out, eaten=True, extra_commit_prefix=ko_p, explicit_commit=True, allow_async_zenz=False)
                    if not self._pin_conversion(s):   # 変換を選んだ状態で次の字を打っても、確定にしない
                        c_auto, _ = self._commit_active_all(s, explicit=True)
                        overflow_commit += c_auto

                # v11: 漢直の打鍵の列の途中で、空白が来たら、その列を取り消して、空白は何もしない（変換や確定に化けさせない）
                if ch == " " and len(s.inp.pending_roma) >= 2 and s.inp.pending_roma[:2] in chaski_input_mod.KANCHOKU_PREFIX:
                    s.inp.pending_roma = ""
                    return self._make_empty_resp(s, eaten=True, extra_commit=overflow_commit, log="漢直の入力を取り消し")
                if ch == " " and not s.inp.np_en_pending:
                    if s.inp.yomi or s.inp.pending_roma:
                        s.inp.flush_pending_n()
                        if not s.in_naoshi:
                            self._snapshot_pins(s)
                        if self.backend.is_native and isinstance(self.backend, NativeBackend):
                            fi0 = None if s.in_naoshi else self._initial_focus_index(s)
                            if fi0 == -1:   # 自動の節が無い（全部固定）: 何も起きない
                                return self._build_from_backend(s, s.last_out, eaten=True, extra_commit_prefix=overflow_commit, allow_async_zenz=False)
                            was_conv = s.in_naoshi
                            out = self.backend.start_or_next_conversion(skip_trailing_particle=False, pinned_map=self._pins(s), focus_index=fi0, advance=was_conv)
                            if was_conv:
                                self._mark_selecting(s)
                        else:
                            out = self.backend.send_special("henkan")
                        return self._build_from_backend(s, out, eaten=True, extra_commit_prefix=overflow_commit, allow_async_zenz=False)
                    if s.kochaku_chunks:
                        return self._pop_last_kochaku_to_active(s, for_ikkai=True)
                    if self._space_should_be_full_width(s):   # 和文のあとの空白は、全角（R-94）
                        commit_sp = overflow_commit + "　"
                        s.katsubun.append("　", explicit=True, from_live=False)
                        self._update_zenmyaku(s, "　")
                        return self._make_empty_resp(s, eaten=True, extra_commit=commit_sp, log="全角空白（和文のあと）")
                    return self._make_empty_resp(s, eaten=False, extra_commit=overflow_commit)

                s.bs_revert_state = None
                _gb = len(s.inp.yomi)
                _pre_sh = self._closer_shadow(s) if (BRACKET_CLOSE_FREEZE and getattr(self, "bracket_close_freeze", True)) else ""   # R-155: 打つ前の、閉じていない括弧
                if (self.ja_dash_auto and ch in ("-", ",") and not is_packet and not s.inp.pending_roma and not s.inp.np_en_pending
                        and s.input_mode == "hira"):
                    ascii_out = self._dash_comma_ascii(s, ch)
                    if ascii_out:
                        s.inp._insert_kana(ascii_out)   # R-99: 数字・英字のあと（ハイフン・コンマ）は、半角のまま、読みに足す（数字と同じ扱い）
                        act = chaski_input_mod.InputAction("kana", ascii_out)
                    else:
                        act = s.inp.feed_key(ch=ch, vk=vk, scan=scan, shift=shift, enable_q_english=self.enable_q_english)
                else:
                  act = s.inp.feed_unicode_kana(ch) if is_packet else s.inp.feed_key(
                    ch=ch, vk=vk, scan=scan, shift=shift, enable_q_english=self.enable_q_english
                  )

                if act.kind == "noop":
                    return self._make_empty_resp(s, eaten=False, extra_commit=overflow_commit)
                self._gap_note(s, _gb, len(s.inp.yomi))   # R-144

                if act.kind == "kochaku_raw":
                    ov_q = ""
                    if s.last_out.segments:
                        cur_v = "".join(sg.value for sg in s.last_out.segments)
                        cur_k = "".join(sg.key for sg in s.last_out.segments)
                        ov_q += self._push_kochaku(s, KochakuChunk(surface=cur_v, yomi=cur_k, rid=s.last_out.segments[-1].rid))
                        s.inp.clear()
                        s.last_out = BackendOutput(activated=s.ime_open)
                        self.backend.reset_context()
                    ov_q += self._push_kochaku(s, KochakuChunk(surface=act.text, rid=DEFAULT_NOUN_ID, explicit=True))
                    return self._make_empty_resp(s, eaten=True, extra_commit=overflow_commit + ov_q, log=f"和文中英文:{act.text}")

                if act.kind == "pending":
                    out_cur = self._convert_yomi_via_backend(s, s.inp.yomi) if s.inp.yomi else BackendOutput(activated=s.ime_open, consumed=True)
                    return self._build_from_backend(s, out_cur, eaten=True, extra_commit_prefix=overflow_commit, allow_async_zenz=False)

                _bk_close = bool(len(_pre_sh) == 1 and s.input_mode == "hira" and act.kind == "kana" and act.text == _pre_sh
                                 and s.inp.yomi.endswith(_pre_sh) and s.inp.cursor == len(s.inp.yomi))   # R-155: 最も外側の閉じ括弧（入れ子の内側・対のない閉じ括弧は対象外）
                if _bk_close and getattr(self, "bracket_close_pin", False):
                    if self._bracket_close_pin(s, s.inp.yomi[:-1]):
                        _bk_close = False   # 括弧の中だけを固定にした。固着にはしない（左の外の語は、自動のまま）
                        act = chaski_input_mod.InputAction("kana", act.text)
                        out_live = self._convert_yomi_via_backend(s, s.inp.yomi)
                        return self._build_from_backend(s, out_live, eaten=True, extra_commit_prefix=overflow_commit, allow_async_zenz=True)
                if (act.kind == "comma" and s.input_mode == "hira" and FREEZE_ON_COMMA) or _bk_close:
                    # 読点より左は、いま見えている変換のまま固定する（確定はしない）。
                    # 格子だけで変換し直すと、Zenz の補正や、旦那様が選んだ語が落ちるので、画面に出ている結果をそのまま使う。
                    prev_o = s.last_out
                    # この時点で、読点は、すでに読みの末尾に入っている。画面に出ている変換は、読点の前まで。
                    body_yomi = s.inp.yomi[:-1] if (s.inp.yomi.endswith("、") or _bk_close) else s.inp.yomi
                    if prev_o.segments and "".join(g.key for g in prev_o.segments) == body_yomi:
                        full_v = "".join(sg.value for sg in prev_o.segments) + s.inp.yomi[len(body_yomi):]   # 画面に出ている変換のまま＋読点
                    else:
                        out_c = self._convert_yomi_via_backend(s, s.inp.yomi)
                        full_v = "".join(sg.value for sg in out_c.segments) if out_c.segments else s.inp.yomi
                    full_k = s.inp.yomi
                    s.inp.clear()
                    s.last_out = BackendOutput(activated=s.ime_open)
                    self.backend.reset_context()
                    _rid_k = 0
                    if FREEZE_RID_CARRY and getattr(self, "kochaku_rid_carry", True) and prev_o.segments and "".join(g.key for g in prev_o.segments) == body_yomi:
                        _rid_k = DEFAULT_NOUN_ID if _bk_close else int(prev_o.segments[-1].rid or 0)   # R-160/R-161: 読点は、固めた最後の語の品詞番号。閉じ括弧は、括弧全体が名詞句なので、名詞の番号
                    ov_cm = self._push_kochaku(s, KochakuChunk(surface=full_v, yomi=full_k, rid=_rid_k, by_comma=not _bk_close))
                    return self._make_empty_resp(s, eaten=True, extra_commit=overflow_commit + ov_cm, log=(f"閉じ括弧固着:{len(full_v)}字" if _bk_close else f"読点固着:{full_v}"))

                if act.kind == "period" and self.auto_commit_period and s.input_mode == "hira":
                    # 句点も、いま画面に出ている変換（Zenz の補正・固定を含む）を、そのまま確定する。読み全体を、格子で作り直すと、
                    # 画面に出ていた字と、確定される字が、違ってしまう。
                    out_p = None
                    nb_ = self.backend
                    body_ = s.inp.yomi[:-1] if s.inp.yomi.endswith("。") else s.inp.yomi
                    try:
                        if (nb_.is_native and isinstance(nb_, NativeBackend) and nb_._segments and not nb_._in_conv
                                and "".join(g.key for g in nb_._segments) == body_):
                            nb_._segments.append(Segment(annotation=SEG_UNDERLINE, value="。", key="。", lid=0, rid=0))
                            nb_._cur_yomi = body_ + "。"
                            out_p = nb_._make_output(consumed=True)
                    except Exception as ex:
                        self.diag.write("WARN", f"句点: 画面の変換の流用に失敗: {ex!r}")
                        out_p = None
                    if out_p is None:
                        out_p = self._convert_yomi_via_backend(s, s.inp.yomi)
                    s.last_out = out_p
                    commit_s, _ = self._commit_active_all(s, explicit=False, undo=True)
                    return self._make_empty_resp(s, eaten=True, extra_commit=overflow_commit + commit_s, log="句点流し確定(活文保持)")

                out_live = self._convert_yomi_via_backend(s, s.inp.yomi)
                return self._build_from_backend(s, out_live, eaten=True, extra_commit_prefix=overflow_commit, allow_async_zenz=True)

            return self._make_empty_resp(s, eaten=False)


ChaskiBrainV7 = ChaskiBrainV10


def _create_permissive_pipe_sa():
    import ctypes
    from ctypes import wintypes

    class SECURITY_ATTRIBUTES(ctypes.Structure):
        _fields_ = [
            ("nLength", wintypes.DWORD),
            ("lpSecurityDescriptor", wintypes.LPVOID),
            ("bInheritHandle", wintypes.BOOL),
        ]

    try:
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(wintypes.LPVOID), ctypes.POINTER(wintypes.ULONG)
        ]
        advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL
        sddl = "D:(A;;GA;;;SY)(A;;GA;;;OW)(A;;GRGW;;;AC)S:(ML;;NW;;;LW)"   # v11: SYSTEM・本人・アプリパッケージ(UWP)だけ。Everyone は外した
        p_sd = wintypes.LPVOID(0)
        if advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, ctypes.byref(p_sd), None):
            sa = SECURITY_ATTRIBUTES()
            sa.nLength = ctypes.sizeof(SECURITY_ATTRIBUTES)
            sa.lpSecurityDescriptor = p_sd
            sa.bInheritHandle = False
            return sa, p_sd
    except Exception:
        pass
    return None, None


# R-205: 打鍵の遅れの内訳。メソッドの所要時間を、この打鍵の記録に足す（挙動は変えない）
for _n, _l in (("_switch_active_ctx", "窓切替"), ("_convert_yomi_via_backend", "変換"), ("_fusion_preds", "予測"),
               ("_shunti_apply", "shunti"), ("_poll_live_unlocked", "神経待ち"), ("_tail_idle_unlocked", "後始末")):
    if hasattr(ChaskiBrainV10, _n):
        setattr(ChaskiBrainV10, _n, _sp.phase(_l)(getattr(ChaskiBrainV10, _n)))
_sp.install_gc_probe()


def start_pipe_server_threads(brain: ChaskiBrainV10, stop_event: threading.Event, workers: int = 32) -> List[threading.Thread]:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    PIPE_ACCESS_DUPLEX = 0x00000003
    PIPE_TYPE_MESSAGE = 0x00000004
    PIPE_READMODE_MESSAGE = 0x00000002
    PIPE_WAIT = 0x00000000
    PIPE_REJECT_REMOTE_CLIENTS = 0x00000008   # v11: ネットワーク越しの接続を拒否
    FILE_FLAG_FIRST_PIPE_INSTANCE = 0x00080000   # v11: 同じ名前のパイプを、すでに誰かが作っていたら失敗（先取りされない）
    INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value
    ERROR_PIPE_CONNECTED = 535

    kernel32.CreateNamedPipeW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
        wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID
    ]
    kernel32.CreateNamedPipeW.restype = wintypes.HANDLE
    kernel32.ConnectNamedPipe.argtypes = [wintypes.HANDLE, wintypes.LPVOID]
    kernel32.ConnectNamedPipe.restype = wintypes.BOOL
    kernel32.ReadFile.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
    kernel32.ReadFile.restype = wintypes.BOOL
    kernel32.WriteFile.argtypes = [wintypes.HANDLE, wintypes.LPCVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
    kernel32.WriteFile.restype = wintypes.BOOL
    kernel32.FlushFileBuffers.argtypes = [wintypes.HANDLE]
    kernel32.DisconnectNamedPipe.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    sa, p_sd = _create_permissive_pipe_sa()
    sa_ptr = ctypes.byref(sa) if sa is not None else None
    brain.diag.write("INFO", f"Persistent FIFO Pipe server starting (instances={workers}, sa={sa is not None})")

    PMODE = PIPE_TYPE_MESSAGE | PIPE_READMODE_MESSAGE | PIPE_WAIT | PIPE_REJECT_REMOTE_CLIENTS
    NINST = max(16, workers * 2)

    # v11: 最初のインスタンスを、先に作る。すでに同じ名前のパイプがあれば（先取り・二重起動）、起動しない。
    h_first = kernel32.CreateNamedPipeW(PIPE_NAME, PIPE_ACCESS_DUPLEX | FILE_FLAG_FIRST_PIPE_INSTANCE, PMODE, NINST, 65536, 65536, 0, sa_ptr)
    if h_first == INVALID_HANDLE_VALUE:
        err = ctypes.get_last_error()
        brain.diag.write("ERROR", f"パイプ {PIPE_NAME} を作れません（すでに別のチャスキが動いているか、先取りされています）: err={err}")
        return []

    def worker_loop(wid: int, h_given=None):
        buf = ctypes.create_string_buffer(65536)
        h = h_given if h_given is not None else kernel32.CreateNamedPipeW(
            PIPE_NAME, PIPE_ACCESS_DUPLEX, PMODE, NINST, 65536, 65536, 0, sa_ptr
        )
        if h == INVALID_HANDLE_VALUE:
            brain.diag.write("ERROR", f"Pipe worker {wid} CreateNamedPipeW failed: err={ctypes.get_last_error()}")
            return
        try:
            while not stop_event.is_set():
                ok = kernel32.ConnectNamedPipe(h, None)
                if not ok and ctypes.get_last_error() != ERROR_PIPE_CONNECTED:
                    time.sleep(0.01)
                    continue
                try:
                    while not stop_event.is_set():
                        nread = wintypes.DWORD(0)
                        r_ok = kernel32.ReadFile(h, buf, 65535, ctypes.byref(nread), None)
                        if not r_ok or nread.value == 0:
                            break
                        raw = buf.raw[:nread.value].decode("utf-8", errors="ignore")
                        try:
                            req = json.loads(raw)
                            resp = brain.handle_event(req)
                        except Exception as ex:
                            brain.diag.write("ERROR", f"Pipe JSON/handle error: {ex!r}")
                            resp = {"eaten": False, "error": str(ex)}
                        out_bytes = json.dumps(resp, ensure_ascii=False).encode("utf-8")
                        nwritten = wintypes.DWORD(0)
                        if not kernel32.WriteFile(h, out_bytes, len(out_bytes), ctypes.byref(nwritten), None):
                            break
                finally:
                    kernel32.DisconnectNamedPipe(h)
        finally:
            kernel32.CloseHandle(h)

    threads = []
    for i in range(max(4, workers)):
        t = threading.Thread(target=worker_loop, args=(i, h_first if i == 0 else None), daemon=True, name=f"ChaskiFifoPipe-{i}")
        t.start()
        threads.append(t)
    brain._pipe_sa_keepalive = (sa, p_sd)
    brain.start_async_warm_up()
    return threads


def run_named_pipe_server(brain: ChaskiBrainV10) -> None:
    st = brain.handle_event({"op": "get_status"})
    print(f"[チャスキ v10.0 起動] Pipe: {PIPE_NAME}")
    print(f"[構成] {st['vocab']}")
    stop_ev = threading.Event()
    start_pipe_server_threads(brain, stop_ev, workers=32)
    try:
        while True:
            time.sleep(1.0)
    except KeyboardInterrupt:
        stop_ev.set()
        brain.close()
        print("\n[チャスキ終了]")


if __name__ == "__main__":
    brain = ChaskiBrainV10()
    try:   # v11: 落ちたときの記録（例外・C の落ち方・心拍の印）
        import chaski_crash
        chaski_crash.install(brain.diag, DATA_DIR)
    except Exception:
        pass
    run_named_pipe_server(brain)
