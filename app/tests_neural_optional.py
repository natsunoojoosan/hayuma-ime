# -*- coding: utf-8 -*-
"""神経つきの確認（任意。回帰試験 tests_regression.py とは別枠）。
神経のサーバー（nagamochi）が動いていないときは、失敗にせず「飛ばした」と表示して終わる（終了コード 0）。
読むだけ。履歴・学習は書かない（convert のみ）。使い方: python tests_neural_optional.py"""
import sys
import os
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

CASES = [
    ("だんがんをうつ", "弾丸を撃つ"),
    ("もじをうつ", "文字を打つ"),
    ("てっぽうをうつ", "鉄砲を撃つ"),
    ("くぎをうつ", "釘を打つ"),
]


def main() -> int:
    try:
        import zenz_client as z
        c = z.NagamochiClient()
        c.ensure_ready(False)
        if not c.is_connected:
            print("飛ばした: 神経のサーバーが動いていない")
            return 0
    except Exception as ex:
        print(f"飛ばした: 神経に接続できない（{ex}）")
        return 0
    if hasattr(c, "_history"):
        c._history = []   # 履歴を使わない（履歴が出力を変えるため。読むだけで、履歴ファイルには書かない）
    ng = 0
    for yomi, want in CASES:
        r = c.convert(yomi, "", use_cache=False, timeout_ms=8000)
        got = r.text if r else None
        ok = got == want
        ng += 0 if ok else 1
        print(("OK  " if ok else "NG  ") + f"{yomi} → {got}（期待 {want}）")
    print(f"{len(CASES) - ng}/{len(CASES)} 一致（神経の出力は確率的で、環境で変わりうる。NG は参考）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
