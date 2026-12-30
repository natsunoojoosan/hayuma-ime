# -*- coding: utf-8 -*-
"""R-145: 再変換の読みの逆引き用の索引（語→読み）を、辞書から作る。dicts/chaski_rev.db。
漢字を含む語だけ、(語, 読み) ごとに最小の費用を残す。辞書本体は変えない。使い方: python build_rev_index.py [辞書 db] [出力 db]"""
import sqlite3, sys, os, re, time
src = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "dicts", "chaski_dict.db")
dst = sys.argv[2] if len(sys.argv) > 2 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "dicts", "chaski_rev.db")
HAN = re.compile(r"[一-鿿々〆ヶ]")
t0 = time.time()
tmp = dst + ".tmp"
if os.path.exists(tmp):
    os.remove(tmp)
s = sqlite3.connect("file:" + src.replace("\\", "/") + "?mode=ro", uri=True)
d = sqlite3.connect(tmp)
d.execute("CREATE TABLE rev (word TEXT NOT NULL, yomi TEXT NOT NULL, cost INTEGER NOT NULL, PRIMARY KEY (word, yomi)) WITHOUT ROWID")
d.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, val TEXT NOT NULL)")
best = {}
n = 0
for yomi, word, cost in s.execute("SELECT yomi, word, MIN(cost) FROM entries GROUP BY yomi, word"):
    if not HAN.search(word) or len(word) > 14:
        continue
    k = (word, yomi)
    if k not in best or cost < best[k]:
        best[k] = cost
    n += 1
    if len(best) >= 400000:
        d.executemany("INSERT INTO rev VALUES (?,?,?) ON CONFLICT(word, yomi) DO UPDATE SET cost=MIN(cost, excluded.cost)", [(w, y, c) for (w, y), c in best.items()])
        best.clear()
if best:
    d.executemany("INSERT INTO rev VALUES (?,?,?) ON CONFLICT(word, yomi) DO UPDATE SET cost=MIN(cost, excluded.cost)", [(w, y, c) for (w, y), c in best.items()])
cnt = d.execute("SELECT COUNT(*) FROM rev").fetchone()[0]
d.execute("INSERT INTO meta VALUES ('rows', ?)", (str(cnt),))
d.execute("INSERT INTO meta VALUES ('built', ?)", (time.strftime("%Y-%m-%d %H:%M:%S"),))
d.commit(); d.close(); s.close()
os.replace(tmp, dst)
print("rows", cnt, "sec", round(time.time() - t0), "bytes", os.path.getsize(dst))
