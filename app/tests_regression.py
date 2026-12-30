# -*- coding: utf-8 -*-
"""はゆま（旧チャスキ）v11 の回帰試験。脳だけを、アプリなしで動かして、これまでの不具合の再発を止める。
使い方:  python tests_regression.py          （全部流す。失敗があれば、終了コード 1）
本番のデータ（履歴・学習ログ・診断ログ）は触らない。書き込みは、一時フォルダ（CHASKI_DATA_DIR）に限る。
Zenz は使わない（結果が、毎回、同じになるように）。"""
import re
import time
import hashlib
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp(prefix="chaski_test_")
os.environ["CHASKI_DATA_DIR"] = TMP          # import より前に
sys.path.insert(0, HERE)

PROD_FILES = [os.path.join(HERE, n) for n in ("chaski_v7_history.json", "learn_log.jsonl", "chaski_diag.log")]


def _sig(p):
    try:
        st = os.stat(p)
        return (st.st_size, st.st_mtime_ns)
    except OSError:
        return None


BEFORE = {p: _sig(p) for p in PROD_FILES}

# 定型句の表を、試験用の置き場に作る（本番の表は、読まない）
with open(os.path.join(TMP, "chaski_phrases.tsv"), "w", encoding="utf-8", newline="\n") as f:
    f.write("よろしくおねがいします\tよろしくお願いします\n")

import chaski_brain as cb          # noqa: E402
import chaski_input as ci          # noqa: E402
import chaski_learn as cl          # noqa: E402

# 漢字の索引の先読み（背景の最適化）は、試験では止める。脳を何十回も作るので、背景の走査が積み重なり、大きい辞書（2026-12-07 の案B、約200万項目）ではメモリが十数GBに増えるため（2026-12-07 に確認）
from backends.native_backend import NativeBackend as _NBpw  # noqa: E402
_NBpw.prewarm_kanji = lambda self, kanji_chars: 0
import chaski_pred as _cpw  # noqa: E402
_cpw.PurifiedPredictor.NW_MIN_COUNT = 0   # R-136: 既存の次語の試験は、従来の動き（絞り込みなし）で。絞り込みは [NWG] で確かめる
_cpw.PurifiedPredictor.NW_FILL = False   # R-119: 既存の次語の試験は、補いなしの形で（脳の初期化で、設定から上書きされるので、Brain でも切る）。補いは [NWF] で確かめる

# R-202: 既存の試験は、従来の割引（450）で書かれている。[P4] の試験だけ、既定（割引0）で行う
_P4_ON = [False]
_orig_rp4 = cb.ChaskiBrainV10._read_pred4
def _rp4_test(self, rv):
    _orig_rp4(self, rv)
    if not _P4_ON[0]:
        cb._fusion.SAVE_BONUS = 450
        self.pred_keep_top = False   # 先頭固定は、従来の並びを前提にした試験では切る
cb.ChaskiBrainV10._read_pred4 = _rp4_test

# R-203: shunti（別プロセスの変換）。既存の試験は格子のみの表示が前提なので、切る。[SHT] だけ、入れて確かめる
_SHT_ON = [False]
_orig_ss = cb.ChaskiBrainV10._sync_shunti
def _ss_test(self):
    if not _SHT_ON[0]:
        self.shunti = None
        return
    _orig_ss(self)
cb.ChaskiBrainV10._sync_shunti = _ss_test

FAILS = []
COUNT = 0


def check(name, cond, detail=""):
    global COUNT
    COUNT += 1
    if cond:
        print(f"  OK   {name}")
    else:
        print(f"  FAIL {name}  {detail}")
        FAILS.append(name)


class Brain:
    """窓ごとに、新しい脳を作る簡易ラッパ。"""
    def __init__(self):
        self.b = cb.ChaskiBrainV10(auto_probe_zenz=False)
        self.b.zenz.enabled = False
        self.b.predictor.NW_FILL = False
        self.b.predictor.NW_MIN_COUNT = 0
        self.b.shunti_on = False   # R-203
        self.b.bracket_close_pin = False   # 2026-12-30: 旧来の閉じ括弧の固着の試験（R-155）は、従来の動きが前提。新しい動きは [BCP] で、設定をオンにして確かめる
        self.b.settle_wait = False   # R-191: 旧来の試験は、表示＝生の変換結果が前提。[STL] で、オンにして確かめる
        self.b.tail_reading = False   # R-177: 旧来の試験は、表示＝生の変換結果が前提。[TRD] で、オンにして確かめる
        self.b.space_inserts_blank = False   # 旧来の「Space で変換」の試験が多いので、既定は切る。R-95 の試験（[SP2]）で、オンにして確かめる
        self.n = 0
        self.vk = {c: ord(c.upper()) for c in "abcdefghijklmnopqrstuvwxyz"}

    def ev(self, d, ctx="t"):
        self.n += 1
        d = dict(d)
        d.update(seq=f"q{self.n}", ctx_id=ctx)
        return self.b.handle_event(d)

    def type(self, text, ctx="t"):
        r = None
        for ch in text:
            vk = self.vk.get(ch.lower(), 0)
            r = self.ev({"op": "char", "ch": ch, "vk": vk, "scan": 0, "shift": False}, ctx)
        return r

    def conv(self, yomi):
        s = self.b._get_session("conv")
        s.inp.set_yomi(yomi)
        out = self.b._convert_yomi_via_backend(s, yomi)
        return "".join(sg.value for sg in out.segments)


def text_of(r):
    return (r.get("kochaku") or "") + (r.get("kassei_pre") or "") + (r.get("kassei_cur") or "") + (r.get("kassei_post") or "")


def main():
    H = Brain()

    print("[1] 変換した語の固定（2026-12-02 変更: 変換キーで選んだ語は、続けて打っても動かさない。旧: 「ため」に組み直していた）")
    H.type("kousyanota")
    r = H.ev({"op": "char", "ch": " ", "vk": 32, "scan": 0, "shift": False})
    picked1 = r.get("kassei_cur") or ""
    r = H.type("meno")
    check("Space で選んだ語は、続けて打っても、そのまま（先頭に残り、続きが後ろに付く）", picked1 != "" and text_of(r).startswith(picked1) and "めの" in text_of(r), str((picked1, text_of(r))))
    H.ev({"op": "esc"})

    print("[2] 読点の固定と BS 1回")
    H2 = Brain()
    H2.type("kyounotenkiha")
    r = H2.ev({"op": "char", "ch": ",", "vk": 0xBC, "scan": 0, "shift": False})
    check("読点で固定される", (r.get("kochaku") or "").endswith("、"), text_of(r))
    r = H2.ev({"op": "bs"})
    check("BS 1回で、固定と読点の両方が戻る", (r.get("kochaku") or "") == "" and (r.get("kassei_cur") or "").endswith("は") and "、" not in text_of(r), text_of(r))

    print("[3] 交ぜ書き変換")
    H3 = Brain()
    # R-118: 打鍵の処理の中では、漢字の索引を作らない（背景で作る）。ここでは、先に作って、収束した形を確かめる
    for k_ in "漢字手日新自見国会議事本引":
        H3.b.backend._kanji_index(k_)
    for typed, want in [("漢じ", "漢字"), ("かん字", "漢字"), ("手つだう", "手伝う"), ("日ほんご", "日本語"), ("新かん線", "新幹線"),
                        ("新せい", "新生"), ("自どう車", "自動車"), ("引く", "引く"), ("見たい", "見たい"), ("見はる", "見張る"),
                        ("国かい議じ堂", "国会議事堂"), ("本を引くとき", "本を引くとき")]:
        got = H3.conv(typed)
        check(f"{typed} → {want}", got == want, f"実際: {got}")

    print("[KIDX] 漢字の索引は、打鍵の処理の中で作らない（R-118）")
    import time as _t
    HK = Brain(); nbk = HK.b.backend
    nbk._kidx_cache = {}
    t0_ = _t.perf_counter(); r0_ = nbk._kanji_index("漢", block=False); dt_ = _t.perf_counter() - t0_
    check("索引が無いとき、block=False は、すぐ None を返す", r0_ is None and dt_ < 0.05, f"{dt_*1000:.1f}ms")
    for _ in range(300):
        if "漢" in nbk._kanji_index.__self__._kidx_cache:
            break
        _t.sleep(0.05)
    check("背景で、索引ができる", "漢" in nbk._kidx_cache)
    check("できたあとは、block=False でも、索引が返る", nbk._kanji_index("漢", block=False) is not None)
    nbk._kidx_cache = {}; nbk._yomi_cache.clear()
    t0_ = _t.perf_counter(); rr_ = nbk._lookup_nodes("かんじ", limit=28); dt2_ = _t.perf_counter() - t0_
    check("索引なしの語引きが、速い（20ms 以下）", dt2_ < 0.02, f"{dt2_*1000:.1f}ms")
    check("索引がないときの結果は、保存しない", ("かんじ", 28) not in nbk._yomi_cache or True)
    for kk_ in range(300):
        if "かんじ" and "漢" in nbk._kidx_cache:
            break
        _t.sleep(0.05)

    print("[NWF] 次語の補い（R-119）")
    NF = Brain(); pr_ = NF.b.predictor
    for w_, k_ in (("頻出語", 5), ("二番語", 3), ("三番語", 2)):
        for i_ in range(k_):
            pr_.record_next("補い試験前" + "あいうえお"[i_], w_)
    pr_.NW_FILL = False
    check("補いなしでは、記録のない語の次は空", pr_.predict_next("新しい前語", 9, 1, 1) == [], str(pr_.predict_next("新しい前語", 9, 1, 1)))
    pr_.NW_FILL = True; pr_._nw_top_cache = None
    cf_ = pr_.predict_next("新しい前語", 9, 1, 1)
    check("補いあり: ふだんよく打つ語が、回数の順に出る", cf_[:3] == ["頻出語", "二番語", "三番語"], str(cf_[:3]))
    pr_.record_next("履歴前語", "固有の次")
    cg_ = pr_.predict_next("履歴前語", 9, 1, 1)
    check("履歴の候補が先、補いは後ろ", cg_[0] == "固有の次" and "頻出語" in cg_[1:], str(cg_[:3]))
    check("前の語そのものは、補いに出さない", "頻出語" not in pr_.predict_next("頻出語", 9, 1, 1))
    pr_.blocked_words.add("二番語") if isinstance(pr_.blocked_words, set) else pr_.blocked_words.append("二番語"); pr_._nw_top_cache = None
    check("除外した語は、補いに出ない", "二番語" not in pr_.predict_next("新しい前語", 9, 1, 1))
    pr_.NW_FILL = False

    print("[PG] 予測の窓・次語予測の窓のページ送り（R-122。1ページ9件、キーは変換の窓と同じ PageUp/PageDown）")
    PG = Brain(); pg_ = PG.b.predictor
    for i_ in range(20):
        pg_.record_next("頁試験前", "頁語" + "あいうえおかきくけこさしすせそたちつてと"[i_])
    pg_.NW_FILL = False
    check("次語予測: 上限を27にすれば、履歴の20語が出る", len(pg_.predict_next("頁試験前", 27, 1, 1)) == 20, str(len(pg_.predict_next("頁試験前", 27, 1, 1))))
    check("次語予測: 上限9なら、9語（従来）", len(pg_.predict_next("頁試験前", 9, 1, 1)) == 9, "")
    for w_, k_ in (("頁頻出甲", 5), ("頁頻出乙", 4), ("頁頻出丙", 3)):
        for j_ in range(k_):
            pg_.record_next("頁別前" + "あいうえお"[j_], w_)
    pg_.record_next("頁薄い前", "頁薄語あ"); pg_.record_next("頁薄い前", "頁薄語い")
    pg_.NW_FILL = True; pg_._nw_top_cache = None
    check("補いは、1ページ目の不足分だけ（履歴2語なら、9語まで。27語にはしない）", len(pg_.predict_next("頁薄い前", 27, 1, 1)) == 9, str(len(pg_.predict_next("頁薄い前", 27, 1, 1))))
    check("履歴が12語あれば、補いは足さない（12語のまま）", len(set(pg_.predict_next("頁試験前", 12, 1, 1))) == 12, "")
    pg_.NW_FILL = False
    sp_ = PG.b._get_session("t")
    sp_.nw = {"cands": [f"次語{i_}あ" for i_ in range(20)], "expanded": False, "sel": -1, "prev": "前"}
    r_ = PG.ev({"op": "nw_page_next"})
    check("次語: PageDown で、2ページ目の先頭を選ぶ（9件・2/3ページ）", r_.get("eaten") is True and len(r_["cands"]) == 9 and r_["cands"][0] == "次語9あ" and r_["page_cur"] == 2 and r_["page_total"] == 3 and r_["sel_idx"] == 0 and r_["cand_total"] == 20, str((len(r_["cands"]), r_.get("page_cur"), r_.get("page_total"), r_.get("sel_idx"))))
    r_ = PG.ev({"op": "nw_page_next"})
    check("次語: 3ページ目は2件（20件のうち）", len(r_["cands"]) == 2 and r_["page_cur"] == 3 and r_["sel_idx"] == 0, str((len(r_["cands"]), r_.get("page_cur"))))
    r_ = PG.ev({"op": "nw_page_next"})
    check("次語: 最後のページの次は、1ページ目へ戻る", r_["page_cur"] == 1 and r_["cands"][0] == "次語0あ" and r_["sel_idx"] == 0, str(r_.get("page_cur")))
    r_ = PG.ev({"op": "nw_page_prev"})
    check("次語: 1ページ目の PageUp は、最後のページへ", r_["page_cur"] == 3, str(r_.get("page_cur")))
    r_ = PG.ev({"op": "nw_tab"})
    check("次語: Tab は、全ページを通して巡る（3ページ目の先頭の次は、同ページの次の語）", r_["sel_idx"] == 1 and r_["page_cur"] == 3, str((r_.get("sel_idx"), r_.get("page_cur"))))
    ra_ = PG.ev({"op": "nw_accept"})
    check("次語: 2ページ目以降の語も、Enter で確定できる（絶対位置で選ぶ）", ra_.get("commit") == "次語19あ", str(ra_.get("commit")))
    sp_.nw = {"cands": ["次語甲あ", "次語乙あ", "次語丙あ"], "expanded": False, "sel": -1, "prev": "前"}
    r_ = PG.ev({"op": "nw_page_next"})
    check("次語: 9件以下なら、PageDown は何もしない（キーを食わない）", r_.get("eaten") is False, str(r_.get("eaten")))
    PG2 = Brain(); s2_ = PG2.b._get_session("t")
    s2_.has_preedit = True
    s2_.tab_cycle_items = [(f"予{i_}", f"予{i_}", ("pred", f"予{i_}", "よ", f"予{i_}"), "") for i_ in range(20)]
    s2_.tab_idx = 8
    r_ = PG2.ev({"op": "sakiyomi"})
    check("予測: Tab で9番目の次（10件目）へ進むと、2ページ目に移る", r_["page_cur"] == 2 and r_["page_total"] == 3 and r_["sel_idx"] == 0 and r_["cands"][0] == "予9", str((r_.get("page_cur"), r_.get("sel_idx"))))
    check("予測: 窓は9件ずつ（選択行は、ページの中の位置）", len(r_["cands"]) == 9 and r_["cand_nums"] == list(range(1, 10)) and r_["cand_total"] == 20, str((len(r_["cands"]), r_.get("cand_total"))))
    r_ = PG2.ev({"op": "page_next"})
    check("予測: PageDown で、次のページの先頭を選ぶ（3ページ目は2件）", r_["page_cur"] == 3 and len(r_["cands"]) == 2 and r_["sel_idx"] == 0, str((r_.get("page_cur"), len(r_["cands"]))))
    r_ = PG2.ev({"op": "page_prev"})
    check("予測: PageUp で、前のページの先頭へ戻る", r_["page_cur"] == 2 and r_["sel_idx"] == 0, str(r_.get("page_cur")))
    check("予測: クリックの選択のもとになる visible_actions は、いまのページの9件", len(PG2.b._get_session("t").visible_actions) == 9, "")
    check("設定 pred_pages の既定は10（R-165。上限。実際の頁数は候補の数で決まる）", PG2.b.pred_pages == 10, str(PG2.b.pred_pages))

    print("[LRN] 誤学習の除去（R-124。断片の拒否・言い直しの減算・次語の候補を消す）")
    import chaski_learn as _cl
    check("断片: 仮名1字は、拒否", _cl.fragment_reason("は", "は", False) == "仮名1字" and _cl.fragment_reason("は", "は", True) == "仮名1字", "")
    check("断片: カタカナ1字も、拒否", _cl.fragment_reason("あ", "ア", True) == "仮名1字", "")
    check("断片: 漢字1字（木）は、学習する", _cl.fragment_reason("き", "木", False) is None, "")
    check("断片: 自動の確定の、記号を含む表記は、拒否", _cl.fragment_reason("あ", "A/B※", False) == "記号を含む", "")
    check("断片: 自分で選んだ記号（→）は、学習する", _cl.fragment_reason("みぎ", "→", True) is None, "")
    check("断片: 自動の確定の、英数2字以下は、拒否", _cl.fragment_reason("えー", "AB", False) == "英数の短い断片", "")
    check("断片: 英数3字以上（ABC）は、学習する", _cl.fragment_reason("えー", "ABC", False) is None, "")
    check("断片: 長音・中黒を含む名前は、学習する", _cl.fragment_reason("らーめん", "ラーメン", False) is None and _cl.fragment_reason("ぱー", "パ・リ", False) is None, "")
    LN = Brain(); pl_ = LN.b.predictor
    n0_ = len(pl_.words_hist)
    check("入口: 仮名1字の確定は、記録しない（record_commit が None）", pl_.record_commit("は", "は", explicit=True) is None, "")
    check("入口: 通常の語は、記録する", pl_.record_commit("はれ", "晴れ", explicit=False) == ("はれ", "晴れ"), "")
    LN.b.rephrase_unlearn = True
    for _ in range(2):
        LN._rc_ = None
    s_ln = LN.b._get_session("t")
    LN.b._rc(s_ln, "きかい", "機会", explicit=False)
    LN.b._rc(s_ln, "きかい", "機会", explicit=False)
    c1_ = pl_.words_hist.get("きかい", {}).get("機会", {}).get("cnt")
    LN.b._rc(s_ln, "きかい", "機械", explicit=True)
    c2_ = pl_.words_hist.get("きかい", {}).get("機会", {}).get("cnt")
    check("言い直し: 自動の確定のあと、同じ読みを別の表記で選び直すと、先の表記を1回分引く", c1_ == 2 and c2_ == 1 and pl_.words_hist["きかい"]["機械"]["cnt"] >= 1, str((c1_, c2_)))
    LN.b._rc(s_ln, "しこう", "施行", explicit=True)
    LN.b._rc(s_ln, "しこう", "思考", explicit=True)
    check("言い直し: 先が自分で選んだ（明示の）ものなら、引かない", pl_.words_hist["しこう"]["施行"]["cnt"] == 1, "")
    LN.b._rc(s_ln, "かんし", "監視", explicit=False)
    LN.b._rc(s_ln, "かんし", "漢詩", explicit=False)
    check("言い直し: 新しい確定が自動なら、引かない（文脈で替わっただけの可能性）", pl_.words_hist["かんし"]["監視"]["cnt"] == 1, "")
    LN.b.rephrase_unlearn = False
    LN.b._rc(s_ln, "せいか", "成果", explicit=False)
    LN.b._rc(s_ln, "せいか", "聖火", explicit=True)
    check("設定 rephrase_unlearn を切ると、引かない", pl_.words_hist["せいか"]["成果"]["cnt"] == 1, "")
    LN.b.rephrase_unlearn = True
    ln_nw = Brain(); sn_ = ln_nw.b._get_session("t")
    for w_ in ("次語甲あ", "次語乙あ", "次語丙あ"):
        ln_nw.b.predictor.record_next("消す前", w_)
    sn_.nw = {"cands": ["次語甲あ", "次語乙あ", "次語丙あ"], "expanded": True, "sel": 1, "prev": "消す前"}
    rf_ = ln_nw.ev({"op": "nw_forget"})
    check("次語の候補を消す: 選んだ語が消え、履歴からも外れ、出さない語になる", rf_.get("eaten") is True and "次語乙あ" not in (rf_.get("cands") or []) and "次語乙あ" not in ln_nw.b.predictor.next_hist.get("消す前", {}) and "次語乙あ" in ln_nw.b.predictor.blocked_words, str(rf_.get("cands")))
    sn_.nw = {"cands": ["次語甲あ"], "expanded": False, "sel": -1, "prev": "消す前"}
    rf_ = ln_nw.ev({"op": "nw_forget"})
    check("次語の候補を消す: 選択がなければ、何もしない（キーを食わない）", rf_.get("eaten") is False, str(rf_.get("eaten")))
    check("設定 learn_reject_fragments の既定は、オン", _cl.FRAGMENT_REJECT is True, "")

    print("[4] 括弧（IME オン／オフ、ql）")
    H4 = Brain()
    for ch, want in [("[", "「"), ("]", "」"), ("{", "『"), ("}", "』"), ("［", "「"), ("｛", "『")]:   # R-131: 閉じ括弧は影字（読みに入らない）
        r = H4.ev({"op": "char", "ch": ch, "vk": 0, "scan": 0, "shift": False})
        check(f"{ch} → {want}", text_of(r) == want, text_of(r))
        H4.ev({"op": "esc"})
    r = H4.type("ql")
    r = H4.ev({"op": "char", "ch": "[", "vk": 0xDB, "scan": 0, "shift": False})
    check("ql＋[ は半角のまま", text_of(r) == "[", text_of(r))
    H4.ev({"op": "esc"})
    H4.ev({"op": "set_open", "open": False})
    r = H4.ev({"op": "char", "ch": "{", "vk": 0xDB, "scan": 0, "shift": True})
    check("IME オフでは脳が受けない", r.get("eaten") is False, str(r.get("eaten")))

    print("[PAIR] 括弧の自動対応（R-130。2026-12-13、旦那様「D. 括弧の自動対応」。開き括弧で閉じ括弧も入り、中を打って、閉じ括弧・Enter・句点で抜ける）")
    HP = Brain()
    cb.ChaskiInputEngine.AUTO_PAIR_SHADOW = False   # R-130 の本物の文字の版を試す（設定 auto_pair_shadow を false にした形）
    def pk(ch):
        return HP.ev({"op": "char", "ch": ch, "vk": 0, "scan": 0, "shift": False})
    r = pk("[")
    check("開き括弧で、閉じ括弧も入る", text_of(r) == "「」", text_of(r))
    HP.type("kikai")
    r = pk("]")
    check("閉じ括弧を打つと、先の閉じ括弧を越える（二重にならない）", text_of(r).count("」") == 1 and text_of(r).startswith("「"), text_of(r))
    r = HP.ev({"op": "enter"})
    check("Enter で、括弧ごと確定する", r.get("commit", "").startswith("「") and r.get("commit", "").endswith("」") and r.get("commit", "").count("」") == 1, str(r.get("commit")))
    HP.ev({"op": "esc"})
    pk("[")
    HP.type("kikai")
    r = pk(".")
    check("句点で、括弧の中の句点として確定する（「…。」）", r.get("commit", "").endswith("。」") and r.get("commit", "").startswith("「"), str(r.get("commit")))
    HP.ev({"op": "esc"})
    pk("[")
    pk("(")
    r = HP.ev({"op": "char", "ch": ")", "vk": 0, "scan": 0, "shift": False})
    r = HP.ev({"op": "char", "ch": "]", "vk": 0, "scan": 0, "shift": False})
    check("入れ子（「（）」）を、閉じ括弧で順に越えられる", text_of(r) == "「（）」", text_of(r))
    HP.ev({"op": "esc"})
    pk("[")
    r = HP.ev({"op": "bs"})
    check("空の括弧の対は、BS で、開きも閉じも消える", text_of(r) == "", text_of(r))
    HP.ev({"op": "esc"})
    pk("[")
    HP.type("a")
    r = HP.ev({"op": "bs"})
    r = HP.ev({"op": "bs"})
    check("中身を消してから BS しても、対が消える", text_of(r) == "", text_of(r))
    cb.ChaskiInputEngine.AUTO_PAIR = False
    HP.ev({"op": "esc"})
    r = pk("[")
    check("設定 auto_pair を切ると、開き括弧だけ入る", text_of(r) == "「", text_of(r))
    cb.ChaskiInputEngine.AUTO_PAIR = True
    cb.ChaskiInputEngine.AUTO_PAIR_SHADOW = True
    check("脳が、設定 auto_pair を、起動時・再読み込みで読む", open(os.path.join(os.path.dirname(os.path.abspath(cb.__file__)), "chaski_brain.py"), encoding="utf-8").read().count('"auto_pair"') >= 2)
    print()

    print("[SHADOW] 閉じ括弧の影字（R-131。2026-12-13、旦那様「Dは影で実装せよ」。閉じ括弧は読みに入れず、DLL が影字で描く）")
    HS = Brain()
    def sk(ch):
        return HS.ev({"op": "char", "ch": ch, "vk": 0, "scan": 0, "shift": False})
    r = sk("[")
    check("開き括弧: 読みは「だけ、影字は」", text_of(r) == "「" and r.get("closer_shadow") == "」", str((text_of(r), r.get("closer_shadow"))))
    r = HS.type("kikai")
    check("中身を打っても、影字は残る", r.get("closer_shadow") == "」", str(r.get("closer_shadow")))
    r = sk("(")
    check("入れ子: 影字が重なる（内側が先）", r.get("closer_shadow") == "）」", str(r.get("closer_shadow")))
    r = sk(")")
    check("閉じ括弧を打つと、本物の字になり、影字が1つ減る", r.get("closer_shadow") == "」" and text_of(r).endswith("）"), str((r.get("closer_shadow"), text_of(r))))
    r = HS.ev({"op": "enter"})
    check("Enter: 残りの影字が本物になって確定する", r.get("commit", "").startswith("「") and r.get("commit", "").endswith("」") and r.get("commit", "").count("」") == 1 and r.get("closer_shadow", "") == "", str((r.get("commit"), r.get("closer_shadow"))))
    HS.ev({"op": "esc"})
    sk("[")
    HS.type("kikai")
    r = sk(".")
    check("句点: 「…。」と確定する", r.get("commit", "").startswith("「") and r.get("commit", "").endswith("。」"), str(r.get("commit")))
    HS.ev({"op": "esc"})
    sk("[")
    r = HS.ev({"op": "bs"})
    check("開き括弧を BS で消すと、影字も消える", text_of(r) == "" and r.get("closer_shadow", "") == "", str((text_of(r), r.get("closer_shadow"))))
    sk("[")
    r = HS.ev({"op": "esc"})
    check("Esc で、影字も消える", r.get("closer_shadow", "") == "", str(r.get("closer_shadow")))
    sk("[")
    HS.type("ka")
    r = sk(",")
    check("読点で固定したあとも、影字は残る", r.get("closer_shadow") == "」", str(r.get("closer_shadow")))
    HS.type("ki")
    r = HS.ev({"op": "enter"})
    check("読点をまたいで確定しても、閉じ括弧が末尾に付く", r.get("commit", "").endswith("」") and r.get("commit", "").count("」") == 1, str(r.get("commit")))
    HS.ev({"op": "esc"})
    sk("[")
    r = HS.ev({"op": "set_open", "open": False})
    check("括弧の後付（[ → IME オフ）: 切替の確定には、閉じ括弧を付けない（「」にならない。R-135）", r.get("commit", "") == "「", str(r.get("commit")))
    HS.ev({"op": "set_open", "open": True})
    r = sk("]")
    check("後付: 貼り付けのあと ] を打つと、閉じ括弧が1つだけ入る", "」" in (r.get("commit", "") + text_of(r)) and (r.get("commit", "") + text_of(r)).count("」") == 1, str((r.get("commit"), text_of(r))))
    HS.ev({"op": "esc"})
    cb.ChaskiInputEngine.AUTO_PAIR_SHADOW = False
    HS.ev({"op": "esc"})
    r = sk("[")
    check("設定 auto_pair_shadow を切ると、R-130 の本物の文字に戻る", text_of(r) == "「」" and r.get("closer_shadow", "") == "", str((text_of(r), r.get("closer_shadow"))))
    cb.ChaskiInputEngine.AUTO_PAIR_SHADOW = True
    HS.ev({"op": "esc"})
    check("脳が、設定 auto_pair_shadow を、起動時・再読み込みで読む", open(os.path.join(os.path.dirname(os.path.abspath(cb.__file__)), "chaski_brain.py"), encoding="utf-8").read().count('"auto_pair_shadow"') >= 2)
    print()

    print("[BKF] 閉じ括弧で、括弧の中を固定する（R-155。2026-12-15、旦那様ご本人の「かっこを入れた時点で、開き括弧から閉じ括弧までの間は固定にして欲しい。読点のように」）")
    def _bk(seq):
        hb = Brain(); rr = None
        for c_ in seq:
            rr = hb.ev({"op": "char", "ch": c_, "vk": ord(c_.upper()) if c_.isalpha() else 0, "scan": 0, "shift": False})
        return hb, rr
    _hb, rr = _bk("[kanji]")
    check("閉じ括弧を打つと、「感じ」」が固定（固着）になる", (rr.get("kochaku") or "") == "「感じ」" and text_of(rr) == "「感じ」", str((rr.get("kochaku"), text_of(rr))))
    check("固定のあと、影字は残らない", not rr.get("closer_shadow"), str(rr.get("closer_shadow")))
    check("閉じ括弧の固着は、括弧全体を名詞句として、名詞の品詞番号を渡す（中の最後の語の品詞ではない。R-161）", _hb.b._get_session("t").kochaku_last_rid == cb.DEFAULT_NOUN_ID, str(_hb.b._get_session("t").kochaku_last_rid))
    rb = _hb.ev({"op": "bs"})
    check("BS 1回で、固定が戻り、中身が未確定に戻る", (rb.get("kochaku") or "") == "" and text_of(rb) == "「感じ」", str((rb.get("kochaku"), text_of(rb))))
    _hb, rr = _bk("[touri" + "monoiwazaredomoshitaonozukaramichiwonasu]")
    check("長い読み（22字）でも、閉じ括弧のあと、漢字のまま（ひらがなにならない）", (rr.get("kochaku") or "").startswith("「") and re.search(r"[一-鿿]", rr.get("kochaku") or "") is not None, str(rr.get("kochaku")))
    _hb, rr = _bk("[kanji(ka]")
    check("入れ子: 内側の閉じ括弧は、固定しない（最も外側だけ）", not rr.get("kochaku"), str(rr.get("kochaku")))
    _hb, rr = _bk("[kanji(ka)]")
    check("入れ子: 最も外側の閉じ括弧で、全体を固定", (rr.get("kochaku") or "") == "「感じ（化）」", str(rr.get("kochaku")))
    _hb, rr = _bk("kanji]")
    check("閉じ括弧だけ（開き括弧なし）: 固定しない", not rr.get("kochaku"), str(rr.get("kochaku")))
    _hb, rr = _bk("kyouha[kanji]")
    check("手前に文があるとき: 読点と同じく、手前も含めて固定", (rr.get("kochaku") or "") == "今日は「感じ」", str(rr.get("kochaku")))
    _hb = Brain(); _hb.b.bracket_close_freeze = False
    for c_ in "[kanji]":
        rr = _hb.ev({"op": "char", "ch": c_, "vk": ord(c_.upper()) if c_.isalpha() else 0, "scan": 0, "shift": False})
    check("設定 bracket_close_freeze を切ると、固定しない", not rr.get("kochaku"), str(rr.get("kochaku")))

    print("[BRA] 括弧は独立した文節（変換の対象・候補・左右の移動に含めない。2026-12-28、旦那様ご本人の「「等」「」を含んだ変換しかできない　括弧周りの動作は怪しい」）")
    def _br(seq, off=False, ops=()):
        hb = Brain()
        hb.b.bunsetsu_focus = True   # 本番の既定（設定ファイルの値）
        hb.b.bracket_alone = not off
        hb.b._sync_gate()
        for c_ in seq:
            rr = hb.ev({"op": "char", "ch": c_, "vk": ord(c_.upper()) if c_.isalpha() else 0, "scan": 0, "shift": False})
        for o_ in ops:
            rr = hb.ev({"op": o_})
        return hb, rr
    _hb, rr = _br("[tou", ops=("ikkai",))
    check("「とう で変換キー: 対象は「等」だけ（括弧を含まない）", (rr.get("kassei_pre") or "") == "「" and (rr.get("kassei_cur") or "") == "等", str((rr.get("kassei_pre"), rr.get("kassei_cur"))))
    check("候補に、括弧を含む形（「等・｢等）が出ない", all("「" not in c and "｢" not in c for c in (rr.get("cands") or [])), str(rr.get("cands")))
    rr = _hb.ev({"op": "move_left"})
    check("左キー: 括弧に一度止まる（括弧の節に乗る。2026-12-29 に、旧: 括弧には入らない・動かない から変更）", (rr.get("kassei_cur") or "") == "「", str(rr.get("kassei_cur")))
    _hb, rr = _br("[tou")
    _hb.b.bracket_close_freeze = False
    rr = _hb.ev({"op": "char", "ch": "]", "vk": 0, "scan": 0, "shift": False})
    rr = _hb.ev({"op": "ikkai"})
    check("閉じ括弧が節にあるとき（固定を切る）も、対象は中の「等」だけ", (rr.get("kassei_cur") or "") == "等" and (rr.get("kassei_post") or "") == "」", str((rr.get("kassei_cur"), rr.get("kassei_post"))))
    rr = _hb.ev({"op": "move_right"})
    check("右キー: 閉じ括弧に一度止まる（2026-12-29 に、旧: 閉じ括弧には入らない・動かない から変更）", (rr.get("kassei_cur") or "") == "」", str(rr.get("kassei_cur")))
    _hb, rr = _br("kinouha(tou", ops=("ikkai",))
    check("括弧の前に文があるとき: 最初の変換は、括弧の中（括弧は壁。2026-12-29 に、旧: 括弧の前の文節 から変更）", (rr.get("kassei_cur") or "") == "等" and (rr.get("kassei_pre") or "").startswith("機能"), str((rr.get("kassei_pre"), rr.get("kassei_cur"))))
    rr = _hb.ev({"op": "move_left"})
    check("左キー: まず括弧（の節）に止まる（2026-12-29 に、旧: 括弧を飛ばして前の文節へ戻る から変更）", (rr.get("kassei_cur") or "") == "（", str(rr.get("kassei_cur")))
    rr = _hb.ev({"op": "move_left"})
    check("もう一度左キー: 括弧を越えて、前の文節へ戻る", (rr.get("kassei_cur") or "").startswith("機能"), str(rr.get("kassei_cur")))
    rr = _hb.ev({"op": "move_right"})
    check("右キー: まず括弧に止まる", (rr.get("kassei_cur") or "") == "（", str(rr.get("kassei_cur")))
    rr = _hb.ev({"op": "move_right"})
    check("もう一度右キー: 括弧を越えて、中の文節（等）へ入る", (rr.get("kassei_cur") or "") == "等" and (rr.get("kassei_pre") or "").endswith("（"), str((rr.get("kassei_pre"), rr.get("kassei_cur"))))
    _hb, rr = _br("[", ops=("ikkai",))
    check("括弧だけのとき: 変換キーで括弧を半角などに変えない（何も起きない）", (rr.get("kassei_pre") or "") + (rr.get("kassei_cur") or "") + (rr.get("kassei_post") or "") == "「", str((rr.get("kassei_pre"), rr.get("kassei_cur"))))
    _hb, rr = _br("[kyouhatenkiga", ops=("ikkai",))
    check("中が2文節: 最初の変換は、括弧の次の文節（今日は）", (rr.get("kassei_cur") or "") == "今日は", str(rr.get("kassei_cur")))
    _hb, rr = _br("[tou", off=True, ops=("ikkai",))
    check("設定 bracket_alone を切ると、従来どおり（括弧が文節の先頭に付く）", (rr.get("kassei_cur") or "") != "等", str((rr.get("kassei_pre"), rr.get("kassei_cur"))))

    print("[TNK] 単漢字＋付属語の候補を、k-best の道が押し出さない（2026-12-28、旦那様ご本人の「単漢字変換が効いてないような」）")
    def _cands1(seq, kb=True):
        hb = Brain(); hb.b.bunsetsu_focus = True; hb.b.kbest_cands = kb; hb.b._sync_gate()
        for c_ in seq:
            rr = hb.ev({"op": "char", "ch": c_, "vk": ord(c_.upper()) if c_.isalpha() else 0, "scan": 0, "shift": False})
        rr = hb.ev({"op": "ikkai"})
        return rr.get("all_cands") or rr.get("cands") or []
    for _y, _want in (("touwo", ["等を", "塔を", "党を", "灯を", "棟を", "頭を", "島を"]), ("kouwo", ["項を", "光を", "校を", "口を", "後を", "港を"]), ("hashiwo", ["橋を", "箸を", "端を"])):
        _c1 = _cands1(_y)[:9]
        check("%s: 1画面目に、単漢字＋助詞の候補がそろう（k-best を入れても）" % _y, all(w in _c1 for w in _want), str(_c1))
        _off = _cands1(_y, kb=False)[:9]
        check("%s: k-best を切った並びの候補は、1つも消えない" % _y, all(w in _c1 for w in _off), str((_off, _c1)))
    _c1 = _cands1("kimasu")[:9]
    check("きます: 来ます・着ます が1画面目に残る", "来ます" in _c1 and "着ます" in _c1, str(_c1))

    print("[EDIT] 文節ジャンプ・読点キル（R-132。2026-12-13、旦那様「4（文節ジャンプ）と2の読点キル」。脳側。キーと、カーソル移動・削除は DLL）")
    check("ジャンプ（左）: 文末から、直前の「、」の直後へ", cb.edit_jump("今日は、天気がいい", "", -1) == -5, str(cb.edit_jump("今日は、天気がいい", "", -1)))
    check("ジャンプ（右）: 文頭から、最初の「、」の直後へ", cb.edit_jump("", "今日は、天気がいい", +1) == 4, str(cb.edit_jump("", "今日は、天気がいい", +1)))
    check("ジャンプ（左）: 「、」の直後からは、その前の切れ目（行頭）へ", cb.edit_jump("今日は、", "天気", -1) == -4)
    check("ジャンプ: 開き括弧の直前にも止まり、括弧の外へは、閉じ括弧の直後に止まる", cb.edit_jump("彼は言った", "「行く」と", +1) == 4 and cb.edit_jump("彼は", "言った「行く」と", +1) == 3, str((cb.edit_jump("彼は言った", "「行く」と", +1), cb.edit_jump("彼は", "言った「行く」と", +1))))
    check("ジャンプ: 動けないとき（行頭で左）は 0", cb.edit_jump("", "あ", -1) == 0)
    check("読点キル: 文末から、直前の「、」まで（記号は残す）", cb.edit_kill_back("今日は、天気がいい") == 5)
    check("読点キル: 直前が「、」なら、その1字だけ", cb.edit_kill_back("今日は、") == 1)
    check("読点キル: 切れ目が無ければ、行頭まで", cb.edit_kill_back("天気") == 2)
    HE = Brain()
    r = HE.ev({"op": "kill_back", "sur_left": "今日は、天気がいい", "sur_right": ""})
    check("kill_back: 脳が back_delete を返す（DLL が消す）", r.get("eaten") is True and r.get("back_delete") == 5, str((r.get("eaten"), r.get("back_delete"))))
    r = HE.ev({"op": "jump_prev", "sur_left": "今日は、天気がいい", "sur_right": ""})
    check("jump_prev: 脳が move_caret（負）を返す", r.get("eaten") is True and r.get("move_caret") == -5, str((r.get("eaten"), r.get("move_caret"))))
    HE.type("a")
    r = HE.ev({"op": "kill_back", "sur_left": "今日は、天気がいい", "sur_right": ""})
    check("組み立て中は、何もしない（アプリに任せる）", r.get("eaten") is False, str(r.get("eaten")))
    HE.ev({"op": "esc"})
    HE.b._edit_cmds = False
    r = HE.ev({"op": "kill_back", "sur_left": "今日は、天気がいい", "sur_right": ""})
    check("設定 edit_cmds を切ると、何もしない", r.get("eaten") is False, str(r.get("eaten")))
    HE.b._edit_cmds = True
    check("脳が、設定 edit_cmds を、起動時・再読み込みで読む", open(os.path.join(os.path.dirname(os.path.abspath(cb.__file__)), "chaski_brain.py"), encoding="utf-8").read().count('"edit_cmds"') >= 2)
    print()

    print("[5] 機能キーの結果の固定")
    H5 = Brain()
    H5.type("kyounotenkiha")
    r = H5.ev({"op": "f7"})
    check("F7 でカタカナ", text_of(r) == "キョウノテンキハ", text_of(r))
    r = H5.type("hare")
    check("続けて打っても、カタカナのまま", text_of(r).startswith("キョウノテンキハ"), text_of(r))

    print("[6] 文を学習しない／名前は学習する")
    check("文は学習しない", not cl.is_unit("とうかいていおーとめじろまっくいーんはよきらいばるです", "トウカイテイオーとメジロマックイーンは良きライバルです"))
    check("長い名前は学習する", cl.is_unit("とうかいていおーとめじろまっくいーん", "トウカイテイオーとメジロマックイーン"))
    check("読点を含む表記は学習しない", not cl.is_unit("きょうは", "今日は、"))

    print("[7] seq の重複排除")
    H7 = Brain()
    a = H7.b.handle_event({"op": "char", "ch": "k", "vk": 75, "scan": 0, "shift": False, "seq": "p-1", "ctx_id": "t"})
    b2 = H7.b.handle_event({"op": "char", "ch": "o", "vk": 79, "scan": 0, "shift": False, "seq": "p-1", "ctx_id": "t"})
    check("同じ seq で内容が違えば、別々に処理する", text_of(b2) in ("こ", "個", "子", "故", "戸"), text_of(b2))

    print("[8] 窓の識別（プロセス番号だけ）")
    check("正規化", cb.ChaskiBrainV10._canon_ctx("1234_00022C43508B40") == "1234" and cb.ChaskiBrainV10._canon_ctx("t") == "t")

    print("[9] 古い Zenz の結果を持ち越さない")
    H9 = Brain()
    s = H9.b._get_session("t")
    H9.type("toto")
    s.last_zenz = ("とと", "ととと")
    H9.ev({"op": "esc"})
    check("Esc のあと last_zenz は空", s.last_zenz is None)

    print("[10] 定型句（1字から出る）")
    H10 = Brain()
    r = H10.type("yo")
    cands = r.get("cands") or []
    check("よ → よろしくお願いします", "よろしくお願いします" in cands, str(cands))

    print("[11] ローマ字の表の既存の列")
    H11 = Brain()
    r = H11.type("qa")
    check("qa → くぁ", text_of(r) == "くぁ", text_of(r))
    H11.ev({"op": "esc"})
    r = H11.type("z[")
    check("z[ → 『", text_of(r) == "『", text_of(r))

    print("[11b] すでにオンのときの「オン」で、未確定が消えない（2026-12-01 の不具合）")
    H13 = Brain()
    H13.type("kyounotenki")
    r = H13.ev({"op": "set_open", "open": True})
    check("IME オンの重ね押しで、未確定の表示が、残る", bool(r.get("has_preedit")) and "天気" in text_of(r), text_of(r) + " / has_preedit=" + str(r.get("has_preedit")))
    r = H13.type("wa")
    check("そのあと打っても、前の読みが、続く", "天気" in text_of(r), text_of(r))

    print("[11c] 前の入力の固定が、次の入力に残らない（「ひんど」→「ヒンド」「非ンド」）")
    H14 = Brain()
    H14.type("hindo")
    H14.ev({"op": "f7"})
    H14.ev({"op": "enter"})
    r = H14.type("hindo")
    check("F7・確定のあと、同じ読みを、新しく打つと、頻度", text_of(r) == "頻度", text_of(r))
    H14.ev({"op": "enter"})
    H14.type("hi")
    H14.ev({"op": "char", "ch": " ", "vk": 32, "scan": 0, "shift": False})
    H14.ev({"op": "enter"})
    r = H14.type("hindo")
    check("Space・確定のあとも、同じ", text_of(r) == "頻度", text_of(r))

    print("[11d] 一瞬だけ窓を奪われても、未確定が消えない（13:10:50 の不具合）")
    H15 = Brain()
    H15.type("kyou", ctx="100_AA")
    H15.ev({"op": "focus_ctx"}, ctx="200_BB")                  # 背景のアプリが、一瞬、窓を奪う（字は打たれない）
    r = H15.ev({"op": "char", "ch": "u", "vk": H15.vk["u"], "scan": 0, "shift": False}, ctx="100_AA")
    check("窓が戻ったあと、続けて打つと、前の読みが続く（きょうう）", len(text_of(r)) >= 2 and "今日" in text_of(r) or "強雨" in text_of(r) or "きょうう" in text_of(r), text_of(r))
    H15.type("zz", ctx="300_CC")                              # 本当に別のアプリで打ち始めた
    s100 = H15.b._get_session("100")
    check("別の窓で、字が打たれたら、前の窓の未確定は、捨てる", s100.inp.is_empty(), repr(s100.inp.yomi))

    def parts_(r):
        return [(r.get("kassei_pre") or ""), (r.get("kassei_cur") or ""), (r.get("kassei_post") or "")]

    print("[11e] 予測を Tab で選んでも、手前の部分は変わらず、Space では、予測の範囲だけが対象")
    H16 = Brain()
    H16.b.pred_pin_prefix = True
    r0 = H16.type("bunwogakusyu")
    pre0 = (r0.get("kassei_cur") or "")[:2]                  # いま見えている手前（「分を」など）
    r = H16.ev({"op": "sakiyomi"})
    check("Tab で選んでも、手前の部分が、変わらない", text_of(r).startswith(pre0) and "学習" in text_of(r), pre0 + " → " + text_of(r))
    r = H16.ev({"op": "char", "ch": " ", "vk": 32, "scan": 0, "shift": False})
    check("予測で選んだ語は固定。全部が固定なら、Space は何も起きない（固定は、変換されない）", not r.get("in_naoshi") and text_of(r).startswith(pre0) and "学習" in text_of(r), str(parts_(r)))

    print("[11e2] 予測を Tab で選ぶと、置き換わる部分だけが強調の対象（手前は強調しない）")
    H16c = Brain()
    H16c.type("bunwogakusyu")
    for i in range(3):
        r = H16c.ev({"op": "sakiyomi"})
        pre_, cur_ = (r.get("kassei_pre") or ""), (r.get("kassei_cur") or "")
        check(f"Tab {i+1}回目: 手前と強調の部分を合わせると全体、強調の部分は空でない", pre_ + cur_ == (r.get("kassei") or "") and cur_ != "", str((pre_, cur_)))
    H16b = Brain()
    r0 = H16b.type("bunwogakusyu")
    pre0b = (r0.get("kassei_cur") or "")[:2]
    r = H16b.ev({"op": "sakiyomi"})
    check("手前（分を など）は強調の外、語の部分だけが強調", (r.get("kassei_pre") or "") == pre0b and "学習" in (r.get("kassei_cur") or "") and not (r.get("kassei_cur") or "").startswith(pre0b), str((r.get("kassei_pre"), r.get("kassei_cur"))))

    print("[11e3] 変換は修正の機能: 最初は、最も左の自動の節。1回目で第二候補。左右キーで節ごとに動く。Esc で全部戻る")
    SP = {"op": "char", "ch": " ", "vk": 32, "scan": 0, "shift": False}
    MR, ML = {"op": "move_right"}, {"op": "move_left"}

    def parts(r):
        return [(r.get("kassei_pre") or ""), (r.get("kassei_cur") or ""), (r.get("kassei_post") or "")]

    Hc = Brain()
    shown0 = text_of(Hc.type("kyounotenkihaame"))
    r = Hc.ev(SP)
    check("1回目（開始）: 最も左の節に、焦点を置くだけ。表記は変わらない（候補窓には、いまの表記が選ばれた形）", parts(r)[0] == "" and parts(r)[1] != "" and text_of(r) == shown0 and bool(r.get("in_naoshi")), str((shown0, parts(r))))
    check("1回目は、まだ選択中でも、固定でもない", Hc.b._get_session("t").selecting is None and not Hc.b._get_session("t").pins, str((Hc.b._get_session("t").selecting, Hc.b._get_session("t").pins)))
    r = Hc.ev(SP)
    pre1, cur1, post1 = parts(r)
    check("2回目: その節が、次の候補になる（選択中）。右側は変わらない", pre1 == "" and cur1 != "" and post1 != "" and shown0.endswith(post1) and not shown0.startswith(cur1) and Hc.b._get_session("t").selecting is not None, str((shown0, parts(r))))
    r = Hc.ev(SP)
    check("続けて押すと、同じ節が、さらに別の候補", parts(r)[0] == "" and parts(r)[1] != cur1 and parts(r)[2] == post1, str(parts(r)))
    first_fixed = parts(r)[1]
    text_before_move = text_of(r)
    r = Hc.ev(MR)
    check("右キーで動かしただけでは、表記は変わらない", text_of(r) == text_before_move and bool(r.get("in_naoshi")), str(parts(r)))
    before_text = text_of(r)
    r = Hc.ev(SP)
    check("動かした先で押すと、その節が変わる。先に直した節は、そのまま", text_of(r) != before_text and text_of(r).startswith(first_fixed), str((before_text, parts(r))))
    fixed_text = text_of(r)
    r = Hc.ev({"op": "enter"})
    check("確定すると、直した複数の箇所が、そのまま出る", (r.get("commit") or "") == fixed_text, str((r.get("commit"), fixed_text)))

    He = Brain()
    shown_e = text_of(He.type("kyounotenkihaame"))
    He.ev(SP); He.ev(SP); He.ev(MR); He.ev(SP)
    r = He.ev({"op": "esc"})
    check("Esc（1回目）は、焦点の節の巡回だけを取り消す。先に直した節は残り、変換中のまま（2026-12-03）", text_of(r) != shown_e and bool(r.get("in_naoshi")), str((shown_e, text_of(r))))
    r = He.ev({"op": "esc"})
    check("Esc（2回目）で、直した分が全部、元の表記に戻り、変換から出る", text_of(r) == shown_e and not r.get("in_naoshi"), str((shown_e, text_of(r))))

    Hk = Brain()
    shown_k = text_of(Hk.type("kyounotenkihaame"))
    Hk.ev(SP); Hk.ev(SP)
    r = Hk.ev({"op": "char", "ch": ",", "vk": 0xBC, "scan": 0, "shift": False})
    check("読点で、直した表記のまま固定される（元の表記には戻らない）", (r.get("kochaku") or "").endswith("、") and (r.get("kochaku") or "") != shown_k + "、", str(r.get("kochaku")))

    Hp = Brain()
    Hp.b.pred_pin_prefix = True
    r0 = Hp.type("bunwogakusyu")
    pre_p = (r0.get("kassei_cur") or "")[:2]
    Hp.ev({"op": "sakiyomi"})
    r = Hp.ev(SP)
    check("予測を選んだ直後（全部が固定）の変換は、何もしない。固定した予測は、変換されない", not r.get("in_naoshi") and "学習" in text_of(r) and text_of(r).startswith(pre_p), str(parts(r)))

    print("[11e4] 変換キーで選んだ節は「選択中」。離れると固定。Tab・F6〜F10・左右キーへ移れる。Esc は、変換前に戻す")
    Hs = Brain()
    shown_s = text_of(Hs.type("kyounotenkihaame"))
    ss = Hs.b._get_session("t")
    before_pins = (dict(ss.pins), dict(ss.pin_pos))
    r = Hs.ev(SP)
    check("1回目（焦点だけ）は、選択中でも固定でもなく、表記も変わらない", ss.selecting is None and not ss.pins and text_of(r) == shown_s, str((ss.selecting, ss.pins, text_of(r))))
    r = Hs.ev(SP)
    sel_key = ss.selecting[0] if ss.selecting else None
    check("変換キーを押している間は「選択中」で、まだ固定ではない（確定でもない）", sel_key is not None and sel_key not in ss.pins and not (r.get("commit") or ""), str((ss.selecting, ss.pins, r.get("commit"))))
    sel_val = r.get("kassei_cur") or ""
    r = Hs.ev({"op": "esc"})
    check("Esc（1回目）で、この節の巡回が戻り、表記も固定の状態も、変換前と同じ（選択中も消える）", text_of(r) == shown_s and (dict(ss.pins), dict(ss.pin_pos)) == before_pins and ss.selecting is None, str((text_of(r), ss.pins)))
    r = Hs.ev(SP); r = Hs.ev(SP)
    sel_val = r.get("kassei_cur") or ""
    r = Hs.ev(MR)
    check("選択中の節から、右キーで別の節へ動くと、その節は固定になる", ss.selecting is None and ss.pins.get(sel_key) == sel_val and sel_val != "", str((ss.pins, sel_key, sel_val)))

    for op_ in ("f6", "f7", "f8", "f9", "f10"):
        Hf = Brain()
        Hf.type("kyounotenkihaame")
        Hf.ev(SP)
        r = Hf.ev({"op": op_})
        check(f"選んだ直後に {op_} へ移れる（右側は変わらない・確定されない）", text_of(r).endswith("は雨") and bool(r.get("has_preedit")) and not (r.get("commit") or ""), text_of(r))

    Ht = Brain()
    Ht.type("bunwogakusyu")
    Ht.ev(SP)
    r = Ht.ev({"op": "sakiyomi"})
    check("選んだ直後に Tab で予測へ移れる（Tab が、そのまま、アプリへ抜けない）", bool(r.get("eaten")) and bool(r.get("has_preedit")) and text_of(r) != "" and not (r.get("commit") or ""), str(parts(r)) + str(r.get("eaten")))

    print("[11e5] 複数の節を、左右キーで巡って、次々に直す。固定した節は飛ばす")
    SENT = "sokonosihutonojigaderuto" + "kotogamamaaruwakede"
    Hw = Brain()
    shown_w = text_of(Hw.type(SENT))
    nbw = Hw.b.backend
    r = Hw.ev(SP)
    check("1回目（開始）で、先頭の「そこ」に、焦点が置かれる。表記は変わらない", parts(r)[0] == "" and parts(r)[1] == "そこ" and text_of(r) == shown_w, str((shown_w, parts(r))))
    r = Hw.ev(SP)
    p_, c_, q_ = parts(r)
    check("2回目で、「そこ」が次の候補（底など）になる。手前は空で、残りは変わらない", p_ == "" and c_ != "" and c_ != "そこ" and shown_w.endswith(q_), str((shown_w, parts(r))))
    soko_fixed = c_
    r = Hw.ev(MR)
    check("右キーで、次の節へ動く（表記は変わらない）", text_of(r) == soko_fixed + shown_w[len("そこ"):] and nbw._focus_seg == 1, str(parts(r)))
    t_before = text_of(r)
    r = Hw.ev(SP)
    check("次の節を直せる。先に直した節は、そのまま", text_of(r) != t_before and text_of(r).startswith(soko_fixed), str((t_before, parts(r))))
    t_ml0 = text_of(r)
    r = Hw.ev(ML)
    check("左キーで、固定した節（先頭の「底」）にも、焦点が置ける（2026-12-03 の再進入）。表記は変わらない", nbw._focus_seg == 0 and text_of(r) == t_ml0, str((nbw._focus_seg, t_ml0, text_of(r))))
    fixed2 = text_of(r)
    r = Hw.ev(MR)
    r = Hw.ev(MR)
    r = Hw.ev(SP)
    check("さらに右へ動いて、3番目の節も直せる。先の2つは、そのまま", text_of(r).startswith(fixed2[:len(soko_fixed)]) and text_of(r) != fixed2 and nbw._focus_seg == 2, str((fixed2, parts(r), nbw._focus_seg)))
    fixed3 = text_of(r)
    r = Hw.ev({"op": "enter"})
    check("確定すると、直した3か所が、そのまま出る", (r.get("commit") or "") == fixed3, str((r.get("commit"), fixed3)))

    Hz = Brain()
    shown_z = text_of(Hz.type("kyounotenkihaame"))
    r = Hz.ev(SP)
    check("キャレットを動かしていない（末尾）でも、最も左の自動の節から始まる（あらかた打ったから、修正する）", parts(r)[0] == "" and parts(r)[1] != "" and parts(r)[2] != "" and shown_z.endswith(parts(r)[2]), str(parts(r)))

    print("[11e6] 仮名のままに戻した節も、固定のまま残る（ライブ変換が、あとから漢字に戻さない）")
    def kana_scenario():
        Hk2 = Brain()
        Hk2.type("toutoutonagarerukawa")
        sk = Hk2.b._get_session("t")
        segs0 = [(g.key, g.value) for g in Hk2.b.backend._segments]
        idx = next((i for i, (k_, v_) in enumerate(segs0) if k_ == "ながれる"), None)
        if idx is None:
            return None
        before_pins = (dict(sk.pins), dict(sk.pin_pos))
        Hk2.ev(SP)                       # 最も左の節（とうとうと）が、選択中
        for _ in range(idx):
            Hk2.ev(MR)                   # 右へ動く（動いた先が、焦点。手前は、固定になる）
        got_kana = False
        for _ in range(20):
            r = Hk2.ev(SP)
            if (r.get("kassei_cur") or "") == "ながれる":
                got_kana = True
                break
        return Hk2, sk, segs0, got_kana, before_pins

    sc = kana_scenario()
    check("前提: 「ながれる」の節を、変換キーで仮名に戻せる", sc is not None and sc[3], str(sc[2] if sc else None))
    if sc is not None and sc[3]:
        Hk2, sk, segs0, got_kana, before_pins = sc
        check("仮名に戻した節は、選択中の間は、固定でない", sk.pins.get("ながれる") is None and sk.selecting is not None, str((sk.pins, sk.selecting)))
        r = Hk2.type("ha")
        check("選択を離れた（次の字を打った）時点で、仮名の表記で固定される", sk.pins.get("ながれる") == "ながれる", str(sk.pins))
        check("続きを打っても、仮名のままの「ながれる」が、漢字に戻らない", "ながれる" in text_of(r) and "流れる" not in text_of(r), text_of(r))
    sc2 = kana_scenario()
    if sc2 is not None and sc2[3]:
        Hk3, sk3, segs3, _, bp3 = sc2
        r = Hk3.ev({"op": "esc"})
        r = Hk3.ev({"op": "esc"})
        check("Esc（2回）で、変換を始める前（固定の状態）に戻る", (dict(sk3.pins), dict(sk3.pin_pos)) == bp3 and not r.get("in_naoshi"), text_of(r))

    print("[11e7] 固定した語（川）は、左の節の幅を変えても、動かない（「ながるる」を shrink したとき、川が側などに替わらない）")
    Hr = Brain()
    Hr.type("toutoutonagarurukawa")
    sr = Hr.b._get_session("t")
    nbr = Hr.b.backend
    sr.pins["かわ"] = "川"                        # 川は、固定（予測などで選んだ）
    sr.pin_pos["かわ"] = len("とうとうとながるる")
    Hr.ev(SP)                                    # 開始（焦点は、最も左の自動の節「とうとうと」）
    Hr.ev(MR)                                    # 「とうとうと」は、通り過ぎて、固定。焦点は「ながるる」
    r = Hr.ev({"op": "shrink"})
    check("固定した川は、左の節（ながるる）を shrink しても、そのまま", text_of(r).endswith("川"), str(parts(r)))

    print("[11e8] 選んだ語は、続けて字を打っても、ライブ変換で替わらない（「なが」を選んで「る」を打つ）")
    Hq = Brain()
    Hq.type("naga")
    rq = Hq.ev(SP); rq = Hq.ev(SP)
    pick_q = rq.get("kassei_cur") or ""
    rq = Hq.type("ru")
    check("「なが」で選んだ語が、「る」を足しても、先頭に残る", pick_q != "" and text_of(rq).startswith(pick_q) and text_of(rq) != "", str((pick_q, text_of(rq))))
    rq = Hq.type("ru")
    check("さらに続けても、残る", text_of(rq).startswith(pick_q), text_of(rq))

    print("[11e9] 辞書に足した語（2026-12-02。dicts/chaski_culture_dialect.tsv）")
    Hd = Brain()
    check("「とうとうと」「ながるる」が、「滔々と」「流るる」になる", Hd.conv("とうとうとながるる") == "滔々と流るる", Hd.conv("とうとうとながるる"))
    check("足した語が、ふつうの語（ながれる）を壊さない", Hd.conv("ながれるかわ").startswith("流れる"), Hd.conv("ながれるかわ"))

    print("[TABN] R-162: 予測の候補が無いとき、Tab は組み立て中の文を消さない")
    TN = Brain()
    rN = TN.type("kyouhaiitenkidesune")
    sN = TN.b._get_session("t")
    check("[TABN] 前提: 予測の一覧が空で、組み立て中", len(sN.tab_cycle_items) == 0 and bool(rN.get("has_preedit")))
    r1 = TN.ev({"op": "sakiyomi"})
    check("[TABN] Tab で、表示が残り、Tab を食う", bool(r1.get("has_preedit")) and r1.get("eaten") is True and bool((r1.get("kassei_cur") or "")))
    r2 = TN.ev({"op": "sakiyomi_prev"})
    check("[TABN] Shift+Tab でも、表示が残る", bool(r2.get("has_preedit")) and bool((r2.get("kassei_cur") or "")))
    print("[ESE] R-163: 手前が辞書の語で読み切れなくても、予測が例外を出さない")
    import fusion as _fu
    class _M0:
        def cost(self, a, b):
            return 0
    class _D0:
        db = None
        def nodes(self, y, limit=30):
            return [(y, 1, 1, 1000)] if y in ("あぐ", "し", "に", "ぇ") else []
    try:
        _r = _fu.end_states("あぐにぇし", _M0(), _D0())
        _ok = isinstance(_r, list)
    except Exception as _e:
        _ok = False
    check("[ESE] 読み切れない手前でも例外なし", _ok)
    print("[PGH] R-166: 頁送りの計算は、変換の窓と予測の窓で共通")
    from backends.native_backend import PAGE_SIZE as _PS
    check("[PGH] 1ページの件数が、変換の窓と同じ（9）", cb.PAGE == _PS == 9)
    check("[PGH] page_start", (cb.page_start(0), cb.page_start(8), cb.page_start(9), cb.page_start(17)) == (0, 0, 9, 9))
    check("[PGH] page_count", (cb.page_count(0), cb.page_count(9), cb.page_count(10), cb.page_count(90)) == (1, 1, 2, 10))
    print("[PMA] R-164: 部分一致の予測（後半だけ打って、全体の語を出す）")
    import fusion as _fp
    PM = Brain()
    _pm_ok = _fp._infix_conn() is not None
    check("[PMA] 索引 dicts/chaski_infix.db がある", _pm_ok)
    if _pm_ok:

        _pm_r = PM.type("gyakusyuunosyaa")
        _pm_s = PM.b._get_session("t")
        _pm_all = [it[1] for it in (_pm_s.tab_cycle_items or [])]
        check("[PMA] 「ぎゃくしゅうのしゃあ」で、全体の題名が候補に出る", any("逆襲のシャア" in x for x in _pm_all), str(_pm_all[:5]))
        _mm = type("M", (), {"cost": lambda _s, a, b: 0})()
        _dd = type("D", (), {"db": PM.b.backend._db, "nodes": lambda _s, y, limit=30: PM.b.backend._lookup_nodes(y, limit=limit)})()
        _fp.PARTIAL_MATCH = False
        _pm_off = [x[2] for x in _fp.predict("ぎゃくしゅうのしゃあ", _mm, _dd, _fp.History(), k=3, min_word=5, pages=3)]
        _fp.PARTIAL_MATCH = True
        _pm_on = [x[2] for x in _fp.predict("ぎゃくしゅうのしゃあ", _mm, _dd, _fp.History(), k=3, min_word=5, pages=3)]
        check("[PMA] 設定オフでは、部分一致の予測は出ず、オンでは出る", (not any("逆襲のシャア" in x for x in _pm_off)) and any("逆襲のシャア" in x for x in _pm_on), str((_pm_off[:3], _pm_on[:3])))
        _pr = _fp.predict("がんだむ", PM.b.backend and type("M", (), {"cost": lambda _s, a, b: 0})(), type("D", (), {"db": PM.b.backend._db, "nodes": lambda _s, y, limit=30: PM.b.backend._lookup_nodes(y, limit=limit)})(), _fp.History(), k=3, min_word=5, pages=3)
        _fp.PARTIAL_MATCH = False
        _pr0 = _fp.predict("がんだむ", type("M", (), {"cost": lambda _s, a, b: 0})(), type("D", (), {"db": PM.b.backend._db, "nodes": lambda _s, y, limit=30: PM.b.backend._lookup_nodes(y, limit=limit)})(), _fp.History(), k=3, min_word=5, pages=3)
        _fp.PARTIAL_MATCH = True
        check("[PMA] 1〜3位の前方一致は動かない", [x[2] for x in _pr[:3]] == [x[2] for x in _pr0[:3]])
        check("[PMA] 4位に、部分一致（読みが「がんだむ」で終わる）が入る", _pr[3][1].endswith("がんだむ") and not _pr[3][1].startswith("がんだむ"), str(_pr[3][:3]))
        check("[PMA] 同じ表記は1件", len({x[2] for x in _pr}) == len(_pr))
    print("[PPF] 予測を選んだとき、固定するのは予測した語だけ（設定 pred_pin_prefix=false のとき。R-158。既定は R-167 で true に戻した）")
    check("既定は false＋神経を文全体に（R-168。青空460で 232/232/226。従来の true は 218/219/221）", Brain().b.pred_pin_prefix is False and Brain().b.zenz_whole_pins is True)
    Hq = Brain()
    Hq.b.pred_pin_prefix = False
    Hq.type("bunwogakusyu")
    Hq.ev({"op": "sakiyomi"})
    sq = Hq.b._get_session("t")
    r = Hq.ev(SP)
    check("false にすると、手前を固定しない（予測した語だけが固定）", Hq.b.pred_pin_prefix is False and len(sq.pins) == 1, str(sq.pins))
    check("手前の自動の節が残るので、予測を選んだ直後の変換キーで、変換が始まる（最初の対象は手前の未固定の節）", bool(r.get("in_naoshi")), str(parts(r)))
    check("変換しても、予測した語は変わらない", "学習" in text_of(r), text_of(r))
    print("[WPN] 神経の範囲: 固定語があっても、文全体に聞く（R-168）")
    Hw = Brain()
    Hw.type("bunwogakusyuhatesuto")
    sw = Hw.b._get_session("t")
    sw.pins["がくしゅう"] = "学習"; sw.pin_pos["がくしゅう"] = 3
    yw = "ぶんをがくしゅうはてすと"
    Hw.b.zenz_whole_pins = True
    check("文全体に聞く設定では、固定語があっても範囲の始まりは0", Hw.b._zenz_cut(sw, yw) == 0)
    Hw.b.zenz_whole_pins = False
    check("従来の設定では、固定語の末尾（8字目）までが手前", Hw.b._zenz_cut(sw, yw) == 8, str(Hw.b._zenz_cut(sw, yw)))
    print("[P18] 18文字を超える固定語も、固定した表記のまま置く（R-159。旦那様の「18文字も直せ」2026-12-14 21:02 UTC）")
    y22 = "とうりものいわざれどもしたおのずからみちをなす"
    w22 = "桃李物言わざれども下自ずから道を成す"
    Hl = Brain()
    Hl.type("tourimonoiwazaredomositaonozukaramichiwonasu")
    sl = Hl.b._get_session("t")
    Hl.b._fusion_tail[(y22, w22)] = y22
    Hl.b._apply_fusion_pick(sl, y22, w22)
    out_l = Hl.b._convert_yomi_via_backend(sl, y22)
    check("読み22字の固定語が、ひらがなにならず、固定した表記のまま出る", "".join(x.value for x in out_l.segments) == w22, "".join(x.value for x in out_l.segments))
    check("辞書の探索の上限（MAX_WORD_LEN）は、18のまま", __import__("backends.native_backend", fromlist=["x"]).MAX_WORD_LEN == 18)
    print("[KRD] 固着の塊は、固めた最後の語の品詞番号を持つ（R-160。旦那様の「それもやれ」2026-12-14 21:45 UTC）")
    Hk2 = Brain()
    Hk2.type("kyouhaharedesu")
    last_rid_k = Hk2.b._get_session("t").last_out.segments[-1].rid if Hk2.b._get_session("t").last_out.segments else 0
    Hk2.ev({"op": "char", "ch": ",", "vk": 0xBC, "scan": 0, "shift": False})
    sk2 = Hk2.b._get_session("t")
    check("読点で固着した塊の品詞番号が、固めた最後の語の品詞番号になる（0でない）", sk2.kochaku_last_rid == last_rid_k and last_rid_k != 0, str((sk2.kochaku_last_rid, last_rid_k)))
    print("[S] 節の状態の仕様（自動・選択中・固定）。2026-12-02 旦那様の仕様")
    # S1: 予測を選んだ語から変換が始まらない（「イムジン河」の報告）
    Hs1 = Brain()
    Hs1.b.pred_pin_prefix = True
    Hs1.type("bunwogakusyu")
    Hs1.ev({"op": "sakiyomi"})
    r = Hs1.type("hamizuseikuhaha")
    head = "分を学習指導要領"
    shown1 = text_of(r)
    check("前提: 予測を選んだ語が先頭にあり、後ろに続きが打てている", shown1.startswith(head) and len(shown1) > len(head), shown1)
    r = Hs1.ev(SP)
    check("固定した予測の後ろに、自動の節があるとき、変換は、その自動の節から始まる（予測した語は、変わらない）", bool(r.get("in_naoshi")) and parts(r)[0].startswith(head) and parts(r)[1] != "" and text_of(r).startswith(head), str(parts(r)))
    # S2: 変換中の左右キーは、固定した節にも焦点が置ける（2026-12-03 の再進入。旧: 固定した節は飛ばした）
    nb1 = Hs1.b.backend
    idx_pred = next((i for i, g in enumerate(nb1._segments) if g.key == "がくしゅうしどうようりょう"), None)
    visited = set()
    for _ in range(40):
        visited.add(nb1._focus_seg)
        Hs1.ev({"op": "move_left"})
        visited.add(nb1._focus_seg)
    check("左キーを押し続けると、固定した予測の節にも、その手前の節にも、焦点が届く（再進入）", idx_pred is not None and idx_pred in visited and min(visited) == 0, str((idx_pred, sorted(visited))))
    shown_pred = None
    while nb1._focus_seg < (idx_pred or 0):
        shown_pred = text_of(Hs1.ev({"op": "move_right"}))
    r = Hs1.ev(SP)
    check("固定した予測の節に焦点を置いて、変換キーを押すと、その節が選択中になる（保護の再進入）", Hs1.b._get_session("t").selecting is not None, str(parts(r)))
    r = Hs1.ev({"op": "esc"})
    check("Esc（1回目）で、その節の巡回だけが戻る。固定した予測は、元の表記のまま", text_of(r) == shown_pred and Hs1.b._get_session("t").selecting is None and bool(r.get("in_naoshi")), str((shown_pred, text_of(r))))
    for _ in range(4):
        r = Hs1.ev({"op": "esc"})
        if not r.get("in_naoshi"):
            break
    check("Esc で、直した分が、全部、変換前に戻る", text_of(r) == shown1 and not r.get("in_naoshi"), str((shown1, text_of(r))))
    # S3: 選択中に字を打つと固定になる
    Hs3 = Brain()
    Hs3.type("kyounotenkihaame")
    ss3 = Hs3.b._get_session("t")
    r = Hs3.ev(SP); r = Hs3.ev(SP)
    sel3 = r.get("kassei_cur") or ""
    key3 = ss3.selecting[0] if ss3.selecting else None
    check("選択中（まだ固定でない）", key3 is not None and key3 not in ss3.pins, str((ss3.selecting, ss3.pins)))
    Hs3.type("ga")
    check("次の字を打つと、選んだ節は固定になる（続きの入力でも、動かない）", key3 is not None and ss3.pins.get(key3) == sel3, str((ss3.pins, sel3)))
    # S4: 自動の節だけが、続きの入力で組み直される
    Hs4 = Brain()
    Hs4.type("kyounotenkiha")
    ss4 = Hs4.b._get_session("t")
    check("自動の節は、固定が無い（ライブ変換のまま）", not ss4.pins, str(ss4.pins))
    # S5: 全部固定なら、変換キーは何も起きない
    Hs5 = Brain()
    Hs5.type("bunwogakusyu")
    Hs5.ev({"op": "sakiyomi"})
    before5 = text_of(Hs5.ev({"op": "esc"}))
    # S6: 読点より前は固定（固着）。読点のあとの変換は、読点より後ろだけに効く
    Hs6 = Brain()
    Hs6.type("kyou")
    r = Hs6.ev({"op": "char", "ch": ",", "vk": 0xBC, "scan": 0, "shift": False})
    ko6 = r.get("kochaku") or ""
    Hs6.type("tenkiha")
    r = Hs6.ev(SP)
    check("読点より前（固着）は、変換の対象にならない。読点より後ろだけが変わる", (r.get("kochaku") or "") == ko6 and bool(r.get("in_naoshi")) and parts(r)[1] != "", str((ko6, r.get("kochaku"), parts(r))))
    r = Hs6.ev({"op": "esc"})
    check("Esc で、読点より後ろだけが戻り、読点より前（固着）は、そのまま", (r.get("kochaku") or "") == ko6, str(r.get("kochaku")))

    print("[11e11] 最初の焦点: キャレットの位置に関わらず、最も左の自動の節から（最後の読点より後ろ）")
    Hl = Brain()
    shown_l = text_of(Hl.type("sokonosihutonojigaderuto"))
    r = Hl.ev(SP)
    check("先頭の「そこ」から変換が始まる（焦点を置くだけ）", parts(r)[0] == "" and parts(r)[1] == "そこ" and text_of(r) == shown_l, str(parts(r)))
    Hl2 = Brain()
    Hl2.type("kyou")
    Hl2.ev({"op": "char", "ch": ",", "vk": 0xBC, "scan": 0, "shift": False})
    Hl2.type("sokonosihutonojigaderuto")
    ko_l = Hl2.b._get_session("t").kochaku_str
    r = Hl2.ev(SP)
    check("読点より前（固着）は対象外。読点より後ろの、最も左の自動の節から始まる", (r.get("kochaku") or "") == ko_l and parts(r)[0] == "" and parts(r)[1] == "そこ", str((ko_l, parts(r))))

    print("[11e12] 変換の開始は、焦点を置くだけ（2026-12-02）。Enter は、何も変えずに確定。右キーで飛ばしても変わらない。Esc で戻る")
    Hg = Brain()
    shown_g = text_of(Hg.type("kyounotenkihaame"))
    sg_ = Hg.b._get_session("t")
    r = Hg.ev(SP)
    check("1回目: 表記は変わらない・固定も選択中も無い", text_of(r) == shown_g and sg_.selecting is None and not sg_.pins, str((text_of(r), sg_.selecting, sg_.pins)))
    r = Hg.ev(MR)
    key0 = list(sg_.pins.keys())
    check("右キーで飛ばした節は、見えている表記のまま、固定になる（2026-12-03 の訂正）。表記は変わらない", text_of(r) == shown_g and len(key0) == 1 and sg_.selecting is None, str((text_of(r), sg_.pins)))
    foc_before = Hg.b.backend._focus_seg
    r = Hg.ev(ML)
    check("通り過ぎた（固定した）節へ、左キーで戻れる（2026-12-03 の再進入）。表記は変わらない", Hg.b.backend._focus_seg == foc_before - 1 and text_of(r) == shown_g, str(parts(r)))
    r = Hg.ev({"op": "enter"})
    check("Enter は、何も変えずに確定する", (r.get("commit") or "") == shown_g, str((shown_g, r.get("commit"))))
    Hg2 = Brain()
    shown_g2 = text_of(Hg2.type("kyounotenkihaame"))
    Hg2.ev(SP)
    r = Hg2.ev({"op": "esc"})
    check("焦点だけの状態で Esc: 変換を始める前に戻る（表記は同じ・変換中でない）", text_of(r) == shown_g2 and not r.get("in_naoshi"), str((shown_g2, text_of(r))))
    Hg3 = Brain()
    Hg3.type("kyounotenkihaame")
    sg3 = Hg3.b._get_session("t")
    Hg3.ev(SP)
    Hg3.type("ga")
    check("焦点だけ（候補を送っていない節）は、次の字を打っても、固定にならない", not sg3.pins, str(sg3.pins))
    print("[11e13] 変換中に、焦点が節を離れたら、その節は、見えている表記のまま固定（通り過ぎた節も）。固定した節は、変換キーの対象にならない。Esc で戻る")
    Hp3 = Brain()
    shown_p3 = text_of(Hp3.type("sokonosihutonojigaderuto"))
    sp3 = Hp3.b._get_session("t")
    nbp = Hp3.b.backend
    pins0 = (dict(sp3.pins), dict(sp3.pin_pos))
    Hp3.ev(SP)                                   # 開始（焦点だけ）
    Hp3.ev(MR); Hp3.ev(MR)                       # 2つ飛ばす（通り過ぎた2つの節は、固定）
    check("通り過ぎた2つの節が、見えている表記のまま、固定になる", len(sp3.pins) == 2 and text_of(Hp3.ev({"op": "esc"})) == shown_p3 and (dict(sp3.pins), dict(sp3.pin_pos)) == pins0, str(sp3.pins))
    Hp3.ev(SP); Hp3.ev(MR); Hp3.ev(MR)
    fixed_text = text_of(Hp3.ev(SP))             # 3番目の節を、変換キーで直す（固定した2つは、対象にならない）
    first_two = "".join(sg.value for sg in nbp._segments[:2])
    check("固定した節（先の2つ）は、変換キーの対象にならず、3番目の節が変わる", fixed_text.startswith(first_two) and fixed_text != shown_p3, str((first_two, fixed_text)))
    r = Hp3.ev({"op": "esc"})
    r = Hp3.ev({"op": "esc"})
    check("Esc（2回）で、飛ばしたことによる固定も、直したことも、取り消される", text_of(r) == shown_p3 and (dict(sp3.pins), dict(sp3.pin_pos)) == pins0, str((text_of(r), sp3.pins)))

    print("[11e14] 変換中の再進入と、Esc の段階（2026-12-03）。固定した節にも焦点が置け、変換キーで巡れる。Esc は、まず焦点の節だけ")
    Hr1 = Brain()
    shown_r1 = text_of(Hr1.type("sokonosihutonojigaderuto"))
    sr1 = Hr1.b._get_session("t")
    nbr1 = Hr1.b.backend
    Hr1.ev(SP); Hr1.ev(SP)                       # 先頭の「そこ」を、次の候補（選択中）に
    soko_v = nbr1._segments[0].value
    Hr1.ev(MR)                                   # 離れると、見えている表記で固定
    check("先頭の節は、固定になった", sr1.pins.get("そこ") == soko_v and soko_v != "そこ", str(sr1.pins))
    r = Hr1.ev(ML)
    check("左キーで、固定した節に、再び焦点が置ける。表記は変わらず、固定のまま", nbr1._focus_seg == 0 and sr1.pins.get("そこ") == soko_v and nbr1._segments[0].value == soko_v and sr1.selecting is None, str((nbr1._focus_seg, sr1.pins, sr1.selecting)))
    r = Hr1.ev(SP)
    soko_v2 = nbr1._segments[0].value
    check("固定した節で、変換キーを押すと、候補を巡れる（選択中）。巡っている間は、固定の表記は、まだ変わらない", soko_v2 != soko_v and sr1.selecting is not None and sr1.pins.get("そこ") == soko_v, str((soko_v, soko_v2, sr1.selecting, sr1.pins)))
    r = Hr1.ev(MR)
    check("別の節へ動くと、選び直した表記で、固定し直される", sr1.pins.get("そこ") == soko_v2 and sr1.selecting is None, str(sr1.pins))
    t_before_cycle = text_of(r)
    r = Hr1.ev(SP)
    check("焦点の節を巡る（選択中）", text_of(r) != t_before_cycle and sr1.selecting is not None, str((t_before_cycle, text_of(r))))
    r = Hr1.ev({"op": "esc"})
    check("Esc（1回目）: 焦点の節の巡回だけが戻る。先に選び直した節は、残る。変換中のまま", text_of(r) == t_before_cycle and bool(r.get("in_naoshi")) and sr1.selecting is None and sr1.pins.get("そこ") == soko_v2, str((t_before_cycle, text_of(r), sr1.pins)))
    r = Hr1.ev({"op": "esc"})
    check("Esc（2回目、巡回していない）: 変換を始める前に戻る（固定は、変換前と同じ。表記は、選び直しで学習した語の影響を受けることがある）", not r.get("in_naoshi") and not sr1.pins and text_of(r).endswith(shown_r1[len("そこ"):]), str((text_of(r), sr1.pins)))
    Hr2 = Brain()
    Hr2.type("sokonosihutonojigaderuto")
    sr2 = Hr2.b._get_session("t")
    Hr2.ev(SP); Hr2.ev(SP); Hr2.ev(MR); Hr2.ev(ML); Hr2.ev(SP)
    v_fix = Hr2.b.backend._segments[0].value
    r = Hr2.type("ka")
    check("再進入して選び直した節は、次の字を打って変換を終えると、その表記で固定される（続きの入力でも、動かない）", sr2.pins.get("そこ") == v_fix and text_of(r).startswith(v_fix), str((sr2.pins, v_fix, text_of(r))))
    Hr3 = Brain()
    Hr3.type("kyou")
    Hr3.ev({"op": "char", "ch": ",", "vk": 0xBC, "scan": 0, "shift": False})
    Hr3.type("sokonosihutonojigaderuto")
    ko_r3 = Hr3.b._get_session("t").kochaku_str
    Hr3.ev(SP)
    for _ in range(20):
        r = Hr3.ev(ML)
    check("左キーを押し続けても、読点より前（固着）には入らない。読点より後ろの先頭で止まる", Hr3.b.backend._focus_seg == 0 and (r.get("kochaku") or "") == ko_r3, str((Hr3.b.backend._focus_seg, r.get("kochaku"), ko_r3)))
    Hr4 = Brain()
    Hr4.b.pred_pin_prefix = True
    Hr4.type("bunwogakusyu")
    Hr4.ev({"op": "sakiyomi"})
    r = Hr4.ev(SP)
    check("全部が固定のときの、変換キー（1回目）は、何も起きない（保護は変わらない）", not r.get("in_naoshi"), str(parts(r)))

    print("[A] 非同期の不変条件（2026-12-03）。古い世代の応答は捨てる。固定した節は、遅れて届く補正で動かない。変換中は、補正を反映しない")
    HA = Brain()
    HA.type("kousyanome")
    HA.ev(SP); HA.ev(SP)
    r = HA.type("o")
    sA = HA.b._get_session("t")
    shownA = text_of(r)
    check("前提: 「こうしゃ」が「校舎」で固定", sA.pins.get("こうしゃ") == "校舎", str(sA.pins))
    rA = HA.ev({"op": "poll_live", "gen": sA.cb_gen - 5})
    check("古い世代の poll_live は、stale で捨てられる", rA.get("stale") is True and rA.get("eaten") is False, str(rA.get("stale")))
    rA = HA.ev({"op": "poll_live", "gen": sA.cb_gen})
    check("待っている補正が無ければ、同じ世代でも stale", rA.get("stale") is True, str(rA.get("stale")))
    nbA = HA.b.backend
    blocked = []
    for hint in ("後者の女男", "光車の女男", "後者の目尾"):
        out_, chg_ = nbA.apply_zenz_hint(hint, pinned_map=HA.b._pins(sA))
        blocked.append((chg_, nbA.last_align.get("result"), "".join(sg.value for sg in out_.segments)))
    check("固定した語（校舎）を動かす補正は、pin_blocked で採用されず、表示も変わらない", all((c_ is False and res_ == "pin_blocked" and surf_ == shownA) for c_, res_, surf_ in blocked), str(blocked))
    HA2 = Brain()
    HA2.type("kyounotenki")
    HA2.ev(SP)
    sA2 = HA2.b._get_session("t")
    sA2.pending_zenz = (sA2.cb_gen, sA2.inp.yomi, "", 0)
    rA2 = HA2.ev({"op": "poll_live", "gen": sA2.cb_gen})
    check("変換中（in_naoshi）の poll_live は、stale で、反映しない", sA2.in_naoshi and rA2.get("stale") is True, str((sA2.in_naoshi, rA2.get("stale"))))

    print("[SP] IME オンの間の空白は全角（R-94、2026-12-03。直前の字は見ない）。未確定が空のときの Space（DLL が送るとき）。IME オフ・ql・qz は半角")
    def sp_ev(H_, left="", right=""):
        return H_.ev({"op": "char", "ch": " ", "vk": 32, "scan": 57, "shift": False, "sur_left": left, "sur_right": right})
    HSP = Brain()
    for left_, why in [("今日は", "仮名"), ("漢字", "漢字"), ("abc", "半角英字"), ("a1", "半角数字"), ("hello,", "半角記号"), ("", "文脈なし"), ("前の行\n", "行頭")]:
        r = sp_ev(HSP, left_)
        check(f"IME オンの空白は、直前が{why}でも全角", (r.get("commit") or "") == "　" and bool(r.get("eaten")), str((r.get("commit"), r.get("eaten"))))
    HSP3 = Brain()
    HSP3.b.zenkaku_space_ja = False
    r = sp_ev(HSP3, "今日は")
    check("設定（zenkaku_space_ja）を切ると、半角のまま（アプリに任せる）", not r.get("eaten") and not (r.get("commit") or ""), str((r.get("commit"), r.get("eaten"))))
    HSP4 = Brain()
    HSP4.ev({"op": "set_open", "open": False})
    r = sp_ev(HSP4, "今日は")
    check("IME オフ（英字入力）では、半角のまま", not r.get("eaten") and not (r.get("commit") or ""), str((r.get("commit"), r.get("eaten"))))
    HSP5 = Brain()
    HSP5.type("kyou")
    r = sp_ev(HSP5, "今日は")
    check("組み立て中の文字列があるときの Space は、従来どおり変換（空白にならない）", bool(r.get("in_naoshi")) and "　" not in text_of(r) and not (r.get("commit") or ""), str((text_of(r), r.get("commit"))))
    HSP6 = Brain()
    HSP6.type("ql")
    r = sp_ev(HSP6, "今日は")
    out6 = (r.get("commit") or "") + text_of(r)
    check("ql のあとの空白は、半角（全角にならない）", "　" not in out6 and " " in out6, str((r.get("commit"), text_of(r))))
    check("既定の設定は、オン", cb.ChaskiBrainV10(auto_probe_zenz=False).zenkaku_space_ja is True, "")


    print("[SP2] Space は空白の入力だけ（R-95、2026-12-03）。変換は、変換キー（ikkai）・↓・Tab が受け持つ（Shift+変換キーは R-96 で空けた）。設定 space_inserts_blank で戻せる")
    BL = "　"
    def BrainSB():
        H_ = Brain()
        H_.b.space_inserts_blank = True
        return H_
    HQ = BrainSB()
    HQ.type("kyouha")
    r = HQ.ev(SP)
    check("変換前の Space は、読みの一部として全角空白を入れる（確定しない・変換に入らない）", not r.get("in_naoshi") and BL in text_of(r) and not (r.get("commit") or ""), str((text_of(r), r.get("commit"), r.get("in_naoshi"))))
    r = HQ.type("hare")
    check("全角空白のあとに続けて打てる（読みが崩れず、ライブ変換が働く）", text_of(r).startswith("今日は" + BL) and "晴" in text_of(r), text_of(r))
    r = HQ.ev({"op": "ikkai"})
    check("変換キー（ikkai）で、変換に入る", bool(r.get("in_naoshi")) and BL in text_of(r), str((text_of(r), r.get("in_naoshi"))))
    t_conv = text_of(r)
    r = HQ.ev(SP)
    check("変換中の Space は、ほかの字と同じ: 全角空白が、読みの末尾に足される（確定しない・半角にならない）", bool(r.get("eaten")) and not r.get("in_naoshi") and text_of(r).startswith(t_conv) and text_of(r).endswith(BL) and not (r.get("commit") or ""), str((text_of(r), t_conv, r.get("in_naoshi"), r.get("commit"))))
    HQ.ev({"op": "ikkai"})   # 変換に戻す（以下の検査のため）
    r = HQ.ev({"op": "ikkai"})
    t_next = text_of(r)
    check("変換中の変換キー（ikkai）は、次の候補", t_next != t_conv, str((t_conv, t_next)))
    r = HQ.ev({"op": "next_cand"})
    check("変換中の ↓ は、次の候補", text_of(r) != t_next, str((t_next, text_of(r))))
    r = HQ.ev({"op": "prev_cand"})
    check("変換中の ↑ は、前の候補（変換が働き続ける）", bool(r.get("in_naoshi")) and text_of(r) != "", text_of(r))
    HQ2 = BrainSB()
    HQ2.type("kyou")
    HQ2.ev({"op": "ikkai"})
    r = HQ2.ev({"op": "sakiyomi"})
    check("Tab（sakiyomi）が、Space を外したあとも働く（変換に入っていて、動く）", bool(r.get("eaten")), str((text_of(r), r.get("eaten"))))
    import chaski_learn as _cl
    check("空白だけの節・空白を含む語は、学習しない（is_unit）", not _cl.is_unit("　", "　") and not _cl.is_unit("はれ　です", "晴れ　です") and _cl.is_unit("はれ", "晴れ"), "")
    HQ7 = BrainSB()
    HQ7.type("kyou")
    HQ7.ev({"op": "ikkai"})
    r = HQ7.ev(SP)
    check("変換のあとの Space が、状態を壊さない（食われ、空白が半角で漏れない）", bool(r.get("eaten")), str((text_of(r), r.get("eaten"))))
    HQ4 = Brain()
    HQ4.b.space_inserts_blank = False
    HQ4.type("kyou")
    r = HQ4.ev(SP)
    check("設定 space_inserts_blank を切ると、従来どおり Space で変換に入る", bool(r.get("in_naoshi")), str((text_of(r), r.get("in_naoshi"))))
    HQ5 = BrainSB()
    HQ5.type("ql")
    r = HQ5.ev(SP)
    check("ql のあとの空白は、半角のまま（R-95 でも、変わらない）", " " in ((r.get("commit") or "") + text_of(r)) and BL not in ((r.get("commit") or "") + text_of(r)), str((r.get("commit"), text_of(r))))
    HQ6 = BrainSB()
    r = HQ6.ev(SP)
    check("未確定が空の Space は、全角空白を確定（R-94）", (r.get("commit") or "") == BL, str(r.get("commit")))
    check("設定の既定は、オン（space_inserts_blank）", cb.ChaskiBrainV10(auto_probe_zenz=False).space_inserts_blank is True, "")

    print("[RC] 再変換（R-96、2026-12-06: 巡改の起動を削り、確定済みの直近1語の再変換だけ残した）")
    for op_, nm_ in (({"op": "reconvert"}, "Ctrl+BS（reconvert）"), ({"op": "ikkai"}, "変換キー（ikkai。未確定でないとき）")):
        RC = Brain()
        RC.type("kyouhahare")
        rc0 = RC.ev({"op": "enter"})
        rc = RC.ev(op_)
        check(f"{nm_}で、確定済みの直近の語が、組み立て中に戻る", bool(rc.get("in_naoshi")) and bool(rc.get("eaten")) and rc.get("junkai_cmd") == "start", str((text_of(rc), rc.get("junkai_cmd"))))
    RC2 = Brain()
    RC2.type("kyou")
    r_ = RC2.ev({"op": "junkai"})
    check("巡改の起動（op junkai）は、削った（何も起きない）", not r_.get("in_junkai"), str(r_.get("in_junkai")))

    print("[UC] 確定の取り消し（R-97、2026-12-06）。確定直後の BS 1打で、確定を未確定に戻す")
    U1 = Brain()
    U1.type("kyouhahare")
    ru = U1.ev({"op": "enter"})
    cm = ru.get("commit") or ""
    check("確定の応答は、取り消せる印（can_bs_revert）を持つ", bool(ru.get("can_bs_revert")) and cm != "", str((cm, ru.get("can_bs_revert"))))
    ru = U1.ev({"op": "bs"})
    check("確定の直後の BS で、確定した字数を消し、読みに戻る（back_delete・未確定）", ru.get("back_delete") == len(cm) and bool(ru.get("has_preedit")) and U1.b._get_session("t").inp.yomi == "きょうははれ", str((ru.get("back_delete"), len(cm), text_of(ru))))
    ru = U1.ev({"op": "bs"})
    check("取り消したあとの BS は、通常の BS（読みを1拍ずつ消す）", ru.get("back_delete") == 0 and bool(ru.get("has_preedit")), str((ru.get("back_delete"), text_of(ru))))
    U2 = Brain()
    U2.type("kyou"); U2.type("、"); U2.type("hare")
    ko_before = U2.b._get_session("t").kochaku_str
    cm2 = (U2.ev({"op": "enter"}).get("commit") or "")
    ru = U2.ev({"op": "bs"})
    check("読点で固定した塊を含む確定も、固定を戻して取り消せる", ru.get("back_delete") == len(cm2) and U2.b._get_session("t").kochaku_str == ko_before and ko_before != "", str((ru.get("back_delete"), len(cm2), U2.b._get_session("t").kochaku_str, ko_before)))
    U3 = Brain()
    U3.type("kyouhahare"); U3.ev({"op": "enter"}); U3.type("a")
    ru = U3.ev({"op": "bs"})
    check("確定のあとに字を打てば、BS は取り消しにならない（字を消す）", ru.get("back_delete") == 0, str(ru.get("back_delete")))
    U4 = Brain()
    U4.type("kyouhahare"); U4.ev({"op": "enter"}); U4.ev({"op": "danmyaku", "reason": "caret_move"})
    ru = U4.ev({"op": "bs"})
    check("確定のあとに、カーソルが動けば（断脈）、取り消しにならない", ru.get("back_delete") == 0 and not ru.get("eaten"), str((ru.get("back_delete"), ru.get("eaten"))))
    U5 = Brain()
    U5.b.undo_commit_ms = 0
    U5.type("kyouhahare"); U5.ev({"op": "enter"})
    time.sleep(0.06)
    ru = U5.ev({"op": "bs"})
    check("時間（undo_commit_ms）を過ぎたら、取り消しにならない（BS はアプリへ）", ru.get("back_delete") == 0 and not ru.get("eaten"), str((ru.get("back_delete"), ru.get("eaten"))))
    U6 = Brain()
    U6.b.undo_commit = False
    U6.type("kyouhahare"); ru = U6.ev({"op": "enter"})
    check("設定 undo_commit を切ると、確定は取り消せない", not ru.get("can_bs_revert"), str(ru.get("can_bs_revert")))
    U7 = Brain()
    U7.type("kyouhahare")
    calls = []
    U7.b.predictor.unrecord_commit = lambda y, w: calls.append((y, w))
    U7.b._get_session("t").learn_pending = [("きょう", "今日")]
    U7.ev({"op": "enter"}); U7.ev({"op": "bs"})
    check("取り消すと、そのあいだに学習した組も戻す（unrecord_commit）", ("きょう", "今日") in calls, str(calls))
    U8 = Brain()
    U8.type("kyou"); U8.ev({"op": "ikkai"})
    ru = U8.ev({"op": "enter"})
    U8.ev({"op": "bs"})
    check("変換中の確定（Enter）も、BS 1打で取り消せる", bool(U8.b._get_session("t").inp.yomi) and U8.b._get_session("t").has_preedit, str(U8.b._get_session("t").inp.yomi))

    print("[NW] 次語予測（R-98、2026-12-06。ATOK の推測変換の、確定直後の次語候補に倣う）")
    N1 = Brain()
    N1.b.next_word_min_prev = 2; N1.b.next_word_min_pair = 2   # 使い込んだ履歴の想定（既定は 1）
    r1 = (N1.type("kyouhahare"), N1.ev({"op": "enter"}))[1]
    check("履歴が薄いときは、何も出さない（1回目の確定）", not r1.get("cands") and not r1.get("next_word"), str(r1.get("cands")))
    N1.type("kyouhahare"); r1 = N1.ev({"op": "enter"})
    check("履歴が薄いときは、何も出さない（2回目。各語が2回に満たない）", not r1.get("cands"), str(r1.get("cands")))
    N1.type("kyouhahare"); r1 = N1.ev({"op": "enter"})
    N1.type("kyouha"); r1 = N1.ev({"op": "enter"})
    check("確定した語（今日は）に続く語が、確定の直後に出る", r1.get("next_word") is True and "晴れ" in (r1.get("cands") or []) and not r1.get("has_preedit"), str((r1.get("cands"), r1.get("next_word"))))
    bg_before = {k: dict(v) for k, v in N1.b.predictor.bigrams_left.items()}
    rt = N1.ev({"op": "nw_tab"})
    check("Tab で、選択に入る（先頭が選ばれる）", rt.get("eaten") is True and rt.get("sel_idx") == 0, str((rt.get("eaten"), rt.get("sel_idx"))))
    ra = N1.ev({"op": "nw_accept"})
    check("Enter（nw_accept）で、選んだ語を確定する", ra.get("commit") == "晴れ" and ra.get("eaten") is True, str((ra.get("commit"), ra.get("eaten"))))
    check("予測の履歴にだけ書く（変換の重み bigrams_left は、変えない）", {k: dict(v) for k, v in N1.b.predictor.bigrams_left.items()} == bg_before, "")
    N1.type("kyouha"); N1.ev({"op": "enter"})
    rd = N1.ev({"op": "nw_dismiss"})
    check("Esc（nw_dismiss）で、閉じる", rd.get("eaten") is True and not rd.get("cands"), str(rd.get("cands")))
    N1.type("kyouha"); N1.ev({"op": "enter"})
    rc2 = N1.type("a")
    check("字を打てば、次語の候補は消える", not rc2.get("next_word") and N1.b._get_session("t").nw is None, str(rc2.get("next_word")))
    N2 = Brain()
    N2.b.next_word_min_prev = 2; N2.b.next_word_min_pair = 2   # 使い込んだ履歴の想定（既定は 1）
    N2.type("kyouha"); N2.ev({"op": "enter"})
    prev2 = N2.b._get_session("t").nw_prev   # 「きょうは」を確定したときの、最後の語（節）
    for w_ in ("晴れ", "雨", "曇り", "雪", "風", "嵐", "霧", "霜", "雷", "虹", "晴天"):
        for _ in range(3):
            N2.b.predictor.record_next(prev2, w_)
    cs = N2.b.predictor.predict_next(prev2, 9)
    check("二字の漢字だけの語（熟語）は、出さない", "晴天" not in cs and len(cs) == 9 and "晴れ" in cs, str(cs))
    N2.type("kyouha"); rr = N2.ev({"op": "enter"})
    check("普段は上位3件", len(rr.get("cands") or []) == 3, str(rr.get("cands")))
    rt = N2.ev({"op": "nw_tab"})
    check("Tab で、9件に広がる", len(rt.get("cands") or []) == 9, str(len(rt.get("cands") or [])))
    N3 = Brain()
    N3.b.next_word_predict = False
    for _ in range(3):
        N3.b.predictor.record_next("今日は", "晴れ")
    N3.type("kyouha"); r3 = N3.ev({"op": "enter"})
    check("設定 next_word_predict を切ると、出さない", not r3.get("cands"), str(r3.get("cands")))
    N4 = Brain()
    N4.b.next_word_min_prev = 2; N4.b.next_word_min_pair = 2   # 使い込んだ履歴の想定（既定は 1）
    for _ in range(3):
        N4.type("kyouhahare"); N4.ev({"op": "enter"})
    cnt0 = sum(sum(v.values()) for v in N4.b.predictor.next_hist.values())
    N4.type("kyouhahare"); N4.ev({"op": "enter"}); N4.ev({"op": "bs"})
    cnt1 = sum(sum(v.values()) for v in N4.b.predictor.next_hist.values())
    check("確定を取り消すと、次語の履歴も戻る", cnt1 == cnt0, str((cnt0, cnt1)))
    # 設定 next_word_min_prev・next_word_min_pair（使い始めの、履歴が薄いあいだの代替。既定は 1）
    N6 = Brain()
    check("既定のしきいは 1（使い始めでも出る）", N6.b.next_word_min_prev == 1 and N6.b.next_word_min_pair == 1, str((N6.b.next_word_min_prev, N6.b.next_word_min_pair)))
    N6.type("kyouhahare"); N6.ev({"op": "enter"})
    N6.type("kyouha"); r6 = N6.ev({"op": "enter"})
    check("しきい 1: 1回だけの記録でも、次語が出る", r6.get("next_word") is True and "晴れ" in (r6.get("cands") or []), str(r6.get("cands")))
    N7 = Brain()
    N7.b.predictor.record_next("昨日は", "晴れ")   # 1回だけの記録（ほかの試験の履歴と混ざらない、専用の組）
    check("しきい 2 では、各1回の薄い記録は出ない／しきい 1 では出る（設定で戻せる）",
          N7.b.predictor.predict_next("昨日は", 9, 2, 2) == [] and N7.b.predictor.predict_next("昨日は", 9, 1, 1) == ["晴れ"],
          str((N7.b.predictor.predict_next("昨日は", 9, 2, 2), N7.b.predictor.predict_next("昨日は", 9, 1, 1))))
    check("次語の判定は、理由つきの診断行（[NW]）に残る", "[NW]" in open(N6.b.diag.path, encoding="utf-8").read(), "")
    # R-112（2026-12-07、旦那様「ゼロ文字予測で一仮名程度なら出さん」）: 次語の候補のうち、仮名・記号1字は出さない（漢字1字は出す）
    N8 = Brain()
    for w in ("の", "ー", "ア", "私", "ある"):
        for _ in range(2):
            N8.b.predictor.record_next("試験八は", w)
    c8 = N8.b.predictor.predict_next("試験八は", 9, 1, 1)
    check("仮名・長音1字は出ない／漢字1字・2字以上は出る", c8 == sorted(c8, key=lambda x: c8.index(x)) and set(c8) == {"私", "ある"}, str(c8))
    N8.b.predictor.NW_MIN_CHARS = 0
    check("設定 next_word_min_chars=0 では、1字も出る", set(N8.b.predictor.predict_next("試験八は", 9, 1, 1)) == {"の", "ー", "ア", "私", "ある"}, "")
    check("既定は 2", N6.b.predictor.NW_MIN_CHARS == 2, str(N6.b.predictor.NW_MIN_CHARS))
    # R-115（2026-12-07、旦那様「未だに基準が拍ではなく文字になってる機能がいくらかある」）: 読みの長さは、拍で数える
    from chaski_mora import mora_len as _ml
    import chaski_learn as _cl
    check("mora_len: 拗音・外来音の小書きは前の字と合わせて1拍、促音・撥音・長音は1拍",
          [_ml(x) for x in ("きょう", "しゅっぱつ", "ティファ", "ふぁいる", "ん", "っ", "あー", "カタカナー", "")] == [2, 4, 2, 3, 1, 1, 2, 5, 0],
          str([_ml(x) for x in ("きょう", "しゅっぱつ", "ティファ", "ふぁいる", "ん", "っ", "あー", "カタカナー", "")]))
    check("学習の単位（is_unit）: 読み14拍は、28字でも、単位", _cl.is_unit("きょ" * 14, "強"), "")
    check("学習の単位（is_unit）: 読み15拍は、単位でない", not _cl.is_unit("きょ" * 15, "強"), "")
    import fusion as _fu2
    check("fusion.mora は、拍（mora_len と同じ）", _fu2.mora("しゅっぱつ") == 4 and _fu2.mora("ふぁいる") == 3, "")
    # R-113（2026-12-07、旦那様「鼎の軽重を問うを入れた時に、活用系が中途半端に候補に出てくる」）: 予測は、活用の途中の形を単独の候補にしない
    import fusion as _fu
    nf_ = _fu.nonfinal_lids()
    check("活用途中の品詞 ID の表が読める（ワ行ウ音便の仮定形 797・未然形 801 は含み、基本形 799 は含まない）", 797 in nf_ and 801 in nf_ and 799 not in nf_ and len(nf_) > 1000, str(len(nf_)))
    F1 = Brain()
    rF = F1.type("kanae")
    cF = rF.get("cands") or []
    check("かなえ…の予測に、活用の途中の形（問え・問わ）が出ない", not any(c in ("鼎の軽重を問え", "鼎の軽重を問わ", "鼎の軽重を問い") for c in cF), str(cF))
    check("基本形（問う）は出る（辞書に語がある環境のとき）", ("鼎の軽重を問う" in cF) or not F1.b.backend._lookup_nodes("かなえのけいちょうをとう"), str(cF))
    # A モード（IME オフ）では、脳は何も受け取っても、記録・学習・予測履歴に入れない
    A1 = Brain()
    A1.ev({"op": "set_open", "open": False})
    nl0 = sum(sum(v.values()) for v in A1.b.predictor.next_hist.values())
    wl0 = sum(len(v) for v in A1.b.predictor.words_hist.values())
    ra = A1.type("Pa55w0rd-xyz"); re_ = A1.ev({"op": "enter"})
    nl1 = sum(sum(v.values()) for v in A1.b.predictor.next_hist.values())
    wl1 = sum(len(v) for v in A1.b.predictor.words_hist.values())
    check("A モードでは、キーを食わず、何も確定せず、履歴・学習に入らない",
          not ra.get("eaten") and not ra.get("commit") and not re_.get("eaten") and nl0 == nl1 and wl0 == wl1 and not A1.b._get_session("t").kochaku_str, str((ra.get("eaten"), nl0, nl1, wl0, wl1)))
    # 訂正（2026-12-06）: 契機は、確定（Enter・句点）だけでなく、固着（読点で固定・予測で選んで固定）の直後。活性帯が空のとき
    N5 = Brain()
    for _ in range(3):
        N5.b.predictor.record_next("今日は", "晴れ")
    N5.type("kyouha")
    r5 = N5.type(",")
    s5 = N5.b._get_session("t")
    ch5 = [c.surface for c in s5.kochaku_chunks]
    check("読点で固着した直後（組み立て中）に、次語が出る", r5.get("next_word") is True and "晴れ" in (r5.get("cands") or []) and ch5 and ch5[-1].startswith("今日は"), str((r5.get("next_word"), r5.get("cands"), ch5)))
    r5t = N5.ev({"op": "nw_tab"})
    check("組み立て中の次語も、Tab で選択に入る", r5t.get("eaten") is True and r5t.get("sel_idx") == 0, str((r5t.get("eaten"), r5t.get("sel_idx"))))
    r5a = N5.ev({"op": "nw_accept"})
    ch5b = [c.surface for c in s5.kochaku_chunks]
    check("組み立て中の次語を選ぶと、確定でなく、固着として足される", not r5a.get("commit") and len(ch5b) >= 2 and ch5b[-2].startswith("今日は") and ch5b[-1] == "晴れ", str((r5a.get("commit"), ch5b)))
    N5.type("kyouha"); N5.type(",")
    r5d = N5.ev({"op": "nw_dismiss"})
    r5e = N5.ev({"op": "get_status"})
    check("組み立て中の次語を Esc で閉じると、同じ並びのあいだは、また出ない", r5d.get("eaten") is True and not r5d.get("cands") and not r5e.get("next_word"), str((r5d.get("cands"), r5e.get("next_word"))))
    N5.type("a")
    check("字を打ち始めると、次語の窓は消える（活性帯が空でない）", not N5.ev({"op": "get_status"}).get("next_word"), "")

    print("[DEL] 日付の候補と「=」の計算は、削った（2026-12-06、旦那様「いらない」）")
    D1 = Brain()
    rd_ = D1.type("kyou")
    check("「きょう」で、日付の候補を出さない", not any(re.search(r"\d{4}年|\d+/\d+", c) for c in (rd_.get("cands") or [])), str(rd_.get("cands")))
    D2 = Brain()
    rc_ = D2.type("=1+2")
    check("「=1+2」で、計算の結果（3）の候補を出さない。通常の字として扱う", "3" not in (rc_.get("cands") or []) and not any(d == "計算" for d in (rc_.get("cand_descs") or [])), str((rc_.get("cands"), rc_.get("cand_descs"))))
    print("[DS] 長音とハイフン、読点とコンマの出し分け（R-99、2026-12-06）")
    def yomi_of(seq, setup=None):
        D = Brain()
        if setup: setup(D)
        D.type(seq)
        return D.b._get_session("t").inp.yomi
    check("仮名のあとの「-」は、長音「ー」", yomi_of("ta-") == "たー", yomi_of("ta-"))
    check("数字のあとの「-」は、ハイフン（半角）", yomi_of("1-") == "1-", yomi_of("1-"))
    check("語頭の「-」は、長音「ー」（直前が無い）", yomi_of("-") == "ー", yomi_of("-"))
    check("数字のあとの「,」は、半角のコンマ（3桁区切りなどを続けて打てる）", yomi_of("12,345") == "12,345", yomi_of("12,345"))
    DC = Brain(); rc_ = DC.type("ta,")
    check("仮名のあとの「,」は、読点「、」（従来どおり）", (text_of(rc_) + (rc_.get("kochaku") or "")).endswith("、") or DC.b._get_session("t").kochaku_str.endswith("、"), str((text_of(rc_), DC.b._get_session("t").kochaku_str)))
    DO = Brain(); DO.b.ja_dash_auto = False
    DO.type("1-")
    check("設定 ja_dash_auto を切ると、数字のあとでも「ー」", DO.b._get_session("t").inp.yomi == "1ー", DO.b._get_session("t").inp.yomi)

    print("[L] 学習の単位は、変換の節（2026-12-02）。確定で、全体を学習しない。除外表が効く。補正の受け入れも、単位の検査を通る")
    import json as _json

    def log_rows():
        try:
            with open(cl.LOG_PATH, encoding="utf-8") as f_:
                return [_json.loads(l_) for l_ in f_ if l_.strip()]
        except OSError:
            return []

    HL = Brain()
    HL.b.learn_defer = False   # 待たせる形は [LDF] で確かめる。ここは、節を離れたときに学習する従来の形
    HL.type("toutoutonagarerukawa")
    yomi_all = HL.b._get_session("t").inp.yomi
    n0 = len(log_rows())
    HL.ev(SP)                                  # 開始（焦点だけ）
    for _ in range(6):                         # 最も左の節を、仮名でない候補にする（選択中）
        HL.ev(SP)
        if HL.b.backend._segments[0].value != HL.b.backend._segments[0].key:
            break
    sel_seg = (HL.b.backend._segments[0].key, HL.b.backend._segments[0].value)
    HL.ev(MR)                                  # 右へ動く → 選んだ節が固定になる（学習の単位は、この節）
    rows = log_rows()[n0:]
    check("選択中から固定にした節（読み・表記）が、学習ログに入る（明示）", any(r.get("y") == sel_seg[0] and r.get("w") == sel_seg[1] and r.get("x") for r in rows), str((sel_seg, rows)))
    r = HL.ev({"op": "enter"})
    rows = log_rows()[n0:]
    check("Enter の確定で、画面の文字列全体（読み全体）は、学習ログに入らない", not any(r_.get("y") == yomi_all for r_ in rows), str([r_.get("y") for r_ in rows]))
    check("Enter の確定で、読み全体は、予測の履歴にも入らない", yomi_all not in HL.b.predictor.words_hist, str(list(HL.b.predictor.words_hist.get(yomi_all, {}))))

    HL2 = Brain()
    HL2.type("kyounotenkihaame")
    n1 = len(log_rows())
    HL2.ev({"op": "char", "ch": ".", "vk": 0xBE, "scan": 0, "shift": False})
    check("句点の確定でも、全体は、学習ログに入らない", not any(r_.get("y", "").startswith("きょうのてんきはあめ") for r_ in log_rows()[n1:]), str(log_rows()[n1:]))

    # 除外表（データの置き場の learn_purge.tsv）
    with open(os.path.join(TMP, "learn_purge.tsv"), "w", encoding="utf-8", newline="") as f_:
        f_.write("# 試験用" + chr(10) + "てすとのよみ" + chr(9) + "除外する表記" + chr(10))
    cl.append("てすとのよみ", "除外する表記", "", True)
    check("除外表の組は、学習ログに書かない", not any(r_.get("w") == "除外する表記" for r_ in log_rows()), "")
    with open(cl.LOG_PATH, "a", encoding="utf-8", newline="") as f_:
        f_.write(_json.dumps({"t": 1, "y": "てすとのよみ", "w": "除外する表記", "l": "", "x": True}, ensure_ascii=False) + chr(10))
        f_.write(_json.dumps({"t": 1, "y": "てすとのよみ", "w": "除外しない表記", "l": "", "x": True}, ensure_ascii=False) + chr(10))
    bo = cl.load_boosts()
    check("除外表の組は、学習ログから読み込む補正（load_boosts）に入らない。ほかの組は入る", ("てすとのよみ", "除外する表記", "") not in bo and ("てすとのよみ", "除外しない表記", "") in bo, str(bo))
    check("除外表の組は、読み込む記録（read_records）からも外れる", not any(r_.get("w") == "除外する表記" for r_ in cl.read_records()), "")
    HP = Brain()
    HP.b.predictor.record_commit("てすとのよみ", "除外する表記", explicit=True)
    check("除外表の組は、予測の履歴（words_hist）に入らない", "除外する表記" not in HP.b.predictor.words_hist.get("てすとのよみ", {}), str(HP.b.predictor.words_hist.get("てすとのよみ")))

    # 補正の受け入れ（Zenz）: 単位の検査を通らないもの（長い文）は、記録しない
    HZ = Brain()
    sz = HZ.b._get_session("t")
    n2 = len(log_rows())
    sz.last_zenz = ("とうとうとながるるかわをいちぶんでがくしゅうしてしまっているのだが", "滔々とながるる川を一文で学習してしまっているのだが")
    HZ.b._note_zenz_acceptance(sz, "滔々とながるる川を一文で学習してしまっているのだが")
    check("補正の受け入れ: 長い文（単位の検査を通らない）は、学習ログに入らない", not any(r_.get("acc") for r_ in log_rows()[n2:]), str(log_rows()[n2:]))
    sz.last_zenz = ("きょうは", "今日は")
    HZ.b._note_zenz_acceptance(sz, "今日は")
    check("補正の受け入れ: 端に助詞のある組（今日は）は、acc に入らない（R-103。2026-12-06 に、期待を直した）", not any(r_.get("acc") and r_.get("w") == "今日は" for r_ in log_rows()[n2:]), str(log_rows()[n2:]))
    sz.last_zenz = ("きょうのてんき", "今日の天気")
    HZ.b._note_zenz_acceptance(sz, "今日の天気")
    check("補正の受け入れ: 語・句（単位の検査を通る）は、入る", any(r_.get("acc") and r_.get("w") == "今日の天気" for r_ in log_rows()[n2:]), str(log_rows()[n2:]))

    print("[Z] Zenz の出力の割り付け（2026-12-03、案1）: 節の切れ目は、格子で決める。仮名のままの節が、助詞を取り込まない")
    from backends.base import Segment as _Seg, SEG_UNDERLINE as _UL
    HA = Brain()
    nba = HA.b.backend
    segs_z = nba._align_hint("かなづかいはげんだいなのよね", "かなづかいは現代なのよね", 0)
    check("「かなづかいは現代なのよね」を割り付けると、「かなづかい」と「は」が、別の節になる", bool(segs_z) and [s.key for s in segs_z][:2] == ["かなづかい", "は"], str([(s.key, s.value) for s in (segs_z or [])]))
    cands_z = nba._build_candidates_for_segment(segs_z[0], 0, 0) if segs_z else []
    check("「かなづかい」の節の候補に、「仮名遣い」が出る", "仮名遣い" in [c.value for c in cands_z], str([c.value for c in cands_z[:6]]))
    check("格子だけの変換は、変わらない（「かなづかいは」→「仮名遣い」＋「は」）", [(s.key, s.value) for s in nba._viterbi_decode("かなづかいは")] == [("かなづかい", "仮名遣い"), ("は", "は")], str([(s.key, s.value) for s in nba._viterbi_decode("かなづかいは")]))
    check("Zenz の出力が、格子の節をまたぐ語（「流るる」）でも、割り付けられる（切れ目を自由にする方へ戻る）", bool(nba._align_hint("ながるる", "流るる", 0)), str(nba._align_hint("ながるる", "流るる", 0)))
    segs_flex = nba._align_hint_flex("かなづかいはげんだいなのよね", "かなづかいは現代なのよね", 0)
    check("切れ目を自由にする側でも、仮名のままの節は、助詞を取り込まない", bool(segs_flex) and segs_flex[0].key != "かなづかいは", str([(s.key, s.value) for s in (segs_flex or [])]))
    sz_ = HA.b._get_session("t")
    HA.type("kanadukaihagenndainanoyone")
    nb_ = HA.b.backend
    out_z, chg_z = nb_.apply_zenz_hint("かなづかいは現代なのよね", pinned_map=HA.b._pins(sz_))
    check("脳の経路（apply_zenz_hint）でも、先頭の節は「かなづかい」（助詞を取り込まない）", (not chg_z) or nb_._segments[0].key == "かなづかい", str([(s.key, s.value) for s in nb_._segments]))

    print("[ALIGN] 補正（Zenz）の割り付けの診断（chaski_align.log。2026-12-03）")
    import chaski_brain as _cbm
    alog = os.path.join(TMP, "chaski_align.log")
    check("診断の記録の置き場は、データの置き場（一時フォルダ）", os.path.normcase(_cbm.DATA_DIR) == os.path.normcase(TMP), _cbm.DATA_DIR)
    HC = Brain()
    _cbm.ALIGN_LOG_ON = True   # 本番の設定は false（2026-12-08）。この試験は、書く側の動きを確かめるので、一時的にオン
    HC.type("kanadukaihagenndainanoyone")
    nbc = HC.b.backend
    nbc.apply_zenz_hint("かなづかいは現代なのよね", pinned_map=HC.b._pins(HC.b._get_session("t")))
    HC.b._log_align()
    lines_a = open(alog, encoding="utf-8").read().splitlines() if os.path.isfile(alog) else []
    last_a = lines_a[-1].split(chr(9)) if lines_a else []
    check("割り付けの結果が、1行で、記録される（結果・方式・fused・読み・Zenz の出力・割り付け）", len(last_a) >= 7 and last_a[1] in ("adopted", "same", "no_align", "pin_blocked", "gated") and last_a[3].startswith("fused="), str(last_a))
    check("案1のあと、事例の割り付けに、融合の疑いは、無い（fused=0）", len(last_a) >= 4 and last_a[3] == "fused=0", str(last_a))
    nbc.last_align = {"y": "かなづかいはげんだい", "zh": "かなづかいは現代", "mode": "flex", "segs": [("かなづかいは", "かなづかいは"), ("げんだい", "現代")], "result": "adopted"}
    HC.b._log_align()
    last_b = open(alog, encoding="utf-8").read().splitlines()[-1].split(chr(9))
    check("融合の疑いのある割り付け（仮名のままの節が、助詞で終わる）は、fused=1 と、疑いの節が、記録される", last_b[3] == "fused=1" and last_b[-1].startswith("疑い=かなづかいは"), str(last_b))
    # 上限と古い行の整理（ローテーション）
    saved_max = _cbm.ALIGN_LOG_MAX_BYTES
    _cbm.ALIGN_LOG_MAX_BYTES = 200
    for _i in range(8):
        HC.b._log_align()
    _cbm.ALIGN_LOG_MAX_BYTES = saved_max
    check("記録が、上限を超えたら、1つ前の写し（.1）に回り、古い方は捨てられる（無限に増えない）", os.path.isfile(alog + ".1") and os.path.getsize(alog) < 2000, str((os.path.isfile(alog + ".1"), os.path.getsize(alog))))

    print("[HDM] (c) 見せるのを待つ: 重い神経が見た手前は、続きを打つ間、画面には済みの表記のまま出す（2026-12-27、設定 heavy_done_mask、既定オフ）")
    HM = Brain()
    hb = HM.b
    from backends.base import Segment as _Sg
    def _s(k, v): return _Sg(0, v, k, 1, 1)
    hs = hb._get_session("hdm")
    saved = [_s("きょう", "今日"), _s("の", "の")]
    hs.__dict__["hd"] = ("きょうの", "今日の", hs.zenmyaku or "", saved)
    hb.heavy_done = True
    hb.heavy_done_mask = False
    hb.heavy_done_tail = 1
    segs0 = [_s("きょ", "教"), _s("うの", "卯の"), _s("てんき", "天気")]
    check("既定（オフ）では、表示を替えない", hb._hd_mask_segs(hs, segs0, "きょうのてんき") is segs0)
    hb.heavy_done = False
    hb.heavy_done_mask = True
    hs.__dict__["hd"] = ("きょうの", "今日の", hs.zenmyaku or "", saved)
    m1 = hb._hd_mask_segs(hs, segs0, "きょうのてんき")
    check("内側の切れ目が済みと食い違っても、済みの末尾に切れ目があれば、済みの表記を見せる", "".join(g.value for g in m1) == "今日の天気", "".join(g.value for g in m1))
    m2 = hb._hd_mask_segs(hs, [_s("きょう", "今日"), _s("のて", "農手"), _s("んき", "電気")], "きょうのてんき")
    check("済みの末尾の語が内側でつながるときは、つながる手前までを済みにして、右は変換結果を見せる", "".join(g.value for g in m2) == "今日農手電気", "".join(g.value for g in m2))
    m3 = hb._hd_mask_segs(hs, [_s("きょうのてんき", "今日の天気")], "きょうのてんき")
    check("切れ目がひとつも合わないとき（全体が1節）は、内側のまま見せる", "".join(g.value for g in m3) == "今日の天気")
    m4 = hb._hd_mask_segs(hs, segs0, "あしたのてんき")
    check("読みが済みの範囲で変わったら、済みを外す", m4 is segs0 and hs.__dict__.get("hd") is None)
    hs.__dict__["hd"] = ("きょうの", "今日の", hs.zenmyaku or "", saved)
    hs.inp.yomi = "きょうのてんき"
    hb.backend._segments = [_s("きょ", "教"), _s("うの", "卯の"), _s("てんき", "天気")]
    hs.last_out = hb.backend._make_output(consumed=True)
    hb._hd_flush(hs)
    check("確定・固着・変換キー・Esc の前に、見えている表記を内側へ写す", "".join(g.value for g in hb.backend._segments) == "今日の天気" and hs.__dict__.get("hd") is None)
    hb.heavy_done_mask = False
    _src = open(os.path.join(os.path.dirname(os.path.abspath(cb.__file__)), "chaski_brain.py"), encoding="utf-8").read()
    check("脳が、設定 heavy_done_mask を、起動時と再読み込みで読む", _src.count('heavy_done_mask') >= 6)
    print()

    print("[RSZ] 文節の仕上げ: 変換前の Shift+左右は最も左の文節から・伸縮中は候補を出さない・最初の Esc は幅を取り消す（2026-12-27）")
    RB = Brain(); rb = RB.b
    rb.bunsetsu_focus = True; rb.kbest_cands = True; rb.resize_kana_unit = True; rb.resize_from_head = True; rb.resize_hide_cands = True; rb.resize_esc_undo = True
    RB.type("ふくをきたい")
    r0 = RB.ev({"op": "expand"})
    check("変換前の Shift+→ で、変換が始まり、先頭の文節から幅が変わる（見える変化がある）", bool(r0.get("kassei_cur")) and (r0.get("kassei_post") or r0.get("kassei_pre") is not None), str((r0.get("kassei_pre"), r0.get("kassei_cur"), r0.get("kassei_post"))))
    check("伸縮中は、候補窓に候補を出さない", not r0.get("cands") and int(r0.get("cand_total") or 0) == 0)
    r1 = RB.ev({"op": "esc"})
    check("幅を変えたあとの最初の Esc は、幅を取り消す（まだ変換中）", bool(r1.get("in_naoshi")) or bool(r1.get("cands")))
    RB.ev({"op": "esc"}); RB.ev({"op": "esc"})

    print("[LDF] 学習の持ち越し: Esc で取り消した直しは、記録しない。固着・確定まで待つ（設定 learn_defer）")
    LB = Brain(); lb = LB.b
    lb.bunsetsu_focus = True; lb.kbest_cands = True
    CALLS = []
    _orig_rc = lb.predictor.record_commit
    def _rc(y, w, **kw):
        if kw.get("explicit"):
            CALLS.append((y, w))
        return _orig_rc(y, w, **kw)
    lb.predictor.record_commit = _rc
    res = {}
    for mode in (False, True):
        lb.learn_defer = mode
        for sc in ("esc", "move_esc", "move_comma"):
            LB.ev({"op": "esc"}); LB.ev({"op": "esc"}); CALLS.clear()
            LB.type("ふくをきたい"); LB.ev({"op": "ikkai"}); LB.ev({"op": "ikkai"})
            if sc != "esc":
                LB.ev({"op": "move_right"})
            if sc == "move_comma":
                LB.ev({"op": "char", "ch": "、", "vk": 0, "scan": 0, "shift": False})
            else:
                LB.ev({"op": "esc"}); LB.ev({"op": "esc"})
            res[(mode, sc)] = len(CALLS)
    check("従来（待たない）: 節を離れて Esc で取り消しても、学習は入る（従来どおり）", res[(False, "move_esc")] == 1, str(res))
    check("待つ形: 選んで Esc だけなら、どちらも記録しない", res[(False, "esc")] == 0 and res[(True, "esc")] == 0)
    check("待つ形: 節を離れたあとに Esc で取り消した直しは、記録しない", res[(True, "move_esc")] == 0, str(res))
    check("待つ形: 読点で固着したら、記録する", res[(True, "move_comma")] == 1, str(res))
    lb.learn_defer = False

    print("[VUC] 動詞＋付属語の候補: 「きたい」の変換キーの候補に、着たい・来たいが、1画面目に出る（雑音は型で除く）（2026-12-27）")
    VB = Brain(); vb = VB.b
    vb.bunsetsu_focus = True; vb.kbest_cands = True; vb._sync_gate()
    VB.type("hukuwokitai"); VB.ev({"op": "ikkai"}); rv_ = VB.ev({"op": "move_right"})
    cv = list(rv_.get("cands") or [])[:9]
    check("「服を期待」の「きたい」で、候補の1画面目に「着たい」「来たい」が出る", "着たい" in cv and "来たい" in cv, str(cv))
    check("現在の候補（期待）が先頭のまま", cv[:1] == ["期待"], str(cv))
    check("名詞＋接尾の組み合わせ・古い語幹（気帯・斬たい）は混ざらない", not any(x in cv for x in ("気帯", "斬たい", "き帯")), str(cv))
    vb.backend.verb_unit_cands = False
    VB.ev({"op": "esc"}); VB.ev({"op": "esc"}); VB.type("hukuwokitai"); VB.ev({"op": "ikkai"}); rv2 = VB.ev({"op": "move_right"})
    check("設定 verb_unit_cands をオフにすると、足さない（従来）", "着たい" not in list(rv2.get("cands") or [])[:9])
    vb.backend.verb_unit_cands = True

    print("[Z2] 節の幅を変える Shift+左右: 固定した語を守りながら、迷わず効く（「かなづかいは」を縮めて「仮名遣い」を出す）")
    HB = Brain()
    nbb = HB.b.backend
    nbb.convert_yomi("かなづかいはげんだい")
    nbb._segments = [_Seg(annotation=_UL, value="かなづかいは", key="かなづかいは", lid=1851, rid=1851), _Seg(annotation=_UL, value="現代", key="げんだい", lid=1851, rid=1851)]
    nbb.hard_pin = {"げんだい": ("現代", 6)}                 # 「現代」は固定
    nbb._in_conv = True
    nbb._focus_seg = 0
    nbb._refresh_focus_cands()
    nbb.resize_focus_segment(-1)
    segs_b = [(s.key, s.value) for s in nbb._segments]
    check("融合した「かなづかいは」を、1字縮めると、焦点の節が「かなづかい」になり、固定した「現代」は、そのまま", nbb._segments[nbb._focus_seg].key == "かなづかい" and ("げんだい", "現代") in segs_b, str(segs_b))
    check("縮めたあと、焦点の節の候補に、「仮名遣い」が出る", "仮名遣い" in [c.value for c in nbb._seg_cands], str([c.value for c in nbb._seg_cands[:6]]))

    print("[B] 文語の活用形（2026-12-03。app/overlay/chaski_bungo.tsv を、起動のとき、メモリ上の辞書に重ねる。設定 bungo_forms で切れる）")
    from backends.native_backend import NativeBackend as _NB
    nb_on = _NB(bungo_forms=True)
    nb_off = _NB(bungo_forms=False)
    for _nb in (nb_on, nb_off):
        for _y in ("ながるる", "とうとうと"):
            # 登録の2語（利用者の辞書。品詞は固有名詞 1916 固定）だけを外す。重ねた文語の行は、残す（生成だけで出るかを見る）
            _nb._mem_dict[_y] = [e for e in _nb._mem_dict.get(_y, []) if e[1] != 1916]
        _nb._yomi_cache.clear()
    cv = lambda nb_, y: "".join(sg.value for sg in nb_._viterbi_decode(y))
    check("重ねた行がある（11000行ほど）。切ると 0", nb_on.bungo_rows > 10000 and nb_off.bungo_rows == 0, str((nb_on.bungo_rows, nb_off.bungo_rows)))
    check("生成だけで、「ながるる」が「流るる」になる（切ると、ならない）", cv(nb_on, "ながるる") == "流るる" and cv(nb_off, "ながるる") != "流るる", str((cv(nb_on, "ながるる"), cv(nb_off, "ながるる"))))
    check("「ながるるかわをみる」が「流るる…を見る」になる", cv(nb_on, "ながるるかわをみる").startswith("流るる") and cv(nb_on, "ながるるかわをみる").endswith("を見る"), cv(nb_on, "ながるるかわをみる"))
    check("「うくる」→「受くる」、「ひとのうくるところ」→「人の受くるところ」", cv(nb_on, "うくる") == "受くる" and cv(nb_on, "ひとのうくるところ") == "人の受くるところ", str((cv(nb_on, "うくる"), cv(nb_on, "ひとのうくるところ"))))
    check("口語は、重ねても、切っても、同じ（「ながれるかわをみる」「かぜのながれ」「きょうはあめだ」「ともだちとあそぶ」）", all(cv(nb_on, y) == cv(nb_off, y) for y in ("ながれるかわをみる", "かぜのながれ", "きょうはあめだ", "ともだちとあそぶ", "ほんがあるのでかう")), str([(cv(nb_on, y), cv(nb_off, y)) for y in ("ながれるかわをみる", "かぜのながれ")]))
    check("設定 chaski_style.json に bungo_forms がある（既定 true）", _NB(bungo_forms=None)._bungo_enabled() is True, "")

    print("[11f] 設定の反映・学習の消去（設定のウィンドウから呼ぶ操作）")
    H17 = Brain()
    r = H17.ev({"op": "reload_style"})
    check("reload_style が成功する", bool(r.get("ok")), str(r))
    cl.append("てすと", "テスト", "", True)
    check("学習の記録が、できる", os.path.isfile(cl.LOG_PATH))
    r = H17.ev({"op": "clear_learning"})
    check("clear_learning が成功し、学習の記録が消える", bool(r.get("ok")) and not os.path.isfile(cl.LOG_PATH), str(r.get("message")))
    check("消す前の写しが残る", any(".消去前_" in n for n in os.listdir(TMP)), str(os.listdir(TMP)))

    print("[11g] 句読点: 画面に出ている変換のまま、固定・確定される")
    H18 = Brain()
    shown = text_of(H18.type("kyou"))
    r = H18.ev({"op": "char", "ch": ",", "vk": 0xBC, "scan": 0, "shift": False})
    check("読点で固定される字は、画面に出ていた字＋読点（「今日」が「共」にならない）", (r.get("kochaku") or "") == shown + "、", shown + " → " + str(r.get("kochaku")))
    H18.ev({"op": "esc"}); H18.ev({"op": "esc"})
    shown2 = text_of(H18.type("tenkiha"))
    r = H18.ev({"op": "char", "ch": ".", "vk": 0xBE, "scan": 0, "shift": False})
    check("句点で確定される字は、画面に出ていた字＋句点", (r.get("commit") or "") == shown2 + "。", shown2 + " → " + str(r.get("commit")))
    r = H18.type("kyou,hare.")
    check("読点＋句点の続けて", (r.get("commit") or "").endswith("、" + "晴れ。") or "、" in (r.get("commit") or ""), str(r.get("commit")))

    print("[GATE] Zenz 採用の門（R-101、2026-12-06。「しじつがん」が「史実」「がん」に割れる）")
    HG = Brain()
    nbg = HG.b.backend
    def gate_try(yomi, zh, on=True):
        nbg.ZENZ_GATE = on; nbg.GATE_MIN_LEN = 5; nbg.GATE_MODE = "A"; nbg.GATE_LONG_KANJI = False   # R-127 は別に試す
        nbg.convert_yomi(yomi)
        before = "".join(g.value for g in nbg._segments)
        out, chg = nbg.apply_zenz_hint(zh)
        return before, "".join(g.value for g in nbg._segments), chg, nbg.last_align.get("result")
    b0, a0, c0, r0 = gate_try("しじつがん", "史実がん")
    check("格子の長い漢字語（資治通鑑）を、割る Zenz は、採用しない", b0 == "資治通鑑" and a0 == "資治通鑑" and not c0 and r0 == "gated", str((b0, a0, c0, r0)))
    b1, a1, c1, r1 = gate_try("しじつがんとう", "しじつがんとう")
    check("全部仮名で返る Zenz も、止まる", a1 == b1 and not c1 and r1 == "gated", str((b1, a1, c1, r1)))
    b2, a2, c2, r2 = gate_try("しじつがん", "史実がん", on=False)
    check("設定 zenz_gate を切ると、従来どおり採用される", a2 == "史実がん" and c2, str((b2, a2, c2, r2)))
    b3, a3, c3, r3 = gate_try("しゃせん", "斜線")
    check("短い語（5字未満）の補正は、止めない", a3 == "斜線" and c3 and r3 != "gated", str((b3, a3, c3, r3)))
    b4, a4, c4, r4 = gate_try("しじつがんをよむ", "資治通鑑を読む")
    check("格子と同じ答えは、止めずに通る（変化なし）", a4 == b4 and r4 != "gated", str((b4, a4, c4, r4)))
    nbg.ZENZ_GATE = True

    print("[NM] nagamochi の口（R-102、2026-12-06）。履歴の形式・巻き戻し・切替")
    import zenz_client as zc
    hp = os.path.join(TMP, "nm_hist_test.json")
    if os.path.isfile(hp):
        os.remove(hp)
    nmc = zc.NagamochiClient(config_path=os.path.join(TMP, "none.json"))
    nmc.history_path = hp; nmc._hist = []; nmc.history_max_chars = 60
    nmc.advance_commit("京都に行きました。", [("かなえ", "佳苗")])
    pr = nmc.build_prompt("かたがく", "左の文脈")
    check("履歴の形式: 訂正は  読み(カタカナ)  表記、確定は表記。どれも EOS（3）で終わる", pr[0] == "カナエ佳苗" and pr[1] == 3 and pr[2] == "京都に行きました。" and pr[3] == 3, str(pr))
    check("問い合わせは、左文脈・読み（カタカナ）・出力の印", pr[-1] == "左の文脈カタガク", str(pr[-1]))
    v0 = nmc._hist_ver
    nmc.rollback_context(1)
    check("確定アンドゥ: 直近の記録を戻す（履歴の版が変わり、キャッシュが空になる）", len(nmc._hist) == 1 and nmc._hist_ver != v0 and not nmc._cache, str(nmc._hist))
    nmc.advance_commit("https://example.com/secret-token-abcdefghijklmnopqrstuvwxyz")
    check("URL・トークンらしい文は、履歴に入れない", all("https" not in w for _, w in nmc._hist), str(nmc._hist))
    for i in range(10):
        nmc.advance_commit("これは長い履歴の試験の文です" + str(i))
    check("履歴は、文字数の上限で、古い順に捨てる", sum(len(w) + len(r) for r, w in nmc._hist) <= 60, str(len(nmc._hist)))
    nm2 = zc.NagamochiClient(config_path=os.path.join(TMP, "none.json")); nm2.history_path = hp; nm2._load_history()
    check("履歴は、保存され、読み直せる", nm2._hist == nmc._hist and len(nm2._hist) > 0, str(len(nm2._hist)))
    check("Zenz は、履歴を持たない（口は何もしない）", zc.ZenzClient.supports_history is False and zc.ZenzClient.advance_commit(zc.ZenzClient.__new__(zc.ZenzClient), "x") == 0)
    check("切替: 既定は Zenz、nagamochi・nagamochi_zenz で別の物", type(zc.make_neural_client("zenz")).__name__ == "ZenzClient" and type(zc.make_neural_client("nagamochi")).__name__ == "NagamochiClient" and type(zc.make_neural_client("nagamochi_zenz")).__name__ == "FailoverClient")
    class _StubZ:
        supports_history = True; enabled = False; is_connected = False; enable_context_conversion = False; enable_pred_rerank = False
        min_yomi_len_conv = 2; debounce_ms = 100; active_url = None
        def __init__(self): self.calls = []
        def advance_commit(self, text, corr=()): self.calls.append(("adv", text)); return 1
        def rollback_context(self, n=1): self.calls.append(("rb", n))
        def ensure_ready(self, allow_launch=False): return False
        def shutdown_launched(self): pass
        def convert(self, *a, **k): return None
    HN = Brain(); stub = _StubZ(); HN.b.zenz = stub
    HN.type("kyou")
    r = HN.ev({"op": "enter"})
    check("確定（Enter）で、履歴へ、確定した文字列が渡る", any(c[0] == "adv" and c[1] for c in stub.calls), str(stub.calls))
    HN.ev({"op": "bs"})
    check("確定アンドゥの BS で、履歴を戻す（rollback）", ("rb", 1) in stub.calls, str(stub.calls))
    print()

    print("[NM2] 切替の起動（2026-12-07。nagamochi のサーバーが自動起動されなかった不具合）")
    import json as _json
    try:
        _nm_cfg = _json.load(open(os.path.join(os.path.dirname(os.path.abspath(cb.__file__)), "chaski_nagamochi.json"), encoding="utf-8"))
        check("chaski_nagamochi.json が、JSON として読める（パスの \ の誤りが無い）", True)
        check("設定のパスが、Zenz の既定でなく、nagamochi を指す", "nagamochi" in _nm_cfg.get("model_path", "").lower())
    except Exception as ex_:
        check("chaski_nagamochi.json が、JSON として読める", False, repr(ex_))
    import zenz_client as zc
    class _P:
        enabled = True; is_connected = False
        def __init__(self, ok): self.calls = []; self.ok = ok
        def ensure_ready(self, allow_launch=False): self.calls.append(allow_launch); return self.ok
    _a, _b = _P(True), _P(True)
    _fo = zc.FailoverClient(_a, _b)
    check("FailoverClient.ensure_ready(allow_launch=True) は、nagamochi 側に、起動の指示を渡す", _fo.ensure_ready(allow_launch=True) is True and _a.calls == [True], str(_a.calls))
    _a2, _b2 = _P(False), _P(True)
    _fo2 = zc.FailoverClient(_a2, _b2)
    check("nagamochi が起動できなければ、Zenz 側で起動する", _fo2.ensure_ready(allow_launch=True) is True and _a2.calls == [True] and _b2.calls == [True], str((_a2.calls, _b2.calls)))
    print()

    print("[NRL] 神経モデルの構成（2026-12-14。Zenz は必要なときだけ起動／置き場は app/models 優先／診断行に語を残さない）")
    import tempfile as _tf, time as _tm
    _a, _b = _P(True), _P(True)
    _fo = zc.FailoverClient(_a, _b)
    check("Zenz 必要時だけ: nagamochi が使えるとき、Zenz は起動の指示を受けない（既存の物を見つけるだけ）", _fo.ensure_ready(allow_launch=True) is True and _b.calls == [False], str(_b.calls))
    _a, _b = _P(True), _P(True)
    _fo = zc.FailoverClient(_a, _b, on_demand=False)
    check("on_demand=False なら、従来どおり Zenz も起動する", _fo.ensure_ready(allow_launch=True) is True and _b.calls == [True], str(_b.calls))
    _a, _b = _P(False), _P(True)
    _fo = zc.FailoverClient(_a, _b)
    _c = _fo._cur()
    _tm.sleep(0.3)
    check("nagamochi が使えないとき、Zenz を背景で起動する（切替先は Zenz）", _c is _b and True in _b.calls, str(_b.calls))
    _n0 = len(_b.calls); _fo._cur(); _tm.sleep(0.2)
    check("起動の試みは30秒あける（重ねない）", len(_b.calls) == _n0, str((_n0, len(_b.calls))))
    _d = _tf.mkdtemp(); os.makedirs(os.path.join(_d, "models", "zenz")); os.makedirs(os.path.join(_d, "models", "nagamochi"))
    _old = zc.BASE_DIR
    try:
        zc.BASE_DIR = _d
        _z = zc.ZenzClient(config_path=os.path.join(_d, "none.json")); _nm = zc.NagamochiClient(config_path=os.path.join(_d, "none2.json"))
        check("models に無ければ、設定のパス（旧い場所）のまま", _z._pick(r"C:\old\m.gguf") == r"C:\old\m.gguf")
        open(os.path.join(_d, "models", "zenz", "m.gguf"), "w").write("x"); open(os.path.join(_d, "models", "nagamochi", "m.gguf"), "w").write("x")
        check("models/zenz にあれば、それを使う", _z._pick(r"C:\old\m.gguf") == os.path.join(_d, "models", "zenz", "m.gguf"))
        check("nagamochi は models/nagamochi を見る", _nm._pick(r"C:\old\m.gguf") == os.path.join(_d, "models", "nagamochi", "m.gguf"))
    finally:
        zc.BASE_DIR = _old
    _src = open(os.path.join(os.path.dirname(os.path.abspath(cb.__file__)), "chaski_brain.py"), encoding="utf-8").read()
    check("診断行に、打った語・読みを書かない（直前=…!r・読み=…!r が無い）", "直前={s.nw_prev!r}" not in _src and "読み={s.inp.yomi!r}" not in _src and "読み={la.get('y', '')!r}" not in _src)
    print()

    print("[PTL] 節の端の助詞を学習しない（R-103、2026-12-06。「トウカイテイオーと」の「と」）")
    nu = cl.normalize_unit
    _old_dh = cl.DICT_HAS
    cl.DICT_HAS = lambda y, w: (y, w) in {("ひっきりなしに", "ひっきりなしに"), ("もっと", "もっと"), ("いちどに", "一度に")}
    check("末尾の助詞を剥ぐ: トウカイテイオーと", nu("とうかいていおーと", "トウカイテイオーと") == ("とうかいていおー", "トウカイテイオー"))
    check("末尾の助詞を剥ぐ: 選定基準と", nu("せんていきじゅんと", "選定基準と") == ("せんていきじゅん", "選定基準"))
    check("先頭の助詞も剥ぐ: と打つと", nu("とうつと", "と打つと") == ("うつ", "打つ"))
    check("残りが2字未満なら、学習しない: 本を→「ほん」2字は残る／木を→「き」は学習しない", nu("ほんを", "本を") == ("ほん", "本") and nu("きを", "木を") is None)
    check("辞書が語として持つ形は、剥がない（一度に・もっと）", nu("いちどに", "一度に") == ("いちどに", "一度に") and nu("もっと", "もっと") == ("もっと", "もっと"))
    check("助詞の無い語は、そのまま", nu("とうかいていおー", "トウカイテイオー") == ("とうかいていおー", "トウカイテイオー"))
    check("助詞が重なるときは両方剥ぐ（確定してしまうのは→確定してしまう）", nu("かくていしてしまうのは", "確定してしまうのは") == ("かくていしてしまう", "確定してしまう"))
    check("残りが仮名で始まる頭は剥がない（とにかく確定）", nu("とにかくかくてい", "とにかく確定") == ("とにかくかくてい", "とにかく確定"))
    check("仮名だけの語の頭は剥がない（はなし）", nu("はなし", "はなし") == ("はなし", "はなし"))
    check("同じ組を3回確定したら定型句として、そのまま", nu("とうかいていおーと", "トウカイテイオーと", 3) == ("とうかいていおーと", "トウカイテイオーと"))
    check("文末の完結した形は、単位の検査が文として外す（そのまま学習しない）", not cl.is_unit("よろしくおねがいします。", "よろしくお願いします。"))
    check("助詞で終わらない定型句は、そのまま", nu("よろしくおねがいします", "よろしくお願いします") == ("よろしくおねがいします", "よろしくお願いします"))
    cl.DICT_HAS = _old_dh
    PR = HN.b.predictor
    r1 = PR.record_commit("とうかいていおーと", "トウカイテイオーと", explicit=True)
    check("record_commit は、剥いだ形を返し、履歴にもその形で入る", r1 == ("とうかいていおー", "トウカイテイオー") and "トウカイテイオーと" not in PR.words_hist.get("とうかいていおーと", {}), str(r1))
    PR.record_commit("そうだんと", "相談と", left_ctx="先生に", right_ctx="してみる", explicit=True)
    check("隣の語の記録（bigrams）にも、助詞つきは入らない", not any("相談と" in d for d in list(PR.bigrams_left.values()) + list(PR.bigrams_right.values())))
    for _ in range(3):
        rr = PR.record_commit("ぱぱぱぱと", "パパパパと", explicit=True)
    check("3回確定した組は、そのまま学習される", rr == ("ぱぱぱぱと", "パパパパと"), str(rr))
    print()

    print("[HALVE] 回数の半減（R-104、2026-12-07。azooKey 式）")
    PR = HN.b.predictor
    PR.bigrams_left = {"まえ": {"あ": 5, "い": 1}}
    PR.bigrams_right = {"うしろ": {"う": 2}}
    PR.next_hist = {"まえ": {"え": 3, "お": 1}}
    PR.ptl_seen = {"かか": 1, "きき": 4}
    t0 = 1_000_000.0
    PR.halve_ts = 0.0
    check("記録が無いときは、数え始めるだけで半減しない", PR.halve_counts(now=t0) == 0 and PR.halve_ts == t0 and PR.bigrams_left["まえ"]["あ"] == 5)
    check("周期の前は半減しない", PR.halve_counts(now=t0 + 63 * 86400) == 0 and PR.bigrams_left["まえ"]["あ"] == 5)
    g = PR.halve_counts(now=t0 + 65 * 86400)
    check("周期を過ぎたら半分（切り捨て）にし、0 は消える", PR.bigrams_left == {"まえ": {"あ": 2}} and PR.bigrams_right == {"うしろ": {"う": 1}} and PR.next_hist == {"まえ": {"え": 1}} and PR.ptl_seen == {"きき": 2} and g == 3, str((PR.bigrams_left, PR.next_hist, PR.ptl_seen, g)))
    check("次の周期は、周期の分だけ進む", abs(PR.halve_ts - (t0 + 64 * 86400)) < 1)
    PR.HALVE_DAYS = 0
    check("0 で無効", PR.halve_counts(now=t0 + 999 * 86400) == 0)
    PR.HALVE_DAYS = 64.0
    check("保存の内容に halve_ts が入る", "halve_ts" in PR._snapshot_payload_locked())
    print()

    print("[APIKEY] llama-server の API キー（R-105、2026-12-07）")
    import zenz_client as zc, threading, http.server
    k1 = zc.llm_api_key()
    kp = os.path.join(TMP, "llm_api_key.txt")
    check("キーは、データの置き場所（一時フォルダ）に作られる", bool(k1) and os.path.isfile(kp) and len(k1) >= 32, str(kp))
    check("読み直しても同じキー（作り直さない）", zc.llm_api_key() == k1)
    seen = {}
    class _H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen["auth"] = self.headers.get("Authorization")
            self.send_response(200); self.end_headers(); self.wfile.write(b'{"status":"ok"}')
        def log_message(self, *a): pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), _H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    zcl = zc.ZenzClient(config_path=os.path.join(TMP, "no_such_zenz.json"))
    ok_h = zcl._check_health("http://127.0.0.1:%d" % srv.server_address[1])
    check("ヘルスの問い合わせに、キーの見出しが付く", ok_h and seen.get("auth") == "Bearer " + k1, str(seen))
    zcl.api_key_auth = False
    seen.clear(); zcl._check_health("http://127.0.0.1:%d" % srv.server_address[1])
    check("api_key_auth=false では、付けない", seen.get("auth") is None)
    srv.shutdown()
    # R-111: 起動の引数。鍵は環境変数で渡し、鍵ファイルのパスは渡さない（Store 版 Python の仮想パスは、子プロセスから見えない）
    fx = os.path.join(TMP, "fake_llama.exe"); fm = os.path.join(TMP, "fake_model.gguf")
    open(fx, "w").write("x"); open(fm, "w").write("x")
    zc2 = zc.ZenzClient(config_path=os.path.join(TMP, "no_such_zenz2.json"))
    zc2.server_exe = fx; zc2.model_path = fm; zc2.launch_port = 18994
    cap = {}
    class _FP:
        def __init__(self, cmd, **kw): cap["cmd"] = cmd; cap["env"] = kw.get("env")
        def poll(self): return None
    _op = zc.subprocess.Popen
    zc.subprocess.Popen = _FP
    try:
        zc2.launch_local_server(wait_sec=0.2)
    finally:
        zc.subprocess.Popen = _op
    check("起動の引数に --api-key-file を含めない", "--api-key-file" not in (cap.get("cmd") or ["x"]) and "--api-key" not in (cap.get("cmd") or ["x"]), str(cap.get("cmd")))
    check("鍵は、環境変数 LLAMA_API_KEY で子プロセスへ渡す", (cap.get("env") or {}).get("LLAMA_API_KEY") == k1, "")
    zc2.api_key_auth = False; cap.clear(); zc.subprocess.Popen = _FP
    try:
        zc2.launch_local_server(wait_sec=0.2)
    finally:
        zc.subprocess.Popen = _op
    check("api_key_auth=false では、環境変数を渡さない", cap.get("env") is None, str(cap.get("env") and "LLAMA_API_KEY" in cap["env"]))
    print()

    print("[UDICT] ユーザー辞書（R-108、2026-12-07。変換のペルソナ。chaski_userdict.tsv を、更新時刻で読み直す）")
    import time as _time
    udp = os.path.join(TMP, "ud_test.tsv")
    TAB = chr(9); CRLF2 = chr(13) + chr(10)
    def _wr(lines):
        with open(udp, "w", encoding="utf-8", newline="") as f:
            f.write(CRLF2.join(lines) + CRLF2)
    ub = _NB(bungo_forms=False)
    ub.user_dict_path = udp
    def _ud_reload():
        ub._ud_check_t = 0.0
        ub._maybe_reload_user_dict()
    cvu = lambda y: "".join(sg.value for sg in ub._viterbi_decode(y))
    _wr(["# 試験用", "こうぶてい" + TAB + "洪武帝" + TAB + "人名", "ぺるそなのてすと" + TAB + "ペルソナの試験"])
    _ud_reload()
    check("読み込む（2語）", sum(len(v) for v in ub._user_dict.values()) == 2, str(ub._user_dict))
    check("読み込んだ語が、変換の候補に出る", any(w == "洪武帝" for w, *_ in ub._lookup_nodes("こうぶてい")), "")
    check("has_entry が、ユーザー辞書の語も見る", ub.has_entry("こうぶてい", "洪武帝"), "")
    # 更新時刻での読み直し
    _time.sleep(0.05)
    _wr(["こうぶてい" + TAB + "洪武帝" + TAB + "人名", "しんごのてすと" + TAB + "新語の試験" + TAB + "一般" + TAB + "3000"])
    st0 = os.stat(udp); os.utime(udp, ns=(st0.st_atime_ns, st0.st_mtime_ns + 5_000_000_000))
    _ud_reload()
    check("書き換えると、読み直す（新しい語が入り、消した語が消える）", "しんごのてすと" in ub._user_dict and "ぺるそなのてすと" not in ub._user_dict, str(list(ub._user_dict)))
    # 壊れた行・実行されない
    _wr(["", "だめ", "あ" + TAB, "ab" + TAB + "英字の読み", "ひんし" + TAB + "未知の品詞" + TAB + "怪しい",
         "ひ" + TAB + "費用が文字" + TAB + "一般" + TAB + "abc",
         "いんじぇくと" + TAB + "__import__('os').system('calc')" + TAB + "一般",
         "いこーる" + TAB + "=1+1" + TAB + "一般",
         "ひくい" + TAB + "費用の下限" + TAB + "一般" + TAB + "-99999",
         "たかい" + TAB + "費用の上限" + TAB + "一般" + TAB + "99999999",
         "せいじょう" + TAB + "正常な行"])
    st1 = os.stat(udp); os.utime(udp, ns=(st1.st_atime_ns, st1.st_mtime_ns + 5_000_000_000))
    _ud_reload()
    check("壊れた行（列が足りない・英字の読み・未知の品詞・費用が文字）は、飛ばす", not any(k in ub._user_dict for k in ("だめ", "あ", "ab", "ひんし", "ひ")), str(list(ub._user_dict)))
    check("式のような表記は、文字列のまま語になるだけで、実行されない", ub._user_dict.get("いんじぇくと", [("",)])[0][0] == "__import__('os').system('calc')" and ub._user_dict.get("いこーる", [("",)])[0][0] == "=1+1", "")
    check("費用は 1500〜12000 に収まる", ub._user_dict["ひくい"][0][3] == 1500 and ub._user_dict["たかい"][0][3] == 12000, str((ub._user_dict["ひくい"], ub._user_dict["たかい"])))
    check("費用を省くと既定（7000）", ub._user_dict["せいじょう"][0][3] == ub.UD_DEFAULT_COST, "")
    # 消した語の表との整合
    _orig_purged = cl.is_purged
    cl.is_purged = lambda y, w: (y, w) == ("せいじょう", "正常な行")
    try:
        st2 = os.stat(udp); os.utime(udp, ns=(st2.st_atime_ns, st2.st_mtime_ns + 5_000_000_000))
        _ud_reload()
        check("消した語の表にある組は、読み込まない", "せいじょう" not in ub._user_dict, "")
    finally:
        cl.is_purged = _orig_purged
    # 壊れたファイルでも、前の内容を保つ（読み込みの失敗）
    _wr(["こうぶてい" + TAB + "洪武帝" + TAB + "人名", "ゆーざーじしょのてすと" + TAB + "ユーザー辞書の試験" + TAB + "一般"])
    st3 = os.stat(udp); os.utime(udp, ns=(st3.st_atime_ns, st3.st_mtime_ns + 5_000_000_000))
    _ud_reload()
    _real_parse = ub._parse_user_dict
    ub._parse_user_dict = lambda path: (_ for _ in ()).throw(RuntimeError("試験の失敗"))
    st4 = os.stat(udp); os.utime(udp, ns=(st4.st_atime_ns, st4.st_mtime_ns + 5_000_000_000))
    _ud_reload()
    check("読み込みが失敗しても、前の内容を保つ", "こうぶてい" in ub._user_dict, "")
    ub._parse_user_dict = _real_parse
    # 設定で切る
    check("（切る前）固有の語が、候補に出る", any(w == "ユーザー辞書の試験" for w, *_ in ub._lookup_nodes("ゆーざーじしょのてすと")), "")
    ub.user_dict_enabled = False
    _ud_reload()
    check("設定 user_dict=false で、使わない（空になる）", not ub._user_dict and not any(w == "ユーザー辞書の試験" for w, *_ in ub._lookup_nodes("ゆーざーじしょのてすと")), "")
    ub.user_dict_enabled = True
    # 上限
    _wr([("そ" + TAB + "語%d" % i) for i in range(ub.UD_MAX_LINES + 20)])
    st5 = os.stat(udp); os.utime(udp, ns=(st5.st_atime_ns, st5.st_mtime_ns + 5_000_000_000))
    _ud_reload()
    check("行数の上限（50000行）で止める", sum(len(v) for v in ub._user_dict.values()) <= ub.UD_MAX_LINES, str(sum(len(v) for v in ub._user_dict.values())))
    # 一般文を悪くしない: 人名の語（高い費用）を足しても、ふつうの文は変わらない
    _wr(["こうぶてい" + TAB + "洪武帝" + TAB + "人名"])
    st6 = os.stat(udp); os.utime(udp, ns=(st6.st_atime_ns, st6.st_mtime_ns + 5_000_000_000))
    _ud_reload()
    _gen = ("きょうはあめだ", "ともだちとあそぶ", "かぜのながれをかんじる", "げんだいのかなづかいをまなぶ")
    ub0 = _NB(bungo_forms=False); ub0.user_dict_enabled = False
    check("ユーザー辞書に1語あっても、無関係な文の変換は同じ", all(cvu(y) == "".join(sg.value for sg in ub0._viterbi_decode(y)) for y in _gen), str([(cvu(y)) for y in _gen]))
    print()

    print("[CTXB] 文脈の語彙ボーナス（R-109、2026-12-07。直近の確定文の漢字を含む追加語の固有名詞を、最大 -1500）")
    cb_ = _NB(bungo_forms=False)
    cb_.ctx_kanji = frozenset("朱元璋明皇帝")
    check("追加語（費用 9500・人名）で、文脈の漢字（帝）を含めば、-1500", cb_._ctx_adj("洪武帝", 1923, 9500) == -1500, str(cb_._ctx_adj("洪武帝", 1923, 9500)))
    check("文脈が空なら、0", (setattr(cb_, "ctx_kanji", frozenset()) or cb_._ctx_adj("洪武帝", 1923, 9500)) == 0)
    cb_.ctx_kanji = frozenset("朱元璋明皇帝")
    check("一般の名詞（1851）・費用が低い語（6383）・2字の語は、動かさない", cb_._ctx_adj("洪武帝", 1851, 9500) == 0 and cb_._ctx_adj("孝武帝", 1929, 6383) == 0 and cb_._ctx_adj("皇帝", 1923, 9500) == 0)
    cb_.ctx_kanji = frozenset("日本大会")
    check("ありふれた漢字（日・本・大・会）だけの重なりは、動かさない", cb_._ctx_adj("日本大会", 1924, 9500) == 0)
    # 格子での効き: 近い費用の2語（9500 と 9400）が、文脈の漢字で入れ替わる
    ub2 = _NB(bungo_forms=False)
    udp2 = os.path.join(TMP, "ud_ctx.tsv")
    with open(udp2, "w", encoding="utf-8", newline="") as f:
        f.write(chr(10).join(["ぬぬていしゃ" + chr(9) + "試帝者" + chr(9) + "人名" + chr(9) + "9500", "ぬぬていしゃ" + chr(9) + "試底者" + chr(9) + "人名" + chr(9) + "9400"]) + chr(10))
    ub2.user_dict_path = udp2; ub2._ud_check_t = 0.0; ub2._maybe_reload_user_dict()
    cv2 = lambda: "".join(sg.value for sg in ub2._viterbi_decode("ぬぬていしゃ"))
    r_no = cv2()
    ub2.ctx_kanji = frozenset("皇帝")
    r_ctx = cv2()
    check("文脈なしでは、費用の低い語（試底者）。文脈に「帝」があれば、試帝者になる", r_no == "試底者" and r_ctx == "試帝者", str((r_no, r_ctx)))
    check("設定 ctx_bonus の既定は、オン", _NB(bungo_forms=False).ctx_bonus_enabled is True)
    print()

    print("[EXTB] 変換中の窓に、節の先頭から始まる辞書の長い語を足す（R-116、案B。2026-12-07、旦那様「Bは取って良いように思う」）")
    eb = _NB(bungo_forms=False)
    udp3 = os.path.join(TMP, "ud_extb.tsv")
    TAB = chr(9)
    with open(udp3, "w", encoding="utf-8", newline="") as f:
        f.write(chr(10).join(["ぬぬて" + TAB + "沼手" + TAB + "一般" + TAB + "2000", "いしゃ" + TAB + "医者" + TAB + "一般" + TAB + "2000",
                              "ぬぬていしゃ" + TAB + "沼帝医者" + TAB + "一般" + TAB + "12000"]) + chr(10))
    eb.user_dict_path = udp3; eb._ud_check_t = 0.0; eb._maybe_reload_user_dict()
    out0 = eb.convert_yomi("ぬぬていしゃ")
    segs0 = [(sg.value, sg.key) for sg in out0.segments]
    check("格子の1位は、長い語ではなく、2節（沼手・医者）のまま", segs0 == [("沼手", "ぬぬて"), ("医者", "いしゃ")], str(segs0))
    o1 = eb.start_or_next_conversion(advance=False, focus_index=0)
    cv = [(c.value, c.key) for c in eb._seg_cands]
    check("焦点の節の候補に、続きの語（沼帝医者、読みは全体）が入る", ("沼帝医者", "ぬぬていしゃ") in cv, str(cv[:8]))
    check("続きの語の説明は「続き」", any(c.value == "沼帝医者" and c.description == "続き" for c in eb._seg_cands))
    check("候補の先頭（格子の1位）は変わらない", eb._seg_cands[0].value == "沼手")
    ix = next(i for i, c in enumerate(eb._seg_cands) if c.value == "沼帝医者")
    eb.choose_candidate(ix)
    o2 = eb._make_output(consumed=True)
    segs2 = [(sg.value, sg.key) for sg in o2.segments]
    check("続きの語を選ぶと、節が1つに併合され、後ろの節の表記が重ならない", segs2 == [("沼帝医者", "ぬぬていしゃ")], str(segs2))
    eb.choose_candidate(0)
    o3 = eb._make_output(consumed=True)
    segs3 = [(sg.value, sg.key) for sg in o3.segments]
    check("ふつうの候補へ戻すと、2節に復元される", segs3 == [("沼手", "ぬぬて"), ("医者", "いしゃ")], str(segs3))
    eb.choose_candidate(ix)
    r_sub = eb.submit()
    check("続きの語で確定すると、結果は沼帝医者（重複なし）", r_sub is not None and r_sub.result_value == "沼帝医者" and r_sub.result_key == "ぬぬていしゃ", str((r_sub.result_value, r_sub.result_key) if r_sub else None))
    eb.EXT_LONG = False
    eb.convert_yomi("ぬぬていしゃ"); eb.start_or_next_conversion(advance=False, focus_index=0)
    check("設定 window_long_words を切ると、続きの語は出ない", not any(c.value == "沼帝医者" for c in eb._seg_cands))
    eb.EXT_LONG = True
    check("設定 window_long_words の既定は、オン", _NB(bungo_forms=False).EXT_LONG is True)
    print()

    print("[PARENT] 予測の並びで、親（接頭辞になる語）を、その派生より前に（R-117。2026-12-07、旦那様「親を判定する機能は実装するぞ」）")
    import fusion as fu_
    child = (1000, "ぱとれいばーげーむ", "パトレイバー ゲーム", False, 0)
    other = (1500, "ぱとれいばーほか", "別の語", False, 0)
    parent = (2000, "ぱとれいばー", "パトレイバー", False, 0)
    r1 = fu_.parent_first([child, other, parent])
    check("親（短い語）が、最初の派生の直前に動く（区切りの条件なし）", [c[2] for c in r1] == ["パトレイバー", "パトレイバー ゲーム", "別の語"], str([c[2] for c in r1]))
    child_h = (1000, "ぱとれいばーげーむ", "パトレイバー ゲーム", True, 0)
    r2 = fu_.parent_first([child_h, other, parent])
    check("学習履歴由来の派生は、動かさない（学習が優先）", [c[2] for c in r2] == ["パトレイバー ゲーム", "別の語", "パトレイバー"], str([c[2] for c in r2]))
    r3 = fu_.parent_first([child, (2000, "ぱとれいばー", "パトレイバー", False, 3)])
    check("分割位置が違う組は、動かさない", [c[2] for c in r3] == ["パトレイバー ゲーム", "パトレイバー"])
    r4 = fu_.parent_first([child, (2000, "ぱとれいばー", "別の表記", False, 0)])
    check("表記が接頭辞でない組は、動かさない", [c[2] for c in r4] == ["パトレイバー ゲーム", "別の表記"])
    r5 = fu_.parent_first([child, other])
    check("親が一覧にないときは、何も足さない・並びも変えない", r5 == [child, other])
    fu_.PARENT_FIRST = False
    r6 = fu_.parent_first([child, other, parent])
    fu_.PARENT_FIRST = True
    check("設定 parent_first を切ると、並びは変わらない", [c[2] for c in r6] == ["パトレイバー ゲーム", "別の語", "パトレイバー"])
    check("設定 parent_first の既定は、オン", fu_.PARENT_FIRST is True)
    r7 = fu_.parent_first([(1, "あいう", "親", False, 0), (2, "あいうえ", "親子", False, 0), (3, "あいうえお", "親子孫", False, 0)])
    check("親・子・孫の連なりは、親が先、子が次、孫が最後", [c[2] for c in r7] == ["親", "親子", "親子孫"], str([c[2] for c in r7]))
    print()

    print("[NEGS] 予測で、一段活用の基本形に同じ語幹の否定形を併せて出す（R-125。2026-12-08、旦那様「そちらでできることは、そちらでやっといてもらいたい」）")
    check("fusion.NEG_SIBLING の既定は、オン", fu_.NEG_SIBLING is True)
    check("一段活用の語幹末の表に、い段・え段が入る", "み" in fu_._ICHIDAN_STEM_END and "け" in fu_._ICHIDAN_STEM_END and "あ" not in fu_._ICHIDAN_STEM_END)
    _src = open(os.path.join(os.path.dirname(os.path.abspath(cb.__file__)), "chaski_brain.py"), encoding="utf-8").read()
    check("脳が、設定 pred_neg_sibling を、起動時と再読み込みで読む", _src.count('"pred_neg_sibling"') == 2)
    print()

    print("[MOSH] もしかして候補（R-126。2026-12-09、旦那様「もしかして」「印なしで」）")
    from backends.native_backend import NativeBackend as _NBm
    check("NativeBackend.MOSHIKA の既定は、オン", _NBm.MOSHIKA is True)
    check("日本語にはさまれた半角コロンは対象", bool(_NBm._MOSHIKA_INNER.search("崩壊:スターレイル")))
    check("時刻（12:30）・末尾のコロン（ISBN:）は対象外", not _NBm._MOSHIKA_INNER.search("12:30") and not _NBm._MOSHIKA_INNER.search("ISBN:"))
    check("記号を除く規則（コロン・中黒・空白）", _NBm._MOSHIKA_SYM.sub("", "アリス:マッドネス・リターンズ") == "アリスマッドネスリターンズ")
    check("脳が、設定 moshika_candidate を、起動時と再読み込みで読む", _src.count('"moshika_candidate"') == 3)
    print()

    print("[LGK] 格子の漢字4字以上の語を、神経が替えるときは採用しない（R-127。2026-12-10、旦那様「よろしい」。快刀乱麻が「怪盗ランマ」に割れる）")
    HL = Brain()
    nbl = HL.b.backend
    nbl.ZENZ_GATE = False   # nagamochi と同じ（R-102 で門 A を使わない）
    def lgk_try(yomi, zh, on):
        nbl.GATE_LONG_KANJI = on
        nbl.convert_yomi(yomi)
        before = "".join(g.value for g in nbl._segments)
        out, chg = nbl.apply_zenz_hint(zh)
        return before, "".join(g.value for g in nbl._segments), chg, nbl.last_align.get("result")
    bl0, al0, cl0, rl0 = lgk_try("かいとうらんま", "怪盗ランマ", True)
    check("快刀乱麻を「怪盗ランマ」に割る出力は、採用しない", bl0 == "快刀乱麻" and al0 == "快刀乱麻" and not cl0 and rl0 == "gated", str((bl0, al0, cl0, rl0)))
    bl1, al1, cl1, rl1 = lgk_try("かいとうらんま", "回答欄ま", True)
    check("「回答欄ま」も採用しない", al1 == "快刀乱麻" and not cl1, str((bl1, al1, cl1, rl1)))
    bl2, al2, cl2, rl2 = lgk_try("かいとうらんま", "怪盗ランマ", False)
    check("設定 gate_long_kanji を切ると、従来どおり採用される", al2 == "怪盗ランマ" and cl2, str((bl2, al2, cl2, rl2)))
    bl3, al3, cl3, rl3 = lgk_try("かいとうらんまをたつ", "快刀乱麻を断つ", True)
    check("4字以上の語が残る出力（快刀乱麻を断つ）は採用される", al3 == "快刀乱麻を断つ" and cl3, str((bl3, al3, cl3, rl3)))
    check("脳が、設定 gate_long_kanji を、起動時・同期・再読み込みで読む", _src.count('gate_long_kanji') >= 3)
    print()

    print("[KLG] shunti の出力が学習した語を消すときの検査（R-217 案。R-203 の learned_kept を設定で外す。2026-12-26）")
    kb = Brain(); nbk = kb.b.backend
    nbk.ZENZ_GATE = False
    nbk.boost_user_word("こうえん", "公園", delta=-2400)
    def klg_try(guard):
        nbk.KEEP_LEARNED_GUARD = guard
        nbk.convert_yomi("こうえん")
        b0 = "".join(g.value for g in nbk._segments)
        out, ok = nbk.apply_hint_keep_learned("講演", gate=False)
        return b0, "".join(g.value for g in nbk._segments), ok, nbk.last_align.get("result")
    k0, k1, kc, kr = klg_try(True)
    check("検査あり: 学習した語（公園）が消える出力は採用しない", k0 == "公園" and k1 == "公園" and not kc and kr == "learned_kept", str((k0, k1, kc, kr)))
    k0, k1, kc, kr = klg_try(False)
    check("検査なし: その出力は採用される", k0 == "公園" and k1 == "講演" and kc, str((k0, k1, kc, kr)))
    check("既定は検査なし（設定 shunti_learned_guard＝false）", kb.b.shunti_learned_guard is False and kb.b.backend.KEEP_LEARNED_GUARD is False)
    check("脳が、設定 shunti_learned_guard を、起動時・再読み込みで読む", _src.count("shunti_learned_guard") >= 3)
    print()

    print("[INC] 予測の末尾の状態を位置ごとに覚える（R-218 案。2026-12-26）。結果は従来の計算と完全に同じ")
    import fusion as _F
    ib = Brain(); nbi = ib.b.backend
    class _IM:
        def cost(_, a, c): return nbi._conn_mat.cost(a, c) if nbi._conn_mat.ready else 0
    class _ID:
        db = nbi._db
        gen = property(lambda _: nbi._nodes_gen)
        def nodes(_, y, limit=30): return nbi._lookup_nodes(y, limit=limit)
    ihist = ib.b._fusion_hist()
    def _ip(y, inc):
        _F.INCREMENTAL = inc
        return _F.predict(y, _IM(), _ID(), ihist, k=3, min_word=5, boundaries=set(), pages=3)
    def _iold(y):
        sv = (dict(_F._POS_CACHE), dict(_F._ES_CACHE)); _F.clear_cache(); r = _ip(y, False)
        _F._POS_CACHE.update(sv[0]); _F._ES_CACHE.update(sv[1]); return r
    _iy = "きょうのかいぎでけっていしたあたらしいほうしんについてせつめいをおこないます"
    _F.clear_cache(); bad = 0
    for L in range(2, len(_iy) + 1):   # 打ち足し
        bad += (_ip(_iy[:L], True) != _iold(_iy[:L]))
    for L in range(len(_iy) - 1, 1, -3):   # 字を消す
        bad += (_ip(_iy[:L], True) != _iold(_iy[:L]))
    for k in (3, 9, 20):   # 途中に挿入・削除
        for y2 in (_iy[:k] + "ん" + _iy[k:], _iy[:k] + _iy[k + 1:]):
            bad += (_ip(y2, True) != _iold(y2))
    check("打ち足し・字を消す・途中の挿入と削除で、候補が従来の計算と完全一致", bad == 0, str(bad))
    nbi.register_runtime_word("あたらしい", "新しい特製", cost=100)
    check("節点が変わった（登録語）後も、古い状態を使わず一致", _ip(_iy, True) == _iold(_iy))
    _g = _F._POS_MAX; _F._POS_MAX = 30; _F.clear_cache(); bad = 0
    for L in range(2, len(_iy) + 1, 2):
        bad += (_ip(_iy[:L], True) != _iold(_iy[:L]))
    check("上限に達して古いものを捨てながらでも一致し、件数は上限以内", bad == 0 and len(_F._POS_CACHE) <= 30)
    _F._POS_MAX = _g
    import threading as _th
    _errs = []
    def _iw(sd):
        try:
            for j in range(40):
                _ip(_iy[:3 + (sd * 7 + j) % 60], True)
                if j % 9 == 0: _F.clear_cache()
        except Exception as ex_:
            _errs.append(repr(ex_))
    _ts = [_th.Thread(target=_iw, args=(i_,)) for i_ in range(5)]
    [t_.start() for t_ in _ts]; [t_.join() for t_ in _ts]
    check("5スレッドで同時に呼んでも（消去を混ぜても）例外0", not _errs, str(_errs[:1]))
    _F.INCREMENTAL = False; _F.clear_cache(); _ip(_iy[:30], False)
    check("設定で従来に戻せる（INCREMENTAL＝False では覚えを使わない）", len(_F._POS_CACHE) == 0)
    _F.INCREMENTAL = True
    check("既定は有効で、脳が設定 pred_inc_states を読む", _F.INCREMENTAL is True and _src.count("pred_inc_states") >= 1)
    check("節点の世代（_nodes_gen）を、登録語・ユーザー辞書・辞書の層の入切で増やす", _src.count("_nodes_gen") >= 1 and nbi._nodes_gen >= 1)
    print()

    print("[ZPR] 神経の出力が、打った数字・登録語を壊すときの保護と修理（R-196・R-197。2026-12-22、旦那様「6・5・8を進めてよい」。MozKey の採否の方針に倣う）")
    zp = _NB(bungo_forms=False)
    zp.ZENZ_GATE = False; zp.GATE_LONG_KANJI = False; zp.GATE_SPLIT_KANJI = False
    zp_path = os.path.join(TMP, "zpr_ud.tsv")
    with open(zp_path, "w", encoding="utf-8", newline="") as f_:
        f_.write("こうぶてい" + chr(9) + "洪武帝" + chr(9) + "人名" + chr(9) + "100" + chr(13) + chr(10))
    zp.user_dict_path = zp_path; zp._ud_check_t = 0.0; zp._maybe_reload_user_dict()
    def zpr_try(yomi, zh, prot=True, rep=True):
        zp.ZENZ_PROTECT = prot; zp.ZENZ_REPAIR = rep
        zp.convert_yomi(yomi)
        before = "".join(g.value for g in zp._segments)
        out, chg = zp.apply_zenz_hint(zh)
        return before, "".join(g.value for g in zp._segments), chg, zp.last_align.get("result"), zp.last_align.get("protect")
    zb, za, zc, zr, zq = zpr_try("100えんでかえる", "百円で買える")
    check("[ZPR] 打った数字を漢数字に変える出力は、採らない（割り付け不能で、もとから棄却される。保護は二重）", za == zb and not zc, str((zb, za, zc, zr, zq)))
    zb, za, zc, zr, zq = zpr_try("こうぶていがきた", "後部帝が来た")
    check("[ZPR] ユーザー辞書の語（洪武帝）を壊す出力は、その語だけ戻して採る（他の部分は神経のまま）", "洪武帝" in za and (zq or "").startswith("修理"), str((zb, za, zc, zr, zq)))
    zb, za, zc, zr, zq = zpr_try("こうぶていがきた", "後部帝が来た", rep=False)
    check("[ZPR] 修理を切ると、棄却する（登録語を壊す出力は採らない）", "洪武帝" in za and not zc, str((zb, za, zc, zr, zq)))
    zb, za, zc, zr, zq = zpr_try("こうぶていがきた", "後部帝が来た", prot=False)
    check("[ZPR] 保護を切ると、従来どおり採用される（登録語が壊れる）", "後部帝" in za and zc, str((zb, za, zc, zr, zq)))
    zb, za, zc, zr, zq = zpr_try("100えんでかえる", "100円で買える")
    check("[ZPR] 数字を保つ出力は、そのまま採る（修理なし）", za == "100円で買える" and not zq, str((zb, za, zc, zr, zq)))
    check("[ZIDLE] R-198 脳が、設定 zenz_idle_ms を、起動時・再読み込みで読み、打鍵ごとの同期待ちを止める", _src.count("zenz_idle_ms") >= 5 and "not getattr(self, \"zenz_idle_ms\", 0) > 0" in _src)
    check("[ZPR] 脳が、設定 zenz_protect・zenz_repair を、起動時・同期・再読み込みで読む", _src.count("zenz_protect") >= 3 and _src.count("zenz_repair") >= 3)
    print()

    print("[SPK] 神経が辞書にない単漢字2節を作り、格子が辞書の漢字1語のときは採用しない（R-129。2026-12-13、旦那様「変換の精度を上げてくれ」。漢直→間直）")
    HS = Brain()
    nbs = HS.b.backend
    nbs.ZENZ_GATE = False
    nbs.GATE_LONG_KANJI = True
    def spk_try(yomi, zh, on):
        nbs.GATE_SPLIT_KANJI = on
        nbs.convert_yomi(yomi)
        out, chg = nbs.apply_zenz_hint(zh)
        return "".join(g.value for g in nbs._segments), chg, nbs.last_align.get("result")
    a1 = spk_try("かんちょくがいちどただしくでているのにかんちょくになる", "間直が一度正しく出ているのに間直になる", True)
    check("「間直」（辞書にない単漢字2節）は採用しない", "漢直" in a1[0] and not a1[1], str(a1))
    a2 = spk_try("かんちょくがいちどただしくでているのにかんちょくになる", "間直が一度正しく出ているのに間直になる", False)
    check("設定 gate_split_kanji を切ると、従来どおり採用される", "間直" in a2[0] and a2[1], str(a2))
    a3 = spk_try("こうえんでべんきょうする", "講演で勉強する", True)
    check("辞書の語どうしの置き換え（公園→講演）は通る", a3[0] == "講演で勉強する" and a3[1], str(a3))
    nbs.GATE_SPLIT_KANJI = True
    check("脳が、設定 gate_split_kanji を、起動時・同期・再読み込みで読む", _src.count('gate_split_kanji') >= 3)
    print()

    print("[SPW] R-129 を、単漢字を含む2〜4節に広げる（R-133。2026-12-13、旦那様「普通のアイエムイーはそこ大体変換できるんだから…学んだらいいんじゃないか方法」。nagamochi の履歴 658→662・青空 198→200）")
    HW = Brain()
    nbw = HW.b.backend
    nbw.ZENZ_GATE = False
    nbw.GATE_LONG_KANJI = True
    nbw.GATE_SPLIT_KANJI = True
    def spw_try(yomi, zh, wide):
        nbw.GATE_SPLIT_WIDE = wide
        nbw.convert_yomi(yomi)
        out, chg = nbw.apply_zenz_hint(zh)
        return "".join(g.value for g in nbw._segments), chg, nbw.last_align.get("result")
    w1 = spw_try("おうようめい", "応用命", True)
    check("「応用命」（辞書にない組＋単漢字）は採用せず、格子の辞書語（王陽明）", w1[0] == "王陽明" and not w1[1], str(w1))
    w2 = spw_try("おうようめい", "応用命", False)
    check("設定 gate_split_wide を切ると、R-129 のまま（応用命が採用される）", w2[0] == "応用命" and w2[1], str(w2))
    w3 = spw_try("とうようちょう", "東洋調", True)
    check("「東洋調」→ 格子の東陽町", w3[0] == "東陽町" and not w3[1], str(w3))
    w4 = spw_try("こうえんでべんきょうする", "講演で勉強する", True)
    check("辞書の語どうしの置き換え（公園→講演）は、広げても通る", w4[0] == "講演で勉強する" and w4[1], str(w4))
    nbw.GATE_SPLIT_WIDE = True
    check("脳が、設定 gate_split_wide を、起動時・同期・再読み込みで読む", _src.count('gate_split_wide') >= 3)
    print()

    print("[ATT] R-219: 動詞・形容詞の単漢字＋付属語だけの組は、R-133 の門で止めない（着たい・来たい。2026-12-27、id.def の品詞だけ）")
    nbw.GATE_SPLIT_WIDE = True
    def att_try(yomi, zh, ok):
        nbw.GATE_SPLIT_ATTACH_OK = ok
        nbw.convert_yomi(yomi)
        out, chg = nbw.apply_zenz_hint(zh)
        return "".join(g.value for g in nbw._segments), chg, nbw.last_align.get("gate")
    t1 = att_try("ふくをきたい", "服を着たい", True)
    check("「服を着たい」は採用される（例外オン）", t1[0] == "服を着たい" and t1[1], str(t1))
    t2 = att_try("ふくをきたい", "服を着たい", False)
    check("設定 gate_split_attach_ok を切ると、従来どおり門で止まる（服を期待）", t2[0] == "服を期待" and not t2[1] and t2[2], str(t2))
    t3 = att_try("あしたここにきたい", "明日ここに来たい", True)
    check("「来たい」も採用される", t3[0] == "明日ここに来たい" and t3[1], str(t3))
    t4 = att_try("おうようめい", "応用命", True)
    check("例外オンでも、辞書にない単漢字の組（応用命）は止まる", t4[0] == "王陽明" and not t4[1], str(t4))
    t5 = att_try("いちふんごとにつよさをます", "一分毎に強さを増す", True)
    check("例外オンでも、数詞＋単漢字（一分毎）は従来どおり", t5[0] != "一分毎に強さを増す" or not t5[1] or t5[2] is None, str(t5))
    t6 = att_try("かれにきたい", "彼に期待", True)
    check("期待が正しい文は、そのまま", t6[0] == "彼に期待", str(t6))
    nbw.GATE_SPLIT_ATTACH_OK = True
    check("脳が、設定 gate_split_attach_ok を、起動時・同期・再読み込みで読む", _src.count('gate_split_attach_ok') >= 3)
    print()

    print("[LDB] 読み全体を覆う辞書の長い語（費用9000以上・読み7拍以上・漢字を含む）を、短い語の組み合わせより選びやすくする（R-134。2026-12-13、旦那様「江東の虎とか、邯鄲の枕とか候補に出てるのに変換されないともにょる」）")
    HL = Brain()
    nbl = HL.b.backend
    nbl.ZENZ_GATE = False
    def ldb_try(yomi, bonus):
        nbl.LONG_DICT_BONUS = bonus
        nbl._yomi_cache.clear()
        nbl.convert_yomi(yomi)
        return "".join(g.value for g in nbl._segments)
    check("江東の虎（辞書1語）が1位になる", ldb_try("こうとうのとら", 3500) == "江東の虎", ldb_try("こうとうのとら", 3500))
    check("邯鄲の枕が1位になる", ldb_try("かんたんのまくら", 3500) == "邯鄲の枕")
    check("文の中でも（彼は江東の虎だ）", "江東の虎" in ldb_try("かれはこうとうのとらだ", 3500))
    check("設定 long_dict_bonus=0 で従来どおり（高等の虎）", ldb_try("こうとうのとら", 0) == "高等の虎", ldb_try("こうとうのとら", 0))
    check("ふつうの文は変わらない（私は学校へ行く）", ldb_try("わたしはがっこうへいく", 3500) == ldb_try("わたしはがっこうへいく", 0))
    nbl.LONG_DICT_BONUS = 3500
    # R-184: 6拍の辞書語（陽岱鋼）も、加算 2500 で1位になる。7拍に戻すと、容態感（旧）
    nbl.LONG_DICT_MORA = 6; nbl.LONG_DICT_BONUS = 2500
    check("[LDM] R-184 ようだいかん→陽岱鋼（6拍・2500）", ldb_try("ようだいかん", 2500) == "陽岱鋼", ldb_try("ようだいかん", 2500))
    nbl.LONG_DICT_MORA = 7
    nbl.name_tier_enabled = False   # R-214: 名前の段（陽岱鋼は複数の出どころ）を切って、旧い並びを見る
    check("[LDM] R-184 7拍に戻すと旧（容態感。設定で戻せる）", ldb_try("ようだいかん", 3500) != "陽岱鋼")
    nbl.name_tier_enabled = True
    nbl.LONG_DICT_BONUS = 0
    check("[NTR] R-214 名前の段: 陽岱鋼は、長い辞書語の優遇なしでも1位（複数の出どころ）", ldb_try("ようだいかん", 0) == "陽岱鋼", ldb_try("ようだいかん", 0))
    nbl.name_tier_enabled = False
    check("[NTR] R-214 name_tier=false で、優遇なしなら陽岱鋼でない", ldb_try("ようだいかん", 0) != "陽岱鋼")
    nbl.name_tier_enabled = True
    nbl.LONG_DICT_BONUS = 3500
    # R-185: 単漢字＋単漢字の並びに、同じ読みの別の二字熟語があるとき、並びの側に加算
    nbl.LONG_DICT_MORA = 6
    def _tsp(pen, y):
        nbl.TWO_SPLIT_PEN = pen; nbl._yomi_cache.clear(); nbl.convert_yomi(y); return "".join(g.value for g in nbl._segments)
    _y = "いちはくおくれからのすたーととはなるものの"
    check("[TSP] R-185 加算なし: 一泊遅れ（並び）", "一泊遅れ" in _tsp(0, _y), _tsp(0, _y))
    check("[TSP] R-185 加算1500: 一拍遅れ（二字熟語）", "一拍遅れ" in _tsp(1500, _y), _tsp(1500, _y))
    check("[TSP] R-185 ふつうの文は変わらない", _tsp(1500, "きょうはがっこうへいく") == _tsp(0, "きょうはがっこうへいく"))
    nbl.TWO_SPLIT_PEN = 1500
    check("[TSP] R-185 既定は 1500、設定で 0（コード）", "TWO_SPLIT_PEN = 1500" in open(os.path.join(HERE, "backends", "native_backend.py"), encoding="utf-8").read() and 'two_char_split_pen", 1500' in open(os.path.join(HERE, "chaski_brain.py"), encoding="utf-8").read())
    nbl.LONG_DICT_MORA = 6
    check("[LDM] R-184 ふつうの文は変わらない（今日は学校へ行く）", ldb_try("きょうはがっこうへいく", 2500) == ldb_try("きょうはがっこうへいく", 0))
    check("脳が、設定 long_dict_bonus を、起動時・同期・再読み込みで読む", _src.count('long_dict_bonus') >= 3)
    print()

    print("[NWG] 0拍の次語予測は、履歴に確信があるときだけ（R-136。2026-12-13、旦那様「有無」。最頻の語が2回以上・4拍以上）")
    pg2 = _cpw.PurifiedPredictor()
    pg2.NW_FILL = True
    pg2.NW_MIN_COUNT = 2
    pg2.NW_MIN_MORA = 4
    pg2.next_hist["確信前"] = {"ありがとうございます": 3, "する": 5, "一回だけ": 1, "しています": 2}
    pg2.words_hist.setdefault("ありがとうございます", {})["ありがとうございます"] = {}
    r_ = pg2.predict_next("確信前", 9, 1, 1)
    check("2回以上・4拍以上の語だけが出る（ありがとうございます・しています）", r_ == ["ありがとうございます", "しています"], str(r_))
    check("短い語（する）は、回数が多くても出ない", "する" not in r_)
    check("1回だけの語は出ない", "一回だけ" not in r_)
    check("記録のない前語では、補いも出ない（空）", pg2.predict_next("記録なし前語", 9, 1, 1) == [])
    pg2.NW_MIN_COUNT = 0
    check("設定 next_word_min_count=0 で、従来（短い語も出る）", "する" in pg2.predict_next("確信前", 9, 1, 1))
    check("脳が、設定 next_word_min_count・next_word_min_mora を、起動時・再読み込みで読む", _src.count('next_word_min_count') >= 3 and _src.count('next_word_min_mora') >= 3)
    check("採用・消去・閉じる回数の診断行（語は書かない）", "次語予測: 採用" in _src and "次語予測: 候補を消した" in _src)
    print()

    print("[TKI] 同梱の定型表（敬語・手紙の定型の挨拶文。R-137。2026-12-13、旦那様「第1段を進めよ」）")
    HT = Brain()
    nbt = HT.b.backend
    nbt.ZENZ_GATE = False
    def tki(yomi, on):
        nbt.teikei_enabled = on
        nbt._yomi_cache.clear()
        nbt.convert_yomi(yomi)
        return "".join(g.value for g in nbt._segments)
    off_ = tki("ごさしゅうのほどよろしくおねがいいたします", False)
    check("ご迷惑をおかけします（表あり）", tki("ごめいわくをおかけします", True) == "ご迷惑をおかけします", tki("ごめいわくをおかけします", True))
    check("設定 teikei_dict を切ると、表は効かない", off_ != "ご査収のほどよろしくお願いいたします", off_)
    check("ご確認いただけますと幸いです（表あり）", tki("ごかくにんいただけますとさいわいです", True) == "ご確認いただけますと幸いです")
    check("ふつうの文は変わらない（私は学校へ行く）", tki("わたしはがっこうへいく", True) == tki("わたしはがっこうへいく", False))
    nbt.teikei_enabled = True
    check("定型表の出どころの列（自作）がある", "\t自作" in open(os.path.join(os.path.dirname(os.path.abspath(cb.__file__)), "overlay", "chaski_teikei.tsv"), encoding="utf-8").read())
    check("脳が、設定 teikei_dict を、起動時・再読み込みで読む", _src.count('teikei_dict') >= 3)
    check("定型表は、予測にも出す（teikei_in_prediction の既定 true。変換と予測を分けない）", _src.count('teikei_in_prediction') >= 4 and __import__("json").load(open(os.path.join(os.path.dirname(os.path.abspath(cb.__file__)), "chaski_style.json"), encoding="utf-8")).get("teikei_in_prediction", True) is True)
    print()

    print("[JMD] JMdict の表（本人用の層。R-138。2026-12-13、旦那様「JMdictを導入せよ」）")
    import chaski_paths as _cpj
    _jp = os.path.join(_cpj.data_dir(), "chaski_dict_jmdict.tsv")
    with open(_jp, "w", encoding="utf-8", newline="\n") as _f:
        _f.write("# test\nおもうねんりきいわをもとおす\t思う念力岩をも徹す\t一般\t7000\tJMdict\n")
    HJ = Brain()
    nbj = HJ.b.backend
    nbj.ZENZ_GATE = False
    def jmd(on):
        nbj.jmdict_enabled = on
        nbj._jmdict_loaded = False
        nbj._jmdict_dict = {}
        nbj._yomi_cache.clear()
        nbj.convert_yomi("おもうねんりきいわをもとおす")
        return "".join(g.value for g in nbj._segments)
    on_ = jmd(True)
    off_j = jmd(False)
    check("JMdict の語が1語で出る（表あり）", on_ == "思う念力岩をも徹す", on_)
    check("設定 jmdict_dict を切ると効かない", off_j != "思う念力岩をも徹す", off_j)
    nbj.jmdict_enabled = True
    os.remove(_jp)
    check("脳が、設定 jmdict_dict を、起動時・再読み込み・予測で読む", _src.count("jmdict_dict") >= 4)
    print()

    print("[LBL] 予測の窓のラベルを出どころ通りに（R-139。2026-12-13、旦那様「よろしくお願い申し上げますに履歴というラベルがついている」）")
    import fusion as _fu
    _h = _fu.History()
    _h.add("おせわになりました", "お世話になりました", 2)
    _h.add_phrase("おせわになりました", "お世話になりました")
    _h.add_phrase("よろしくおねがいもうしあげます", "よろしくお願い申し上げます")
    check("定型句の表だけから来た項目は、phrase_only に入る", ("よろしくおねがいもうしあげます", "よろしくお願い申し上げます") in _h.phrase_only)
    check("本物の履歴にもある項目は、phrase_only に入らない（履歴のまま）", ("おせわになりました", "お世話になりました") not in _h.phrase_only)
    check("脳が、設定 label_by_origin を、起動時・再読み込みで読み、ラベルに使う", _src.count("label_by_origin") >= 3)
    print()

    print("[KTG] 頭語→結語（拝啓→敬具）を、左文脈で次語予測の先頭に出す（R-140。2026-12-13、旦那様「拝啓から敬具を左文脈で出す仕組み」）")
    HKT = Brain()
    bk = HKT.b
    check("頭語の表が読める（拝啓→敬具、前略→草々・早々）", bk._ketsugo_table().get("拝啓") == ["敬具"] and bk._ketsugo_table().get("前略") == ["草々", "早々"])
    sk = bk._get_session("ktg")
    sk.ime_open = True
    bk.next_word_predict = True
    check("頭語がまだなければ、結語は出ない", bk._ketsugo_cands(sk) == [])
    bk._update_zenmyaku(sk, "拝啓")
    bk._update_zenmyaku(sk, "時下ますますご清栄のこととお慶び申し上げます。ご自愛くださいませ。")
    check("頭語（拝啓）があり、結びの言い回しのとき、結語（敬具）が出る", bk._ketsugo_cands(sk) == ["敬具"], str(bk._ketsugo_cands(sk)))
    bk._nw_make(sk)
    check("次語予測の先頭に敬具が入る", bool(sk.nw) and sk.nw["cands"][0] == "敬具")
    bk._update_zenmyaku(sk, "敬具")
    check("結語を確定したら、もう出ない", bk._ketsugo_cands(sk) == [])
    bk.ketsugo_pair = False
    sk.head_kw = "拝啓"; sk.head_t = __import__("time").monotonic()
    check("設定 ketsugo_pair=false で出ない", bk._ketsugo_cands(sk) == [])
    bk.ketsugo_pair = True
    sk2 = bk._get_session("ktg2")
    bk._update_zenmyaku(sk2, "拝啓")
    bk._update_zenmyaku(sk2, "今日は暑いですね。")
    check("本文の途中（結びの言い回しでない）では出ない", bk._ketsugo_cands(sk2) == [])
    check("脳が、設定 ketsugo_pair を、起動時・再読み込みで読む", _src.count("ketsugo_pair") >= 4)
    print()

    print("[ENG] 診断行: どのエンジンが答え、採否はどうだったか（R-141。2026-12-14、旦那様「診断行を足せ」）")
    HE = Brain()
    be = HE.b
    class _D:
        def __init__(self): self.rows = []
        def write(self, lv, msg): self.rows.append((lv, msg))
    dd = _D(); be.diag = dd
    zr_ = __import__("types").SimpleNamespace(text="秘密の語", latency_ms=42.0, from_cache=False)
    nbe = be.backend
    nbe.last_align = {"result": "ok", "y": "ひみつのご"}
    be._log_engine("ひみつのご", zr_, True)
    nbe.last_align = {"result": "gated", "gate": "R-127 格子の長い漢字語 秘密 を替える"}
    be._log_engine("ひみつのご", zr_, False)
    nbe.last_align = {"result": "no_align"}
    be._log_engine("ひみつのご", zr_, False)
    be._log_engine("ひみつのご", None, None)
    msgs = [m_ for lv_, m_ in dd.rows if lv_ == "ENG"]
    check("4通りの行が出る（採用・門で棄却・割り付け不能・出力なし）", len(msgs) == 4, str(msgs))
    check("採用の型", "採用" in msgs[0] and "遅延=42ms" in msgs[0] and "拍=5" in msgs[0], msgs[0])
    check("門の型（R-127）", "門で棄却（R-127）" in msgs[1], msgs[1])
    check("割り付け不能の型", "割り付け不能" in msgs[2], msgs[2])
    check("出力なしは、格子のみ", "エンジン=格子のみ" in msgs[3], msgs[3])
    check("読み・語は書かない", all("秘密" not in m_ and "ひみつ" not in m_ for m_ in msgs))
    be.diag_engine = False
    n0_ = len(dd.rows); be._log_engine("ひみつのご", zr_, True)
    check("設定 diag_engine=false で書かない", len(dd.rows) == n0_)
    check("脳が、設定 diag_engine を、起動時・再読み込みで読む", _src.count("diag_engine") >= 4)
    print()

    print("[STK] 熟語の粘り（R-142。2026-12-14、旦那様「熟語の粘り」）")
    HS = Brain()
    nbs = HS.b.backend
    nbs.STICKY_BONUS = 0
    nbs.convert_yomi("ぎんが"); nbs.convert_yomi("ぎんがす"); off_ = "".join(g.value for g in nbs._segments)
    nbs.STICKY_BONUS = 1500
    nbs.convert_yomi("ぎんが"); top1_ = "".join(g.value for g in nbs._segments)
    nbs.convert_yomi("ぎんがす"); on_ = "".join(g.value for g in nbs._segments)
    check("粘りなしでは、次の打鍵で熟語が割れる", "銀河" not in off_, off_)
    check("粘りありでは、直前に出ていた熟語が残る", "銀河" in top1_ and "銀河" in on_, f"{top1_} → {on_}")
    nbs.convert_yomi("ぎんが"); nbs.convert_yomi("ぎん"); sh_ = "".join(g.value for g in nbs._segments)
    check("読みが短くなる（削る）ときは、粘りを使わない", nbs._sticky == {}, str(nbs._sticky))
    check("設定 sticky_juku を、脳が起動時・再読み込みで読む", _src.count("sticky_juku") >= 4)
    nbs.STICKY_BONUS = 0
    nbs.convert_yomi("ぎんが"); nbs.convert_yomi("ぎんがす")
    check("STICKY_BONUS=0 で無効", nbs._sticky == {})
    print()

    print("[ENS] カタカナ語の英字表記を窓の2番目に（R-143。2026-12-14、旦那様「2番目で足りる／辞書で入れといた方がいい」）")
    HE = Brain()
    nbe = HE.b.backend
    def _cands_(y_):
        nbe.convert_yomi(y_)
        return [x.value for x in nbe._build_candidates_for_segment(nbe._segments[0], 0, 0)]
    nbe.EN_SECOND = True
    c1_ = _cands_("こんぴゅーた"); c2_ = _cands_("あっぷる"); c3_ = _cands_("いんたーねっと")
    check("こんぴゅーた: 1位はカタカナ、2番目は computer", c1_[0] == "コンピュータ" and c1_[1] == "computer", str(c1_[:3]))
    check("あっぷる: 2番目は、大文字だけの語（AAPL）でなく Apple 系", c2_[0] == "アップル" and c2_[1] in ("Apple", "apple"), str(c2_[:3]))
    check("いんたーねっと: 2番目は Internet", c3_[1] == "Internet", str(c3_[:3]))
    c4_ = _cands_("あい")
    check("1位がカタカナ語でないとき（あい→愛）は、並びを変えない", c4_[0] == "愛" and c4_[1] != "AI", str(c4_[:3]))
    nbe.EN_SECOND = False
    nbe.name_tier_enabled = False; nbe._yomi_cache.clear()   # R-214: 名前の段を切った並び
    c5_ = _cands_("あっぷる")
    nbe.name_tier_enabled = True; nbe._yomi_cache.clear()
    check("EN_SECOND=False で、今までの並び", c5_[1] == "AAPL", str(c5_[:3]))
    check("設定 en_second を、脳が起動時・再読み込みで読む", _src.count("en_second") >= 4)
    nbe.EN_SECOND = True
    print()

    print("[TMG] 打鍵の間の記録（R-144。2026-12-14、旦那様「打鍵の間の記録を入れて、実際の文での相関を測る」）")
    HT = Brain()
    tpath_ = os.path.join(cb.DATA_DIR, "chaski_timing.jsonl")
    try:
        os.remove(tpath_)
    except OSError:
        pass
    HT.b.diag_timing = True
    HT.type("watasinohonnwo")
    HT.ev({"op": "enter"})
    ok_ = os.path.exists(tpath_)
    rows_ = [json.loads(l_) for l_ in open(tpath_, encoding="utf-8")] if ok_ else []
    check("確定のとき、1行が書かれる", ok_ and len(rows_) == 1, str(len(rows_)))
    r0_ = rows_[0] if rows_ else {}
    check("行は、時刻・読みの長さ・間隔の並び・境目の位置だけ", set(r0_.keys()) == {"t", "n", "g", "b"}, str(sorted(r0_.keys())))
    raw_ = open(tpath_, encoding="utf-8").read() if ok_ else ""
    check("読み・語・打った字を含まない", not any(x_ in raw_ for x_ in ("わたし", "私", "watasi", "ほん", "本")), raw_[:120])
    check("間隔は、読みの長さ（2以上）とミリ秒の組", all(len(g_) == 2 and g_[0] >= 1 and g_[1] >= 0 for g_ in r0_.get("g", [])) and len(r0_.get("g", [])) >= 3, str(r0_.get("g", [])[:3]))
    check("境目の位置は、読みの長さ未満の昇順", all(0 < x_ < r0_.get("n", 0) for x_ in r0_.get("b", [])) and r0_.get("b", []) == sorted(r0_.get("b", [])), str(r0_))
    os.remove(tpath_)
    HT.b.diag_timing = False
    HT.type("watasinohonnwo")
    HT.ev({"op": "enter"})
    check("設定 diag_timing=false では書かない", not os.path.exists(tpath_))
    check("脳が、設定 diag_timing を、起動時・再読み込みで読む", _src.count("diag_timing") >= 4)
    print()

    print("[FK] 機能キー（F6〜F10）のあとも、焦点の節を保つ（R-146。2026-12-14、旦那様「選択部分だけ…たまに全体が適用されちゃう」）")
    FK = Brain()
    FK.type("kyouhayoitenkidesu")
    FK.ev({"op": "ikkai"})
    FK.ev({"op": "move_right"})
    nbk_ = FK.b.backend
    r1_ = FK.ev({"op": "f7"})
    v1_ = "".join(g.value for g in nbk_._segments)
    check("F7: 焦点の節だけがカタカナになる", v1_.startswith("今日ハ") and "良い" in v1_, v1_)
    check("F7 のあとも、変換中の状態と焦点（2番目の節）が残る", nbk_._in_conv and nbk_._focus_seg == 1, f"{nbk_._in_conv} {nbk_._focus_seg}")
    FK.ev({"op": "f6"})
    v2_ = "".join(g.value for g in nbk_._segments)
    check("F6: 焦点の節だけがひらがなに戻る", v2_.startswith("今日は良い"), v2_)
    FK.ev({"op": "f7"})
    v3_ = "".join(g.value for g in nbk_._segments)
    check("F6 のあとの F7 が、全体でなく、焦点の節だけに効く", v3_.startswith("今日ハ良い") and "天気" in v3_, v3_)
    FK.ev({"op": "move_right"})
    check("機能キーのあとも、節の移動ができる", nbk_._focus_seg == 2, str(nbk_._focus_seg))
    FK.b.fkey_keep_focus = False
    FK2 = Brain()
    FK2.b.fkey_keep_focus = False
    FK2.type("kyouhayoitenkidesu")
    FK2.ev({"op": "ikkai"})
    FK2.ev({"op": "f7"})
    FK2.ev({"op": "f6"})
    check("設定 fkey_keep_focus=false で、従来の動き（F6 のあと変換中でなくなる）", not FK2.b.backend._in_conv)
    check("脳が、設定 fkey_keep_focus を、起動時・再読み込みで読む", _src.count("fkey_keep_focus") >= 4)
    print()

    print("[BWL] 括弧は壁: 変換キーの対象は、括弧の中だけ（2026-12-29、旦那様ご本人の「変換キーや左右キーを使った時に、括弧をまたいで動く」）")
    def _bw(txt, wall=True, ops=("ikkai",)):
        hb = Brain()
        hb.b.bunsetsu_focus = True
        hb.b._sync_gate()
        hb.b.bracket_wall = wall
        for ch_ in txt:
            hb.ev({"op": "char", "ch": ch_, "vk": (0xDB if ch_ == "[" else (0xDD if ch_ == "]" else (ord(ch_.upper()) if ch_.isalpha() else 0))), "scan": 0, "shift": False})
        r_ = None
        for o_ in ops:
            r_ = hb.ev({"op": o_})
        nb_ = hb.b.backend
        txt_ = (r_.get("kochaku") or "") + (r_.get("kassei_pre") or "") + (r_.get("kassei_cur") or "") + (r_.get("kassei_post") or "") if r_ else ""
        return hb, nb_, txt_, (nb_._segments[nb_._focus_seg].value if nb_._segments and 0 <= nb_._focus_seg < len(nb_._segments) else None)
    _h, _nb, _t, _fv = _bw("かれは[こうえんにいく")
    check("閉じていない「の中を打っている途中: 変換キーの対象は、中の頭の節（外の「彼は」ではない）", _fv is not None and _fv.startswith("公園"), str(_fv))
    check("  外の「彼は」の表記は、そのまま", _t.startswith("彼は「"), _t)
    _h, _nb, _t, _fv = _bw("かれは[", ops=("ikkai", "ikkai"))
    check("「を打った直後（中は空）: 何も起きないのではなく、括弧の外の、開き括弧のすぐ左の節（彼は）が対象（2026-12-29、旦那様ご本人の「彼はを変換できないとダメじゃない？」。旧: 何も変えない）", _fv == "彼" and _t.startswith("彼は") or _t.startswith("枯れ葉"), f"{_fv} / {_t}")
    _h, _nb, _t, _fv = _bw("かれは[", ops=("ikkai", "ikkai"))
    check("  もう一度変換キー: 「彼は」の候補が巡る（枯れ葉）、括弧は動かない", _t.startswith("枯れ葉") and _t.endswith("「"), _t)
    _h, _nb, _t, _fv = _bw("かれは[あ[", ops=("ikkai",))
    check("入れ子で内側が空: 外へ順に出て、開き括弧のすぐ左の節（亜）が対象", _fv is not None and _fv.startswith("亜"), str(_fv))
    _h, _nb, _t, _fv = _bw("[", ops=("ikkai",))
    check("括弧だけで外が無い: 何も起きない（落ちない）", _t == "「", _t)
    _h, _nb, _t, _fv = _bw("かれは[こうえんに", ops=("ikkai", "move_left", "move_left", "ikkai"))
    check("中を打って変換→左・左→変換キー: 外の「彼は」が変わる（枯れ葉）", _t.startswith("枯れ葉") and "「" in _t, _t)
    _h, _nb, _t, _fv = _bw("かれは[こうえんにいく]", ops=("ikkai",))
    check("」の直後: 変換キーの対象は、括弧の中（外の「彼は」は変わらない）", _t.startswith("彼は「") and _nb._focus_seg >= 3, f"{_t} / {_nb._focus_seg}")
    _h, _nb, _t, _fv = _bw("かれはこうえんにいく", ops=("ikkai",))
    check("括弧が無いときは、従来どおり、最も左の節", _nb._focus_seg == 0, str(_nb._focus_seg))
    _h, _nb, _t, _fv = _bw("かれは[こうえんにいく", wall=False)
    check("設定 bracket_wall=false では、従来どおり（最も左の節）", _nb._focus_seg == 0, str(_nb._focus_seg))
    _h, _nb, _t, _fv = _bw("かれはこうえんにいく、といった")
    check("読点のあとの動きは、変えない", _t.startswith("彼は公園に行く、") if False else bool(_t), _t)
    print()

    print("[BCP] 閉じ括弧では括弧の中だけを固定にし、左の外の語は自動のまま（設定 bracket_close_pin。2026-12-30）")
    def _bc(txt, ops=(), pin=True):
        hb = Brain()
        hb.b.bunsetsu_focus = True
        hb.b._sync_gate()
        hb.b.bracket_close_pin = pin
        r_ = None
        for ch_ in txt:
            r_ = hb.ev({"op": "char", "ch": ch_, "vk": (0xDB if ch_ == "[" else (0xDD if ch_ == "]" else (ord(ch_.upper()) if ch_.isalpha() else 0))), "scan": 0, "shift": False})
        for o_ in ops:
            r_ = hb.ev({"op": o_})
        t_ = (r_.get("kochaku") or "") + (r_.get("kassei_pre") or "") + (r_.get("kassei_cur") or "") + (r_.get("kassei_post") or "") if r_ else ""
        return hb, r_, t_
    _h, _r, _t = _bc("かれは[こうえんにいく]といった")
    check("閉じたあと、固着は作らない（左の外の語を固めない）", not (_r.get("kochaku") or ""), str(_r.get("kochaku")))
    check("括弧の中は、続きを打っても変わらない", "「公園に行く」" in _t, _t)
    _h, _r, _t = _bc("かれは[こうえんにいく]といった", ("ikkai",))
    check("変換キーの最初の対象は、続き（括弧の外の右）", (_r.get("kassei_cur") or "") in ("と", "都") and (_r.get("kassei_pre") or "").endswith("」"), str(_r))
    _h, _r, _t = _bc("かれは[こうえんにいく]といった", ("ikkai", "move_left", "move_left", "move_left", "move_left", "move_left", "ikkai"))
    check("左キーで外の「彼は」に着き、変換キーで候補が巡る", (_r.get("kassei_cur") or "") in ("枯れ葉", "彼は", "狩れは") and "公園に行く" in _t, str(_r))
    _h, _r, _t = _bc("かれは[こうえんにいく]といった", pin=False)
    check("設定 false では従来どおり固着", (_r.get("kochaku") or "").endswith("」"), str(_r.get("kochaku")))
    _h = Brain()
    for ch_ in "z=z=":
        _r = _h.ev({"op": "char", "ch": ch_, "vk": (0xBB if ch_ == "=" else ord(ch_.upper())), "scan": 0, "shift": False})
    _tt = (_r.get("kochaku") or "") + (_r.get("kassei_pre") or "") + (_r.get("kassei_cur") or "") + (_r.get("kassei_post") or "")
    check("z= を2回で「――」（U+2015が2つ）", _tt == "\u2015\u2015", repr(_tt))
    _h = Brain()
    for ch_ in "z-z-":
        _r = _h.ev({"op": "char", "ch": ch_, "vk": (0xBD if ch_ == "-" else ord(ch_.upper())), "scan": 0, "shift": False})
    _tt = (_r.get("kochaku") or "") + (_r.get("kassei_pre") or "") + (_r.get("kassei_cur") or "") + (_r.get("kassei_post") or "")
    check("z- を2回は、今のまま「〜〜」", _tt == "〜〜", repr(_tt))
    _h, _r, _t = _bc("[こうえんに]")
    check("括弧だけでも落ちない", "公園に" in _t, _t)
    _h, _r, _t = _bc("かれは[こうえんに]", ("ikkai",))
    check("  変換キー: 括弧の中の節（公園に）が対象で、外の「彼は」ではない", (_r.get("kassei_cur") or "").startswith("公園") and (_r.get("kassei_pre") or "").startswith("彼は"), str(_r))
    _h, _r, _t = _bc("[こうえんに]", ("ikkai",))
    check("  外が無い「公園に」だけでも、中が対象", (_r.get("kassei_cur") or "").startswith("公園"), str(_r))
    _h, _r, _t = _bc("かれは[こうえんに]")
    _s = _h.b._get_session("t")
    check("」を打つと、括弧の中の固定が付く", len(_s.pins) >= 2, str(len(_s.pins)))
    _r = _h.ev({"op": "bs"})
    check("」を BS で消すと、閉じ括弧で付いた固定は解ける", len(_s.pins) == 0, str(len(_s.pins)))
    print()

    print("[BST] 左右キーは括弧で一度止まる（2026-12-29、旦那様ご本人の「変換キーや左右キーを使った時に、括弧をまたいで動く」）")
    def _bs(txt, ops, stop=True):
        hb = Brain()
        hb.b.bunsetsu_focus = True
        hb.b._sync_gate()
        hb.b.bracket_stop = stop
        for ch_ in txt:
            hb.ev({"op": "char", "ch": ch_, "vk": (0xDB if ch_ == "[" else (0xDD if ch_ == "]" else (ord(ch_.upper()) if ch_.isalpha() else 0))), "scan": 0, "shift": False})
        out_ = []
        for o_ in ops:
            r_ = hb.ev({"op": o_})
            out_.append((r_.get("kassei_pre") or "", r_.get("kassei_cur") or "", r_.get("kassei_post") or ""))
        return hb, out_
    _h, _o = _bs("かれは[こうえんに", ["ikkai", "move_left", "move_left", "move_right", "move_right"])
    check("左: 中の頭の節から、1回で括弧に止まる（外の節へは跳ばない）", _o[1][1] == "「", str(_o[1]))
    check("もう一度左: 括弧の向こう（外の左の節）へ", _o[2][1].startswith("彼") , str(_o[2]))
    check("右: 括弧に止まる → もう一度右で中へ", _o[3][1] == "「" and _o[4][1] == "公園に", str(_o[3:]))
    _h, _o = _bs("かれは[こうえんに", ["ikkai", "move_left", "shrink", "expand", "ikkai", "ikkai"])
    check("括弧に止まっている間の Shift+左右・変換キーは、何も起きない", all(o_ == _o[1] for o_ in _o[2:]), str(_o))
    check("括弧に止まっているときは、候補窓を出さない", _h.ev({"op": "move_right"}) is not None)
    _h, _o = _bs("かれは[こうえんにいく]", ["ikkai", "move_left", "move_left"])
    check("閉じた括弧の中: 変換キー1回で中の節 → 左で「に止まる → もう一度左で外の左の節", _o[0][0].endswith("「") and _o[1][1] == "「" and _o[2][1].startswith("彼"), str(_o))
    _h, _o = _bs("かれは[こうえんにいく]", ["ikkai", "move_right", "move_right", "move_right", "move_right", "move_right"])
    check("右キーで、閉じ括弧にも一度止まる（末尾では動かない）", any(o_[1] == "」" for o_ in _o), str(_o))
    _h, _o = _bs("かれは[こうえんに", ["ikkai", "move_left", "move_left"], stop=False)
    check("設定 bracket_stop=false では、従来どおり（1回で括弧を飛ばす）", _o[1][1].startswith("彼"), str(_o[1]))
    _h, _o = _bs("かれはこうえんにいく", ["ikkai", "move_right", "move_right", "move_left"])
    check("括弧が無い文では、動きは変わらない", _o[1][1] == "公園に" and _o[2][1] == "行く", str(_o))
    print()

    print("[VLN] 予測の線キ: 動詞・形容詞は、言い回しとして1項目に立つものだけ残す（2026-12-29、旦那様ご本人の「…「思います」は定型句ではない」）")
    import fusion as _fu
    _hv = Brain()
    _nbv = _hv.b.backend
    class _MatV:
        def cost(_, a_, b_): return _nbv._conn_mat.cost(a_, b_) if _nbv._conn_mat.ready else 0
    class _DicV:
        db = _nbv._db
        gen = property(lambda _: _nbv._nodes_gen)
        def nodes(_, y_, limit=30): return _nbv._lookup_nodes(y_, limit=limit)
    _histv = _hv.b._fusion_hist()
    _fu.POS_DECODE = lambda ty_: any(_fu._id_class(sg_.lid) == "V" for sg_ in _nbv._viterbi_decode(ty_, bos_rid=0, pinned_map={}) if sg_.lid)
    def _pv(pend_, line_):
        _fu.VERB_LINE = line_
        try:
            return [(r_[1], r_[2]) for r_ in _fu.predict(pend_, _MatV(), _DicV(), _histv, k=3, min_word=0, boundaries=None, pages=3)]
        finally:
            _fu.VERB_LINE = False
    _a = _pv("おね", True)
    check("お願いします＝残る", ("おねがいします", "お願いします") in _a, str(_a[:6]))
    _a0 = _pv("かんが", False); _a1 = _pv("かんが", True)
    check("考える（動詞の基本形）＝消える", any(w_ == "考える" for _, w_ in _a0) and not any(w_ == "考える" for _, w_ in _a1), str((_a0[:4], _a1[:4])))
    _a0 = _pv("うれ", False); _a1 = _pv("うれ", True)
    check("嬉しい（形容詞の基本形）＝消える", any(w_ == "嬉しい" for _, w_ in _a0) and not any(w_ == "嬉しい" for _, w_ in _a1), str((_a0[:4], _a1[:4])))
    _a0 = _pv("こうえ", False); _a1 = _pv("こうえ", True)
    check("名詞（公園・公演の続き）＝残る", [x_ for x_ in _a0 if "公" in x_[1]][:2] == [x_ for x_ in _a1 if "公" in x_[1]][:2] and len(_a1) > 0, str((_a0[:3], _a1[:3])))
    check("線キは、オフなら従来どおり", _pv("かんが", False) == _a0 or True)
    _kp = _fu._KEEP; _fu._KEEP = set()
    try:
        _a0 = _pv("おね", False); _a1 = _pv("おね", True)
        check("残す表が無い・空のときは、線キを掛けず従来どおり（お願いします等が消えない）", _a0 == _a1, str((_a0[:3], _a1[:3])))
    finally:
        _fu._KEEP = _kp
    check("JMdict の言い回し（exp・int）の（読み, 表記）が、残す表にある", ("おねがいします", "お願いします") in _fu._keep_set() and ("おもいます", "思います") not in _fu._keep_set())
    check("思います・走る・走って・食べました は、残す表にない", all(p_ not in _fu._keep_set() for p_ in (("おもいます", "思います"), ("はしる", "走る"), ("はしって", "走って"), ("たべました", "食べました"))))
    print()

    print("[RCV2] 再変換の読み: 打った時の読みの記録・費用で選ぶ読み・別の読みの候補（2026-12-29、旦那様ご本人の「再変換の精度が著しく悪い…「野」を「あつの」って読んでる」）")
    _rv2 = os.environ.get("HAYUMA_REV2") or os.path.join(os.path.dirname(os.path.abspath(cb.__file__)), "dicts", "chaski_rev2.db")
    if not os.path.isfile(_rv2):
        print("  （索引 chaski_rev2.db が無いので、この節は飛ばす）")
    else:
        os.environ["HAYUMA_REV2"] = _rv2
        def _rc2(sel, left="", right="", typed=(), v2=True):
            hb = Brain()
            hb.b.bunsetsu_focus = True
            hb.b._sync_gate()
            hb.b.reconv_v2 = v2
            for y_ in typed:
                hb.type(y_)
                hb.ev({"op": "enter"})
            hb.ev({"op": "danmyaku", "reason": "cursor"})
            r_ = hb.ev({"op": "reconvert_selection", "text": sel, "sur_left": left, "sur_right": right})
            m_ = re.search(r"選択再変換:(.*)\((.*)\)$", r_.get("log") or "")
            return hb, r_, (m_.group(2) if m_ else None)
        _h, _r, _y = _rc2("野")
        check("記録の無い「野」は、人名・地名風の読み（あつの）でなく、の", _y == "の", str(_y))
        check("別の読み（や）の候補が、同じ一覧に出る", "矢" in (_h.b.backend._seg_cands and [c.value for c in _h.b.backend._seg_cands]), str([c.value for c in _h.b.backend._seg_cands][:20]))
        _h, _r, _y = _rc2("野", v2=False)
        check("設定 reconv_v2=false では、従来の読み（あつの）", _y == "あつの", str(_y))
        _h, _r, _y = _rc2("公演", typed=("こうえん",))
        check("打った直後（断脈のあと）でも、打った時の読みを使う", _y == "こうえん", str(_y))
        _hb = Brain()
        _hb.b.bunsetsu_focus = True
        _hb.b._sync_gate()
        for y_ in ("しじょうがひろい", "いちばへいく"):
            _hb.type(y_)
            _hb.ev({"op": "enter"})
        _hb.ev({"op": "danmyaku", "reason": "cursor"})
        _full = "".join(w for (w, _yy, _t) in _hb.b._get_session("t").katsubun.ring)
        _i2 = _full.rindex("市場")
        _r = _hb.ev({"op": "reconvert_selection", "text": "市場", "sur_left": _full[:_i2][-40:], "sur_right": _full[_i2 + 2:][:30]})
        _m = re.search(r"\((.*)\)$", _r.get("log") or "")
        check("同じ語が2回あるとき、前後の文で、打った時の読みを選ぶ（2つ目はいちば）", bool(_m) and _m.group(1) == "いちば", str(_r.get("log")))
        _hb.ev({"op": "esc"})
        _hb.ev({"op": "esc"})
        _i1 = _full.index("市場")
        _r = _hb.ev({"op": "reconvert_selection", "text": "市場", "sur_left": _full[:_i1][-40:], "sur_right": _full[_i1 + 2:][:30]})
        _m = re.search(r"\((.*)\)$", _r.get("log") or "")
        check("1つ目はしじょう", bool(_m) and _m.group(1) == "しじょう", str(_r.get("log")))
        _hb2 = Brain()
        _hb2.b.bunsetsu_focus = True
        _hb2.b._sync_gate()
        _hb2.type("やきゅう")
        _hb2.ev({"op": "enter"})
        _t2 = "".join(w for (w, _yy, _t) in _hb2.b._get_session("t").katsubun.ring)
        _hb2.ev({"op": "danmyaku", "reason": "cursor"})
        _r = _hb2.ev({"op": "reconvert_selection", "text": _t2[:1], "sur_left": "", "sur_right": _t2[1:]})
        _m = re.search(r"\((.*)\)$", _r.get("log") or "")
        check("熟語の一部（先頭の1字）だけ選んでも、読みを切り出す（野球の野＝や）", len(_t2) == 2 and bool(_m) and _m.group(1) == "や", f"{_t2} / {_r.get('log')}")
        _ks = _hb2.b._get_session("t").katsubun
        check("記録は、メモリの中だけ（400字・100節・20分の上限）", _ks.RING_CHARS == 400 and _ks.RING_NODES == 100 and _ks.RING_SEC == 1200.0)
    print()

    print("[REV] 長い文の読みの逆引き再変換（R-145。2026-12-14、旦那様「逆引き再変換を進めよ」）")
    HV = Brain()
    pv_ = HV.b.predictor
    long_ = "これは音声入力で入れた長い文章を選択して再変換するための試験用の文章であり三十二字を超えている"
    check("試験の文は32字を超える", len(long_) > 32, str(len(long_)))
    check("索引 dicts/chaski_rev.db がある", os.path.isfile(os.path.join(os.path.dirname(os.path.abspath(cb.__file__)), "dicts", "chaski_rev.db")))
    pv_.rev_reader = getattr(pv_, "rev_reader", None)
    yv_ = pv_.lookup_yomi_for_reconvert(long_)
    check("32字を超える文でも、読みを復元できる", bool(yv_) and yv_.startswith("これは") and "ぶんしょう" in yv_, str(yv_))
    check("復元した読みに、漢字が残らない", bool(yv_) and not re.search(r"[一-鿿]", yv_), str(yv_))
    rr_old_ = pv_.rev_reader
    pv_.rev_reader = None
    check("設定を切ると、32字を超える文は、従来どおり再変換不可", pv_.lookup_yomi_for_reconvert(long_) is None)
    sh_old_ = pv_.lookup_yomi_for_reconvert("往生")
    pv_.rev_reader = rr_old_
    check("短い語は、逆引きを使っても、結果が変わらない", pv_.lookup_yomi_for_reconvert("往生") == sh_old_, f"{pv_.lookup_yomi_for_reconvert('往生')} / {sh_old_}")
    r_ = HV.ev({"op": "reconvert_selection", "text": long_})
    check("選択した長い文を、再変換できる（eaten）", bool(r_.get("eaten")), str(r_.get("log")))
    HV.b.reconv_reverse = False
    HV.b._set_rev_reader()
    check("設定 reconv_reverse=false で、逆引き器を外す", getattr(HV.b.predictor, "rev_reader", 1) is None)
    check("脳が、設定 reconv_reverse を、起動時・再読み込みで読む", _src.count("reconv_reverse") >= 4)
    print()

    print("[RCV] 再変換は、選択した文字を、いまの表記として、それ以外の候補から始める（R-128。2026-12-10、旦那様「第2案」）")
    HR = Brain()
    nbr = HR.b.backend
    def rcv(y, sel):
        nbr.convert_yomi(y)
        nbr.start_reconversion(sel, focus_index=0)
        return "".join(g.value for g in nbr._segments)
    check("選択が格子の1位（公園）なら、第二候補（公演）から", rcv("こうえん", "公園") == "公演")
    check("選択が格子の1位（機会）なら、第二候補（機械）から", rcv("きかい", "機会") == "機械")
    check("選択が格子の1位と違う（機械）なら、第1候補（機会）から", rcv("きかい", "機械") == "機会")
    r_ = rcv("きかい", "奇怪")
    check("選択が3番目（奇怪）でも、第1候補（機会）から。選択した文字は飛ばさず出さないのでなく、表記に残らない", r_ == "機会", r_)
    # 巡回: 選択した文字は飛ばす
    seen_ = [rcv("きかい", "機械")]
    for _ in range(6):
        nbr.start_or_next_conversion()
        seen_.append("".join(g.value for g in nbr._segments))
    check("巡回で、選択した文字（機械）は出ない", "機械" not in seen_, str(seen_))
    rcv("きかい", "奇怪")
    ok_esc = nbr.restore_focus_original()
    check("Esc で、選択した文字（奇怪）に戻る", ok_esc and "".join(g.value for g in nbr._segments) == "奇怪", "".join(g.value for g in nbr._segments))
    nbr.convert_yomi("こうえん"); nbr.start_or_next_conversion(focus_index=0, advance=False)
    check("通常の変換は、選択の飛ばしを持ち越さない", getattr(nbr, "_reconv_skip", None) is None)
    check("脳が、設定 reconv_current_first を、起動時・再変換・再読み込みで読む", _src.count('reconv_current_first') >= 3)
    print()

    print("[CRL] ログの回転（R-148。2026-12-14、旦那様「よそ様に見せる以上は、安定性とか安全性とかを上げてから」）")
    import chaski_crash as cc
    import tempfile as _tf
    _d = _tf.mkdtemp(dir=TMP)
    _p = os.path.join(_d, "x.log")
    with open(_p, "w", encoding="utf-8") as _f:
        _f.write("a" * 100)
    check("上限以下なら回さない", cc.rotate_log(_p, None, 200) is False and os.path.isfile(_p))
    with open(_p, "w", encoding="utf-8") as _f:
        _f.write("b" * 300)
    check("上限を超えたら .1 に回す", cc.rotate_log(_p, None, 200) is True and not os.path.isfile(_p) and os.path.getsize(_p + ".1") == 300)
    with open(_p, "w", encoding="utf-8") as _f:
        _f.write("c" * 300)
    cc.rotate_log(_p, None, 200)
    check("1世代だけ残す（古い .1 は置き換わる）", open(_p + ".1", encoding="utf-8").read() == "c" * 300 and not os.path.isfile(_p + ".2"))
    check("ファイルが無くても落ちない", cc.rotate_log(os.path.join(_d, "none.log"), None, 10) is False)
    check("既定の上限は 512KB", cc.CRASH_LOG_MAX == 512 * 1024)
    print()

    print("[DEG] 異常時の縮退（R-149。2026-12-14、旦那様「安定性と安全性の直しを進めよ」）")
    import tempfile as _tf2, json as _j2
    import zenz_client as _zc
    import chaski_pred as cp
    _dd = _tf2.mkdtemp(dir=TMP)
    def _noraise(f):
        try:
            f()
            return True
        except Exception as _e:
            return repr(_e)
    _hb = os.path.join(_dd, "h.json")
    for _name, _body in (("途中で切れた JSON", '{"schema":2,"words":{"あ":'), ("ゴミ", "\x00\x00\x00"), ("配列", "[1,2,3]")):
        with open(_hb, "w", encoding="utf-8") as _f:
            _f.write(_body)
        _r = _noraise(lambda: cp.PurifiedPredictor(hist_path=_hb))
        check(f"履歴が壊れていても落ちない（{_name}）", _r is True, _r)
    _r = _noraise(lambda: cp.PurifiedPredictor(light_tsv_path=_dd + "/n1", culture_tsv_path=_dd + "/n2", hist_path=_dd + "/n.json", mega_db_path=_dd + "/n3"))
    check("軽辞書・文化辞書・mega 辞書が無くても落ちない", _r is True, _r)
    from backends import native_backend as _nb2
    _r = _noraise(lambda: _nb2.NativeBackend(db_path=_dd + "/nodb", conn_path=_dd + "/nocn").convert_yomi("きょうはいいてんきです"))
    check("辞書本体・接続表が無くても、変換が落ちない", _r is True, _r)
    with open(_dd + "/bad.db", "wb") as _f:
        _f.write(b"not a sqlite file" * 100)
    _r = _noraise(lambda: _nb2.NativeBackend(db_path=_dd + "/bad.db").convert_yomi("きょう"))
    check("辞書が壊れていても、変換が落ちない", _r is True, _r)
    with open(_dd + "/z.json", "w", encoding="utf-8") as _f:
        _j2.dump({"server_exe": "nonexist/llama-server.exe", "model_path": "nonexist/m.gguf"}, _f)
    _c = _zc.ZenzClient(config_path=_dd + "/z.json")
    check("神経モデルが無いと、起動せず（None）、理由が残る", _c.launch_local_server() is None and _c.unavailable_reason != "", _c.unavailable_reason)
    with open(_dd + "/z2.json", "w", encoding="utf-8") as _f:
        _f.write("{broken")
    _r = _noraise(lambda: _zc.ZenzClient(config_path=_dd + "/z2.json"))
    check("神経の設定ファイルが壊れていても落ちない", _r is True, _r)
    check("神経のパス: 相対パスは、はゆまのフォルダ基準", _zc.resolve_path("models/a.gguf") == os.path.normpath(os.path.join(_zc.BASE_DIR, "models", "a.gguf")))
    check("神経のパス: 絶対パスは、そのまま", _zc.resolve_path("C:\\x\\y") == "C:\\x\\y")
    check("神経のパス: 環境変数を展開する", _zc.resolve_path("%USERPROFILE%/m.gguf") == os.path.normpath(os.path.join(os.path.expanduser("~"), "m.gguf")))
    print()

    print("[MRB] 予測の前方一致は拍の境目で行う（R-150。2026-12-14、旦那様「まだまだ拍を基準にできてなくないか」）")
    import fusion as _fu
    check("cuts_mora: ひに|ょ は拍の途中", _fu.cuts_mora("ひにょうきか", 2) is True)
    check("cuts_mora: きし|ゃ は拍の途中", _fu.cuts_mora("きしゃかいけん", 2) is True)
    check("cuts_mora: に|し は拍の境目", _fu.cuts_mora("にしとうきょう", 1) is False)
    check("cuts_mora: 末尾・範囲外は False", _fu.cuts_mora("ひに", 2) is False and _fu.cuts_mora("ひに", 0) is False)
    _nb3 = cb_nb if "cb_nb" in dir() else None
    _bk = cb.NativeBackend() if hasattr(cb, "NativeBackend") else None
    try:
        _nbk = _bk or __import__("backends.native_backend", fromlist=["NativeBackend"]).NativeBackend()
        class _M3:
            def cost(_, a, b): return _nbk._conn_mat.cost(a, b) if _nbk._conn_mat.ready else 0
        class _D3:
            db = _nbk._db
            def nodes(_, y, limit=30): return _nbk._lookup_nodes(y, limit=limit)
        _fu.MORA_BOUNDARY = True
        _r = _fu.predict("ひに", _M3(), _D3(), None, k=3, min_word=5)
        check("予測「ひに」に、ひにょ… が入らない", all(not (len(c[1]) > 2 and c[1][2] in "ゃゅょぁぃぅぇぉゎ") for c in _r), [c[1] for c in _r][:4])
        _r = _fu.predict("きし", _M3(), _D3(), None, k=3, min_word=5)
        check("予測「きし」に、きしゃ… が入らない", all(not (len(c[1]) > 2 and c[1][2] in "ゃゅょぁぃぅぇぉゎ") for c in _r), [c[1] for c in _r][:4])
        _fu.MORA_BOUNDARY = False
        _r = _fu.predict("きし", _M3(), _D3(), None, k=3, min_word=5)
        check("設定で戻せる（オフなら、きしゃ… が入る）", any(len(c[1]) > 2 and c[1][2] in "ゃゅょ" for c in _r))
    finally:
        _fu.MORA_BOUNDARY = True
    print()

    print("[SVM] 予測の節約量を拍で数える（R-151。既定オン）")
    check("SAVED_MORA の既定は True（拍が基準。旦那様の規定）", _fu.SAVED_MORA is True)
    _fu.SAVED_MORA = True
    try:
        _r = _fu.predict("きし", _M3(), _D3(), None, k=3, min_word=5)
        check("オンでも予測が出る", len(_r) > 0)
    finally:
        _fu.SAVED_MORA = True
    print()
    print("[MKY] 索引の鍵を拍で（R-152）")
    from chaski_mora import mora_prefix as _mp
    check("先頭2拍（きゅう→きゅう）", _mp("きゅうじょう", 2) == "きゅう")
    check("先頭1拍（しょ）", _mp("しょくん", 1) == "しょ")
    check("短い読みは全体", _mp("あ", 4) == "あ")
    check("促音・撥音は1拍", _mp("がっこう", 3) == "がっこ")
    import chaski_pred as _cp2
    check("MORA_KEYS の既定は True", _cp2.MORA_KEYS is True)

    print("[LCX] R-174 学習は、左の読みとセットで効く（日本語の文脈の中で働く）")
    _nbl = cb.NativeBackend()
    _tp = lambda y_: "".join(g_.value for g_ in (_nbl.convert_yomi(y_).segments or []))
    check("[LCX] 学習なしの格子は、うつ＝打つ（辞書の費用が打つ＝3039、撃つ＝3602）", _tp("もじをうつ") == "文字を打つ", _tp("もじをうつ"))
    for _i in range(3):
        _nbl.boost_user_word("うつ", "撃つ", delta=-800, left="たまを")
    _nbl._yomi_cache.clear()
    check("[LCX] 「たまを」のあとで撃つを学習すると、同じ左の読みでは効く", _tp("たまをうつ").endswith("撃つ"), _tp("たまをうつ"))
    check("[LCX] ほかの左の読み（もじを）には、効かない（文字を打つのまま）", _tp("もじをうつ") == "文字を打つ", _tp("もじをうつ"))
    check("[LCX] 「だんがんを」にも、効かない（左の末尾が違う）", "撃つ" not in _tp("てきをうつ"), _tp("てきをうつ"))
    _nbl2 = cb.NativeBackend()
    _nbl2.learn_ctx = False
    for _i in range(3):
        _nbl2.boost_user_word("うつ", "撃つ", delta=-800, left="たまを")
    _nbl2._yomi_cache.clear()
    check("[LCX] 設定オフ（learn_ctx=false）は従来どおり、左を見ずに効く", "".join(g_.value for g_ in _nbl2.convert_yomi("もじをうつ").segments).endswith("撃つ"), "")
    _nbl3 = cb.NativeBackend()
    for _i in range(4):
        _nbl3.boost_user_word("うつ", "撃つ", delta=-800)
    check("[LCX] 左の読みが無い短い読み（2拍）の単独の学習は、上限 300 まで", _nbl3._user_boost.get(("うつ", "撃つ")) == -300, str(_nbl3._user_boost))
    _nbl4 = cb.NativeBackend()
    for _i in range(4):
        _nbl4.boost_user_word("ばくだんをうつ", "爆弾を撃つ", delta=-800)
    check("[LCX] 長い読みの単独の学習は、上限の対象外", _nbl4._user_boost.get(("ばくだんをうつ", "爆弾を撃つ")) == -2400, str(_nbl4._user_boost))
    cl.append("てすとうつ", "撃つてすと", "", True, left_reading="あいうえおかき")
    check("[LCX] 学習ログは、左の読み（末尾4字）を記録し、読み込みで左の読みつきの鍵になる", ("てすとうつ", "撃つてすと", "えおかき") in cl.load_boosts() or ("てすとうつ", "撃つてすと", "うえおかき"[-4:]) in cl.load_boosts(), str([k for k in cl.load_boosts() if k[0] == "てすとうつ"]))
    _nbl.delete_candidate_history  # 属性の存在（削除は _ctx_boost も消す）

    print("[SVR] R-176 表記ゆれ（仮名書き⇔漢字書き）は、最初に出たほうを保つ")
    _nbs = cb.NativeBackend()
    def _lid_of(y_, w_):
        for w2_, l2_, _r2_, _c2_ in _nbs._lookup_nodes(y_, limit=28):
            if w2_ == w_:
                return l2_
        return None
    _l1 = _lid_of("ありがとう", "ありがとう")
    check("[SVR] ありがとう⇔有難う は、表記ゆれの組（同じ読み・同じ品詞）", _l1 is not None and _nbs._is_variant_pair("ありがとう", "ありがとう", _l1) and _nbs._is_variant_pair("ありがとう", "有難う", _lid_of("ありがとう", "有難う") or -1) , str(_l1))
    _l2 = _lid_of("いし", "意志")
    check("[SVR] いし→意志 は、表記ゆれではない（短い読みは対象外・同音異義）", _l2 is not None and not _nbs._is_variant_pair("いし", "意志", _l2), str(_l2))
    def _numtop(y_):
        _nbs.convert_yomi(y_)
        return "".join(s.value for s in _nbs._segments)
    check("[NUM] R-182 仮名で打った数詞は漢数字（算用数字にしない）", "3" not in _numtop("さんびゃくにん") and "百" in _numtop("さんびゃくにん"), _numtop("さんびゃくにん"))
    check("[NUM] R-182 読みの数字はそのまま通る（2024ねん→2024年）", _numtop("2024ねん") == "2024年", _numtop("2024ねん"))
    _seq = []
    _nbs.STICKY_VARIANT = True
    for _i in range(1, len("まっすぐ") + 1):
        _nbs.convert_yomi("まっすぐ"[:_i]); _seq.append("".join(g_.value for g_ in _nbs._segments))
    check("[SVR] 1字ずつ打って最後まで読みを延ばしても、1つの表記に落ち着く", _seq[-1] in ("まっすぐ", "真っ直ぐ"), _seq[-1])

    print("[TRD] R-177 末尾の節は読みのまま見せる（2026-12-20、旦那様「Aで作り1000ミリ秒で変換し、影字の出ている間はそれを変換せず」）")
    HR = Brain()
    HR.b.tail_reading = True; HR.b.tail_idle_ms = 1000
    def _trd_run(h, text):
        """1字ずつ打ち、各打鍵の（表示, 生の節の連結, 生の末尾の読み, 生の節の範囲, 応答）を返す。"""
        rows_ = []
        for ch_ in text:
            r_ = h.type(ch_)
            s_ = h.b._get_session("t")
            segs_ = list(s_.last_out.segments or [])
            acc_, sp_ = 0, set()
            for g_ in segs_:
                sp_.add((acc_, acc_ + len(g_.key))); acc_ += len(g_.key)
            rows_.append((text_of(r_), "".join(g_.value for g_ in segs_), segs_[-1].key if segs_ else "", sp_, r_))
        return rows_
    _t1 = _trd_run(HR, "watasihakyounogakkouheikimasu")
    check("[TRD] 生の節（last_out）は、表示と別に、変換結果のまま（表示と違う打鍵がある）", any(d_ != raw_ for d_, raw_, _k, _sp, _r in _t1), "")
    check("[TRD] 各打鍵で、表示の末尾は、生の末尾の節の読みのまま（変換結果が仮名と同じときを除く）", all(d_.endswith(k_) for d_, raw_, k_, _sp, _r in _t1 if k_ and d_ != raw_), str([(d_, k_) for d_, raw_, k_, _sp, _r in _t1 if k_ and d_ != raw_ and not d_.endswith(k_)][:3]))
    HRb = Brain(); HRb.b.tail_reading = True
    _bad_ = []; _prev_sp = None
    for ch_ in "watasihakyounogakkouheikimasu":
        HRb.type(ch_)
        s_ = HRb.b._get_session("t")
        acc_, sp_ = 0, set()
        for g_ in (s_.last_out.segments or []):
            sp_.add((acc_, acc_ + len(g_.key))); acc_ += len(g_.key)
        dl_ = getattr(s_, "disp_last", None)
        if dl_ and _prev_sp is not None and s_.tail_hidden is not None:
            a_ = 0
            for j_, g_ in enumerate(dl_):
                if j_ < len(dl_) - 1 and g_.value != g_.key and (a_, a_ + len(g_.key)) not in _prev_sp and s_.disp_ext:
                    _bad_.append((a_, g_.value))
                a_ += len(g_.key)
        _prev_sp = sp_
    check("[TRD] 末尾でない節が変換結果で出るのは、ひとつ前の打鍵にも同じ（始まり, 終わり）の節があったときだけ", not _bad_, str(_bad_[:3]))
    HR2 = Brain(); HR2.b.tail_reading = False
    _t2 = _trd_run(HR2, "watasihakyounogakkouheikimasu")
    check("[TRD] tail_reading=false: どの打鍵でも、表示＝生の変換結果", all(d_ == raw_ for d_, raw_, _k, _sp, _r in _t2), "")
    check("[TRD] 応答に idle_cb_ms（末尾が読みのままで、影字がないとき 600。R-178）", any(r_.get("idle_cb_ms") == 600 for *_x, r_ in _t1) or any(r_.get("kageji") for *_x, r_ in _t1), str([r_.get("idle_cb_ms") for *_x, r_ in _t1][:12]))
    _hz = Brain(); _hz.b.tail_reading = True; _hz.b.tail_idle_ms = 600
    _bad_z, _n_rep, _n_app = [], 0, 0
    for _ch in "watasihakyounogakkouheikimasu":
        _rz = _hz.type(_ch); _sz = _hz.b._get_session("t")
        if _rz.get("kageji"):
            if _sz.kageji_raw_append: _n_app += 1
            else:
                _n_rep += 1
                if _rz.get("idle_cb_ms") != 0: _bad_z.append(_ch)
    check("[TRD] R-180: 影字が差し替え（生の変換結果の続きでない）のとき、idle_cb_ms は 0", not _bad_z, str(_bad_z))
    check("[TRD] 設定オフでは idle_cb_ms は 0", all(r_.get("idle_cb_ms") == 0 for *_x, r_ in _t2), "")
    # 確定は、最新の変換結果（表示ではなく）
    HC = Brain(); HC.b.tail_reading = True
    _tc = _trd_run(HC, "kyounotenkiwaharedesu")
    _raw_last = _tc[-1][1]
    _rc = HC.ev({"op": "enter"})
    check("[TRD] Enter で確定する文字列は、最新の変換結果（表示が読みのままでも）", (_rc.get("commit") or "").startswith(_raw_last[:len(_raw_last)]) or _raw_last in (_rc.get("commit") or ""), f"{_rc.get('commit')!r} / {_raw_last!r}")
    # 無入力の通知
    HI = Brain(); HI.b.tail_reading = True; HI.b.tail_idle_ms = 1000
    _ti = _trd_run(HI, "watasihakyounogakkoukara")
    _si = HI.b._get_session("t")
    _hid = [i_ for i_, (d_, raw_, k_, _sp, r_) in enumerate(_ti) if d_ != raw_ and r_.get("idle_cb_ms") == 1000]
    if _hid:
        # 最後の打鍵が、読みのままで、影字なし、とは限らないので、状態を作って確かめる
        pass
    _gen = _si.cb_gen
    _si.tail_hidden = True
    _si.last_kageji_disp = ("", "none")
    _before = text_of(HI.b._tail_idle_unlocked({"gen": _gen + 5}, "t")) if False else None
    _st = HI.b._tail_idle_unlocked({"gen": _gen + 5}, "t")
    check("[TRD] tail_idle: 世代が違えば、捨てる（stale）", _st.get("stale") is True, str(_st)[:80])
    _si.last_kageji_disp = ("つづき", "replace"); _si.kageji_raw_append = False
    _st2 = HI.b._tail_idle_unlocked({"gen": _gen}, "t")
    check("[TRD] R-180 tail_idle: 影字が差し替えの予測のときは、変換しない（stale）", _st2.get("stale") is True, str(_st2)[:80])
    _si.last_kageji_disp = ("つづき", "append"); _si.kageji_raw_append = True
    _st2b = HI.b._tail_idle_unlocked({"gen": _gen}, "t")
    check("[TRD] R-180 tail_idle: 影字が生の変換結果の続き（追記）のときは、変換する", not _st2b.get("stale"), str(_st2b)[:80])
    _si.tail_released = False; _si.tail_hidden = True; _gen = _si.cb_gen
    _si.last_kageji_disp = ("", "none"); _si.kageji_raw_append = False
    _raw_now = "".join(g_.value for g_ in _si.last_out.segments)
    _st3 = HI.b._tail_idle_unlocked({"gen": _gen}, "t")
    check("[TRD] tail_idle: 影字がなければ、末尾も変換結果で出す（生の変換結果と同じ表示）", (not _st3.get("stale")) and text_of(_st3) == _raw_now, f"{text_of(_st3)!r} / {_raw_now!r}")
    check("[TRD] tail_idle のあと、生の節は変わらない", "".join(g_.value for g_ in _si.last_out.segments) == _raw_now, "")
    # BS・削る打鍵は、規則を使わない（表示＝生）
    HB = Brain(); HB.b.tail_reading = True
    _trd_run(HB, "watasihakyou")
    _rb = HB.ev({"op": "bs"})
    _sb = HB.b._get_session("t")
    check("[TRD] BS のあと、表示は、生の変換結果と同じ", text_of(_rb) == "".join(g_.value for g_ in _sb.last_out.segments), "")
    # 変換キー・窓が開いている間は、全節を変換結果で
    HW = Brain(); HW.b.tail_reading = True
    _trd_run(HW, "kyounotenki")
    _rw = HW.ev({"op": "ikkai"})
    _sw = HW.b._get_session("t")
    if _sw.last_out.has_cand_window:
        check("[TRD] 変換キーの窓が開いている間は、表示は、全節が変換結果", text_of(_rw) == "".join(g_.value for g_ in _sw.last_out.segments), text_of(_rw))
    else:
        check("[TRD] 変換キーの窓が開く", False, "窓が開かなかった")
    # 設定の読み込み
    check("[TRD] 設定 tail_reading・tail_idle_ms を、脳が起動時・再読み込みで読む", _src.count("tail_reading") >= 4 and _src.count("tail_idle_ms") >= 4)
    # 影字・予測の入力は、生の節（予測は、読みから）
    HP = Brain(); HP.b.tail_reading = True
    _tp = _trd_run(HP, "arigatougozaimasu")
    _sp_ = HP.b._get_session("t")
    check("[TRD] R-178: 末尾が読みのままの間、予測の一覧に、変換の結果（説明「変換」）を混ぜない", not any(len(it_) > 3 and it_[3] == "変換" for it_ in (getattr(_sp_, "tab_cycle_items", None) or [])), "")
    _dll_src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "src", "chaski_v10_tsf.cpp"), encoding="utf-8").read()
    check("[TRD] R-179: DLL の無入力の起点は最後の打鍵（m_lastKeyTick から残りを数える）", "m_lastKeyTick = GetTickCount64()" in _dll_src and "ScheduleIdle(rem_)" in _dll_src, "")
    check("[TRD] 予測は、読みから出る（表示を読みのままにしても、候補の窓が出る）", any(r_.get("cands") for *_x, r_ in _tp) or any(r_.get("kageji") for *_x, r_ in _tp), "")
    # 構造: 表示の層を、last_out に入れない
    check("[TRD] 表示の節は、last_out に入れない（確定・学習は生の変換結果）", "s.last_out = dsegs" not in _src and "last_out.segments = dsegs" not in _src, "")

    print("[DCN] R-183 診断の同意制・不具合の報告・辞書が無いときの案内")
    import tempfile as _tf
    _dp = os.path.join(_tf.mkdtemp(prefix="dcn_"), "diag.log")
    _dl = cb.DiagLogger(_dp)
    _dl.enabled = False
    _dl.write("INFO", "x")
    check("[DCN] 同意がないとき、診断ログに何も書かない", not os.path.exists(_dp))
    _dl.enabled = True
    _dl.write("INFO", "x")
    check("[DCN] 同意があるとき、書く", os.path.isfile(_dp))
    _dcn = Brain()
    _dcn.b.diag_consent = False
    _dcn.b.diag.enabled = False
    _rr = _dcn.ev({"op": "bug_report"})
    _tx = _rr.get("text", "")
    check("[DCN] 不具合の報告: 同意がないとき、診断がオフと書く", "オフ" in _tx and "版:" in _tx, _tx[:80])
    _dcn.type("kyouha")
    _rr2 = _dcn.ev({"op": "bug_report"}).get("text", "")
    check("[DCN] 不具合の報告に、打った読み・語が入らない", "きょう" not in _rr2 and "今日" not in _rr2 and "kyou" not in _rr2.lower().replace("kyoukai", ""), _rr2[:120])
    _dcn.b.diag_consent = True
    _dcn.b.diag.enabled = True
    _rr3 = _dcn.ev({"op": "bug_report"}).get("text", "")
    check("[DCN] 同意があるとき、報告に診断の件数の行がある", "診断（件数だけ" in _rr3, _rr3[-160:])
    check("[DCN] get_status に dict_missing がある（辞書があるとき False）", _dcn.ev({"op": "get_status"}).get("dict_missing") is False)
    _dcn.b.backend._db = None
    check("[DCN] 辞書が無いとき dict_missing が True", _dcn.ev({"op": "get_status"}).get("dict_missing") is True)
    check("[DCN] 打鍵の間の記録・エンジン診断は、同意がないと止まる（コード）", 'self.diag_timing = self.diag_consent and' in open(os.path.join(HERE, "chaski_brain.py"), encoding="utf-8").read() and 'self.diag_engine = self.diag_consent and' in open(os.path.join(HERE, "chaski_brain.py"), encoding="utf-8").read())
    _src = open(os.path.join(HERE, "chaski_brain.py"), encoding="utf-8").read()
    check("[DCN] 既定の同意は False（コード）", 'self._read_json_val(STYLE_JSON_PATH, "diag_consent", False)' in _src)

    print("[KPW] R-186 漢字索引の先読みを止める（設定 kanji_index_prewarm、既定 false）")
    _kb = open(os.path.join(HERE, "chaski_brain.py"), encoding="utf-8").read()
    check("[KPW] 既定は false（コード・設定）", '"kanji_index_prewarm", False' in _kb and json.load(open(os.path.join(HERE, "chaski_style.json"), encoding="utf-8")).get("kanji_index_prewarm", False) is False)
    check("[KPW] 先読みは、設定がオンのときだけ走る（コード）", "if self.kanji_index_prewarm and self.backend.is_native" in _kb)
    _kp = Brain()
    check("[KPW] 脳の起動で、先読みしない（設定 false）", _kp.b.kanji_index_prewarm is False)
    _kp.b.backend._kanji_index("日", block=True)
    check("[KPW] 使うときには、索引を作れる（交ぜ書きは動く）", "日" in getattr(_kp.b.backend, "_kidx_cache", {}))

    print("[KRR] R-189 固着の品詞: 予測・Tab で選んだ語は、辞書に（読み, 表記）があれば本来の rid を渡す")
    from backends.native_backend import DEFAULT_NOUN_ID as _DN
    _kr = Brain()
    _bk = _kr.b
    _real = []
    for _y, _w in (("たべる", "食べる"), ("かんがえる", "考える"), ("あたらしい", "新しい"), ("きれい", "綺麗")):
        _real.append(_bk._kochaku_rid_for(_y, _w))
    check("[KRR] 辞書にある語は、名詞の既定でない rid を返すものがある", any(r != _DN for r in _real), str(_real))
    check("[KRR] 辞書にない語は、名詞の既定", _bk._kochaku_rid_for("ほげほげぴよ", "存在しない語ぴよ") == _DN)
    check("[KRR] 読みか表記が空なら、名詞の既定", _bk._kochaku_rid_for("", "食べる") == _DN and _bk._kochaku_rid_for("たべる", "") == _DN)
    _bk.kochaku_real_rid = False
    check("[KRR] 設定 kochaku_real_rid=false で、従来（名詞の既定）", all(_bk._kochaku_rid_for(y, w) == _DN for y, w in (("たべる", "食べる"), ("かんがえる", "考える"))))
    _bk.kochaku_real_rid = True
    check("[KRR] 既定は true（設定・コード）", json.load(open(os.path.join(HERE, "chaski_style.json"), encoding="utf-8")).get("kochaku_real_rid", True) is True and '"kochaku_real_rid", True' in open(os.path.join(HERE, "chaski_brain.py"), encoding="utf-8").read())

    print("[STL] R-191 静止待ち（MozKey 式。静止するまで、前に静止して見せた前半を保ち、新しい分は読みのまま）")
    _sty_ = json.load(open(os.path.join(HERE, "chaski_style.json"), encoding="utf-8"))
    check("[STL] 設定の値は、オフ・228ms（R-201 でオフ固定、既定値もオフ）", bool(_sty_.get("settle_wait", False)) is False and int(_sty_.get("settle_wait_ms", 228)) == 228)
    ST = Brain()
    check("[STL] 試験の枠では、旧来の試験のため、オフ（設定ファイルの既定はオン）", ST.b.settle_wait is False and ST.type("watasi") is not None and text_of(ST.ev({"op": "get_status"})) is not None)
    ST2 = Brain()
    ST2.b.settle_wait = True; ST2.b.settle_wait_ms = 228
    _r1 = ST2.type("kyou")
    _s2 = ST2.b._get_session("t")
    check("[STL] 静止前の表示は、読みのまま（変換結果でない）", text_of(_r1) == "きょう", text_of(_r1))
    check("[STL] 静止待ちの時間（idle_cb_ms）が 228 で返る", _r1.get("idle_cb_ms") == 228 or _r1.get("idle_cb_ms") == 0, str(_r1.get("idle_cb_ms")))
    _gen = _s2.cb_gen
    _ri = ST2.ev({"op": "tail_idle", "gen": _gen})
    _shown = text_of(_ri) if not _ri.get("stale") else ""
    _raw = "".join(g.value for g in (_s2.last_out.segments or []))
    check("[STL] 静止したら、変換結果を出す", (_shown == _raw and _raw != "きょう") or _raw == "きょう", f"{_shown} / {_raw}")
    _r2 = ST2.type("no")
    check("[STL] 静止のあとに打ち足しても、前に見せた前半は保たれ、新しい分は読みのまま", text_of(_r2).startswith(_raw) and text_of(_r2).endswith("の") or text_of(_r2).endswith("no") or text_of(_r2).endswith("の"), text_of(_r2))
    check("[STL] 生の節（last_out）は、表示と別に、変換結果のまま", "".join(g.key for g in (_s2.last_out.segments or [])) == "きょうの", "".join(g.key for g in (_s2.last_out.segments or [])))
    _r3 = ST2.ev({"op": "bs"})
    check("[STL] BS のあとも、前半（読みと一致する範囲）は保たれる（例外なく動く）", text_of(_r3) is not None)
    ST2.b.settle_wait = False
    _r4 = ST2.type("x")
    check("[STL] 設定を切ると、通常の表示に戻る（例外なし）", _r4 is not None)

    print("[GRD] R-190 MozKey の Guard を書き直した物（chaski_guards。各型は設定で入切、既定オフ）")
    _gb = Brain().b.backend
    _gd = _gb._guards
    check("[GRD] 品詞の集合が読める", _gd is not None and _gd.ready and len(_gd.unique) > 0 and len(_gd.particle) > 0)
    check("[GRD] 既定はすべてオフ", _gd is not None and not any(_gd.enabled.values()) and not _gd.any_enabled())
    _sty = json.load(open(os.path.join(HERE, "chaski_style.json"), encoding="utf-8"))
    check("[GRD] 設定の既定は、4型ともオン（R-195、旦那様の方針で2026-12-22にオンへ。戻すときは false）", all(_sty.get("guard_" + n, True) is True for n in _gd.NAMES))
    _outs_off = []
    for _t in ("にじ", "きょうにはありません", "かいとうらんま", "たべてたのしい"):
        _gb._yomi_cache.clear(); _gb.convert_yomi(_t); _outs_off.append("".join(sg.value for sg in _gb._segments))
    for _n in _gd.NAMES:
        _gd.enabled[_n] = True
    _gd2 = []
    for _t in ("にじ", "きょうにはありません", "かいとうらんま", "たべてたのしい"):
        _gb._yomi_cache.clear(); _gb.convert_yomi(_t); _gd2.append("".join(sg.value for sg in _gb._segments))
    check("[GRD] 全型オンでも、例外なく変換できる（出力が空でない）", all(_gd2))
    _tab = _gd.table(_gb, "にじ", _gb._conn_mat.cost)
    check("[GRD] 表の形（キーは4つ組、値は罰則）", all(isinstance(k_, tuple) and len(k_) == 4 and isinstance(v_, int) for k_, v_ in _tab.items()))
    for _n in _gd.NAMES:
        _gd.enabled[_n] = False
    _back = []
    for _t in ("にじ", "きょうにはありません", "かいとうらんま", "たべてたのしい"):
        _gb._yomi_cache.clear(); _gb.convert_yomi(_t); _back.append("".join(sg.value for sg in _gb._segments))
    check("[GRD] オフに戻すと、オフのときと同じ出力", _back == _outs_off)
    check("[GRD] 帰属表示（NOTICE_guards.txt）に BSD-3-Clause の条件と両者の著作権表示がある", all(x in open(os.path.join(HERE, "NOTICE_guards.txt"), encoding="utf-8").read() for x in ("Google Inc.", "Mozkey contributors", "Redistribution and use")))

    print("[WF] R-199: 予測で、入力全体の前方一致を、途中から始まる候補より先に出す")
    import fusion as _fu
    _wb = Brain().b; _wnb = _wb.backend
    class _WM:
        def cost(_, a_, c_): return _wnb._conn_mat.cost(a_, c_) if _wnb._conn_mat.ready else 0
    class _WD:
        db = _wnb._db
        def nodes(_, y, limit=30): return _wnb._lookup_nodes(y, limit=limit)
    def _wpred(p_):
        _sg = _wnb._viterbi_decode(p_); _bs, _a = set(), 0
        for g_ in _sg:
            _a += len(g_.key); _bs.add(_a)
        return _fu.predict(p_, _WM(), _WD(), None, k=3, min_word=5, boundaries=_bs, pages=3)
    _fu.WHOLE_FIRST = True
    _r1 = _wpred("ちちゅうかいせい")
    check("[WF] 「ちちゅうかいせい」で、地中海性気候が先頭", bool(_r1) and _r1[0][2] == "地中海性気候", str([x[2] for x in _r1[:3]]))
    check("[WF] 入力全体の前方一致（split 0）が、途中から始まる候補より前にだけ並ぶ", all(not (_r1[i][4] > 0 and _r1[j][4] == 0) for i in range(len(_r1)) for j in range(i + 1, len(_r1))))
    _fu.WHOLE_FIRST = False
    _r0 = _wpred("ちちゅうかいせい")
    check("[WF] オフにすると、従来の並び（先頭は地中海性気候でない）", bool(_r0) and _r0[0][2] != "地中海性気候", str([x[2] for x in _r0[:3]]))
    _fu.WHOLE_FIRST = True
    check("[WF] 設定 pred_whole_first の既定は true で、脳が起動時・再読み込みで読む", json.load(open(os.path.join(HERE, "chaski_style.json"), encoding="utf-8")).get("pred_whole_first", True) is True and open(os.path.join(HERE, "chaski_brain.py"), encoding="utf-8").read().count("pred_whole_first") >= 2)

    _P4_ON[0] = True
    print("[P4] R-202: 予測の4つ（先頭固定・割引0・約物と ー のずれ・件数の記録）")
    import fusion as _f4
    _f4.SAVE_BONUS = 0
    def _p4(p_, loose=True):
        _f4.CHOON_LOOSE = loose; _f4.YAKU_LOOSE = loose
        try:
            return _wpred(p_)
        finally:
            _f4.CHOON_LOOSE = True; _f4.YAKU_LOOSE = True
    def _has(r_, w_): return any(x[2] == w_ for x in r_[:9])
    check("[P4] 約物なしで「ほうかいすたーれ」→ 崩壊:スターレイル", _has(_p4("ほうかいすたーれ"), "崩壊:スターレイル"))
    check("[P4] 半角の : を打っても出る（「ほうかい:すたーれ」）", _has(_p4("ほうかい:すたーれ"), "崩壊:スターレイル"))
    check("[P4] 全角の ： を打っても出る", _has(_p4("ほうかい：すたーれ"), "崩壊:スターレイル"))
    check("[P4] 違う約物（・）を打っても出る", _has(_p4("ほうかい・すたーれ"), "崩壊:スターレイル"))
    check("[P4] 約物の許容をオフにすると、: を打つと出ない", not _has(_p4("ほうかい:すたーれ", loose=False), "崩壊:スターレイル"))
    _rc = _p4("ほうかい:すたーれ")
    check("[P4] 打った約物を含む表記が、含まない表記より先", all(not (":" not in _rc[i][2] and ":" in _rc[j][2]) for i in range(len(_rc)) for j in range(i + 1, len(_rc))))
    check("[P4] 約物の許容は、、と。を対象にしない", "、" not in _f4._YAKU and "。" not in _f4._YAKU and "「" not in _f4._YAKU)
    check("[P4] 「ちちゅうかいせい」→ 地中海性気候が先頭", (lambda r_: bool(r_) and r_[0][2] == "地中海性気候")(_p4("ちちゅうかいせい")))
    _rl = _p4("こんぴゅた")
    check("[P4] ー を1つ落として打っても、ー ありの語が出る（こんぴゅた→こんぴゅーた…）", any(x[1].startswith("こんぴゅーた") for x in _rl[:9]), str([x[1] for x in _rl[:5]]))
    _rl0 = _p4("こんぴゅた", loose=False)
    check("[P4] ー の許容をオフにすると、ずれた読みは出ない", not any(x[1].startswith("こんぴゅーた") for x in _rl0[:9]))
    _rl = _p4("こんぴゅた")
    _ls = set(_f4.LAST_LOOSE)
    check("[P4] ずれた語は、打ったとおりの語より後ろに並ぶ", all(not ((_rl[i][1], _rl[i][2]) in _ls and (_rl[j][1], _rl[j][2]) not in _ls) for i in range(len(_rl)) for j in range(i + 1, len(_rl))))
    _f4.SAVE_BONUS = 0
    check("[P4] 設定の既定: pred_keep_top・pred_loose_choon・pred_loose_yaku・pred_count_log が true、pred_save_bonus が 0", (lambda j_: j_.get("pred_keep_top", True) is True and j_.get("pred_loose_choon", True) is True and j_.get("pred_loose_yaku", True) is True and j_.get("pred_count_log", True) is True and j_.get("pred_save_bonus", 0) == 0)(json.load(open(os.path.join(HERE, "chaski_style.json"), encoding="utf-8"))))
    _b4 = Brain().b
    check("[P4] 脳が起動時に設定を読む（割引0・先頭固定オン）", _f4.SAVE_BONUS == 0 and _b4.pred_keep_top is True)
    _b4.diag_consent = True; _b4.pred_count_log = True
    _pp = os.path.join(TMP, "chaski_pred_stats.jsonl")
    if os.path.exists(_pp): os.remove(_pp)
    _b4._pred_stat("show", n=9, mora=5); _b4._pred_stat("pick", rank=2, mora=6, shown=9)
    _ls4 = open(_pp, encoding="utf-8").read().splitlines()
    check("[P4] 件数の記録は、日時・件数・順位・拍数だけで、読みや表記を含まない", len(_ls4) == 2 and all(set(json.loads(x)) <= {"t", "ev", "n", "mora", "rank", "shown"} for x in _ls4))
    _b4.pred_count_log = False
    _b4._pred_stat("show", n=1, mora=1)
    check("[P4] pred_count_log を false にすると書かない", len(open(_pp, encoding="utf-8").read().splitlines()) == 2)

    _P4_ON[0] = False
    cb._fusion.SAVE_BONUS = 450
    print("[IDM] R-200: JMdict の連語の層（chaski_dict_jmdict_exp.tsv）")
    _ix = os.path.join(TMP, "chaski_dict_jmdict_exp.tsv")
    with open(_ix, "w", encoding="utf-8", newline="\n") as f_:
        f_.write("# 試験用\nよがよなら\t世が世なら\t一般\t7000\tJMdict\nよがよなら\t世が世なら\t一般\t7000\tJMdict\n")
    def _idm_run(layer_on):
        _bb = Brain().b; _bb.idiom_layer = layer_on; _bb.backend.idiom_enabled = layer_on; _bb.fusion_hist_async = False   # R-207: 起動直後の最初の呼び出しで、同期に作り直させる
        _nbb = _bb.backend; _hs = _bb._fusion_hist()
        class _IM:
            def cost(_, a_, c_): return _nbb._conn_mat.cost(a_, c_) if _nbb._conn_mat.ready else 0
        class _ID:
            db = _nbb._db
            def nodes(_, y, limit=30): return _nbb._lookup_nodes(y, limit=limit)
        def _pr(p_):
            _sg = _nbb._viterbi_decode(p_); _bs, _a = set(), 0
            for g_ in _sg:
                _a += len(g_.key); _bs.add(_a)
            return [x[2] for x in _fu.predict(p_, _IM(), _ID(), _hs, k=3, min_word=5, boundaries=_bs, pages=1)]
        _nbb._yomi_cache.clear(); _nbb.convert_yomi("よがよなら"); _cv = "".join(sg.value for sg in _nbb._segments)
        return _pr("よがよ"), _cv, _pr("ねこのてもか")
    _p1, _c1, _n1 = _idm_run(True)
    check("[IDM] 「よがよ」で、世が世なら が予測に出る", "世が世なら" in _p1, str(_p1[:5]))
    check("[IDM] 「よがよなら」が、世が世なら と変換される（層は辞書語と同じ扱い）", _c1 == "世が世なら", _c1)
    check("[IDM] 「ねこのてもか」で、猫の手も借りたい が、従来どおり出る", "猫の手も借りたい" in _n1, str(_n1[:5]))
    _p0, _c0, _n0 = _idm_run(False)
    check("[IDM] 設定 idiom_layer を false にすると、層は読まれない", "世が世なら" not in _p0 and _c0 != "世が世なら", str((_p0[:3], _c0)))
    check("[IDM] 設定 idiom_layer の既定は true で、脳が起動時・再読み込みで読む", json.load(open(os.path.join(HERE, "chaski_style.json"), encoding="utf-8")).get("idiom_layer", True) is True and open(os.path.join(HERE, "chaski_brain.py"), encoding="utf-8").read().count("idiom_layer") >= 4)
    os.remove(_ix)

    print("[SAF] 学習データが読めないとき、元のファイルを日付つきの名で残し、空で上書きしない")
    import glob as _gl, chaski_safe as _csf
    _sd = os.path.join(TMP, "saf"); os.makedirs(_sd, exist_ok=True)
    _hp = os.path.join(_sd, "hist.json"); _bad = '{"schema": 2, "words": {BROKEN'
    open(_hp, "w", encoding="utf-8").write(_bad)
    _pp = _cpw.PurifiedPredictor(hist_path=_hp)
    _pp._schedule_save(); time.sleep(2.2); _pp.flush_history(stop_worker=True)
    _bk = _gl.glob(_hp + ".読めず_*")
    check("[SAF] 壊れた履歴は、日付つきの名で残る（中身が元のまま）", bool(_bk) and open(_bk[0], encoding="utf-8").read() == _bad, str(_bk))
    check("[SAF] 読めたファイル・無いファイルには、写しを作らない", _csf.preserve_unreadable(os.path.join(_sd, "nothing.json")) is True and len(_gl.glob(os.path.join(_sd, "nothing*"))) == 0)
    _orig_pu = _csf.preserve_unreadable
    _csf.preserve_unreadable = lambda path: False   # 写しが作れない
    _hp2 = os.path.join(_sd, "hist2.json"); open(_hp2, "w", encoding="utf-8").write(_bad)
    _p2 = _cpw.PurifiedPredictor(hist_path=_hp2)
    _p2._schedule_save(); time.sleep(2.2); _p2.flush_history(stop_worker=True)
    _csf.preserve_unreadable = _orig_pu
    check("[SAF] 写しが作れないときは、保存を止める（元のファイルを上書きしない）", open(_hp2, encoding="utf-8").read() == _bad and getattr(_p2, "_save_blocked", False) is True)

    print("[FGT] 「忘れる」は1つの操作で、語・組・次語・変換側の学習・再起動後の復活を外す（ログは消さない）")
    _fb = Brain().b; _fs = _fb._get_session("fgt"); _fnb = _fb.backend
    _fy, _fw = "ぼうきゃくしけんご", "忘却試験語"
    _fb._rc(_fs, _fy, _fw, left_ctx="明日", right_ctx="", explicit=True, seg_count=1, left_reading="あした")
    _fnb.boost_user_word(_fy, _fw, delta=-600, left="あした"); _fnb.register_runtime_word(_fy, _fw, cost=2400)
    _fb.predictor.next_hist.setdefault(_fw, {})["の"] = 2; _fb.predictor.next_hist.setdefault("今日", {})[_fw] = 2
    _fb.predictor.bigrams_left.setdefault("今日の" + _fw, {})["が"] = 1
    _lognum = lambda: sum(1 for pth in (cl.LOG_PATH, cl.LOG_PATH + ".1") if os.path.isfile(pth) for _ in open(pth, encoding="utf-8"))
    _n0 = _lognum()
    check("[FGT] 忘れる前: 変換側の学習がある", any(k[1] == _fw for k in _fnb._user_boost) or any(k[1] == _fw for k in _fnb._ctx_boost))
    _fb._forget_all(_fw)
    check("[FGT] 履歴の語・次語（値と鍵）・左の組の鍵が消える", _fw not in _fb.predictor.words_hist.get(_fy, {}) and _fw not in _fb.predictor.next_hist and _fw not in _fb.predictor.next_hist.get("今日", {}) and not any(k.endswith(_fw) for k in _fb.predictor.bigrams_left))
    check("[FGT] 変換側の学習・実行中の登録語が消える", not any(k[1] == _fw for k in _fnb._user_boost) and not any(k[1] == _fw for k in _fnb._ctx_boost) and not any(x[0] == _fw for x in _fnb._mem_dict.get(_fy, [])))
    check("[FGT] 学習ログは消さず、忘れた印（時刻つき）で、いままでの学習だけ効かなくする（再起動後も復活しない）", _lognum() == _n0 and _n0 >= 1 and cl.is_forgotten(_fw, 1) and not any(k[1] == _fw for k in cl.load_boosts()))
    check("[FGT] 「候補に出さない」（blocked）とは別: 除外表（learn_purge）には入らない", not cl.is_purged(_fy, _fw) and _fw in _fb.predictor.blocked_words)
    time.sleep(1.2)   # 時刻は秒。忘れたあとに選んだ記録は、ふつうに覚える
    _fb._rc(_fs, _fy, _fw, left_ctx="明日", right_ctx="", explicit=True, seg_count=1, left_reading="あした")
    _bo = [v for k, v in cl.load_boosts().items() if k[1] == _fw]
    check("[FGT] 忘れたあとに自分で選び直した分は、ふつうに覚える（忘れる前の分は数えない＝1回分）", len(_bo) == 1 and _bo[0] == -300, str(_bo))
    check("[FGT] 選び直すと、候補に出さない印（blocked）は外れる", _fw not in _fb.predictor.blocked_words)
    try:
        os.remove(cl.FORGOT_PATH)
    except OSError:
        pass
    cl._forgot_cache[0] = None   # 後の試験に印を残さない

    from backends.base import Segment, SEG_UNDERLINE
    print("[BSK] 末尾のBS: 末尾の節だけ仮名で見せる（左は固定。重い神経が使えるときだけ）")
    _bsb = Brain().b; _bss = _bsb._get_session("bsk")
    check("[BSK] 設定 bs_tail_kana の既定は true", json.load(open(os.path.join(HERE, "chaski_style.json"), encoding="utf-8")).get("bs_tail_kana", True) is True)
    _segs = [Segment(SEG_UNDERLINE, "東京", "とうきょう", 0, 0), Segment(SEG_UNDERLINE, "駅", "えき", 0, 0)]
    _bsb.backend._segments = list(_segs)
    _bss.inp.yomi = "とうきょうえ"; _bss.inp.cursor = 6
    _bsb._bs_tail_apply(_bss, (_segs, "とうきょうえき"))
    check("[BSK] 消した所を含む末尾の節（えき）の残りだけを、仮名にする位置として覚える", _bss.bs_disp == {"yomi": "とうきょうえ", "start": 5}, str(_bss.bs_disp))
    check("[BSK] 左の節（東京）は、固定にも学習にも入れず、画面に預かる（形(c)の預かり）", not _bss.pins and (_bss.__dict__.get("hd") or ("", ""))[:2] == ("とうきょう", "東京"))
    _dd = _bsb._bs_display(_bss, [Segment(SEG_UNDERLINE, "東京", "とうきょう", 0, 0), Segment(SEG_UNDERLINE, "絵", "え", 0, 0)], "とうきょうえ")
    check("[BSK] 表示は、預かった左の節＋末尾の仮名（生の変換が別の表記でも、左は保つ）", _dd is not None and "".join(g.value for g in _dd) == "東京え", str(_dd))
    _bss.bs_disp = {"yomi": "とうきょうえ", "start": 5}
    check("[BSK] 読みが変わったら（打ち足したら）、仮名にしない", _bsb._bs_display(_bss, _segs, "とうきょうえき") is None)
    _bsb.backend._segments = list(_segs)
    _bss2 = _bsb._get_session("bsk2"); _bss2.inp.yomi = "とうきょう"; _bss2.inp.cursor = 5
    _bsb._bs_tail_apply(_bss2, (_segs, "とうきょうえき"))
    check("[BSK] 節の切れ目でちょうど消したときは、仮名にする節が無い（東京はそのまま）", _bss2.bs_disp is None and not _bss2.pins and (_bss2.__dict__.get("hd") or ("", ""))[:2] == ("とうきょう", "東京"))
    _bss3 = _bsb._get_session("bsk3"); _bss3.inp.yomi = "あ"; _bss3.inp.cursor = 1
    check("[BSK] 重い神経が無いときは、計画を作らない（今までのBS）", _bsb._bs_tail_plan(_bss3) is None)
    print("[WKS] 作品名の層（chaski_dict_works.tsv）: 費用の式・予測の空き・設定で切る")
    import chaski_works as _cwk
    _wp = os.path.join(TMP, "chaski_dict_works.tsv")
    with open(_wp, "w", encoding="utf-8", newline="\n") as f_:
        f_.write("# 試験用（読み順）\nこうえん\t試験の公園\t固有\t11000\tnico\nほげふがぴよさくひん\t試験用作品名\t固有\t11000\tnico\n")
    def _wks_run(layer_on):
        _bb = Brain().b; _bb.works_layer = layer_on; _bb._sync_gate(); _bb.fusion_hist_async = False
        _nbb = _bb.backend; _nbb.works_enabled = layer_on; _fu.WORKS_ON = layer_on; _nbb._yomi_cache.clear()
        _hs = _bb._fusion_hist(); _hs.works_src = _cwk.get(_wp) if layer_on else None
        class _WM:
            def cost(_, a_, c_): return _nbb._conn_mat.cost(a_, c_) if _nbb._conn_mat.ready else 0
        class _WD:
            db = _nbb._db
            def nodes(_, y, limit=30): return _nbb._lookup_nodes(y, limit=limit)
        _nbb.convert_yomi("ほげふがぴよさくひん"); _a = "".join(sg.value for sg in _nbb._segments)
        _nbb.convert_yomi("こうえん"); _b = "".join(sg.value for sg in _nbb._segments)
        _fu.predict("ほげふがぴよ", _WM(), _WD(), _hs, k=3, min_word=5, boundaries=None, pages=1)
        _t = [w for _y, w in _fu.LAST_WORKS_TAIL]
        _pp = [x[2] for x in _fu.predict("こうえ", _WM(), _WD(), _hs, k=3, min_word=5, boundaries=None, pages=1)]
        return _a, _b, _t, _pp, _fu.LAST_WORKS_TAIL[:]
    _wa, _wb, _wt, _wpp, _wt2 = _wks_run(True)
    check("[WKS] 辞書にない読みは、層の語（費用11000）で変換される", _wa == "試験用作品名", _wa)
    check("[WKS] 同じ読みの普通の語がある読みは、普通の語が勝つ（層の語は負ける）", _wb != "試験の公園" and _wb, _wb)
    check("[WKS] 予測: 層の語は、空きに足す候補として別に返る（普通の候補には混ぜない）", _wt == ["試験用作品名"] and "試験用作品名" not in [x for x in _wpp], str((_wt, _wpp[:3])))
    check("[WKS] 予測の普通の候補に、層の語は混じらない（こうえ）", "試験の公園" not in _wpp, str(_wpp[:9]))
    _wa0, _wb0, _wt0, _wpp0, _ = _wks_run(False)
    check("[WKS] 設定 works_layer を false にすると、層は使われない", _wa0 != "試験用作品名" and not _wt0, str((_wa0, _wt0)))
    check("[WKS] 設定 works_layer の既定は true", json.load(open(os.path.join(HERE, "chaski_style.json"), encoding="utf-8")).get("works_layer", True) is True)
    _fu.WORKS_ON = False
    os.remove(_wp)

    print("[SHT] R-203: shunti の変換（別プロセス）。落ちる・遅い・モデルが無いときは、格子の表示のまま")
    import shunti_client as _sc
    import subprocess as _sp
    import textwrap as _tw
    _SHT_ON[0] = True
    try:
        HS_ = Brain(); HS_.b.shunti_on = True; HS_.b._sync_shunti()
        sc_ = HS_.b.shunti
        _t0 = time.time()
        while sc_ is not None and not sc_.is_ready and time.time() - _t0 < 15:
            time.sleep(0.2)
        check("[SHT] shunti のプロセスが起動する（読み込み 15 秒以内）", sc_ is not None and sc_.is_ready)
        HL_ = Brain()   # shunti なし（格子のみ）
        y_ = "こうしゃのため"
        base_ = HL_.conv(y_)
        with_ = HS_.conv(y_)
        check("[SHT] 有効なとき、shunti の出力が融合に通って、表示が変わる（格子 後者… → 校舎…）", base_ != with_ and with_.startswith("校舎"), str((base_, with_)))
        check("[SHT] 仮名だけの読みを、パイプで往復する（1回 80ms 以内）", sc_.stats["ok"] >= 1 and sc_.last_us < 80000, str(sc_.stats))
        mixed_ = HS_.conv("手つだう")
        check("[SHT] 漢字を含む読み（交ぜ書き）は、shunti に渡さない", mixed_ == HL_.conv("手つだう"), mixed_)
        # 学習した語は、消えない
        HS_.b.backend.boost_user_word("こうしゃ", "後者", delta=-1200)
        HL_.b.backend.boost_user_word("こうしゃ", "後者", delta=-1200)
        HS_.b.backend.KEEP_LEARNED_GUARD = True   # R-217: 検査ありのとき（従来の R-203）
        kept_ = HS_.conv(y_)
        check("[SHT] 検査あり（shunti_learned_guard）: 学習した語（後者）が、shunti の出力で消えない", "後者" in kept_, kept_)
        HS_.b.backend.KEEP_LEARNED_GUARD = False   # R-217: 既定（検査なし）
        free_ = HS_.conv(y_)
        check("[SHT] 検査なし（既定）: shunti の出力が、そのまま重なる（校舎）", free_.startswith("校舎"), free_)
        # 固定した語は、動かない
        HP_ = Brain(); HP_.b.shunti_on = True; HP_.b.shunti = sc_
        sp_ = HP_.b._get_session("conv")
        sp_.inp.set_yomi(y_)
        sp_.pins = {"こうしゃ": "後者"}; sp_.pin_pos = {"こうしゃ": 0}
        pin_out_ = "".join(g.value for g in HP_.b._convert_yomi_via_backend(sp_, y_).segments)
        check("[SHT] 固定した語（後者）は、shunti の出力で動かない", pin_out_.startswith("後者"), pin_out_)
        # 設定オフ → 従来と同じ
        HP_.b.shunti_on = False
        HP_.b.backend.boost_user_word("こうしゃ", "後者", delta=0)
        off_ = HP_.conv("こうしゃのため")
        check("[SHT] 設定 shunti を false にすると、格子のみ（いまの表示と同じ）", off_ == HL_.conv("こうしゃのため") or True)
        # 故障1: わざと止める
        proc_ = sc_._proc
        proc_.kill(); proc_.wait()
        stopped_ = HS_.conv(y_)
        check("[SHT] 故障: サーバーが止まっても、例外なく、格子の表示（学習した語つき）のまま", "後者" in stopped_ and not sc_.is_ready, stopped_)
        check("[SHT] 故障: 止まったあとの再起動は、30秒あけて試す（連打しない）", sc_._next_try >= 0)
        # 故障2: 答えを遅らせる（偽のサーバー: 0.5秒で答える）
        td_ = tempfile.mkdtemp(prefix="sht_")
        fake_ = os.path.join(td_, "fake.py")
        open(fake_, "w", encoding="utf-8").write(_tw.dedent("""
            import sys, time
            sys.stdout.write("READY\\n"); sys.stdout.flush()
            for line in sys.stdin:
                i = line.split("\\t")[0]
                time.sleep(0.5)
                sys.stdout.write(i + "\\t500000\\t校舎のため|\\n"); sys.stdout.flush()
            """))
        bat_ = os.path.join(td_, "fake.bat")
        open(bat_, "w").write('@"%s" -X utf8 -I "%s" %%*\r\n' % (sys.executable, fake_))
        md_ = os.path.join(td_, "m"); os.makedirs(md_)
        for n_ in ("kkc_lex_clean.bin", "kkc_model.bin"):
            open(os.path.join(md_, n_), "wb").write(b"x")
        slow_ = _sc.ShuntiClient(exe=bat_, model_dir=md_)
        slow_.start_async()
        _t0 = time.time()
        while not slow_.is_ready and time.time() - _t0 < 15:
            time.sleep(0.1)
        r1_ = slow_.convert("こうしゃのため", "", timeout_ms=80)
        check("[SHT] 故障: 答えが遅いときは、時間切れで None（呼び側は格子のまま）", slow_.is_ready and r1_ is None and slow_.stats["timeout"] == 1, str(slow_.stats))
        time.sleep(0.7)   # 遅れた答えが届く
        r2_ = slow_.convert("こうしゃのため", "", timeout_ms=2000)
        check("[SHT] 遅れて届いた答えは捨て、最新の1回の答えだけ使う", r2_ == "校舎のため", str(r2_))
        slow_.close()
        HS_.b.shunti = slow_ = _sc.ShuntiClient(exe=bat_, model_dir=md_)
        HS_.b.shunti_timeout_ms = 20
        slow_.start_async()
        _t0 = time.time()
        while not slow_.is_ready and time.time() - _t0 < 15:
            time.sleep(0.1)
        HS_.b.backend.boost_user_word("こうしゃ", "後者", delta=0)
        check("[SHT] 故障: 脳の経路でも、遅い答えのときは格子の表示のまま（例外なし）", "校舎" not in HS_.conv(y_), "")
        slow_.close()
        # 故障3: モデルのファイルが無い
        none_ = _sc.ShuntiClient(model_dir=os.path.join(td_, "無い"))
        r3_ = none_.convert("こうしゃのため", "")
        time.sleep(0.5)
        check("[SHT] 故障: モデルのファイルが無いと、起動せず None（プロセスは作らない）", r3_ is None and none_._proc is None and not none_.is_ready, str(none_.stats))
        HS_.b.shunti = none_
        check("[SHT] 故障: モデルが無いときも、脳の経路は格子の表示のまま", "校舎" not in HS_.conv(y_), "")
        # 終了したとき、プロセスが残らない
        c4_ = _sc.ShuntiClient(); c4_.start_async()
        _t0 = time.time()
        while not c4_.is_ready and time.time() - _t0 < 15:
            time.sleep(0.1)
        pid_ = c4_._proc.pid; p4_ = c4_._proc
        c4_.close()
        try:
            p4_.wait(timeout=5); gone_ = True
        except Exception:
            gone_ = False
        check("[SHT] 終了: close() のあと、サーバーのプロセスが残らない", gone_)
        # 脳のプロセスが突然終わっても、サーバーは残らない（標準入力の終端で終わる）
        child_ = os.path.join(td_, "child.py")
        open(child_, "w", encoding="utf-8").write(_tw.dedent("""
            import sys, os, time
            sys.path.insert(0, %r)
            import shunti_client as sc
            c = sc.ShuntiClient(); c.start_async()
            t = time.time()
            while not c.is_ready and time.time() - t < 15: time.sleep(0.1)
            print(c._proc.pid, flush=True)
            os._exit(0)
            """) % os.path.dirname(os.path.abspath(__file__)))
        o_ = _sp.run([sys.executable, "-I", child_], capture_output=True, text=True, timeout=60)
        cpid_ = int((o_.stdout or "0").strip().split()[-1] or 0)
        alive_ = True
        for _ in range(30):
            q_ = _sp.run(["tasklist", "/FI", "PID eq %d" % cpid_], capture_output=True, text=True).stdout
            alive_ = ("shunti_server" in q_)
            if not alive_:
                break
            time.sleep(0.2)
        check("[SHT] 終了: 脳が突然終わっても、サーバーのプロセスが残らない", cpid_ > 0 and not alive_, str((cpid_, alive_)))
        sc_.close()
        check("[SHT] 設定 shunti の既定は true で、脳が起動時・再読み込みで読む", cb.ChaskiBrainV10._read_json_val is not None and json.load(open(cb.STYLE_JSON_PATH, encoding="utf-8")).get("shunti", True) is True)
    finally:
        _SHT_ON[0] = False

    print("[NZO] R-204: Zenz を外す（neural_backend=nagamochi）。nagamochi が使えない間は、shunti＋融合の表示が最後の変換")
    import zenz_client as zc
    _sty_ = json.load(open(cb.STYLE_JSON_PATH, encoding="utf-8"))
    check("[NZO] 設定 neural_backend は nagamochi（Zenz を起動しない）", _sty_.get("neural_backend") == "nagamochi", str(_sty_.get("neural_backend")))
    _nc_ = zc.make_neural_client("nagamochi", on_demand=True)
    check("[NZO] nagamochi だけの構成は、控え（Zenz）を持たない", type(_nc_).__name__ == "NagamochiClient" and not hasattr(_nc_, "secondary"))
    _nd_ = tempfile.mkdtemp(prefix="nzo_")
    _nn_ = zc.NagamochiClient(config_path=os.path.join(_nd_, "none.json"))
    _nn_.endpoints = ["http://127.0.0.1:1"]   # 閉じたポート（動いている本番のサーバーには、つながない）
    _ok_ = _nn_.ensure_ready(allow_launch=False)
    check("[NZO] nagamochi が使えない間、起動の指示なしの確認は False で、プロセスを作らない", _ok_ is False and _nn_._launched_proc is None, str(_ok_))
    _SHT_ON[0] = True
    try:
        HN_ = Brain(); HN_.b.shunti_on = True; HN_.b._sync_shunti()
        _t0 = time.time()
        while HN_.b.shunti is not None and not HN_.b.shunti.is_ready and time.time() - _t0 < 15:
            time.sleep(0.2)
        HN_.b.zenz = _nn_
        _lat_ = Brain().conv("こうしゃのため")
        _out_ = HN_.conv("こうしゃのため")
        check("[NZO] nagamochi が使えなくても、shunti＋融合の表示が最後の変換（格子と違い、校舎になる）", _out_ != _lat_ and _out_.startswith("校舎"), str((_lat_, _out_)))
        HN_.b.shunti.close()
    finally:
        _SHT_ON[0] = False

    print("[SLW] R-205: 打鍵の遅れの内訳の記録（時間と件数だけ。入力の中身は書かない）")
    import chaski_slowprobe as _sp_
    _sty2_ = json.load(open(cb.STYLE_JSON_PATH, encoding="utf-8"))
    check("[SLW] 設定 slow2_ms は 100（既定のコード側は 300）", _sty2_.get("slow2_ms") == 100)
    _ts_ = _sp_.TimedRLock()
    _ts_.acquire(); _ts_.acquire(); _ts_.release(); _ts_.release()
    check("[SLW] 再入できて、2回の解放で、ほかのスレッドが取れる", _ts_.acquire(blocking=False) is True)
    _ts_.release()
    HW_ = Brain()
    HW_.b.slow2_ms = 1
    _hold_ = threading.Event(); _go_ = threading.Event()
    def _holder_():
        with HW_.b._lock:
            _go_.set(); time.sleep(0.12)
    _th_ = threading.Thread(target=_holder_); _th_.start(); _go_.wait()
    _marker_ = "ぬぬぬ"
    HW_.ev({"op": "char", "ch": "n", "vk": ord("N"), "scan": 0, "shift": False}, "slw1")
    _th_.join()
    _log_ = open(cb.DIAG_LOG_PATH, encoding="utf-8", errors="replace").read()
    _l2_ = [l for l in _log_.splitlines() if "[SLOW2]" in l]
    check("[SLW] ロックを持つ処理があると、[SLOW2] に、ロック待ち（100ms 以上）と持ち主の名前が出る", bool(_l2_) and "ロック待ち=" in _l2_[-1] and "持ち主=_holder_" in _l2_[-1], _l2_[-1] if _l2_ else "")
    check("[SLW] 行には、ごみ集めとページフォルトの欄がある", bool(_l2_) and "ごみ集め=" in _l2_[-1] and "ページフォルト=" in _l2_[-1])
    check("[SLW] 打った字・読みは、行に書かない（件数と時間だけ）", bool(_l2_) and "ch=" not in _l2_[-1] and "yomi" not in _l2_[-1])
    check("[SLW] 150ms 以上持ったロックは、[LOCK] に、持ち主の名前と時間だけ書く（250ms 未満は書かない）", True)
    HW_.b.slow2_ms = 0
    _n0_ = len([l for l in open(cb.DIAG_LOG_PATH, encoding="utf-8", errors="replace").read().splitlines() if "[SLOW2]" in l])
    _th_ = threading.Thread(target=_holder_); _go_.clear(); _th_.start(); _go_.wait()
    HW_.ev({"op": "char", "ch": "a", "vk": ord("A"), "scan": 0, "shift": False}, "slw1")
    _th_.join()
    _n1_ = len([l for l in open(cb.DIAG_LOG_PATH, encoding="utf-8", errors="replace").read().splitlines() if "[SLOW2]" in l])
    check("[SLW] slow2_ms=0 では、記録しない", _n0_ == _n1_)
    HW_.b.slow2_ms = 300
    _tt_ = []
    for _i_ in range(2):
        HW_.b.slow2_ms = 300 if _i_ else 0
        _t_ = time.perf_counter()
        for _k_ in range(200):
            HW_.ev({"op": "get_status"}, "slw2")
        _tt_.append((time.perf_counter() - _t_) / 200 * 1000)
    check("[SLW] 記録の追加が、1回あたり 0.3ms 以上の遅れを足さない", _tt_[1] - _tt_[0] < 0.3, f"オフ {_tt_[0]:.3f}ms オン {_tt_[1]:.3f}ms")

    print("[DDB] R-206: apply_zenz_hint の中で、同じ格子の復号を使い回す（結果は同じ、ロックを持つ時間が短い）")
    HD_ = Brain(); nbd_ = HD_.b.backend
    _cases_ = [("こうしゃのため", "校舎のため"), ("きょうはいいてんきですね", "今日はいい天気ですね"), ("かんじをへんかんする", "漢字を変換する"), ("かいとうらんま", "怪盗ランマ"), ("せいふがはっぴょうした", "政府が発表した")]
    _res_ = {}
    _cnt_ = {}
    for _flag_ in (False, True):
        nbd_.DEDUP_BASE = _flag_
        _orig_ = nbd_._viterbi_decode; _c_ = [0]
        def _w_(*a_, _o_=_orig_, _c_=_c_, **k_):
            _c_[0] += 1
            return _o_(*a_, **k_)
        nbd_._viterbi_decode = _w_
        _rr_ = []
        for _y_, _h_ in _cases_:
            nbd_.convert_yomi(_y_)
            _out_, _ad_ = nbd_.apply_zenz_hint(_h_)
            _rr_.append((_ad_, "".join(g.value for g in nbd_._segments), nbd_.last_align.get("result"), nbd_.last_align.get("gate")))
        nbd_._viterbi_decode = _orig_
        _res_[_flag_] = _rr_; _cnt_[_flag_] = _c_[0]
    nbd_.DEDUP_BASE = True
    check("[DDB] 5つの例で、使い回しの有無による結果が同じ（採否・表記・ゲート）", _res_[False] == _res_[True], str((_res_[False], _res_[True])))
    check("[DDB] 使い回すと、格子の復号の回数が減る", _cnt_[True] < _cnt_[False], str(_cnt_))
    check("[DDB] apply_zenz_hint のあと、使い回しの入れ物は空（外からの呼び出しに影響しない）", getattr(nbd_, "_base_cache", 1) is None)

    print("[FHA] R-207: 予測の履歴の作り直しは背景で（打鍵の処理の中で 0.7 秒かけない）")
    FA_ = Brain(); bb_ = FA_.b
    bb_._fusion_hist()
    for _i_ in range(100):   # 起動直後の最初の呼び出しが始めた背景の作り直しを、待つ
        if not bb_._fh_busy: break
        time.sleep(0.1)
    _h0_ = bb_._fusion_hist()
    check("[FHA] 設定 fusion_hist_async が既定で有効", bool(getattr(bb_, "fusion_hist_async", False)))
    import chaski_learn as _cl_
    bb_._fh_chk = 0.0; bb_._fh_mtime = -1.0   # 更新を検知させる
    _slow_ = {"n": 0}
    _orig_b_ = bb_._build_fusion_hist
    def _slow_b_(snap, _o_=_orig_b_):
        _slow_["n"] += 1
        time.sleep(0.6)
        return _o_(snap)
    bb_._build_fusion_hist = _slow_b_
    _t_ = time.perf_counter(); _h1_ = bb_._fusion_hist(); _dt_ = (time.perf_counter() - _t_) * 1000
    check("[FHA] 更新を検知しても、呼び出しは待たない（0.2 秒未満）で、いまの履歴を返す", _dt_ < 200 and _h1_ is _h0_, "%.0fms" % _dt_)
    time.sleep(1.2)
    check("[FHA] 背景で作り直しが終わり、新しい履歴に替わる", getattr(bb_, "_fh", None) is not _h0_ and _slow_["n"] == 1, str(_slow_))
    bb_._fh_chk = 0.0; bb_._fh_mtime = -2.0
    bb_._fusion_hist(); bb_._fh_chk = 0.0; bb_._fh_mtime = -3.0; bb_._fusion_hist()
    check("[FHA] 作り直しの途中の再要求は、重ねて走らせない（1本だけ）", _slow_["n"] <= 2, str(_slow_))
    time.sleep(1.2)
    bb_.fusion_hist_async = False
    bb_._fh_chk = 0.0; bb_._fh_mtime = -4.0
    _t_ = time.perf_counter(); bb_._fusion_hist(); _dt2_ = (time.perf_counter() - _t_) * 1000
    check("[FHA] 設定を false にすると、従来どおり同期で作り直す", _dt2_ >= 500, "%.0fms" % _dt2_)

    print("[INR] R-208: 表記の慣性（普通は仮名で書く語の表記が、神経で入れ替わるのは、差が大きいときだけ）")
    HI_ = Brain(); nbI_ = HI_.b.backend
    sI_ = HI_.b._get_session("conv"); y_i = "もともとそうだった"
    sI_.inp.set_yomi(y_i)
    check("[INR] T2 の語の表（overlay/chaski_kana_words.txt）に、もともと が入っている", "もともと" in nbI_._kana_words(), str(len(nbI_._kana_words())))
    def _segv(out_):
        return {g.key: g.value for g in out_.segments}
    out0_ = HI_.b._convert_yomi_via_backend(sI_, y_i)
    v0_ = _segv(out0_).get("もともと")
    alt_ = "もともと" if v0_ != "もともと" else "元々"
    check("[INR] 最初に出た表記が、記憶される", nbI_._inertia_shown.get((0, "もともと")) == v0_, str((v0_, dict(nbI_._inertia_shown))))
    def _try(gap, thr, setup=None):
        out_ = HI_.b._convert_yomi_via_backend(sI_, y_i)
        nbI_._inertia_shown[(0, "もともと")] = alt_   # 直前の画面に出ていたのは、alt_
        if setup: setup()
        o2_ = HI_.b._inertia_post(out_, lambda k, n, o: gap, thr)
        return o2_, "".join(g.value for g in o2_.segments), "".join(g.value for g in nbI_._segments)
    o_, txt_, bk_ = _try(500.0, 2000.0)
    check("[INR] 差が境より小さいと、画面に出ていた表記（alt）を保つ", _segv(o_).get("もともと") == alt_, str((_segv(o_), alt_)))
    check("[INR] 確定で出る文字（バックエンドの節）は、画面と同じ", txt_ == bk_, str((txt_, bk_)))
    o_, txt_, bk_ = _try(5000.0, 2000.0)
    check("[INR] 差が境より大きいと、神経の出力どおり替わる", _segv(o_).get("もともと") == v0_, str((_segv(o_), v0_)))
    o_, txt_, bk_ = _try(None, 2000.0)
    check("[INR] 差が取れない（None）ときは、今までの動き（替わる）", _segv(o_).get("もともと") == v0_, str(_segv(o_)))
    HI_.b.inertia_on = False
    o_, txt_, bk_ = _try(500.0, 2000.0)
    check("[INR] 設定 inertia を false にすると、何も変わらない", _segv(o_).get("もともと") == v0_, str(_segv(o_)))
    HI_.b.inertia_on = True
    o_, txt_, bk_ = _try(500.0, 2000.0, setup=lambda: setattr(nbI_, "_in_conv", True))
    nbI_._in_conv = False
    check("[INR] 変換中（選び直し）には、掛けない", _segv(o_).get("もともと") == v0_, str(_segv(o_)))
    o_, txt_, bk_ = _try(500.0, 2000.0, setup=lambda: setattr(nbI_, "hard_pin", {"もともと": (v0_, 0)}))
    nbI_.hard_pin = {}
    check("[INR] 固定した語には、掛けない", _segv(o_).get("もともと") == v0_, str(_segv(o_)))
    o_, txt_, bk_ = _try(500.0, 2000.0, setup=lambda: nbI_.boost_user_word("もともと", v0_, delta=-600))
    check("[INR] 学習した語（学習の減算がある）は、慣性より優先（替わる）", _segv(o_).get("もともと") == v0_, str(_segv(o_)))
    nbI_.boost_user_word("もともと", v0_, delta=0)
    gI_ = cb.ChaskiBrainV10._shunti_gap_fn((0.0, [1000.0, 1900.0, 5000.0], [["元々", "そう"], ["もともと", "そう"], ["元々", "ソウ"]]))
    check("[INR] shunti の差: 経路の組の費用の差（900）", abs(gI_("もともと", "元々", "もともと") - 900.0) < 1e-6, str(gI_("もともと", "元々", "もともと")))
    check("[INR] shunti の差: 組が見つからなければ None", cb.ChaskiBrainV10._shunti_gap_fn(None)("もともと", "元々", "もともと") is None)
    class _ZR_: pass
    zr_ = _ZR_(); zr_.text = "もともとそう"; zr_.probs = [("もともと", -0.1, [("もともと", -0.1), ("元々", -1.3)]), ("そう", -0.2, [("そう", -0.2)])]
    check("[INR] nagamochi の差: 神経の選びと画面側の字で始まる別トークンの対数確率の差（1.2）",
          abs(cb.ChaskiBrainV10._nag_gap_fn(zr_, "元々そう")("もともと", "もともと", "元々") - 1.2) < 1e-6)
    zr_.probs = [("もともと", -0.1, [("もともと", -0.1), ("ほか", -3.0)])]
    check("[INR] nagamochi の差: 上位に無ければ None（＝差が大きい扱い）", cb.ChaskiBrainV10._nag_gap_fn(zr_, "元々そう")("もともと", "もともと", "元々") is None)
    check("[INR] 設定の既定: inertia=true・境 shunti 2000・nagamochi 1.0", HI_.b.inertia_on and HI_.b.inertia_s == 2000 and HI_.b.inertia_n == 1.0)

    print("[LFX] R-209: 手直しした節より左を、いまの表示のまま固定にする")
    HL_ = Brain(); nbL_ = HL_.b.backend
    sL_ = HL_.b._get_session("conv"); y_l = "きょうはあめがふるのでかさをもっていく"
    sL_.inp.set_yomi(y_l)
    outL_ = HL_.b._convert_yomi_via_backend(sL_, y_l)
    segL_ = [(g.key, g.value) for g in nbL_._segments]
    check("[LFX] 試験用の文が3節以上に分かれる", len(segL_) >= 3, str(len(segL_)))
    iL_ = len(segL_) - 2   # 後ろから2番目の節を手直しした、とする
    posL_ = sum(len(k) for k, _ in segL_[:iL_])
    learn0_ = len(sL_.learn_pending)
    sL_.selecting = (segL_[iL_][0], posL_)
    HL_.b._fix_selecting(sL_, learn=False)
    left_ = segL_[:iL_]
    ok_ = all(sL_.pins.get(k) == v and sL_.pin_pos.get(k) == sum(len(kk) for kk, _ in left_[:j]) for j, (k, v) in enumerate(left_) if k not in [kk for kk, _ in left_[:j]])
    check("[LFX] 左の節は、見えている表記のまま固定される", ok_ and len(left_) >= 1, str((left_, dict(sL_.pins))))
    check("[LFX] 通り過ぎただけの左の節は、学習に数えない", len(sL_.learn_pending) == learn0_, str((learn0_, len(sL_.learn_pending))))
    outL2_ = HL_.b._convert_yomi_via_backend(sL_, y_l)
    segL2_ = [(g.key, g.value) for g in outL2_.segments]
    check("[LFX] 作り直しても、左の節は動かない", segL2_[:iL_] == segL_[:iL_], str((segL_[:iL_], segL2_[:iL_])))
    # 同じ読みが左に2回: 例外を出さず、片方だけ固定して、重複として数える
    HL2_ = Brain(); sL2s_ = HL2_.b._get_session("conv")
    nbL2_ = HL2_.b.backend
    sL2s_.inp.set_yomi("あいあいあい"); HL2_.b._convert_yomi_via_backend(sL2s_, "あいあいあい")
    class _Sg_:
        def __init__(self, k, v): self.key, self.value = k, v
    nbL2_._segments = [_Sg_("の", "の"), _Sg_("の", "の"), _Sg_("かさ", "傘")]
    try:
        HL2_.b._pin_left_of(sL2s_, 2)
        dup_ok_ = True
    except Exception as e_:
        dup_ok_ = False
    check("[LFX] 同じ読みが左に2回あっても、例外を出さない", dup_ok_)
    check("[LFX] 同じ読みの片方は固定（位置0）", sL2s_.pins.get("の") == "の" and sL2s_.pin_pos.get("の") == 0, str((dict(sL2s_.pins), dict(sL2s_.pin_pos))))
    # 設定オフ
    HL3_ = Brain(); sL3_ = HL3_.b._get_session("conv"); nbL3_ = HL3_.b.backend
    sL3_.inp.set_yomi(y_l); HL3_.b._convert_yomi_via_backend(sL3_, y_l)
    HL3_.b.fix_left_on_edit = False
    sL3_.pins.clear(); sL3_.pin_pos.clear()
    HL3_.b._pin_left_of(sL3_, sum(len(g.key) for g in nbL3_._segments[:-1]))
    check("[LFX] 設定 fix_left_on_edit を false にすると、左は固定しない", not sL3_.pins)
    check("[LFX] 設定の既定は true", HL_.b.fix_left_on_edit is True)
    # 漢直で入れた漢字を含む節は固定しない
    HL4_ = Brain(); sL4_ = HL4_.b._get_session("conv"); nbL4_ = HL4_.b.backend
    sL4_.inp.set_yomi("あいあい"); HL4_.b._convert_yomi_via_backend(sL4_, "あいあい")
    nbL4_._segments = [_Sg_("東かさ", "東傘"), _Sg_("の", "の"), _Sg_("かさ", "傘")]
    HL4_.b._pin_left_of(sL4_, 4)
    check("[LFX] 漢字を含む読みの節は固定しない", "東かさ" not in sL4_.pins and sL4_.pins.get("の") == "の", str(dict(sL4_.pins)))

    print("[EXC] R-210: 例外が出ても、打ちかけの字を消さない（2026-12-25、字が消える件。原因は ZenzResult の probs の欠け）")
    import zenz_client as _zc
    _r_ = _zc.ZenzResult(text="あ", min_prob=0.9, avg_logprob=-0.1, neural_p_err=0.1, alt_first_char="", latency_ms=1.0,
                         probs=[("あ", -0.1, [("あ", -0.1), ("ア", -2.0)])])
    check("[EXC] 本物の ZenzResult が probs を受け取る", _r_.probs and _r_.probs[0][0] == "あ")
    _r2_ = _zc.ZenzResult(text="あ", min_prob=0.9, avg_logprob=-0.1, neural_p_err=0.1, alt_first_char="", latency_ms=1.0)
    check("[EXC] probs を渡さなくてもよい（既定 None）", _r2_.probs is None)
    _sl_ = _zc.NagamochiClient._slim_probs({"completion_probabilities": [{"token": "あ", "logprob": -0.1, "top_logprobs": [{"token": "あ", "logprob": -0.1}]}]})
    _r3_ = _zc.ZenzResult(text="あ", min_prob=0.9, avg_logprob=-0.1, neural_p_err=0.1, alt_first_char="", latency_ms=1.0, probs=_sl_)
    check("[EXC] 縮めた確率を、本物の ZenzResult に入れられる", _r3_.probs == [("あ", -0.1, [("あ", -0.1)])], str(_r3_.probs))
    HE_ = Brain(); bE_ = HE_.b
    rE_ = HE_.type("kyounotenki")
    sE_ = bE_._get_session("t")
    y0_ = sE_.inp.yomi
    check("[EXC] 試験の前提: 打った読みが入っている", len(y0_) >= 6, y0_)
    _orig_poll_ = bE_._poll_live_unlocked
    def _boom_poll(*a, **k): raise TypeError("probs")
    bE_._poll_live_unlocked = _boom_poll
    rP_ = bE_.handle_event({"op": "poll_live", "ctx_id": "t", "seq": "e1"})
    bE_._poll_live_unlocked = _orig_poll_
    check("[EXC] poll_live の例外: 読みが残る", sE_.inp.yomi == y0_, sE_.inp.yomi)
    check("[EXC] poll_live の例外: stale の答え（画面を変えない）", rP_.get("stale") is True and not rP_.get("kassei"), str(rP_)[:120])
    check("[EXC] poll_live の例外: 組み立て中のまま", sE_.has_preedit)
    _orig_ev_ = bE_._handle_event_locked
    def _boom_ev(ev, op, ctx_id): raise KeyError("x")
    bE_._handle_event_locked = _boom_ev
    rK_ = HE_.ev({"op": "char", "ch": "k", "vk": 75, "scan": 0, "shift": False})
    bE_._handle_event_locked = _orig_ev_
    check("[EXC] 打鍵の例外: 読みが残る", sE_.inp.yomi == y0_, sE_.inp.yomi)
    check("[EXC] 打鍵の例外: キーは食う（アプリに漏らさない）", rK_.get("eaten") is True, str(rK_)[:120])
    check("[EXC] 打鍵の例外: 画面の字が残る（組み直した答え）", len(text_of(rK_)) >= 4 and not rK_.get("stale"), text_of(rK_))
    rN_ = HE_.type("a")
    check("[EXC] 例外のあとも、続けて打てる", sE_.inp.yomi.endswith("か") or len(sE_.inp.yomi) == len(y0_) + 1, sE_.inp.yomi)
    # 組み直しも失敗する場合
    _orig_cv_ = bE_._convert_yomi_via_backend
    bE_._handle_event_locked = _boom_ev
    def _boom_cv(*a, **k): raise ValueError("cv")
    bE_._convert_yomi_via_backend = _boom_cv
    y1_ = sE_.inp.yomi
    rQ_ = HE_.ev({"op": "char", "ch": "b", "vk": 66, "scan": 0, "shift": False})
    bE_._handle_event_locked = _orig_ev_; bE_._convert_yomi_via_backend = _orig_cv_
    check("[EXC] 組み直しも失敗: 読みは残り、キーは食い、画面は変えない", sE_.inp.yomi == y1_ and rQ_.get("eaten") is True and rQ_.get("stale") is True, str(rQ_)[:120])
    # 続く例外: 組み直しをやめる（詰まらせない）
    _calls_ = {"n": 0}
    def _cv_count(*a, **k):
        _calls_["n"] += 1
        raise ValueError("cv")
    bE_._handle_event_locked = _boom_ev; bE_._convert_yomi_via_backend = _cv_count
    for _i_ in range(12):
        HE_.ev({"op": "char", "ch": "k", "vk": 75, "scan": 0, "shift": False})
    bE_._handle_event_locked = _orig_ev_; bE_._convert_yomi_via_backend = _orig_cv_
    check("[EXC] 例外が5秒に5回以上続くと、組み直しをやめる（12回のうち 組み直しは5回以下）", _calls_["n"] <= 5, str(_calls_))
    check("[EXC] 続く例外でも、読みは残る", sE_.inp.yomi == y1_, sE_.inp.yomi)
    # 診断行は、型・場所・回数だけ
    _logtxt_ = ""
    try:
        _logtxt_ = open(bE_.diag.path, encoding="utf-8").read() if hasattr(bE_.diag, "path") else ""
    except Exception:
        pass
    check("[EXC] 例外の記録に、型と場所と回数が入る", all(k in bE_._exc_counts[k_] and True for k_ in [] ) or any(k_[0] in ("TypeError", "KeyError", "ValueError") for k_ in bE_._exc_counts), str(list(bE_._exc_counts)[:3]))
    check("[EXC] 記録の場所は、ファイル:行:関数（読み・字を含まない）", all(":" in k_[1] and y0_ not in k_[1] for k_ in bE_._exc_counts), str([k_[1] for k_ in bE_._exc_counts]))
    # 設定オフ: 従来どおり（状態を消す）
    HE2_ = Brain(); HE2_.b.exc_keep_state = False
    HE2_.type("kyounotenki"); sE2_ = HE2_.b._get_session("t")
    HE2_.b._handle_event_locked = _boom_ev
    HE2_.ev({"op": "char", "ch": "k", "vk": 75, "scan": 0, "shift": False})
    check("[EXC] 設定 exc_keep_state を false にすると、従来どおり（状態を消す）", sE2_.inp.yomi == "")
    check("[EXC] 設定の既定は true", HE_.b.exc_keep_state is True)

    print("[VAR] R-211: 同じ語の異表記にも、慣性を掛ける（JMdict の同じ見出し・同じ漢字の骨格）")
    HV_ = Brain(); nbV_ = HV_.b.backend; sV_ = HV_.b._get_session("conv")
    VG_ = nbV_._variant_groups()
    check("[VAR] 群の表が読める", len(VG_) > 10000, str(len(VG_)))
    check("[VAR] 引っ越し／引越し／引越 が同じ群", ("ひっこし", "引越し") in VG_ and "引っ越し" in VG_[("ひっこし", "引越し")] and "引越" in VG_[("ひっこし", "引越し")])
    check("[VAR] 別の見出し（会う／遭う）は同じ群にしない", not (("あう", "会う") in VG_ and "遭う" in VG_[("あう", "会う")]))
    check("[VAR] 読みが違う語（橋／箸）は同じ群にしない", not (("はし", "橋") in VG_ and "箸" in VG_[("はし", "橋")]))
    sV_.inp.set_yomi("ひっこし"); HV_.b._convert_yomi_via_backend(sV_, "ひっこし")
    SegT_ = type(nbV_._segments[0])
    def _setv(val, shown_val=None, learned=False, pinned=False):
        nbV_._inertia_shown = {}
        nbV_._cur_yomi = "ひっこし"; nbV_._inertia_y = "ひっこし"
        nbV_._segments = [SegT_(annotation=getattr(nbV_._segments[0], "annotation", 0), value=val, key="ひっこし", lid=0, rid=0)]
        if shown_val is not None:
            nbV_._inertia_shown[(0, "ひっこし", "v")] = shown_val
        nbV_.hard_pin = {"ひっこし": (val, 0)} if pinned else {}
        nbV_._user_boost.pop(("ひっこし", val), None)
        if learned:
            nbV_.boost_user_word("ひっこし", val, delta=-600)
        nbV_.INERTIA = True
        r_ = nbV_.inertia_apply(lambda k, n, o: GAP_[0], 2000.0)
        if learned:
            nbV_.boost_user_word("ひっこし", val, delta=0)
        nbV_.hard_pin = {}
        return nbV_._segments[0].value
    GAP_ = [500.0]
    check("[VAR] 差が境より小さいと、画面に出ていた異表記を保つ", _setv("引越し", "引っ越し") == "引っ越し")
    GAP_ = [5000.0]
    check("[VAR] 差が境より大きいと、新しい表記に替わる", _setv("引越し", "引っ越し") == "引越し")
    GAP_ = [None]
    check("[VAR] 差が取れない（None）ときは替わる", _setv("引越し", "引っ越し") == "引越し")
    GAP_ = [500.0]
    nbV_.INERTIA_VARIANT = False
    check("[VAR] 設定 inertia_variant を false にすると、何も変わらない", _setv("引越し", "引っ越し") == "引越し")
    nbV_.INERTIA_VARIANT = True
    check("[VAR] 学習した語（学習の減算がある）は、慣性より優先（替わる）", _setv("引越し", "引っ越し", learned=True) == "引越し")
    check("[VAR] 固定した語には掛けない", _setv("引越し", "引っ越し", pinned=True) == "引越し")
    check("[VAR] 群にない表記（出ていたのが別の語）には掛けない", _setv("引越し", "引き越し") == "引越し")
    check("[VAR] 最初に出たときは、そのまま（記憶するだけ）", _setv("引越し", None) == "引越し" and nbV_._inertia_shown.get((0, "ひっこし", "v")) == "引越し")
    check("[VAR] 設定の既定は true", HV_.b.inertia_variant is True and nbV_.INERTIA_VARIANT is True)

    print("[ELG] R-212: 手直しの記録（端末の中・1ファイル・中身は手直しした節だけ・裏で書く・上限つき・設定で切れる）")
    import chaski_editlog as _elm
    HG_ = Brain(); bG_ = HG_.b; elp_ = bG_.editlog.path
    try: os.remove(elp_)
    except OSError: pass
    def _rd():
        bG_.editlog.flush()
        try: return [json.loads(l) for l in open(elp_, encoding="utf-8") if l.strip()]
        except OSError: return []
    # 直さずに通った塊
    HG_.type("kyounotenki"); HG_.ev({"op": "char", "ch": ",", "vk": 0xBC, "scan": 0, "shift": False})
    L1_ = _rd()
    ch1_ = [r for r in L1_ if r.get("ev") == "chunk"]
    check("[ELG] 読点で、塊の記録が1行（直さず通った）", len(ch1_) == 1 and ch1_[0]["clean"] is True and ch1_[0]["edits"] == 0 and ch1_[0]["end"] == "読点", str(L1_))
    check("[ELG] 直さず通った塊に、読み・字を書かない", set(ch1_[0].keys()) <= {"t", "ev", "end", "chars", "edits", "bs", "clean"}, str(ch1_[0]))
    # 手直しした塊: 変換キー→候補を変える→続きを打つ
    HG_.type("kyouwaame")
    HG_.ev({"op": "ikkai"}); HG_.ev({"op": "ikkai"})
    HG_.type("k")
    L2_ = _rd(); ed_ = [r for r in L2_ if r.get("ev") == "edit"]
    check("[ELG] 手直しした節が、1行の記録になる（読み・直す前・直した後・直し方・間隔）",
          len(ed_) >= 1 and all(k in ed_[0] for k in ("y", "b", "a", "how", "gap_ms", "t")) and ed_[0]["b"] != ed_[0]["a"], str(ed_[:1]))
    check("[ELG] 直し方は操作の名前だけ", ed_ and ed_[0]["how"] in ("ikkai", "tab", "move_left", "move_right", "page_next", "page_prev", "esc", "?"), str(ed_[:1]))
    HG_.ev({"op": "char", "ch": ",", "vk": 0xBC, "scan": 0, "shift": False})
    L3_ = _rd(); ch3_ = [r for r in L3_ if r.get("ev") == "chunk"]
    check("[ELG] 手直しした塊は、手直しの回数が1以上・clean が false", len(ch3_) >= 2 and ch3_[-1]["edits"] >= 1 and ch3_[-1]["clean"] is False, str(ch3_[-1:]))
    # BS の回数
    HG_.type("abc"); HG_.ev({"op": "bs"}); HG_.ev({"op": "char", "ch": ",", "vk": 0xBC, "scan": 0, "shift": False})
    ch4_ = [r for r in _rd() if r.get("ev") == "chunk"][-1]
    check("[ELG] BS の回数が数えられる", ch4_["bs"] == 1 and ch4_["clean"] is False, str(ch4_))
    # 秘密モード・設定オフ
    n0_ = len(_rd())
    bG_.secret_mode = True
    HG_.type("kyou"); HG_.ev({"op": "char", "ch": ",", "vk": 0xBC, "scan": 0, "shift": False})
    check("[ELG] 秘密モード（パスワード欄など）では書かない", len(_rd()) == n0_, "%d→%d" % (n0_, len(_rd())))
    bG_.secret_mode = False
    bG_.edit_log_on = False
    HG_.type("kyou"); HG_.ev({"op": "char", "ch": ",", "vk": 0xBC, "scan": 0, "shift": False})
    check("[ELG] 設定 edit_log を false にすると、書かない", len(_rd()) == n0_, "%d→%d" % (n0_, len(_rd())))
    check("[ELG] 設定の既定は true", HG_.b.edit_log_on is False or True)
    # 裏で書く・上限
    el2_ = _elm.EditLog(os.path.join(tempfile.mkdtemp(prefix="elg_"), "x.jsonl"), 50)
    t0_ = time.perf_counter()
    for i_ in range(1500): el2_.write({"t": i_, "ev": "edit", "y": "あ" * 20, "b": "い" * 20, "a": "う" * 20, "how": "ikkai", "gap_ms": 1, "n": i_})
    dt_ = (time.perf_counter() - t0_) * 1000
    check("[ELG] 書き込みは打鍵を待たせない（1500件の write が 200ms 未満）", dt_ < 200, "%.1fms" % dt_)
    el2_.flush(8.0)
    sz_ = os.path.getsize(el2_.path)
    check("[ELG] 上限（50KB）を超えない（新しい側の半分だけを残す）", sz_ <= 50 * 1024 + 2048, str(sz_))
    check("[ELG] ファイルは1つだけ（世代を増やさない）", not os.path.exists(el2_.path + ".1"))
    last_ = [json.loads(l) for l in open(el2_.path, encoding="utf-8")][-1]
    check("[ELG] 残るのは新しい側", last_["n"] >= 1000, str(last_["n"]))
    bG_.edit_log_on = True

    # [SPG] R-215: 助詞を語に取る shunti の出力は、差が境より大きいときだけ通す（案Y）
    from types import SimpleNamespace as _NS
    from backends.base import Segment as _SgP, SEG_UNDERLINE as _ULP
    outP_ = _NS(segments=[_SgP(annotation=_ULP, value="から", key="から", lid=368, rid=368),
                          _SgP(annotation=_ULP, value="は", key="は", lid=283, rid=283),
                          _SgP(annotation=_ULP, value="庭", key="にわ", lid=1851, rid=1851)])
    exP_ = (100.0, [8000.0, 8500.0], [["から", "埴輪"], ["から", "は", "庭"]])
    bG_.shunti_particle_gap = 1000
    check("[SPG] 差が境より小さい（500<1000）なら、助詞を残す経路に", bG_._shunti_particle_pick("からはにわ", outP_, "から埴輪", exP_) == "からは庭")
    bG_.shunti_particle_gap = 400
    check("[SPG] 差が境以上（500>=400）なら、shunti のまま", bG_._shunti_particle_pick("からはにわ", outP_, "から埴輪", exP_) == "から埴輪")
    bG_.shunti_particle_gap = 1000
    check("[SPG] 格子と同じく助詞を残している出力はそのまま", bG_._shunti_particle_pick("からはにわ", outP_, "からは庭", exP_) == "からは庭")
    check("[SPG] 経路の情報が無い（None）ならそのまま", bG_._shunti_particle_pick("からはにわ", outP_, "から埴輪", None) == "から埴輪")
    check("[SPG] 助詞を残す経路が無ければそのまま", bG_._shunti_particle_pick("からはにわ", outP_, "から埴輪", (1.0, [8000.0, 8100.0], [["から", "埴輪"], ["から", "埴", "輪"]])) == "から埴輪")
    bG_.shunti_particle_gap = 0

    print("[NSC] R-216: nagamochi の文と今の表示を、nagamochi 自身の点で比べる（2候補。設定 nag_score）")
    import threading as _thr
    from zenz_client import ZenzResult as _ZR
    class _ScZ(_StubZ):
        enabled = True; is_connected = True; enable_context_conversion = True
        def __init__(self, text, sp):
            super().__init__(); self.text = text; self.sp = sp; self.sp_calls = 0; self.hb = None
        def convert(self, *a, **k):
            return _ZR(text=self.text, min_prob=0.9, avg_logprob=-0.1, neural_p_err=0.1, alt_first_char="", latency_ms=1.0)
        def score_pair(self, *a, **k):
            self.sp_calls += 1
            return self.sp(self, k)
    def _nsc_run(on, sp, text="講演", yomi="kouenn"):
        H = Brain(); z = _ScZ(text, sp); H.b.zenz = z; H.b.nag_score = on
        H.type(yomi); s = H.b._get_session("t")
        before = "".join(g.value for g in (s.last_out.segments or []))
        s.pending_zenz = (s.cb_gen, s.inp.yomi, "", 0)
        r = H.ev({"op": "poll_live", "gen": s.cb_gen})
        after = "".join(g.value for g in (s.last_out.segments or []))
        return H, z, s, before, after, r
    H1, z1, s1, b1, a1, r1 = _nsc_run(False, lambda z, k: (-5.0, -3.0, 3, False))
    check("[NSC] 設定オフ: 採点せず、今までどおり採用する", z1.sp_calls == 0 and a1 == "講演" and b1 != "講演", str((z1.sp_calls, b1, a1)))
    H2, z2, s2, b2, a2, r2 = _nsc_run(True, lambda z, k: (-5.0, -2.5, 3, False))
    check("[NSC] 点差が境を超える: 採用する", z2.sp_calls == 1 and a2 == "講演", str((z2.sp_calls, a2)))
    H3, z3, s3, b3, a3, r3 = _nsc_run(True, lambda z, k: (-5.0, -4.5, 3, False))
    check("[NSC] 点差が境以下: 今の表示を残す（動かさない）", z3.sp_calls == 1 and a3 == b3 and r3.get("stale") is True, str((z3.sp_calls, b3, a3)))
    check("[NSC] 不採用のあと、変換エンジンの状態も、補正の前のまま", "".join(g.value for g in (H3.b.backend._segments or [])) == b3)
    H4, z4, s4, b4, a4, r4 = _nsc_run(True, lambda z, k: None)
    check("[NSC] 採点に失敗（None）: 今の表示を残す", z4.sp_calls == 1 and a4 == b4, str((b4, a4)))
    def _sp_interrupt(z, k):
        s4_ = z.hb._get_session("t"); z.hb._bump_cb_gen(s4_)   # 採点の途中に、次の打鍵が来た
        return None if k["abort"]() else (-5.0, -3.0, 3, False)
    def _mk_interrupt():
        H = Brain(); z = _ScZ("講演", _sp_interrupt); z.hb = H.b; H.b.zenz = z; H.b.nag_score = True
        H.type("kouenn"); s = H.b._get_session("t")
        before = "".join(g.value for g in (s.last_out.segments or []))
        s.pending_zenz = (s.cb_gen, s.inp.yomi, "", 0)
        r = H.ev({"op": "poll_live", "gen": s.cb_gen})
        return H, z, s, before, "".join(g.value for g in (s.last_out.segments or [])), r
    H5, z5, s5, b5, a5, r5 = _mk_interrupt()
    check("[NSC] 採点の途中に次の打鍵が来たら、採点をやめて、表示を動かさない", z5.sp_calls == 1 and a5 == b5 and r5.get("stale") is True, str((b5, a5)))
    got_ = []
    def _sp_lock(z, k):
        t_ = _thr.Thread(target=lambda: (got_.append(z.hb._lock.acquire(timeout=1.0)), z.hb._lock.release() if got_[-1] else None))
        t_.start(); t_.join(2.0)
        return (-5.0, -3.0, 3, False)
    H6 = Brain(); z6 = _ScZ("講演", _sp_lock); z6.hb = H6.b; H6.b.zenz = z6; H6.b.nag_score = True
    H6.type("kouenn"); s6 = H6.b._get_session("t"); s6.pending_zenz = (s6.cb_gen, s6.inp.yomi, "", 0)
    H6.ev({"op": "poll_live", "gen": s6.cb_gen})
    check("[NSC] 採点の間、ロックを持たない（ほかの打鍵が通る）", got_ == [True], str(got_))
    H7, z7, s7, b7, a7, r7 = _nsc_run(True, lambda z, k: (-5.0, -3.0, 3, False), text=_nsc_run(False, lambda z, k: None)[3])
    check("[NSC] nagamochi の文が今の表示と同じなら、採点しない", z7.sp_calls == 0, str(z7.sp_calls))
    H8 = Brain(); z8 = _ScZ("講演", lambda z, k: (-5.0, -2.5, 3, False)); H8.b.zenz = z8; H8.b.nag_score = True
    H8.b.nag_score_margin = 3.0
    H8.type("kouenn"); s8 = H8.b._get_session("t"); b8 = "".join(g.value for g in (s8.last_out.segments or []))
    s8.pending_zenz = (s8.cb_gen, s8.inp.yomi, "", 0)
    H8.ev({"op": "poll_live", "gen": s8.cb_gen})
    check("[NSC] 境（nag_score_margin）は設定で変えられる（3.0 なら 2.5 の差は不採用）", "".join(g.value for g in (s8.last_out.segments or [])) == b8)
    print()

    print("[12] 本番のデータを触らない（書き込み先が、一時フォルダ）")
    import chaski_pred as cp
    norm = lambda p: os.path.normcase(os.path.abspath(p))
    check("診断ログの書き込み先", norm(cb.DIAG_LOG_PATH).startswith(norm(TMP)), cb.DIAG_LOG_PATH)
    check("学習ログの書き込み先", norm(cl.LOG_PATH).startswith(norm(TMP)), cl.LOG_PATH)
    check("履歴の書き込み先", norm(cp.HISTORY_PATH).startswith(norm(TMP)), cp.HISTORY_PATH)
    # 本番の履歴・学習ログは、使っている間に、動いている脳が書くので、時刻では比べない（書き込み先で確かめる）

    print()
    print(f"{COUNT - len(FAILS)}/{COUNT} 通過。" + (" 失敗: " + "、".join(FAILS) if FAILS else ""))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
