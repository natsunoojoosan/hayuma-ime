# R-205（2026-12-25）: 打鍵の処理の遅れの内訳を、時間と件数だけで記録する。入力の中身は、一切、書かない。
# 脳のロック（RLock）の持ち主と待ち時間、窓の切り替え・変換・予測・shunti・神経待ちの所要時間、ごみ集め、ページフォルトの数。
import ctypes
import gc
import sys
import threading
import time
from collections import deque

_perf = time.perf_counter
TL = threading.local()   # この打鍵（スレッド）の内訳


def reset_op() -> None:
    TL.lock_wait = 0.0
    TL.lock_holder = ""
    TL.lock_holder_ms = 0.0
    TL.phases = {}


def phase_ms(name: str, ms: float) -> None:
    ph = getattr(TL, "phases", None)
    if ph is not None:
        ph[name] = ph.get(name, 0.0) + ms


def phase(name: str):
    """メソッドの所要時間を、この打鍵の内訳に足す（入れ子は、それぞれ全体の時間）。"""
    def deco(fn):
        def wrapper(*a, **k):
            t = _perf()
            try:
                return fn(*a, **k)
            finally:
                phase_ms(name, (_perf() - t) * 1000.0)
        wrapper.__name__ = fn.__name__
        wrapper.__wrapped__ = fn
        return wrapper
    return deco


class TimedRLock:
    """RLock と同じに使える。外側の取得だけ、待ち時間と持ち主（関数名）を測る。長く持った（hold_log_ms 以上）ときは on_long(持ち主, ms) を呼ぶ。"""
    def __init__(self, on_long=None, hold_log_ms: float = 250.0):
        self._l = threading.RLock()
        self._depth = 0
        self.holder = ""
        self._t0 = 0.0
        self._on_long = on_long
        self.hold_log_ms = hold_log_ms

    def acquire(self, blocking=True, timeout=-1, _depth=1):
        t = _perf()
        h_name, h_t0 = self.holder, self._t0   # 要求した時点の持ち主（読むだけ。ずれても、ログの参考）
        ok = self._l.acquire(blocking, timeout)
        if ok:
            if self._depth == 0:
                try:
                    self.holder = sys._getframe(_depth).f_code.co_name
                except Exception:
                    self.holder = "?"
                self._t0 = _perf()
                TL.lock_wait = getattr(TL, "lock_wait", 0.0) + (self._t0 - t) * 1000.0
                if h_name and (self._t0 - t) * 1000.0 >= 50.0:
                    TL.lock_holder = h_name
                    TL.lock_holder_ms = (t - h_t0) * 1000.0 if h_t0 else 0.0   # 要求したとき、すでに持っていた時間
            self._depth += 1
        return ok

    def release(self):
        self._depth -= 1
        if self._depth == 0:
            held = (_perf() - self._t0) * 1000.0
            name = self.holder
            self.holder = ""
            self._l.release()
            if self._on_long and held >= self.hold_log_ms:
                try:
                    self._on_long(name, held)
                except Exception:
                    pass
            return
        self._l.release()

    def __enter__(self):
        self.acquire(_depth=2)
        return self

    def __exit__(self, *a):
        self.release()


# ---- ごみ集め ----
_GC = deque(maxlen=64)   # (世代, 開始, 終了)
_gc_t = {}


def _gc_cb(phase_, info):
    g = info.get("generation", -1)
    if phase_ == "start":
        _gc_t[g] = _perf()
    else:
        s = _gc_t.pop(g, None)
        if s is not None:
            _GC.append((g, s, _perf()))


def install_gc_probe() -> None:
    if _gc_cb not in gc.callbacks:
        gc.callbacks.append(_gc_cb)


def gc_in_window(t0: float, t1: float):
    """[t0, t1] に重なったごみ集めを、世代ごとの所要時間（ms）で返す。"""
    out = {}
    for g, s, e in list(_GC):
        o = min(e, t1) - max(s, t0)
        if o > 0:
            out[g] = out.get(g, 0.0) + o * 1000.0
    return out


# ---- ページフォルト（読み直し）----
class _PMC(ctypes.Structure):
    _fields_ = [("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong), ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t), ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t), ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t), ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t)]


try:
    _GPMI = ctypes.windll.psapi.GetProcessMemoryInfo
    _GPMI.argtypes = [ctypes.c_void_p, ctypes.POINTER(_PMC), ctypes.c_ulong]
    _GCP = ctypes.windll.kernel32.GetCurrentProcess
    _GCP.restype = ctypes.c_void_p
    _H = _GCP()
except Exception:
    _GPMI = None
    _H = None


def page_faults() -> int:
    if _GPMI is None:
        return -1
    m = _PMC()
    m.cb = ctypes.sizeof(_PMC)
    return int(m.PageFaultCount) if _GPMI(_H, ctypes.byref(m), m.cb) else -1


def format_line(op: str, total_ms: float, t0: float, t1: float, pf0: int, pf1: int) -> str:
    ph = getattr(TL, "phases", {}) or {}
    g = gc_in_window(t0, t1)
    parts = [f"op={op} 合計={total_ms:.0f}ms", f"ロック待ち={getattr(TL, 'lock_wait', 0.0):.0f}ms"]
    if getattr(TL, "lock_holder", ""):
        parts.append(f"（持ち主={TL.lock_holder} 持って{TL.lock_holder_ms:.0f}ms）")
    for k in ("窓切替", "変換", "予測", "shunti", "神経待ち", "後始末"):
        if k in ph:
            parts.append(f"{k}={ph[k]:.0f}ms")
    parts.append("ごみ集め=" + (",".join(f"世代{k}:{v:.0f}ms" for k, v in sorted(g.items())) if g else "なし"))
    parts.append(f"ページフォルト={pf1 - pf0 if pf0 >= 0 and pf1 >= 0 else '不明'}")
    return " ".join(parts)
