# -*- coding: utf-8 -*-
"""R-164: 部分一致の予測（後半だけ打って、全体の語を出す）用の索引を、辞書から作る。dicts/chaski_infix.db。
漢字・カタカナ・ギリシャ文字を含む長めの語（読み8〜24字）を、語の区切り位置（前も後ろも、辞書にある読みに割れる位置）で割り、
後ろの読み（tail）→ (全体の読み, 表記, 費用) を残す。辞書本体は変えない。辞書を差し替えたら、作り直す。
使い方: python build_infix_index.py [辞書 db] [出力 db]"""
import sqlite3, sys, os, re, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import fusion as F
src = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "dicts", "chaski_dict.db")
dst = sys.argv[2] if len(sys.argv) > 2 else os.path.join(HERE, "dicts", "chaski_infix.db")
KJ = re.compile(r"[一-鿿゠-ヿΑ-Ωα-ω]")
t0 = time.time()
tmp = dst + ".tmp"
if os.path.exists(tmp):
    os.remove(tmp)
s = sqlite3.connect("file:" + src.replace("\\", "/") + "?mode=ro", uri=True)
short = set(r[0] for r in s.execute("SELECT DISTINCT yomi FROM entries WHERE length(yomi)<=14"))
d = sqlite3.connect(tmp)
d.execute("CREATE TABLE infix (tail TEXT NOT NULL, yomi TEXT NOT NULL, word TEXT NOT NULL, cost INTEGER NOT NULL, alen INTEGER NOT NULL)")
d.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, val TEXT NOT NULL)")
buf = []
n = 0
for y, w, c in s.execute("SELECT yomi, word, cost FROM entries WHERE length(yomi) BETWEEN 8 AND 24"):
    if len(w) < 4 or not KJ.search(w):
        continue
    for j in range(2, len(y) - 3):
        a, b = y[:j], y[j:]
        if a in short and b in short and F.mora(b) >= 3 and F.mora(a) >= 2 and not F.cuts_mora(y, j):
            buf.append((b, y, w, int(c), j)); n += 1
    if len(buf) >= 200000:
        d.executemany("INSERT INTO infix VALUES (?,?,?,?,?)", buf); buf.clear()
if buf:
    d.executemany("INSERT INTO infix VALUES (?,?,?,?,?)", buf)
d.execute("CREATE INDEX infix_tail ON infix(tail)")
d.execute("INSERT INTO meta VALUES ('rows', ?)", (str(n),))
d.execute("INSERT INTO meta VALUES ('built', ?)", (time.strftime("%Y-%m-%d %H:%M:%S"),))
d.execute("INSERT INTO meta VALUES ('dict_bytes', ?)", (str(os.path.getsize(src)),))
d.commit(); d.close(); s.close()
os.replace(tmp, dst)
print("rows", n, "sec", round(time.time() - t0), "bytes", os.path.getsize(dst))
