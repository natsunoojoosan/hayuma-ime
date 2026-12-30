# -*- coding: utf-8 -*-
"""学習データが読めないときの守り: 元のファイルを、日付つきの名で残す。残せなかったときは、上書きしない印を返す。"""
import os
import shutil
import time


def preserve_unreadable(path: str) -> bool:
    """path が存在して読めなかったとき、path.読めず_日付 へ写して True。写せなかったら False（呼び出し側は、保存を止める）。
    存在しなければ True（守るものが無い）。"""
    try:
        if not os.path.isfile(path):
            return True
        dst = f"{path}.読めず_{time.strftime('%Y%m%d_%H%M%S')}"
        if os.path.exists(dst):
            return True
        shutil.copy2(path, dst)
        return True
    except Exception:
        return False
