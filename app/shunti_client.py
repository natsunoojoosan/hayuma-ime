# -*- coding: utf-8 -*-
"""R-203: shunti（MIT）の変換エンジンを、別のプロセス（app/shunti/shunti_server.exe）として動かし、標準入出力のパイプで呼ぶ。
- 通信（ネットワーク）はしない。入力した文字は、このパイプの外へ出ない。
- 落ちる・遅い・モデルが無い・起動できない、のどれでも、convert は None を返す（呼び側は、格子の表示のまま）。脳は落ちない。
- 遅れて届いた答えは、番号が違うので捨てる（最新の1回の答えだけ使う）。
- 脳が終わる（パイプが閉じる）と、サーバーは標準入力の終端で自分で終わる。close() でも止める。
"""
import os
import subprocess
import threading
import time
import itertools

_HERE = os.path.dirname(os.path.abspath(__file__))
SERVER_EXE = os.path.join(_HERE, "shunti", "shunti_server.exe")
SERVER_EXE_SCORE = os.path.join(_HERE, "shunti", "shunti_server_score.exe")   # R-208: 4〜6列目に、1位と2位の差・上位の経路の費用・語の区切りを足した版
MODEL_DIR = os.path.join(_HERE, "models", "shunti")
LEX_NAME = "kkc_lex_clean.bin"      # CC BY-SA の kkc_lex.bin は使わない
MODEL_NAME = "kkc_model.bin"


class ShuntiClient:
    def __init__(self, exe=None, model_dir=None, log=None):
        self.exe = exe or (SERVER_EXE_SCORE if os.path.isfile(SERVER_EXE_SCORE) else SERVER_EXE)   # R-208
        self.last_extra = None   # R-208: 直前の convert の (差, [費用…], [[語…]…])。得点の列が無い・失敗は None
        self.model_dir = model_dir or MODEL_DIR
        self.log = log or (lambda kind, msg: None)
        self._proc = None
        self._lock = threading.Lock()
        self._cv = threading.Condition()
        self._resp = {}
        self._ids = itertools.count(1)
        self._ready = False
        self._starting = False
        self._next_try = 0.0
        self.stats = {"ok": 0, "timeout": 0, "fail": 0, "late_drop": 0, "starts": 0}
        self.last_us = 0

    # ---- 起動 ----
    def lex_path(self):
        return os.path.join(self.model_dir, LEX_NAME)

    def model_path(self):
        return os.path.join(self.model_dir, MODEL_NAME)

    def files_ok(self):
        return os.path.isfile(self.exe) and os.path.isfile(self.lex_path()) and os.path.isfile(self.model_path())

    @property
    def is_ready(self):
        p = self._proc
        return bool(self._ready and p is not None and p.poll() is None)

    def start_async(self):
        """背景で起動する（読み込み 0.3 秒ほど）。打鍵の処理は待たない。起動に失敗したら、30秒あけて、また試す。"""
        now = time.monotonic()
        with self._lock:
            if self.is_ready or self._starting or now < self._next_try:
                return
            self._starting = True
        threading.Thread(target=self._start, daemon=True, name="ShuntiStart").start()

    def _start(self):
        try:
            if not self.files_ok():
                self.log("SHUNTI", "起動しない: 実行ファイルかモデルが無い")
                self._next_try = time.monotonic() + 30
                return
            self._kill()
            flags = 0x08000000 if os.name == "nt" else 0   # CREATE_NO_WINDOW
            p = subprocess.Popen([self.exe, self.lex_path(), self.model_path()],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 creationflags=flags, bufsize=0)
            self.stats["starts"] += 1
            line = self._readline(p, 8.0)
            if line is None or line.strip() != b"READY":
                try:
                    p.kill()
                except Exception:
                    pass
                self.log("SHUNTI", "起動しない: READY が来ない")
                self._next_try = time.monotonic() + 30
                return
            with self._cv:
                self._resp.clear()
            self._proc = p
            self._ready = True
            threading.Thread(target=self._reader, args=(p,), daemon=True, name="ShuntiReader").start()
            self.log("SHUNTI", "起動した")
        except Exception as ex:
            self.log("SHUNTI", f"起動の例外: {type(ex).__name__}")
            self._next_try = time.monotonic() + 30
        finally:
            self._starting = False

    @staticmethod
    def _readline(p, timeout):
        box = []
        def rd():
            try:
                box.append(p.stdout.readline())
            except Exception:
                box.append(None)
        t = threading.Thread(target=rd, daemon=True)
        t.start()
        t.join(timeout)
        return box[0] if box else None

    def _reader(self, p):
        try:
            while True:
                line = p.stdout.readline()
                if not line:
                    break
                parts = line.decode("utf-8", "replace").rstrip("\r\n").split("\t")
                if len(parts) < 3:
                    continue
                try:
                    rid = int(parts[0])
                    us = int(float(parts[1]))
                except ValueError:
                    continue
                cands = [c for c in parts[2].split("|") if c]
                extra = None
                if len(parts) >= 6:
                    try:
                        extra = (float(parts[3]), [float(x) for x in parts[4].split(",") if x], [p_.split("/") for p_ in parts[5].split("|")])
                    except ValueError:
                        extra = None
                with self._cv:
                    self._resp[rid] = (us, cands, extra)
                    if len(self._resp) > 64:   # 取りに来なかった古い答えを捨てる
                        for k in sorted(self._resp)[:-16]:
                            self._resp.pop(k, None)
                    self._cv.notify_all()
        except Exception:
            pass
        finally:
            if self._proc is p:
                self._ready = False

    # ---- 変換 ----
    def convert(self, yomi, left_ctx="", timeout_ms=80):
        """読みの変換結果の上位1（文字列）。使えない・遅い・失敗は None。"""
        self.last_extra = None
        if not self.is_ready:
            self.start_async()
            return None
        y = (yomi or "").replace("\t", "").replace("\n", "")
        c = (left_ctx or "").replace("\t", " ").replace("\n", " ")[-60:]
        if not y:
            return None
        rid = next(self._ids)
        try:
            with self._lock:
                self._proc.stdin.write(f"{rid}\t{c}\t{y}\n".encode("utf-8"))
                self._proc.stdin.flush()
        except Exception:
            self.stats["fail"] += 1
            self._ready = False
            self._kill()
            return None
        deadline = time.monotonic() + max(5, int(timeout_ms)) / 1000.0
        with self._cv:
            while rid not in self._resp:
                left = deadline - time.monotonic()
                if left <= 0 or not self.is_ready:
                    break
                self._cv.wait(left)
            r = self._resp.pop(rid, None)
        if r is None:
            if self.is_ready:
                self.stats["timeout"] += 1
            else:
                self.stats["fail"] += 1
            return None
        self.stats["ok"] += 1
        self.last_us = r[0]
        self.last_extra = r[2] if len(r) > 2 else None
        return r[1][0] if r[1] else None

    # ---- 終わり ----
    def _kill(self):
        p = self._proc
        self._proc = None
        self._ready = False
        if p is not None:
            try:
                p.stdin.close()
            except Exception:
                pass
            try:
                if p.poll() is None:
                    p.kill()
            except Exception:
                pass

    def close(self):
        self._kill()
