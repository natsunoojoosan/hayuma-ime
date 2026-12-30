# -*- coding: utf-8 -*-
"""通し試験（常設・2026-12-25、R-213）。本物の nagamochi（別ポートで自分で起動）と score 版 shunti を使い、
止まる・変換キーで直す・読点・左の固定・BS・確定・予測の採用を混ぜて打たせ、例外0・字の欠け0・画面と確定の食い違い0 を確かめる。
実行: python tests_e2e_real.py [文の数 既定24]   終了コード 0＝全通過、1＝失敗あり、2＝神経が起動できず（試験できない）。
本番のデータ・本番のサーバーは使わない（データは一時フォルダ、nagamochi は空きポートで別に起動し、終わりに止める）。
決まり: 神経の経路（zenz_client・shunti_client・apply_*hint・慣性・門）か打鍵の経路（chaski_brain の handle_event）に触る変更は、本番に入れる前に、これを通す。
偽の結果の入れ物（スタブ）でなく、本物の結果の型を通すこと。"""
import collections
import json
import os
import random
import shutil
import socket
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.stdout.reconfigure(encoding="utf-8")
N = int(sys.argv[1]) if len(sys.argv) > 1 else 24
TMP = tempfile.mkdtemp(prefix="e2ereal_")
os.environ["CHASKI_DATA_DIR"] = TMP
if os.environ.get("E2E_WORKS_LAYER") and os.path.isfile(os.environ["E2E_WORKS_LAYER"]):   # 作品名の層を入れた状態での通し試験（層のファイルの場所を環境変数で渡す）
    shutil.copy(os.environ["E2E_WORKS_LAYER"], os.path.join(TMP, "chaski_dict_works.tsv"))
sys.path.insert(0, HERE)
os.chdir(HERE)
import zenz_client as zc   # noqa: E402

# 本番の設定を写し、別ポートに替える（本番の nagamochi には、つながない）
s_ = socket.socket(); s_.bind(("127.0.0.1", 0)); PORT = s_.getsockname()[1]; s_.close()
cfg = json.load(open(os.path.join(HERE, "chaski_nagamochi.json"), encoding="utf-8"))
cfg["endpoints"] = ["http://127.0.0.1:%d" % PORT]; cfg["launch_port"] = PORT; cfg["auto_launch"] = True
CFG = os.path.join(TMP, "chaski_nagamochi_e2e.json")
json.dump(cfg, open(CFG, "w", encoding="utf-8"), ensure_ascii=False)
zc.NagamochiClient.__init__.__defaults__ = (CFG,)
import chaski_brain as cb   # noqa: E402

SENT = ["きょうはいいてんきですね", "あしたもあめがふるでしょう", "わたしはまいにちほんをよんでいます", "このほんはとてもおもしろいとおもいます",
        "かれはせんせいにしつもんをしました", "ゆうがたにこうえんをさんぽしました", "しんぶんをよんでからあさごはんをたべる", "でんしゃがおくれてかいしゃにつくのがおそくなった",
        "あたらしいくるまをかうけいかくです", "ともだちとえいがをみにいきました", "さくらのはながさきはじめました", "どうぞよろしくおねがいします",
        "こんげつのうりあげをほうこくします", "かいぎのしりょうをじゅんびしてください", "このもんだいはむずかしいけれどおもしろい", "ひるやすみにかいだんをのぼってやくしょへいく",
        "かいとうらんまをしんじてはしった", "せいかくなじかんをおしえてください", "きのうのよるはよくねむれませんでした", "はるのかぜがやさしくふいている",
        "しょうらいのゆめについてかんがえる", "いろいろなひとにあってはなしをきいた", "とうきょうえきまであるいてじゅっぷんです", "げんばのしゅうりをいらいしました"]
B = {"あ": "a", "い": "i", "う": "u", "え": "e", "お": "o", "か": "ka", "き": "ki", "く": "ku", "け": "ke", "こ": "ko", "さ": "sa", "し": "si", "す": "su", "せ": "se", "そ": "so", "た": "ta", "ち": "ti", "つ": "tu", "て": "te", "と": "to", "な": "na", "に": "ni", "ぬ": "nu", "ね": "ne", "の": "no", "は": "ha", "ひ": "hi", "ふ": "hu", "へ": "he", "ほ": "ho", "ま": "ma", "み": "mi", "む": "mu", "め": "me", "も": "mo", "や": "ya", "ゆ": "yu", "よ": "yo", "ら": "ra", "り": "ri", "る": "ru", "れ": "re", "ろ": "ro", "わ": "wa", "を": "wo", "ん": "nn", "が": "ga", "ぎ": "gi", "ぐ": "gu", "げ": "ge", "ご": "go", "ざ": "za", "じ": "zi", "ず": "zu", "ぜ": "ze", "ぞ": "zo", "だ": "da", "で": "de", "ど": "do", "ば": "ba", "び": "bi", "ぶ": "bu", "べ": "be", "ぼ": "bo", "ぱ": "pa", "ぴ": "pi", "ぷ": "pu", "ぺ": "pe", "ぽ": "po", "ゃ": "xya", "ゅ": "xyu", "ょ": "xyo"}


def units(y):
    r = []; i = 0
    while i < len(y):
        c = y[i]
        if c == "っ" and i + 1 < len(y) and y[i + 1] in B and y[i + 1] not in "ゃゅょあいうえおん":
            r.append((c + y[i + 1], B[y[i + 1]][0] + B[y[i + 1]])); i += 2; continue
        if c in B: r.append((c, B[c])); i += 1; continue
        return None
    return r


b = cb.ChaskiBrainV10(auto_probe_zenz=True)
b.shunti_on = True; b._sync_shunti()
if os.environ.get("NAGSC") == "1":
    b.nag_score = True   # R-216
NSC_N = collections.Counter()   # R-216: 採点が実際に何回走ったか（0回なら、試験が動いていない）
_nsc_orig = b._log_nag_score
def _nsc_lg(result, diff, ms, nq, reused=False):
    NSC_N[result] += 1
    _nsc_orig(result, diff, ms, nq, reused)
b._log_nag_score = _nsc_lg
t0 = time.time()
while time.time() - t0 < 90 and not (b.zenz.is_connected and b.shunti.is_ready):
    time.sleep(0.5)
print("神経接続", b.zenz.is_connected, type(b.zenz).__name__, "shunti", b.shunti.is_ready, "ポート", PORT, flush=True)
if not (b.zenz.is_connected and b.shunti.is_ready):
    print("神経が起動できなかった（試験できない）")
    sys.exit(2)

res = collections.Counter(); fails = []; seqn = [0]


SCREEN = {"r": None}   # 画面に最後に出た内容（DLL と同じく、stale でない応答を、順に反映する）


def ev(d):
    seqn[0] += 1; d = dict(d); d.update(seq="e%d" % seqn[0], ctx_id="e2e"); r = b.handle_event(d)
    if not r.get("stale") and ("kassei_cur" in r or "kochaku" in r):
        SCREEN["r"] = r
    return r


def tx(r): return (r.get("kochaku") or "") + (r.get("kassei_pre") or "") + (r.get("kassei_cur") or "") + (r.get("kassei_post") or "")


def ok(cond, tag, why=""):
    res[tag + " 検査"] += 1
    if not cond:
        res[tag + " 失敗"] += 1; fails.append(tag + " " + why)
    return cond


def chk(tag, r, pend, commas):
    s = b._get_session("e2e")
    ok(s.inp.yomi == pend, tag + " 読みの欠け", "yomi=%r pend=%r" % (s.inp.yomi, pend))
    if pend:
        ok(bool(r.get("has_preedit") or r.get("stale")), tag + " 組み立てが消えた")
        ok(bool(r.get("stale") or tx(r)), tag + " 画面の字が空")
    ok(len(s.kochaku_chunks) == commas, tag + " 固着の数")


def typ(ro):
    last = None
    for ch in ro:
        last = ev({"op": "char", "ch": ch, "vk": ord(ch.upper()) if ch.isalpha() else 0xBD, "scan": 0, "shift": False})
    return last


def idle(r):
    time.sleep(0.75)
    r2 = ev({"op": "poll_live", "gen": r.get("cb_gen", -1)})
    return r if r2.get("stale") else r2


def run_scen(scen, u):
    ev({"op": "esc"}); s = b._get_session("e2e"); s.inp.clear(); b._clear_all_ephemeral_state(s)
    pend = ""; commas = 0; last = None; n = 0; i = 0
    while i < len(u):
        for k_, ro in u[i:i + 4]:
            last = typ(ro); pend += k_
        i += 4
        chk(scen, last, pend, commas); r2 = idle(last); chk(scen, r2, pend, commas); n += 1
        if scen == "B変換キー" and n == 2:
            chk(scen + "(変換キー)", ev({"op": "ikkai"}), pend, commas)
            r3 = ev({"op": "ikkai"}); chk(scen + "(2回目)", r3, pend, commas)
            chk(scen + "(直した後に止まる)", idle(r3), pend, commas)
        if scen == "C読点" and n == 2 and i < len(u):
            last = ev({"op": "char", "ch": ",", "vk": 0xBC, "scan": 0, "shift": False}); commas += 1; pend = ""
            chk(scen + "(読点)", last, pend, commas)
        if scen == "D左固定" and n == 2:
            ev({"op": "ikkai"}); ev({"op": "ikkai"})
            seg0 = [(g.key, g.value) for g in b.backend._segments]
            if len(seg0) >= 3:
                ev({"op": "move_right"}); ev({"op": "ikkai"}); ev({"op": "ikkai"})
                seg1 = [(g.key, g.value) for g in b.backend._segments]
                ok(seg0[0] == seg1[0], "D左固定 手直し後に左の節が動いた")
                rr = typ("ka"); pend += "か"
                seg2 = [(g.key, g.value) for g in b.backend._segments]
                ok(seg1[0] == seg2[0], "D左固定 続きを打った後に左の節が動いた")
                chk(scen + "(続きを打つ)", rr, pend, commas)
            else:
                chk(scen + "(節が少ない)", idle(last), pend, commas)
        if scen == "E_BS" and n == 2:
            for _ in range(2):
                last = ev({"op": "bs"})
                cur = b._get_session("e2e").inp.yomi
                # BS は拗音（りょ など）を1回で消すことがある: 1〜2字だけ短くなり、前の読みの先頭と同じであること
                ok(pend.startswith(cur) and 1 <= len(pend) - len(cur) <= 2, scen + "(BS) 消え方が不自然", "前=%r 後=%r" % (pend, cur))
                pend = cur
                chk(scen + "(BS)", last, pend, commas)
            k_, ro = u[min(len(u) - 1, 0)]
            last = typ(ro); pend += k_; chk(scen + "(打ち直し)", last, pend, commas)
        if scen == "F確定" and n == 2:
            r3 = idle(last)
            for _ in range(3):   # 神経の答えが遅れて届く場合に備え、画面が落ち着くまで見る
                time.sleep(0.4); rp = ev({"op": "poll_live", "gen": r3.get("cb_gen", -1)})
                if not rp.get("stale"): r3 = rp
            shown = tx(SCREEN["r"])
            rc = ev({"op": "enter"})
            ok(bool(rc.get("commit")) and rc.get("commit") == shown, scen + " 画面と確定の食い違い", "画面=%r 確定=%r" % (shown, rc.get("commit")))
            ok(b._get_session("e2e").inp.yomi == "", scen + " 確定後に読みが残る")
            return
        if scen == "G予測の採用" and n == 1:
            before = len(b._get_session("e2e").kochaku_chunks)
            rt = ev({"op": "tab"})
            sg = b._get_session("e2e")
            ok(not (rt.get("eaten") and not (rt.get("has_preedit") or rt.get("kochaku") or rt.get("commit") or rt.get("stale"))), scen + " 画面が消えた")
            if sg.tab_idx >= 0:
                ev({"op": "enter"})   # 候補を採る
            return


SC = ["A止まる", "B変換キー", "C読点", "D左固定", "E_BS", "F確定", "G予測の採用"]
random.seed(11); sents = random.sample(SENT, min(N, len(SENT)))
for si, y in enumerate(sents):
    u = units(y)
    if not u: continue
    for sc in SC:
        run_scen(sc, u)
    if si % 6 == 5: print("進み", si + 1, flush=True)
b.editlog.flush() if getattr(b, "editlog", None) else None
errs = 0
try:
    errs = sum(1 for l in open(os.path.join(TMP, "chaski_diag.log"), encoding="utf-8", errors="ignore") if "[ERROR]" in l)
except OSError:
    pass
exc = dict(getattr(b, "_exc_counts", {}))
print("== 結果")
for k in sorted(res): print(k, res[k])
print("例外", exc, "診断ログの ERROR 行", errs)
print("採点の回数", dict(NSC_N))
if b.nag_score and sum(NSC_N.values()) == 0:
    fails.append("採点が1回も走らなかった（試験が動いていない）")
good = (not fails) and (not exc) and errs == 0
print("通過" if good else "失敗: " + "; ".join(fails[:8]))
try: b.close()
except Exception: pass
time.sleep(1)
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(0 if good else 1)
