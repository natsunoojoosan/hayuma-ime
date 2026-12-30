# -*- coding: utf-8 -*-
"""再変換の読みの推定用の索引（語→読み→費用・人名地名風の印）を、辞書から作る。dicts/chaski_rev2.db。辞書本体は変えない。
使い方: python build_rev2_index.py [辞書 db] [出力 db]。nm=1 は、その（語, 読み）が、人名・地名風の品詞（1922・1923）の行だけにあること。"""
import sqlite3,re,sys,os,time
HERE=os.path.dirname(os.path.abspath(__file__))
src=sys.argv[1] if len(sys.argv)>1 else os.path.join(HERE,"dicts","chaski_dict.db"); dst=sys.argv[2] if len(sys.argv)>2 else os.path.join(HERE,"dicts","chaski_rev2.db")
HAN=re.compile(r"[一-鿿々〆ヶ]")
s=sqlite3.connect("file:"+src.replace("\\","/")+"?mode=ro",uri=True)
if os.path.exists(dst): os.remove(dst)
d=sqlite3.connect(dst)
d.execute("CREATE TABLE rev (word TEXT NOT NULL, yomi TEXT NOT NULL, cost INTEGER NOT NULL, nm INTEGER NOT NULL, PRIMARY KEY (word,yomi)) WITHOUT ROWID")
cur={}
t=time.time()
for y,w,mo,mn in s.execute("SELECT yomi,word,MIN(CASE WHEN lid IN (1922,1923) THEN NULL ELSE cost END),MIN(cost) FROM entries GROUP BY yomi,word"):
    if not HAN.search(w) or len(w)>14: continue
    cur[(w,y)]=(mo if mo is not None else mn, 0 if mo is not None else 1)
    if len(cur)>=400000:
        d.executemany("INSERT OR REPLACE INTO rev VALUES (?,?,?,?)",[(a,b,c,e) for (a,b),(c,e) in cur.items()]); cur.clear()
d.executemany("INSERT OR REPLACE INTO rev VALUES (?,?,?,?)",[(a,b,c,e) for (a,b),(c,e) in cur.items()])
d.commit(); print(d.execute("select count(*),sum(nm) from rev").fetchone(), round(time.time()-t))
