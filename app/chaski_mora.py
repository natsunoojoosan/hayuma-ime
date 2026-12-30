"""読み（かな）の長さを、拍で数える（R-115、2026-12-07、旦那様「未だに基準が拍ではなく文字になってる機能がいくらかある」）。

拍の数え方: 拗音の小書き（ゃゅょ・ゎ）と外来音の小書き（ぁぃぅぇぉ。カタカナも）は、前の字と合わせて1拍。促音っ・撥音ん・長音ーは、それぞれ1拍。
読み（かな）の長さの、しきい・上限に使う。表記（漢字かな交じり）の長さは、文字数のままでよい（len）。
文字列のスライス（y[:4] など、索引の鍵）は、文字の位置なので、拍にしない。
"""
SMALL_KANA = frozenset("ゃゅょぁぃぅぇぉゎャュョァィゥェォヮ")


def mora_len(y: str) -> int:
    """読みの拍の数。"""
    if not y:
        return 0
    return len(y) - sum(1 for c in y if c in SMALL_KANA)


def mora_prefix(y: str, n: int) -> str:
    """読みの先頭 n 拍（直後の小書きは含める）。n 拍に満たなければ全体。索引の鍵に使う（R-152）。"""
    if n <= 0 or not y:
        return ""
    cnt = 0
    for i, ch in enumerate(y):
        if ch not in SMALL_KANA:
            cnt += 1
            if cnt > n:
                return y[:i]
    return y
