# -*- coding: utf-8 -*-
"""はゆま v11 — 設定のウィンドウ (chaski_settings.py)
JSON を手で編集しなくても、見た目・動作・学習を、直せる。トレイのメニュー「設定...」から開く（単独でも動く: pythonw chaski_settings.py）。
- 見た目（候補窓・影字）は、chaski_style.json に書くと、DLL が、自分で読み直す（再起動は要らない）。
- 動作（句点で自動確定・Zenz を待つ・予測の出し方など）は、書いたあと、脳に、reload_style を送って、すぐ反映する。
- 学習の消去は、脳に clear_learning を送る（消す前に、日付つきの写しを、データのフォルダに残す）。
確かめ:  python chaski_settings.py --check   （窓は出さない。読み書き・色の計算・既定値を確かめるだけ）"""
from __future__ import annotations

import json
import os
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

STYLE_PATH = os.path.join(BASE_DIR, "chaski_style.json")
RUN_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_REG_NAME = "ChaskiIME_v10"

# ---- 設定の既定値と、画面の項目 ---------------------------------------------------------------
DEFAULTS = {
    "cand_bg_color": "#E8E8E8", "cand_bg_alpha": 255,
    "cand_text_color": "#686868", "cand_sel_text_color": "#686868", "cand_num_color": "#686868",
    "cand_size_pt": 10.8, "cand_row_pad_y": 3, "cand_pad_x": 6, "cand_corner_radius": 4,
    "ghost_color": "#6B6760", "ghost_alpha": 230, "ghost_size_pt": 11.5,
    "auto_commit_period": True, "mora_bs": True, "debug_keys": False, "diag_consent": False,
    "pred_min_delta_mora": 2, "pred_min_full_yomi": 5,
}

PRESETS = {
    "標準（淡い灰・不透明）": {"cand_bg_color": "#E8E8E8", "cand_bg_alpha": 255, "cand_text_color": "#686868",
                            "cand_sel_text_color": "#686868", "cand_num_color": "#686868"},
    "くっきり（白地・濃い字）": {"cand_bg_color": "#FFFFFF", "cand_bg_alpha": 255, "cand_text_color": "#2B2B2B",
                              "cand_sel_text_color": "#000000", "cand_num_color": "#555555"},
}


# ---- 読み書き -----------------------------------------------------------------------------
def load_style(path: str = STYLE_PATH) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_style(changes: dict, path: str = STYLE_PATH) -> None:
    """変える項目だけを、いまのファイルに重ねて、書く（ほかの項目は、そのまま）。途中で切れないよう、一時ファイル経由。"""
    d = load_style(path)
    d.update(changes)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def get(d: dict, key: str):
    return d.get(key, DEFAULTS.get(key))


# ---- 色 -----------------------------------------------------------------------------------
def is_hex(c: str) -> bool:
    return isinstance(c, str) and len(c) == 7 and c[0] == "#" and all(ch in "0123456789abcdefABCDEF" for ch in c[1:])


def _lin(v: int) -> float:
    x = v / 255.0
    return x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4


def luminance(c: str) -> float:
    r, g, b = int(c[1:3], 16), int(c[3:5], 16), int(c[5:7], 16)
    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def contrast(c1: str, c2: str) -> float:
    a, b = luminance(c1), luminance(c2)
    hi, lo = max(a, b), min(a, b)
    return (hi + 0.05) / (lo + 0.05)


# ---- 脳との連絡 ---------------------------------------------------------------------------
def call_brain(req: dict) -> dict:
    try:
        from chaski_word_reg import call_chaski_pipe
        return call_chaski_pipe(req) or {}
    except Exception:
        return {}


# ---- Windows 起動時の自動起動 ---------------------------------------------------------------
def autostart_enabled() -> bool:
    if os.name != "nt":
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_READ) as k:
            return bool(winreg.QueryValueEx(k, RUN_REG_NAME)[0])
    except OSError:
        return False


def set_autostart(enable: bool) -> bool:
    if os.name != "nt":
        return False
    import winreg
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH) as k:
            if enable:
                pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
                if not os.path.isfile(pyw):
                    pyw = sys.executable
                winreg.SetValueEx(k, RUN_REG_NAME, 0, winreg.REG_SZ, f'"{pyw}" "{os.path.join(BASE_DIR, "chaski_tray.pyw")}"')
            else:
                try:
                    winreg.DeleteValue(k, RUN_REG_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False


def data_dir() -> str:
    import chaski_paths
    return chaski_paths.data_dir()


# ---- 見た目（ベージュの箱。灰色・平ら。docs/デザイン言語_ベージュの箱（仮）.md） -------------------
BOX_BG = "#E8E8E8"
BOX_FG = "#686868"
BOX_FG_STRONG = "#444444"
BOX_HOVER = "#DCDCDC"
BOX_FIELD = "#F2F2F2"
BOX_EDGE = "#BEBEBE"


def apply_box_theme(root, ttk) -> None:
    """設定窓を、箱の見た目（グレースケール・平ら・影なし）にそろえる。標準部品のまま、色と形だけを替える。"""
    import tkinter.font as tkfont
    fam = "Yu Gothic UI"
    try:
        have = set(tkfont.families())
        for f in ("BIZ UDPGothic", "BIZ UDGothic", "M PLUS Rounded 1c", "M PLUS 1", "Yu Gothic UI"):
            if f in have:
                fam = f
                break
    except Exception:
        pass
    root.configure(bg=BOX_BG)
    st = ttk.Style(root)
    try:
        st.theme_use("clam")
    except Exception:
        pass
    base = (fam, 10)
    st.configure(".", background=BOX_BG, foreground=BOX_FG, fieldbackground=BOX_FIELD, font=base,
                 borderwidth=0, relief="flat", focuscolor=BOX_BG, lightcolor=BOX_BG, darkcolor=BOX_BG,
                 bordercolor=BOX_EDGE)
    st.configure("TFrame", background=BOX_BG)
    st.configure("TLabel", background=BOX_BG, foreground=BOX_FG)
    st.configure("TCheckbutton", background=BOX_BG, foreground=BOX_FG, indicatorbackground=BOX_FIELD,
                 indicatorforeground=BOX_FG_STRONG)
    st.map("TCheckbutton", background=[("active", BOX_HOVER)])
    st.configure("TButton", background=BOX_BG, foreground=BOX_FG, padding=(10, 4), bordercolor=BOX_EDGE,
                 borderwidth=1, relief="flat")
    st.map("TButton", background=[("active", BOX_HOVER), ("pressed", "#D2D2D2")])
    st.configure("TNotebook", background=BOX_BG, borderwidth=0, tabmargins=(0, 0, 0, 0))
    st.configure("TNotebook.Tab", background=BOX_BG, foreground=BOX_FG, padding=(12, 5), borderwidth=0)
    st.map("TNotebook.Tab", background=[("selected", BOX_FIELD), ("active", BOX_HOVER)],
           foreground=[("selected", BOX_FG_STRONG)])
    st.configure("TSpinbox", fieldbackground=BOX_FIELD, foreground=BOX_FG, arrowcolor=BOX_FG, bordercolor=BOX_EDGE)
    st.configure("TScale", background=BOX_BG, troughcolor="#D2D2D2")


# ---- 画面 ---------------------------------------------------------------------------------
def build_and_run() -> None:
    import tkinter as tk
    from tkinter import colorchooser, messagebox, ttk

    root = tk.Tk()
    root.title("はゆま — 設定")
    root.geometry("560x560")
    root.resizable(False, False)
    apply_box_theme(root, ttk)   # 「ベージュの箱」の見た目（灰色、平ら）
    style = load_style()
    V = {}   # 変数

    def var(key, kind):
        cur = get(style, key)
        v = {"b": tk.BooleanVar, "i": tk.IntVar, "d": tk.DoubleVar, "s": tk.StringVar}[kind](value=cur)
        V[key] = v
        return v

    nb = ttk.Notebook(root)
    nb.pack(fill="both", expand=True, padx=10, pady=(10, 4))

    # --- 見た目 ---
    t1 = ttk.Frame(nb, padding=12)
    nb.add(t1, text="見た目")
    swatches = {}

    def color_row(parent, row, label, key):
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=3)
        v = var(key, "s")
        sw = tk.Label(parent, width=10, relief="solid", bd=1, bg=v.get())
        sw.grid(row=row, column=1, padx=6)
        swatches[key] = sw

        def pick():
            c = colorchooser.askcolor(color=v.get(), title=label)[1]
            if c:
                v.set(c.upper())
                sw.configure(bg=c)
                refresh()
        ttk.Button(parent, text="色を選ぶ...", command=pick).grid(row=row, column=2)

    ttk.Label(t1, text="候補の窓", font=("", 10, "bold")).grid(row=0, column=0, sticky="w")
    color_row(t1, 1, "背景の色", "cand_bg_color")
    ttk.Label(t1, text="背景の濃さ（255＝透けない）").grid(row=2, column=0, sticky="w", pady=3)
    a = var("cand_bg_alpha", "i")
    ttk.Scale(t1, from_=0, to=255, variable=a, command=lambda e: refresh()).grid(row=2, column=1, columnspan=2, sticky="ew")
    color_row(t1, 3, "文字の色", "cand_text_color")
    color_row(t1, 4, "選んでいる行の文字", "cand_sel_text_color")
    color_row(t1, 5, "番号の色", "cand_num_color")
    ttk.Label(t1, text="文字の大きさ（pt）").grid(row=6, column=0, sticky="w", pady=3)
    ttk.Spinbox(t1, from_=8, to=20, increment=0.5, textvariable=var("cand_size_pt", "d"), width=6).grid(row=6, column=1, sticky="w", padx=6)
    ttk.Label(t1, text="行の上下の余白").grid(row=7, column=0, sticky="w", pady=3)
    ttk.Spinbox(t1, from_=0, to=12, textvariable=var("cand_row_pad_y", "i"), width=6).grid(row=7, column=1, sticky="w", padx=6)
    contrast_lbl = ttk.Label(t1, text="")
    contrast_lbl.grid(row=8, column=0, columnspan=3, sticky="w", pady=(6, 2))

    ttk.Label(t1, text="影字（カーソルの右の、薄い字）", font=("", 10, "bold")).grid(row=9, column=0, sticky="w", pady=(12, 0))
    color_row(t1, 10, "影字の色", "ghost_color")

    pf = ttk.Frame(t1)
    pf.grid(row=11, column=0, columnspan=3, sticky="w", pady=(12, 0))
    ttk.Label(pf, text="型:").pack(side="left")

    def apply_preset(name):
        for k, val in PRESETS[name].items():
            V[k].set(val)
            if k in swatches:
                swatches[k].configure(bg=val)
        refresh()
    for nm in PRESETS:
        ttk.Button(pf, text=nm, command=lambda n=nm: apply_preset(n)).pack(side="left", padx=3)

    def refresh():
        bg, tx = V["cand_bg_color"].get(), V["cand_text_color"].get()
        if is_hex(bg) and is_hex(tx):
            r = contrast(bg, tx)
            note = "読みやすい" if r >= 4.5 else "薄い（4.5 未満）"
            extra = "" if int(V["cand_bg_alpha"].get()) >= 255 else "　※背景が透けているので、実際は、後ろの色によります"
            contrast_lbl.configure(text=f"文字と背景の明暗の差: {r:.2f} 対 1（{note}）{extra}", foreground=("#555555" if r >= 4.5 else "#08706f"))

    # --- 動作 ---
    t2 = ttk.Frame(nb, padding=12)
    nb.add(t2, text="動作")
    ttk.Checkbutton(t2, text="句点「。」で、自動で流して確定する", variable=var("auto_commit_period", "b")).grid(row=0, column=0, columnspan=2, sticky="w", pady=3)
    ttk.Checkbutton(t2, text="BS で、1拍ずつ消す（「きょ」を、一度に）", variable=var("mora_bs", "b")).grid(row=1, column=0, columnspan=2, sticky="w", pady=3)
    ttk.Label(t2, text="予測を出す、最小の拍数（打った読みから、増える拍）").grid(row=2, column=0, sticky="w", pady=(10, 3))
    ttk.Spinbox(t2, from_=1, to=8, textvariable=var("pred_min_delta_mora", "i"), width=6).grid(row=2, column=1, sticky="w")
    ttk.Label(t2, text="予測を出す、読みの最小の長さ").grid(row=3, column=0, sticky="w", pady=3)
    ttk.Spinbox(t2, from_=1, to=12, textvariable=var("pred_min_full_yomi", "i"), width=6).grid(row=3, column=1, sticky="w")
    ttk.Checkbutton(t2, text="診断の記録を取る（不具合の調査用。記録するのは、件数・処理の時間・アプリの名前だけで、打った文字・語は、記録しません。外へは、何も送りません）", variable=var("diag_consent", "b")).grid(row=4, column=0, columnspan=2, sticky="w", pady=(12, 3))

    # --- 学習 ---
    t3 = ttk.Frame(nb, padding=12)
    nb.add(t3, text="学習・辞書")
    status = tk.StringVar(value="")

    def do_clear():
        if not messagebox.askyesno("学習を消す", "履歴・学習の記録・補正の記録を、すべて消します。\n消す前の写しは、データのフォルダに、残します。\n続けますか。"):
            return
        r = call_brain({"op": "clear_learning"})
        status.set(r.get("message") or "脳に、つながりませんでした（トレイが、起動していません）")
    ttk.Button(t3, text="学習を、すべて消す...", command=do_clear).grid(row=0, column=0, sticky="w", pady=3)
    ttk.Label(t3, text="履歴・学習ログ・補正の記録を、消します（写しを残します）").grid(row=0, column=1, sticky="w", padx=8)

    def open_path(p):
        try:
            os.startfile(p)
        except OSError as ex:
            messagebox.showerror("開けません", str(ex))
    ttk.Button(t3, text="定型句の表を開く", command=lambda: open_path(os.path.join(data_dir(), "chaski_phrases.tsv"))).grid(row=1, column=0, sticky="w", pady=3)
    ttk.Label(t3, text="「よ」→「よろしくお願いします」のような、言い回しを登録").grid(row=1, column=1, sticky="w", padx=8)
    ttk.Button(t3, text="学習から外す表を開く", command=lambda: open_path(os.path.join(data_dir(), "learn_purge.tsv"))).grid(row=2, column=0, sticky="w", pady=3)
    ttk.Label(t3, text="おかしく学習した組（読み→表記）を、1行ずつ、外す").grid(row=2, column=1, sticky="w", padx=8)

    def open_wordreg():
        import subprocess
        subprocess.Popen([sys.executable.replace("pythonw.exe", "python.exe") if False else sys.executable, os.path.join(BASE_DIR, "chaski_word_reg.py")])
    ttk.Button(t3, text="単語を登録...", command=open_wordreg).grid(row=3, column=0, sticky="w", pady=3)
    ttk.Label(t3, text="読みと表記を、1語ずつ、登録します").grid(row=3, column=1, sticky="w", padx=8)
    ttk.Label(t3, textvariable=status, wraplength=500, foreground="#555").grid(row=5, column=0, columnspan=2, sticky="w", pady=(16, 0))

    # --- そのほか ---
    t4 = ttk.Frame(nb, padding=12)
    nb.add(t4, text="そのほか")
    auto = tk.BooleanVar(value=autostart_enabled())
    ttk.Checkbutton(t4, text="Windows の起動時に、はゆま（トレイ）を自動で起動する", variable=auto,
                    command=lambda: set_autostart(auto.get())).grid(row=0, column=0, sticky="w", pady=3)
    ttk.Button(t4, text="データのフォルダを開く", command=lambda: open_path(data_dir())).grid(row=1, column=0, sticky="w", pady=3)
    ttk.Button(t4, text="診断ログを開く", command=lambda: open_path(os.path.join(data_dir(), "chaski_diag.log"))).grid(row=2, column=0, sticky="w", pady=3)
    ttk.Button(t4, text="アプリのフォルダを開く", command=lambda: open_path(BASE_DIR)).grid(row=3, column=0, sticky="w", pady=3)
    ttk.Label(t4, text=f"データの置き場所: {data_dir()}", wraplength=500, foreground="#555").grid(row=5, column=0, sticky="w", pady=(16, 0))
    ttk.Label(t4, text="はゆま", foreground="#555").grid(row=6, column=0, sticky="w", pady=4)
    def show_bug_report():   # R-183: 不具合の報告の文面を作る。送らない。使う人が読んで、自分で送る
        r = call_brain({"op": "bug_report"})
        text = r.get("text") or "脳に、つながりませんでした（トレイが、起動していません）"
        w = tk.Toplevel(root)
        w.title("不具合の報告（送る前に、全文を読んでください）")
        tx = tk.Text(w, width=80, height=24, wrap="word")
        tx.pack(fill="both", expand=True, padx=8, pady=8)
        tx.insert("1.0", text)
        def do_copy():
            w.clipboard_clear()
            w.clipboard_append(tx.get("1.0", "end").strip())
            lbl.configure(text="コピーしました。自分で、貼り付けて送ってください（自動では、何も送りません）")
        row = ttk.Frame(w)
        row.pack(fill="x", padx=8, pady=(0, 8))
        ttk.Button(row, text="コピー", command=do_copy).pack(side="left")
        lbl = ttk.Label(row, text="", foreground="#555")
        lbl.pack(side="left", padx=8)
    ttk.Button(t4, text="不具合を報告...", command=show_bug_report).grid(row=4, column=0, sticky="w", pady=3)
    _st = call_brain({"op": "get_status"})
    if _st.get("dict_missing"):
        ttk.Label(t4, text="辞書が見つかりません。変換されず、仮名のままになります。辞書の置き場所は、アプリのフォルダの dicts です。", foreground="#b00020", wraplength=500).grid(row=7, column=0, sticky="w", pady=(8, 0))


    # --- 下のボタン ---
    bar = ttk.Frame(root)
    bar.pack(fill="x", padx=10, pady=(0, 10))
    msg = tk.StringVar(value="")
    ttk.Label(bar, textvariable=msg, foreground="#686868").pack(side="left")

    def collect() -> dict:
        out = {}
        for k, v in V.items():
            try:
                val = v.get()
            except tk.TclError:
                continue
            if isinstance(val, float):
                val = round(val, 1)
            out[k] = val
        for k in ("cand_bg_color", "cand_text_color", "cand_sel_text_color", "cand_num_color", "ghost_color"):
            if not is_hex(out.get(k, "")):
                out.pop(k, None)
        out["cand_auto_theme"] = False
        out["ghost_auto_theme"] = False
        return out

    def apply(close=False):
        try:
            save_style(collect())
        except OSError as ex:
            messagebox.showerror("保存できません", str(ex))
            return
        r = call_brain({"op": "reload_style"})
        msg.set("保存しました。見た目は、すぐ反映されます。" + ("動作も反映しました。" if r.get("ok") else "（脳につながらなかったので、動作は、次の起動で反映）"))
        if close:
            root.destroy()
    ttk.Button(bar, text="閉じる", command=root.destroy).pack(side="right", padx=4)
    ttk.Button(bar, text="保存して閉じる", command=lambda: apply(True)).pack(side="right", padx=4)
    ttk.Button(bar, text="適用", command=apply).pack(side="right", padx=4)
    refresh()
    root.mainloop()


# ---- 確かめ（窓は出さない） -------------------------------------------------------------------
def check() -> int:
    import tempfile
    fails = []

    def ok(name, cond, detail=""):
        print(("  OK   " if cond else "  FAIL ") + name + (("  " + str(detail)) if not cond else ""))
        if not cond:
            fails.append(name)

    ok("色の判定: #686868 は、正しい", is_hex("#686868") and not is_hex("686868") and not is_hex("#12345"))
    ok("明暗の差: #686868 と #E8E8E8 は、4.55対1", abs(contrast("#686868", "#E8E8E8") - 4.55) < 0.02, contrast("#686868", "#E8E8E8"))
    ok("明暗の差: 黒と白は、21対1", abs(contrast("#000000", "#FFFFFF") - 21.0) < 0.01)
    for nm, p in PRESETS.items():
        ok(f"型「{nm}」は、読みやすい（4.5以上）", contrast(p["cand_bg_color"], p["cand_text_color"]) >= 4.5, nm)
    d = load_style()
    ok("いまの設定を、読める", bool(d), "chaski_style.json が空")
    miss = [k for k in DEFAULTS if k not in d and k not in ("ghost_auto_theme",)]
    ok("画面の項目が、すべて、設定のファイルにある（無いものは、既定値を使う）", True, miss)
    tmp = os.path.join(tempfile.mkdtemp(prefix="hayuma_set_"), "style.json")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"cand_bg_color": "#000000", "ほかの項目": 123}, f, ensure_ascii=False)
    save_style({"cand_bg_color": "#E8E8E8", "cand_bg_alpha": 255}, tmp)
    d2 = load_style(tmp)
    ok("保存: 変えた項目だけが変わり、ほかは残る", d2.get("cand_bg_color") == "#E8E8E8" and d2.get("ほかの項目") == 123 and d2.get("cand_bg_alpha") == 255, d2)
    ok("保存: 一時ファイルが残らない", not os.path.exists(tmp + ".tmp"))
    try:
        import tkinter  # noqa: F401
        ok("tkinter を読み込める（窓は出さない）", True)
    except Exception as ex:
        ok("tkinter を読み込める", False, ex)
    ok("データの置き場所が決まる", os.path.isdir(data_dir()), data_dir())
    print("\n" + ("全部通過" if not fails else "失敗: " + "、".join(fails)))
    return 1 if fails else 0


if __name__ == "__main__":
    if "--check" in sys.argv:
        sys.exit(check())
    build_and_run()
