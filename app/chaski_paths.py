# -*- coding: utf-8 -*-
"""はゆま v11: データの置き場所。
- 書き込むデータ（履歴・学習ログ・除外の表・定型句の表・診断ログ・落ちた記録）は、ユーザーごとの %APPDATA%\Hayuma に置く。
  アプリのフォルダを、差し替え・消去しても、履歴が消えない。
- 環境変数 CHASKI_DATA_DIR があれば、そちら（試験用。移し替えはしない）。
- 初めて %APPDATA%\Hayuma を使うとき、アプリのフォルダにある、いまのデータを、写す（写すだけで、元は消さない）。
- 設定の JSON（chaski_style.json など）と、辞書（dicts）は、アプリのフォルダのまま（DLL が、同じフォルダから読む）。"""
import os
import shutil

APP_DIR = os.path.dirname(os.path.abspath(__file__))
USER_FILES = ("chaski_v7_history.json", "learn_log.jsonl", "learn_log.jsonl.1", "learn_purge.tsv", "chaski_phrases.tsv")
_cached = None


def data_dir() -> str:
    global _cached
    if _cached:
        return _cached
    env = os.environ.get("CHASKI_DATA_DIR")
    if env:
        os.makedirs(env, exist_ok=True)
        _cached = env
        return env
    appdata = os.environ.get("APPDATA")
    if not appdata:
        _cached = APP_DIR   # 取れなければ、これまでどおり、アプリのフォルダ
        return _cached
    d = os.path.join(appdata, "Hayuma")
    first = not os.path.isdir(d)
    os.makedirs(d, exist_ok=True)
    if first or not os.path.isfile(os.path.join(d, ".migrated")):
        for n in USER_FILES:
            src, dst = os.path.join(APP_DIR, n), os.path.join(d, n)
            try:
                if os.path.isfile(src) and not os.path.isfile(dst):
                    shutil.copy2(src, dst)
            except OSError:
                pass
        try:
            with open(os.path.join(d, ".migrated"), "w", encoding="utf-8") as f:
                f.write("アプリのフォルダから、データを写した（元のファイルは、消していない）\n")
        except OSError:
            pass
    _cached = d
    return d
