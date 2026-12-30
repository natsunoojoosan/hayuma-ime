# -*- coding: utf-8 -*-
"""setsuna-engine（MIT）+ Diphylleia-v1.1-flash（Apache-2.0）を軽量変換プロセスとして呼び出すクライアント。
- ネットワーク通信は一切しない。標準入出力パイプ（JSONL）のみで完結する。
- モデルや実行ファイルが無い・起動失敗・タイムアウト時は None を返し、脳は格子の表示のまま継続する。
- 直前の convert() が返した上位候補一覧を last_cands に保持する（変換候補リスト補完用）。
"""
import itertools
import json
import os
import subprocess
import threading
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
SETSUNA_DIR = os.path.join(_HERE, "models", "setsuna")
SERVER_EXE = os.path.join(SETSUNA_DIR, "setsuna-engine.exe")
DEFAULT_MANIFEST = os.path.join(SETSUNA_DIR, "Diphylleia-v1.1-flash", "Diphylleia-v1.1-flash.manifest.json")


class SetsunaClient:
    def __init__(self, exe=None, manifest=None, log=None):
        self.exe = exe or SERVER_EXE
        self.manifest = manifest or DEFAULT_MANIFEST
        self.log = log or (lambda kind, msg: None)
        self.last_extra = None
        self.last_cands = []
        self.last_us = 0
        self._proc = None
        self._lock = threading.Lock()
        self._cv = threading.Condition()
        self._resp = {}
        self._ids = itertools.count(1)
        self._ready = False
        self._starting = False
        self._next_try = 0.0
        self.stats = {"ok": 0, "timeout": 0, "fail": 0, "late_drop": 0, "starts": 0}

    def files_ok(self):
        return os.path.isfile(self.exe) and os.path.isfile(self.manifest)

    @property
    def is_ready(self):
        p = self._proc
        return bool(self._ready and p is not None and p.poll() is None)

    def start_async(self):
        now = time.monotonic()
        with self._lock:
            if self.is_ready or self._starting or now < self._next_try:
                return
            self._starting = True
        threading.Thread(target=self._start, daemon=True, name="SetsunaStart").start()

    def _start(self):
        try:
            if not self.files_ok():
                self.log("SETSUNA", "起動しない: 実行ファイルかモデルが無い")
                self._next_try = time.monotonic() + 30
                return
            self._kill()
            flags = 0x08000000 if os.name == "nt" else 0   # CREATE_NO_WINDOW
            p = subprocess.Popen(
                [self.exe, "daemon", "--manifest", self.manifest],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=flags,
                bufsize=0,
            )
            self.stats["starts"] += 1
            line = self._readline(p, 8.0)
            ok = False
            if line:
                try:
                    ok = bool(json.loads(line.decode("utf-8", "replace")).get("ready"))
                except Exception:
                    ok = False
            if not ok:
                try:
                    p.kill()
                except Exception:
                    pass
                self.log("SETSUNA", "起動しない: ready が来ない")
                self._next_try = time.monotonic() + 30
                return
            with self._cv:
                self._resp.clear()
            self._proc = p
            self._ready = True
            threading.Thread(target=self._reader, args=(p,), daemon=True, name="SetsunaReader").start()
            self.log("SETSUNA", "起動した")
        except Exception as ex:
            self.log("SETSUNA", f"起動の例外: {type(ex).__name__}")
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
                try:
                    obj = json.loads(line.decode("utf-8", "replace"))
                    if not isinstance(obj, dict):
                        continue
                    rid = int(obj.get("id") or 0)
                except Exception:
                    continue
                if rid <= 0:
                    continue
                if obj.get("error"):
                    cands = []
                    us = 0
                else:
                    cands = [c for c in (obj.get("candidates") or []) if isinstance(c, str) and c]
                    try:
                        us = int(float(obj.get("engine_ms") or 0.0) * 1000.0)
                    except Exception:
                        us = 0
                with self._cv:
                    self._resp[rid] = (us, cands)
                    if len(self._resp) > 64:
                        for k in sorted(self._resp)[:-16]:
                            self._resp.pop(k, None)
                    self._cv.notify_all()
        except Exception:
            pass
        finally:
            if self._proc is p:
                self._ready = False

    def convert(self, yomi, left_ctx="", timeout_ms=80):
        """読みの変換結果の上位1（文字列）。上位候補一覧は last_cands に保存。使えない・遅い・失敗は None。"""
        self.last_extra = None
        self.last_cands = []
        if not self.is_ready:
            self.start_async()
            return None
        y = (yomi or "").replace("\t", "").replace("\n", "").replace("\r", "")
        c = (left_ctx or "").replace("\t", " ").replace("\n", " ").replace("\r", " ")[-60:]
        if not y:
            return None
        rid = next(self._ids)
        payload = (json.dumps({"id": rid, "context": c, "reading": y}, ensure_ascii=False) + "\n").encode("utf-8")
        try:
            with self._lock:
                self._proc.stdin.write(payload)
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
        self.last_cands = r[1][:5]
        return r[1][0] if r[1] else None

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
