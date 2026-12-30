# -*- coding: utf-8 -*-
"""R-212: 手直しの記録（2026-12-25、旦那様ご本人の「その記録も取る」）。
手直しした節の（読み・直す前の表記・直した後の表記・直し方・最後の字からの間隔）と、読点や確定までの塊ごとの（手直しの回数・BS の回数・直さずに通ったか）だけを、
端末の中の1つのファイル（データフォルダの chaski_edit_log.jsonl）に、裏の1本のスレッドで追記する。直さずに通った塊の中身（読み・字）は書かない。
大きさの上限（既定 1000KB）を超えたら、新しい側の半分だけを残す。設定 edit_log=false で書かない。パスワード欄などの秘密モード中は書かない（呼び出し側）。
ファイルを消せば、全部消える。失敗は黙って捨てる（打鍵を待たせない・例外を出さない）。"""
import json
import os
import queue
import threading


class EditLog:
    def __init__(self, path: str, cap_kb: int = 1000):
        self.path = path
        self.cap_bytes = max(50, int(cap_kb)) * 1024
        self.enabled = True
        self._q: "queue.Queue" = queue.Queue(maxsize=2000)
        self._t = None
        self._lock = threading.Lock()

    def set_cap_kb(self, kb: int) -> None:
        self.cap_bytes = max(50, int(kb)) * 1024

    def write(self, rec: dict) -> None:
        """打鍵を待たせない: キューに入れるだけ。満杯のときは捨てる。"""
        if not self.enabled:
            return
        try:
            self._q.put_nowait(rec)
            self._ensure_thread()
        except Exception:
            pass

    def _ensure_thread(self) -> None:
        with self._lock:
            if self._t is not None and self._t.is_alive():
                return
            self._t = threading.Thread(target=self._run, name="editlog", daemon=True)
            self._t.start()

    def _run(self) -> None:
        while True:
            try:
                rec = self._q.get(timeout=5.0)
            except queue.Empty:
                return   # 使われないときは、スレッドを終える（次の書き込みで起こす）
            try:
                line = json.dumps(rec, ensure_ascii=False) + "\n"
                with open(self.path, "a", encoding="utf-8") as f:
                    f.write(line)
                self._trim()
            except Exception:
                pass

    def _trim(self) -> None:
        try:
            if os.path.getsize(self.path) <= self.cap_bytes:
                return
            with open(self.path, "r", encoding="utf-8") as f:
                lines = f.readlines()
            keep = lines[len(lines) // 2:]
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.writelines(keep)
            os.replace(tmp, self.path)
        except Exception:
            pass

    def flush(self, timeout: float = 3.0) -> None:
        """試験用: キューが空になるまで待つ。"""
        import time
        t0 = time.time()
        while not self._q.empty() and time.time() - t0 < timeout:
            time.sleep(0.02)
        time.sleep(0.05)
