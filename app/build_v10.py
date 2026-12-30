# -*- coding: utf-8 -*-
"""チャスキ (Chaski) v10.0 — 堅牢 TSF DLL ビルダー & 登録ツール (build_v10.py)"""

from __future__ import annotations
import ctypes
import datetime
import glob
import os
import random
import subprocess
import sys
import traceback
from typing import List, Optional

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_PATH = os.path.join(BASE_DIR, "build_v10.log")


class TeeLogger:
    def __init__(self, path: str):
        self.path = path
        self._fp = open(path, "w", encoding="utf-8", newline="\n")

    def log(self, msg: str = "") -> None:
        print(msg, flush=True)
        try:
            self._fp.write(msg + "\n")
            self._fp.flush()
        except Exception:
            pass

    def close(self) -> None:
        try:
            self._fp.close()
        except Exception:
            pass


def is_admin() -> bool:
    if os.name != "nt":
        return True
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def relaunch_as_admin() -> int:
    script = os.path.abspath(__file__)
    py_exe = sys.executable
    params = f'/k ""{py_exe}" "{script}" --elevated"'
    ret = ctypes.windll.shell32.ShellExecuteW(None, "runas", "cmd.exe", params, BASE_DIR, 1)
    if ret <= 32:
        print(f"[失敗] 管理者昇格に失敗しました (code={ret})。右クリック→「管理者として実行」を試してください。")
        input("\nEnter キーで閉じます...")
        return 1
    return 0


def decode_win_output(data: bytes) -> str:
    if not data:
        return ""
    for enc in ("utf-8", "cp932"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def find_vcvarsall(logger: TeeLogger) -> Optional[str]:
    vswhere_cands = [
        os.path.join(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
                     "Microsoft Visual Studio", "Installer", "vswhere.exe"),
        os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"),
                     "Microsoft Visual Studio", "Installer", "vswhere.exe"),
    ]
    for vsw in vswhere_cands:
        if os.path.isfile(vsw):
            logger.log(f"[探索] vswhere 検出: {vsw}")
            for req in (
                ["-latest", "-products", "*", "-requires", "Microsoft.VisualStudio.Component.VC.Tools.x86.x64", "-property", "installationPath"],
                ["-latest", "-products", "*", "-property", "installationPath"],
            ):
                try:
                    cp = subprocess.run([vsw] + req, capture_output=True, timeout=15)
                    for line in decode_win_output(cp.stdout).splitlines():
                        inst = line.strip()
                        vc = os.path.join(inst, "VC", "Auxiliary", "Build", "vcvarsall.bat") if inst else ""
                        if vc and os.path.isfile(vc):
                            return vc
                except Exception as ex:
                    logger.log(f"  [WARN] vswhere 失敗: {ex}")
    found: List[str] = []
    for pat in (
        r"C:\Program Files\Microsoft Visual Studio\*\*\VC\Auxiliary\Build\vcvarsall.bat",
        r"C:\Program Files (x86)\Microsoft Visual Studio\*\*\VC\Auxiliary\Build\vcvarsall.bat",
    ):
        found.extend(glob.glob(pat))
    if found:
        found.sort(reverse=True)
        return found[0]
    return None


def safe_backup_dll(dll_name: str, ts: int, logger: TeeLogger) -> None:
    p = os.path.join(BASE_DIR, dll_name)
    if not os.path.isfile(p):
        return
    base, ext = os.path.splitext(dll_name)
    bak = os.path.join(BASE_DIR, f"{base}_old_{ts}{ext}")
    try:
        os.replace(p, bak)
        logger.log(f"[退避] {dll_name} -> {os.path.basename(bak)}")
    except OSError as ex:
        logger.log(f"[注意] {dll_name} 退避失敗 ({ex})")


def build_arch(vcvars: str, arch: str, out_dll: str, logger: TeeLogger) -> bool:
    tmp_cmd = os.path.join(BASE_DIR, "_tmp_build_v10.cmd")
    wrapper = (
        "@echo off\r\n"
        'call "%CHASKI_VCVARS%" %1\r\n'
        "if errorlevel 1 exit /b 1\r\n"
        r"cl /nologo /utf-8 /std:c++17 /O2 /EHsc /LD src\chaski_v10_tsf.cpp /Fe:%2 /link /DEF:src\chaski_v10_tsf.def"
        "\r\n"
    )
    with open(tmp_cmd, "w", encoding="ascii", newline="") as f:
        f.write(wrapper)

    env = os.environ.copy()
    env["CHASKI_VCVARS"] = vcvars
    env["VSCMD_START_DIR"] = BASE_DIR
    try:
        cp = subprocess.run(["cmd.exe", "/c", tmp_cmd, arch, out_dll], cwd=BASE_DIR, env=env, capture_output=True, timeout=180)
        for txt in (decode_win_output(cp.stdout), decode_win_output(cp.stderr)):
            if txt.strip():
                logger.log(txt.rstrip())
        ok = (cp.returncode == 0) and os.path.isfile(os.path.join(BASE_DIR, out_dll))
        if not ok:
            logger.log(f"[エラー] {arch} ビルド終了コード = {cp.returncode}")
        return ok
    finally:
        for junk in (
            "_tmp_build_v10.cmd",
            "chaski_v10_tsf.obj",
            os.path.splitext(out_dll)[0] + ".exp",
            os.path.splitext(out_dll)[0] + ".lib",
        ):
            jp = os.path.join(BASE_DIR, junk)
            if os.path.isfile(jp):
                try:
                    os.remove(jp)
                except OSError:
                    pass


def register_dll(regsvr_path: str, dll_path: str, label: str, logger: TeeLogger) -> bool:
    if not os.path.isfile(dll_path):
        return False
    cp = subprocess.run([regsvr_path, "/s", dll_path], capture_output=True, timeout=30)
    if cp.returncode == 0:
        logger.log(f"[登録OK] {label}: {os.path.basename(dll_path)}")
        return True
    logger.log(f"[登録失敗] {label}: code={cp.returncode}")
    return False


def run_build() -> int:
    logger = TeeLogger(LOG_PATH)
    try:
        logger.log("============================================================")
        logger.log(" チャスキ (Chaski) v10.0 [1] TSF DLL ビルド & Windows IME 登録")
        logger.log(f" 実行時刻 : {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        logger.log(f" 作業場所 : {BASE_DIR}")
        logger.log("============================================================")

        src_cpp = os.path.join(BASE_DIR, "src", "chaski_v10_tsf.cpp")
        if not os.path.isfile(src_cpp):
            logger.log(f"[失敗] ソースが見つかりません: {src_cpp}")
            return 1

        vcvars = find_vcvarsall(logger)
        if not vcvars:
            logger.log("[失敗] Visual Studio / Build Tools の vcvarsall.bat が見つかりませんでした。")
            return 1
        logger.log(f"[検出] vcvarsall.bat = {vcvars}")

        ts = random.randint(10000, 99999)
        safe_backup_dll("chaski_v10_tsf.dll", ts, logger)
        safe_backup_dll("chaski_v10_tsf_x86.dll", ts, logger)

        logger.log("\n=== [1/2] 64bit (x64) chaski_v10_tsf.dll をビルド中 ===")
        if not build_arch(vcvars, "x64", "chaski_v10_tsf.dll", logger):
            logger.log("\n[失敗] x64 ビルドでエラーが発生しました。")
            return 1

        logger.log("\n=== [2/2] 32bit (x86) chaski_v10_tsf_x86.dll をビルド中 ===")
        if not build_arch(vcvars, "x86", "chaski_v10_tsf_x86.dll", logger):
            logger.log("[注意] x86 ビルドはスキップされましたが x64 は成功しているため登録へ進みます。")

        logger.log("\n=== Windows TSF IME 「チャスキ」を v10.0 へ登録中 ===")
        sysroot = os.environ.get("SystemRoot", r"C:\Windows")
        reg64 = os.path.join(sysroot, "System32", "regsvr32.exe")
        reg32 = os.path.join(sysroot, "SysWOW64", "regsvr32.exe")

        if not register_dll(reg64, os.path.join(BASE_DIR, "chaski_v10_tsf.dll"), "x64", logger):
            return 1
        if os.path.isfile(os.path.join(BASE_DIR, "chaski_v10_tsf_x86.dll")) and os.path.isfile(reg32):
            register_dll(reg32, os.path.join(BASE_DIR, "chaski_v10_tsf_x86.dll"), "x86", logger)

        logger.log("\n============================================================")
        logger.log(" [完了] Windows IME「チャスキ」を v10.0 へ登録しました！")
        logger.log("   1) 2_test_v10_all.bat で動作確認")
        logger.log("   2) 3_start_chaski_v10_tray.bat で常駐起動")
        logger.log("============================================================")
        return 0
    except Exception:
        logger.log("\n[致命的エラー]:\n" + traceback.format_exc())
        return 1
    finally:
        logger.close()


def main() -> int:
    os.chdir(BASE_DIR)
    if os.name == "nt" and not is_admin() and "--no-elevate" not in sys.argv:
        print("[昇格] 管理者権限でビルドと IME 登録を実行します...")
        return relaunch_as_admin()
    rc = run_build()
    print(f"\n(詳細ログを {LOG_PATH} に保存しました)")
    if "--elevated" in sys.argv:
        try:
            input("Enter キーを押すと終了します...")
        except EOFError:
            pass
    return rc


if __name__ == "__main__":
    sys.exit(main())
