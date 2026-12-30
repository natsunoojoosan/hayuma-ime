# -*- coding: utf-8 -*-
"""はゆま v11: 脳が、黙って落ちたときの記録。
- 未捕捉の例外（メインのスレッド・別のスレッド）を、診断ログ（[CRASH]）に残す。
- C のレベルの落ち方（アクセス違反など）は、faulthandler が、chaski_crash.log に、全スレッドの呼び出しの列を書く。
- 起動の印のファイル brain.running を、20秒おきに更新する（心拍＋メモリ）。次の起動のとき、印が残っていれば、
  「前回は、正常終了せずに終わった（起動 N 分、最後の心拍 HH:MM:SS、メモリ）」を、診断ログに残す。
  （タスクの強制終了・電源断・OS による終了は、フックできないが、この印で、見分けられる。）
- 正常終了（atexit）では、印を消す。
使い方: chaski_crash.install(diag, data_dir)   ※ 試験（tests_regression.py）では、呼ばない。"""
import atexit
import ctypes
import faulthandler
import json
import os
import sys
import threading
import time
import traceback
from ctypes import wintypes

BEAT_SEC = 20
MEM_LOG_SEC = 300
CRASH_LOG_MAX = 512 * 1024   # chaski_crash.log の上限（超えたら .1 に回す。1世代）


def _rss_kb() -> int:
    """このプロセスの、使っているメモリ（KB。作業セット）。取れなければ 0。"""
    try:
        class PMC(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                        ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]
        pmc = PMC()
        pmc.cb = ctypes.sizeof(PMC)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        ps = ctypes.WinDLL("psapi", use_last_error=True)
        ps.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(PMC), wintypes.DWORD]
        ps.GetProcessMemoryInfo.restype = wintypes.BOOL
        h = k32.GetCurrentProcess()
        if ps.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb):
            return int(pmc.WorkingSetSize // 1024)
    except Exception:
        pass
    return 0


def _tick_sec() -> float:
    """この PC が起動してからの秒数。"""
    try:
        k = ctypes.windll.kernel32
        k.GetTickCount64.restype = ctypes.c_ulonglong
        return float(k.GetTickCount64()) / 1000.0
    except Exception:
        return 0.0


def _fmt(t: float) -> str:
    return time.strftime("%H:%M:%S", time.localtime(t))


def rotate_log(path: str, diag=None, max_bytes: int = None) -> bool:
    """（R-148）ログが上限を超えていたら、path.1 に回す（1世代だけ残す）。回したら True。"""
    lim = CRASH_LOG_MAX if max_bytes is None else max_bytes
    try:
        if os.path.isfile(path) and os.path.getsize(path) > lim:
            os.replace(path, path + ".1")
            if diag is not None:
                diag.write("INFO", f"{os.path.basename(path)} が上限（{lim // 1024}KB）を超えたので、.1 に回した")
            return True
    except Exception as ex:
        if diag is not None:
            diag.write("WARN", f"log rotate error: {ex!r}")
    return False


def install(diag, data_dir: str, name: str = "brain") -> None:
    pid = os.getpid()
    start = time.time()
    marker = os.path.join(data_dir, f"{name}.running")
    crash_path = os.path.join(data_dir, "chaski_crash.log")

    # 1) 前回が、正常終了したか
    try:
        if os.path.isfile(marker):
            with open(marker, "r", encoding="utf-8") as f:
                prev = json.load(f)
            up = (prev.get("beat", 0) - prev.get("start", 0)) / 60.0
            boot = time.time() - _tick_sec()   # この PC が起動した時刻
            why = ("最後の心拍は、PC の起動より前。PC の再起動（または電源断）で終わった、と見られる"
                   if prev.get("beat", 0) < boot - 5 else
                   "PC の起動より後に終わった。落ちた・強制終了（Stop-Process など、人が止めた場合を含む）・再起動のための停止のいずれか。区別は付かない")
            diag.write("CRASH", f"前回の起動（pid {prev.get('pid')}）は、正常終了の記録なしに終わった（落ちたとは限らない）。"
                                f"起動 {_fmt(prev.get('start', 0))}、最後の心拍 {_fmt(prev.get('beat', 0))}（動いていた時間 約{up:.0f}分）、"
                                f"そのときのメモリ {prev.get('mem_kb', 0) // 1024}MB。{why}（PC の起動 {_fmt(boot)}）")
    except Exception as ex:
        diag.write("WARN", f"前回の印の読み取り error: {ex!r}")

    # 2) C のレベルの落ち方
    #    （R-148）ログが増え続けないよう、上限を超えたら1世代だけ残して回転する。
    rotate_log(crash_path, diag)
    try:
        fh = open(crash_path, "a", encoding="utf-8", buffering=1)
        fh.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} 起動 pid={pid} ===\n")
        faulthandler.enable(file=fh, all_threads=True)
    except Exception as ex:
        diag.write("WARN", f"faulthandler error: {ex!r}")

    # 3) 未捕捉の例外
    def _hook(t, v, tb):
        diag.write("CRASH", "未捕捉の例外: " + "".join(traceback.format_exception(t, v, tb)).strip())

    def _thook(args):
        diag.write("CRASH", f"スレッド {getattr(args.thread, 'name', '?')} の未捕捉の例外: "
                            + "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)).strip())

    sys.excepthook = _hook
    threading.excepthook = _thook

    # 4) 心拍の印
    def _write_marker():
        try:
            tmp = marker + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"pid": pid, "start": start, "beat": time.time(), "mem_kb": _rss_kb()}, f)
            os.replace(tmp, marker)
        except Exception:
            pass

    _write_marker()
    stop = threading.Event()

    def _beat():
        last_mem_log = time.time()
        while not stop.wait(BEAT_SEC):
            _write_marker()
            if time.time() - last_mem_log >= MEM_LOG_SEC:
                last_mem_log = time.time()
                diag.write("MEM", f"{_rss_kb() // 1024}MB（起動から約{(time.time() - start) / 60:.0f}分）")

    threading.Thread(target=_beat, daemon=True, name="ChaskiBeat").start()

    # 5) 正常終了
    def _bye():
        stop.set()
        try:
            diag.write("INFO", f"終了の処理に入った（正常終了。メモリ {_rss_kb() // 1024}MB、起動から約{(time.time() - start) / 60:.0f}分）")
        except Exception:
            pass
        try:
            os.remove(marker)
        except OSError:
            pass

    atexit.register(_bye)
    diag.write("INFO", f"落ちた記録の仕組みを入れた（pid {pid}、メモリ {_rss_kb() // 1024}MB）")
