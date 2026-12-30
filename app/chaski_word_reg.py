# -*- coding: utf-8 -*-
"""
チャスキ (Chaski) v8.3 — ワンアクション単語登録ダイアログ (chaski_word_reg.py)
- 表記・読み・種別・先頭固定チェックを入力して「登録」するだけで、
  dicts/chaski_culture_dialect.tsv へ永続保存＋稼働中チャスキへ再起動なし即時反映！
"""

from __future__ import annotations
import json
import os
import sys
import tkinter as tk
from tkinter import ttk, messagebox

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

PIPE_NAME = r"\\.\pipe\chaski_v10"


def call_chaski_pipe(req_obj: dict) -> dict:
    """稼働中のチャスキ頭脳パイプへ JSON リクエストを送信（未起動時は None 相当を返す）"""
    if os.name != "nt":
        return {}
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE
    ]
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.SetNamedPipeHandleState.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID, wintypes.LPVOID
    ]
    k32.WriteFile.argtypes = [
        wintypes.HANDLE, wintypes.LPCVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID
    ]
    k32.ReadFile.argtypes = [
        wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID
    ]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]

    GENERIC_RW = 0x80000000 | 0x40000000
    OPEN_EXISTING = 3
    PIPE_READMODE_MESSAGE = 0x00000002
    INVALID = wintypes.HANDLE(-1).value

    h = k32.CreateFileW(PIPE_NAME, GENERIC_RW, 0, None, OPEN_EXISTING, 0, None)
    if h == INVALID:
        return {}
    try:
        mode = wintypes.DWORD(PIPE_READMODE_MESSAGE)
        k32.SetNamedPipeHandleState(h, ctypes.byref(mode), None, None)
        payload = json.dumps(req_obj, ensure_ascii=False).encode("utf-8")
        nw = wintypes.DWORD(0)
        k32.WriteFile(h, payload, len(payload), ctypes.byref(nw), None)
        buf = ctypes.create_string_buffer(32768)
        nr = wintypes.DWORD(0)
        if k32.ReadFile(h, buf, 32768, ctypes.byref(nr), None) and nr.value > 0:
            return json.loads(buf.raw[:nr.value].decode("utf-8", errors="ignore"))
    except Exception:
        pass
    finally:
        k32.CloseHandle(h)
    return {}


def launch_word_reg_dialog(initial_word: str = "", initial_yomi: str = "") -> None:
    root = tk.Tk()
    root.title("チャスキ — 単語登録")
    root.resizable(False, False)
    root.attributes("-topmost", True)
    root.configure(bg="#FCFBFA")

    # 画面中央へ配置
    w, h = 420, 265
    sw = root.winfo_screenwidth()
    sh = root.winfo_screenheight()
    root.geometry(f"{w}x{h}+{(sw - w)//2}+{(sh - h)//2}")

    # 初期表記が空ならクリップボードの短い文字列（改行なし 1〜24字）を自動提案
    if not initial_word:
        try:
            clip = root.clipboard_get().strip()
            if clip and ("\n" not in clip) and ("\r" not in clip) and len(clip) <= 24:
                initial_word = clip
        except Exception:
            pass

    font_ui = ("M PLUS Rounded 1c", 10)
    font_sm = ("M PLUS Rounded 1c", 9)

    frm = tk.Frame(root, bg="#FCFBFA", padx=18, pady=16)
    frm.pack(fill="both", expand=True)

    tk.Label(frm, text="表記（登録したい語）", bg="#FCFBFA", fg="#262421", font=font_ui).grid(row=0, column=0, sticky="w", pady=(0, 6))
    var_word = tk.StringVar(value=initial_word)
    ent_word = ttk.Entry(frm, textvariable=var_word, width=30, font=font_ui)
    ent_word.grid(row=0, column=1, sticky="ew", pady=(0, 6), padx=(10, 0))

    tk.Label(frm, text="読み（ひらがな）", bg="#FCFBFA", fg="#262421", font=font_ui).grid(row=1, column=0, sticky="w", pady=6)
    var_yomi = tk.StringVar(value=initial_yomi)
    ent_yomi = ttk.Entry(frm, textvariable=var_yomi, width=30, font=font_ui)
    ent_yomi.grid(row=1, column=1, sticky="ew", pady=6, padx=(10, 0))

    tk.Label(frm, text="種別", bg="#FCFBFA", fg="#262421", font=font_ui).grid(row=2, column=0, sticky="w", pady=6)
    var_kind = tk.StringVar(value="固有名詞 (人名・作品名・専門語)")
    cmb_kind = ttk.Combobox(
        frm, textvariable=var_kind, state="readonly", width=28, font=font_sm,
        values=[
            "固有名詞 (人名・作品名・専門語)",
            "口語・方言・定型文",
            "一般名詞・熟語",
        ]
    )
    cmb_kind.grid(row=2, column=1, sticky="ew", pady=6, padx=(10, 0))

    var_pin = tk.BooleanVar(value=True)
    chk_pin = tk.Checkbutton(
        frm, text="この読みの 1 位候補として先頭に固定する",
        variable=var_pin, bg="#FCFBFA", fg="#262421",
        activebackground="#FCFBFA", font=font_sm
    )
    chk_pin.grid(row=3, column=0, columnspan=2, sticky="w", pady=(8, 6))

    lbl_status = tk.Label(frm, text="", bg="#FCFBFA", fg="#3A6B4C", font=font_sm)
    lbl_status.grid(row=4, column=0, columnspan=2, sticky="w", pady=(2, 8))

    def do_register(_event=None):
        w_val = var_word.get().strip()
        y_val = var_yomi.get().strip()
        k_txt = var_kind.get()
        kind = 1 if "固有" in k_txt else (2 if "口語" in k_txt else 0)
        cost = 2400 if kind in (1, 2) else 2900
        pin = bool(var_pin.get())

        resp = call_chaski_pipe({
            "op": "register_word",
            "word": w_val,
            "yomi": y_val,
            "kind": kind,
            "cost": cost,
            "pin": pin,
        })
        if resp:
            if resp.get("ok"):
                lbl_status.configure(text=resp.get("message", "登録しました"), fg="#2E6B42")
                root.after(650, root.destroy)
            else:
                lbl_status.configure(text=resp.get("message", "登録に失敗しました"), fg="#B53D3D")
        else:
            # チャスキ未起動時でも直接 TSV へ保存できるようにフォールバック
            from chaski_pred import PurifiedPredictor
            pred = PurifiedPredictor()
            ok, msg = pred.register_word_live(y_val, w_val, kind=kind, cost=cost, pin=pin)
            pred.flush_history(stop_worker=True)
            if ok:
                lbl_status.configure(text=msg + " (次回起動時反映)", fg="#2E6B42")
                root.after(750, root.destroy)
            else:
                lbl_status.configure(text=msg, fg="#B53D3D")

    btn_frm = tk.Frame(frm, bg="#FCFBFA")
    btn_frm.grid(row=5, column=0, columnspan=2, sticky="e", pady=(6, 0))
    ttk.Button(btn_frm, text="閉じる (Esc)", command=root.destroy).pack(side="right", padx=(8, 0))
    ttk.Button(btn_frm, text="登録する (Enter)", command=do_register).pack(side="right")

    frm.columnconfigure(1, weight=1)
    root.bind("<Return>", do_register)
    root.bind("<Escape>", lambda e: root.destroy())

    if initial_word and not initial_yomi:
        ent_yomi.focus_set()
    else:
        ent_word.focus_set()
    root.mainloop()


if __name__ == "__main__":
    init_w = sys.argv[1] if len(sys.argv) >= 2 else ""
    init_y = sys.argv[2] if len(sys.argv) >= 3 else ""
    launch_word_reg_dialog(initial_w, init_y)
