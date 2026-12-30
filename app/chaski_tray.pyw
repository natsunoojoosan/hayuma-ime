# -*- coding: utf-8 -*-
"""
チャスキ (Chaski) v10.0 独立トレイ常駐ランチャー (chaski_tray.pyw)
- 入力方式切替: JISかな直結 (等流果標準) ⇔ 自前ローマ字 (ノートPC向け)
- 変換エンジン: NativeViterbi（完全プロセス独立）
- 入力モード (あ / か / ア / ｱ / Ａ / A) / Zenzai / シークレット / 単語登録 / 自動起動
"""

import ctypes
from ctypes import wintypes
import glob
import os
import shutil
import subprocess
import sys
import threading
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import chaski_brain as cb

WM_DESTROY = 0x0002
WM_COMMAND = 0x0111
WM_USER = 0x0400
WM_TRAYICON = WM_USER + 20
WM_LBUTTONUP = 0x0202
WM_RBUTTONUP = 0x0205

NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002
NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004

MF_STRING = 0x00000000
MF_GRAYED = 0x00000001
MF_CHECKED = 0x00000008
MF_SEPARATOR = 0x00000800
TPM_BOTTOMALIGN = 0x0020
TPM_LEFTALIGN = 0x0000
IDI_APPLICATION = 32512

ID_TOGGLE_OPEN       = 1001
ID_TOGGLE_ZENZ       = 1025
ID_RECONNECT_ZENZ    = 1026
ID_TOGGLE_SECRET     = 1028
ID_WORD_REG          = 1029
ID_RELOAD_DB         = 1016
ID_SETTINGS          = 1060
ID_EXIT              = 1099

MUTEX_NAME = "Local\\ChaskiV10TrayMutex"
ERROR_ALREADY_EXISTS = 183


def cleanup_old_dlls() -> int:
    removed = 0
    for pat in ("chaski_v10_tsf*_old_*.dll", "chaski_v9_tsf*_old_*.dll", "chaski_v7_tsf*_old_*.dll"):
        for fp in glob.glob(os.path.join(BASE_DIR, pat)):
            try:
                os.remove(fp)
                removed += 1
            except OSError:
                pass
    return removed


def register_launch_command() -> None:
    r"""R-106（2026-12-07）: 新しい DLL は HKCU\Software\Hayuma\Launch を読まない。"""
    return


def acquire_single_instance_mutex():
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    k32.CreateMutexW.restype = wintypes.HANDLE
    h = k32.CreateMutexW(None, True, MUTEX_NAME)
    if not h:
        return None
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        k32.CloseHandle(h)
        return None
    return h


def run_tray():
    h_mutex = acquire_single_instance_mutex()
    if not h_mutex:
        return

    cleanup_old_dlls()
    brain = cb.ChaskiBrainV10()
    register_launch_command()
    try:   # v11: 落ちたときの記録（例外・C の落ち方・心拍の印）
        import chaski_crash
        chaski_crash.install(brain.diag, cb.DATA_DIR)
    except Exception:
        pass

    def _launch_word_reg_proc(init_w: str = "", init_y: str = "") -> None:
        reg_script = os.path.join(BASE_DIR, "chaski_word_reg.py")
        if os.path.isfile(reg_script):
            try:
                subprocess.Popen([sys.executable, reg_script, init_w or "", init_y or ""])
            except Exception:
                pass

    brain.word_reg_callback = _launch_word_reg_proc
    stop_ev = threading.Event()
    cb.start_pipe_server_threads(brain, stop_ev, workers=32)

    user32 = ctypes.windll.user32
    shell32 = ctypes.windll.shell32
    kernel32 = ctypes.windll.kernel32
    gdi32 = ctypes.windll.gdi32

    WNDPROC = ctypes.WINFUNCTYPE(wintypes.LPARAM, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [
            ("style", wintypes.UINT), ("lpfnWndProc", WNDPROC),
            ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HICON), ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR),
        ]

    class NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uID", wintypes.UINT),
            ("uFlags", wintypes.UINT), ("uCallbackMessage", wintypes.UINT),
            ("hIcon", wintypes.HICON), ("szTip", wintypes.WCHAR * 128),
        ]

    class POINT(ctypes.Structure):
        _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

    class MSG(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND), ("message", wintypes.UINT),
            ("wParam", wintypes.WPARAM), ("lParam", wintypes.LPARAM),
            ("time", wintypes.DWORD), ("pt", POINT),
        ]

    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.DefWindowProcW.restype = wintypes.LPARAM

    def make_badge_icon(text_char: str, bg_rgb: int) -> wintypes.HICON:
        sz = 32
        hdc_scr = user32.GetDC(0)
        hdc_mem = gdi32.CreateCompatibleDC(hdc_scr)
        hbm_col = gdi32.CreateCompatibleBitmap(hdc_scr, sz, sz)
        hbm_msk = gdi32.CreateBitmap(sz, sz, 1, 1, None)
        old_bm = gdi32.SelectObject(hdc_mem, hbm_col)

        rect = (wintypes.LONG * 4)(0, 0, sz, sz)
        br = gdi32.CreateSolidBrush(bg_rgb)
        user32.FillRect(hdc_mem, rect, br)
        gdi32.DeleteObject(br)

        gdi32.SetBkMode(hdc_mem, 1)
        gdi32.SetTextColor(hdc_mem, 0x00FAFBFC)
        hfont = gdi32.CreateFontW(-22, 0, 0, 0, 400, 0, 0, 0, 128, 0, 0, 5, 0, "M PLUS Rounded 1c")
        old_f = gdi32.SelectObject(hdc_mem, hfont)
        user32.DrawTextW(hdc_mem, text_char, -1, rect, 0x01 | 0x04 | 0x20)
        gdi32.SelectObject(hdc_mem, old_f)
        gdi32.DeleteObject(hfont)
        gdi32.SelectObject(hdc_mem, old_bm)
        gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(0, hdc_scr)

        class ICONINFO(ctypes.Structure):
            _fields_ = [
                ("fIcon", wintypes.BOOL), ("xHotspot", wintypes.DWORD), ("yHotspot", wintypes.DWORD),
                ("hbmMask", wintypes.HBITMAP), ("hbmColor", wintypes.HBITMAP),
            ]
        ii = ICONINFO(True, 0, 0, hbm_msk, hbm_col)
        hicon = user32.CreateIconIndirect(ctypes.byref(ii))
        gdi32.DeleteObject(hbm_col)
        gdi32.DeleteObject(hbm_msk)
        return hicon or user32.LoadIconW(0, IDI_APPLICATION)

    badge_icons = {
        "あ": make_badge_icon("あ", 0x00404040),
        "A":  make_badge_icon("A",  0x00787878),
    }
    nid = NOTIFYICONDATAW()

    def update_tray_icon(hwnd):
        st = brain.handle_event({"op": "get_status"})
        badge = st.get("mode_badge", "あ")
        nid.hIcon = badge_icons.get(badge, badge_icons["あ"])
        z_st = "神経" if st.get("zenz_connected") else "辞書"
        sec = "[秘]" if st.get("secret_mode") else ""
        nid.szTip = f"はゆま v11 {sec}({badge}/{z_st}) 活文{st.get('katsubun_len', 0)}字"[:120]
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def show_menu(hwnd):
        st = brain.handle_event({"op": "get_status"})
        is_open = st.get("ime_open", True)

        hmenu = user32.CreatePopupMenu()
        user32.AppendMenuW(hmenu, MF_STRING | MF_GRAYED, 0, "はゆま")
        try:
            user32.AppendMenuW(hmenu, MF_STRING | MF_GRAYED, 0, "版: " + cb.version_text())
        except Exception:
            pass
        user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)

        mode_label = f"入力モード: [{st.get('mode_badge','あ')}] → 直接入力(A)へ" if is_open else "入力モード: [A 直接] → 和文へ"
        user32.AppendMenuW(hmenu, MF_STRING, ID_TOGGLE_OPEN, mode_label)
        user32.AppendMenuW(hmenu, MF_STRING | (MF_CHECKED if st.get("secret_mode") else 0), ID_TOGGLE_SECRET, "学習を一時停止（シークレット）")
        user32.AppendMenuW(hmenu, MF_STRING, ID_WORD_REG, "単語を登録...")
        user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)

        user32.AppendMenuW(hmenu, MF_STRING, ID_SETTINGS, "設定...")
        z_on = f"神経モデルによる補正 [{'接続済' if st.get('zenz_connected') else '未接続'}]"
        user32.AppendMenuW(hmenu, MF_STRING | (MF_CHECKED if brain.zenz.enabled else 0), ID_TOGGLE_ZENZ, z_on)
        user32.AppendMenuW(hmenu, MF_STRING, ID_RECONNECT_ZENZ, "神経モデルを再接続")
        user32.AppendMenuW(hmenu, MF_STRING, ID_RELOAD_DB, "辞書を再読込")
        user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(hmenu, MF_STRING, ID_EXIT, "はゆまを終了")

        pt = POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        user32.SetForegroundWindow(hwnd)
        user32.TrackPopupMenu(hmenu, TPM_LEFTALIGN | TPM_BOTTOMALIGN, pt.x, pt.y, 0, hwnd, None)
        user32.DestroyMenu(hmenu)

    def shutdown(hwnd):
        stop_ev.set()
        brain.close()
        shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
        user32.PostQuitMessage(0)

    def wnd_proc(hwnd, msg, wp, lp):
        if msg == WM_TRAYICON:
            if lp == WM_RBUTTONUP:
                show_menu(hwnd)
            elif lp == WM_LBUTTONUP:
                brain.handle_event({"op": "toggle_open"})
                update_tray_icon(hwnd)
            return 0
        if msg == WM_COMMAND:
            cmd = wp & 0xFFFF
            if cmd == ID_TOGGLE_OPEN:
                brain.handle_event({"op": "toggle_open"})
                update_tray_icon(hwnd)
            elif cmd == ID_TOGGLE_ZENZ:
                brain.zenz.save_enabled(not brain.zenz.enabled)
                if brain.zenz.enabled:
                    threading.Thread(target=lambda: brain.zenz.ensure_ready(allow_launch=True), daemon=True).start()
                update_tray_icon(hwnd)
            elif cmd == ID_RECONNECT_ZENZ:
                def _rz():
                    brain.zenz.reload_config(force=True)
                    brain.zenz.ensure_ready(allow_launch=True)
                    update_tray_icon(hwnd)
                threading.Thread(target=_rz, daemon=True).start()
            elif cmd == ID_TOGGLE_SECRET:
                brain.handle_event({"op": "toggle_secret"})
                update_tray_icon(hwnd)
            elif cmd == ID_WORD_REG:
                _launch_word_reg_proc(brain.last_committed_word or "", "")
            elif cmd == ID_RELOAD_DB:
                brain.predictor.reload_db()
                update_tray_icon(hwnd)
            elif cmd == ID_SETTINGS:
                try:
                    subprocess.Popen([sys.executable, os.path.join(BASE_DIR, "chaski_settings.py")], cwd=BASE_DIR)
                except Exception:
                    pass
            elif cmd == ID_EXIT:
                shutdown(hwnd)
            return 0
        if msg == WM_DESTROY:
            shutdown(hwnd)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wp, lp)

    hinst = kernel32.GetModuleHandleW(None)
    cb_proc = WNDPROC(wnd_proc)
    cls_name = "ChaskiTrayWindowV10"
    wc = WNDCLASSW()
    wc.lpfnWndProc = cb_proc
    wc.hInstance = hinst
    wc.lpszClassName = cls_name
    user32.RegisterClassW(ctypes.byref(wc))

    hwnd = user32.CreateWindowExW(0, cls_name, "ChaskiV10Tray", 0, 0, 0, 0, 0, 0, 0, hinst, None)
    nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
    nid.hWnd = hwnd
    nid.uID = 1
    nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
    nid.uCallbackMessage = WM_TRAYICON
    nid.hIcon = badge_icons["あ"]
    nid.szTip = "はゆま v11"
    shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))

    def sync_loop():
        last_sig = None
        while not stop_ev.is_set():
            st = brain.handle_event({"op": "get_status"})
            sig = (st.get("mode_badge"), st.get("input_scheme"), st.get("zenz_connected"), st.get("secret_mode"), st.get("katsubun_len"))
            if sig != last_sig:
                last_sig = sig
                update_tray_icon(hwnd)
            time.sleep(0.4)

    threading.Thread(target=sync_loop, daemon=True).start()

    msg = MSG()
    while user32.GetMessageW(ctypes.byref(msg), 0, 0, 0) > 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))

    kernel32.CloseHandle(h_mutex)
    os._exit(0)


if __name__ == "__main__":
    run_tray()
