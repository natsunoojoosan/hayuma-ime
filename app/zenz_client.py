# -*- coding: utf-8 -*-
"""
チャスキ (Chaski) v8.2 — llama-server (zenz-v3.2) 直接連携クライアント (zenz_client.py)

役割:
  1. 手元の llama-server.exe + zenz-v3.2-small-Q5_K_M.gguf を自動検出 (18080 / 8080) または自動起動。
  2. zenz-v3 公式プロンプト形式 ("\uEE02{左文脈}\uEE00{カタカナ読み}\uEE01") で /completion を叩く。
  3. 厳格サニタイザ + 方言/口語語尾の仮名優先ガードでハルシネーションを完全遮断。
  4. completion_probabilities から真のニューラル迷い度 p_err = 1 - p_min を算出し、巡改へ供給。
  5. 同音予測グループおよび有力候補群を左文脈で高速リランキング (LRUキャッシュ付き)。
"""

from __future__ import annotations
from collections import OrderedDict
from dataclasses import dataclass
from chaski_mora import mora_len
import json
import math
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
_BLOCKED_LLAMA_ARGS = frozenset({
    "--host", "--api-key", "--api-key-file",
    "--ssl-key-file", "--ssl-cert-file", "--path", "--public-path",
})


def _is_loopback_url(url: str) -> bool:
    try:
        p = urllib.parse.urlparse(url)
        return (
            p.scheme == "http"
            and p.hostname in ("127.0.0.1", "localhost")
            and p.port is not None and 1 <= p.port <= 65535
            and p.path in ("", "/")
        )
    except Exception:
        return False


def _sanitize_extra_args(args: List[str]) -> List[str]:
    out: List[str] = []
    skip_next = False
    for a in args:
        s = str(a)
        if skip_next:
            skip_next = False
            continue
        low = s.lower().replace("_", "-")
        if low in _BLOCKED_LLAMA_ARGS:
            skip_next = True
            continue
        if any(low.startswith(b + "=") for b in _BLOCKED_LLAMA_ARGS):
            continue
        out.append(s)
    return out
from typing import Dict, List, Optional, Tuple

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def resolve_path(p: str, base: str = None) -> str:
    """（R-149）設定のパスを解決する。%VAR%・~ を展開し、相対パスは、はゆまのフォルダ基準にする。
    絶対パスは、そのまま（今までの設定は変わらない）。空は空のまま。"""
    if not p:
        return p
    q = os.path.expanduser(os.path.expandvars(str(p)))
    if not os.path.isabs(q):
        q = os.path.join(base or BASE_DIR, q)
    return os.path.normpath(q)
ZENZ_CONFIG_PATH = os.path.join(BASE_DIR, "chaski_zenz.json")

# zenz-v3 公式制御文字 (U+EE02=左文脈, U+EE00=カタカナ読み開始, U+EE01=変換出力開始)
MARK_LEFT = "\uEE02"
MARK_YOMI = "\uEE00"
MARK_OUT  = "\uEE01"
STOP_SEQS = [MARK_YOMI, MARK_OUT, MARK_LEFT, "\uEE03", "\uEE04", "\n", "\r"]

RE_CTRL_PUA = re.compile(r"[\uEE00-\uEEFF\x00-\x1F\x7F]")
RE_KANA_ONLY = re.compile(r"^[\u3041-\u3096\u30A1-\u30FAーゔ]+$")
RE_BAD_GARBAGE = re.compile(r"[<>{}|\\^~`]")

# 方言・口語終助詞で不要な漢字化を抑制すべき語尾
DIALECT_KANA_SUFFIXES = (
    "じゃん", "だべ", "っぺ", "ちゃう", "ちゃった", "てる", "とく",
    "よね", "っけ", "やん", "ばい", "さかい", "へん",
)


def hira_to_kata(s: str) -> str:
    return "".join(chr(ord(c) + 0x60) if "\u3041" <= c <= "\u3096" else c for c in s)


def kata_to_hira(s: str) -> str:
    return "".join(chr(ord(c) - 0x60) if "\u30A1" <= c <= "\u30F6" else c for c in s)


_RE_EMOJI = re.compile("[🌀-🫿☀-➿️]")

_SENSITIVE_CTX = re.compile(
    r"(https?://|ftp://|www\.|[\w.+-]+@[\w-]+\.[\w.]+|[A-Za-z]:[\\/]|\\\\[\w$.-]+\\|/(?:usr|etc|home|var|Users)/|"
    r"[A-Za-z0-9_\-+/=]{24,}|\d{9,}|(?:\d[ -]?){12,})"
)


def is_sensitive_context(ctx: str) -> bool:
    """v11（モズッキー君の方針に倣う）: URL・メール・ファイルパス・トークンらしい長い英数字・長い数字の並びを含む文脈は、Zenz に渡さない。"""
    return bool(ctx and _SENSITIVE_CTX.search(ctx))


def normalize_zenz_context(ctx: str, max_chars: int = 48) -> str:
    """zenz-v3 学習仕様に合わせて改行除去・半角スペース→全角スペース正規化"""
    if not ctx:
        return ""
    if is_sensitive_context(ctx):
        return ""
    s = ctx.replace("\r", "").replace("\n", "")
    s = RE_CTRL_PUA.sub("", s)
    s = s.replace(" ", "\u3000")
    return s[-max_chars:]


def normalize_zenz_yomi(yomi: str) -> str:
    s = RE_CTRL_PUA.sub("", yomi or "")
    s = s.replace("\r", "").replace("\n", "").replace(" ", "\u3000")
    return hira_to_kata(s)


@dataclass
class ZenzResult:
    text: str
    min_prob: float       # 全トークン中の最小1位確率
    avg_logprob: float    # 平均対数確率
    neural_p_err: float   # 1.0 - min_prob ベースのニューラル迷い度 [0.0, 0.95]
    alt_first_char: str   # 先頭ステップの第2候補文字（分岐ヒント）
    latency_ms: float
    from_cache: bool = False
    probs: Optional[list] = None   # R-208: nagamochi の completion_probabilities を縮めた列（(token, logprob, [(token, logprob)…])）。無ければ None


def llm_api_key():
    """R-105: llama-server の API キー。データの置き場所（本人だけが読める %APPDATA%\Hayuma）の llm_api_key.txt。
    無ければ作る。作れない・読めないときは None（キーなし＝これまでどおり）。"""
    try:
        import chaski_paths
        p = os.path.join(chaski_paths.data_dir(), "llm_api_key.txt")
        if os.path.isfile(p):
            with open(p, "r", encoding="utf-8") as f:
                for ln in f:
                    ln = ln.strip()
                    if ln and not ln.startswith("#"):
                        return ln
        import secrets
        k = secrets.token_hex(24)
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write("# はゆま: llama-server（Zenz・nagamochi）の API キー。他人に見せない。消せば作り直す（サーバーの再起動が要る）\n" + k + "\n")
        return k
    except Exception:
        return None


class ZenzClient:
    MODELS_SUBDIR = "zenz"   # 2026-12-14: モデルの置き場 app/models/<名前>/ を先に探す（見つからなければ設定のパス＝旧い場所）
    CACHE_MAX = 256
    FAIL_BACKOFF_SEC = 15.0

    def __init__(self, config_path: str = ZENZ_CONFIG_PATH):
        self.config_path = config_path
        self._lock = threading.RLock()
        self._cache: "OrderedDict[Tuple[str, str], ZenzResult]" = OrderedDict()

        # 設定デフォルト
        self.enabled: bool = True
        self.auto_launch: bool = True
        self.endpoints: List[str] = ["http://127.0.0.1:18080"]   # v11: 8080 など他のサーバーが多い所は、自動では採用しない
        self.launch_port: int = 18080
        self.unavailable_reason: str = ""
        self.server_exe: str = r"C:\Program Files (x86)\Mozc\llama-server.exe"
        self.model_path: str = r"C:\Program Files (x86)\Mozc\models\zenz-v3.2-small-Q5_K_M.gguf"
        self.extra_args: List[str] = ["-c", "1024", "-np", "2"]
        self.enable_context_conversion: bool = True
        self.enable_pred_rerank: bool = True
        self.min_yomi_len_conv: int = 2
        self.debounce_ms: int = 55
        self.timeout_ms: int = 450
        self.prefer_kana_dialect: bool = True
        self.api_key_auth: bool = True   # R-105: llama-server に API キーを付ける（設定の api_key_auth: false で無効）

        self._active_url: Optional[str] = None
        self._last_fail_ts: float = 0.0
        self._last_cfg_mtime: float = 0.0
        self._last_cfg_check: float = 0.0
        self._launched_proc: Optional[subprocess.Popen] = None
        self.last_latency_ms: float = 0.0

        self.reload_config(force=True)

    @property
    def active_url(self) -> Optional[str]:
        return self._active_url

    @property
    def is_connected(self) -> bool:
        return bool(self.enabled and self._active_url)

    def reload_config(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and (now - self._last_cfg_check) < 1.0:
            return
        self._last_cfg_check = now
        if not os.path.isfile(self.config_path):
            return
        try:
            mt = os.path.getmtime(self.config_path)
            if not force and mt == self._last_cfg_mtime:
                return
            self._last_cfg_mtime = mt
            with open(self.config_path, "r", encoding="utf-8") as f:
                d = json.load(f)
            if not isinstance(d, dict):
                return
            with self._lock:
                self.enabled = bool(d.get("enabled", True))
                self.auto_launch = bool(d.get("auto_launch", True))
                eps = d.get("endpoints")
                if isinstance(eps, list) and eps:
                    safe_eps = [str(u).rstrip("/") for u in eps if u and _is_loopback_url(str(u).rstrip("/"))]
                    if safe_eps:
                        self.endpoints = safe_eps
                self.launch_port = int(d.get("launch_port", 18080))
                self.server_exe = resolve_path(str(d.get("server_exe", self.server_exe)))
                self.model_path = resolve_path(str(d.get("model_path", self.model_path)))
                ea = d.get("extra_args")
                if isinstance(ea, list):
                    self.extra_args = _sanitize_extra_args([str(x) for x in ea])
                self.enable_context_conversion = bool(d.get("enable_context_conversion", True))
                self.enable_pred_rerank = bool(d.get("enable_pred_rerank", True))
                self.api_key_auth = bool(d.get("api_key_auth", True))
                self.min_yomi_len_conv = max(1, int(d.get("min_yomi_len_conv", 2)))
                self.debounce_ms = max(20, min(250, int(d.get("debounce_ms", 55))))
                self.timeout_ms = max(120, min(2000, int(d.get("timeout_ms", 450))))
                self.prefer_kana_dialect = bool(d.get("prefer_kana_dialect", True))
        except Exception:
            pass

    def save_enabled(self, enabled: bool) -> None:
        with self._lock:
            self.enabled = bool(enabled)
        try:
            d = {}
            if os.path.isfile(self.config_path):
                with open(self.config_path, "r", encoding="utf-8") as f:
                    d = json.load(f)
            d["enabled"] = bool(enabled)
            tmp = self.config_path + ".tmp"
            with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                json.dump(d, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.config_path)
            self._last_cfg_mtime = os.path.getmtime(self.config_path)
        except Exception:
            pass

    def _auth_headers(self, h: dict) -> dict:
        if getattr(self, "api_key_auth", False):
            k = llm_api_key()
            if k:
                h = dict(h)
                h["Authorization"] = "Bearer " + k
        return h

    def _check_health(self, base_url: str, timeout_sec: float = 0.35) -> bool:
        if not _is_loopback_url(base_url):
            return False
        try:
            # /health には不要な API キーを付けない
            req = urllib.request.Request(base_url + "/health", method="GET")
            with _LOCAL_OPENER.open(req, timeout=timeout_sec) as resp:
                if resp.status == 200:
                    body = resp.read().decode("utf-8", errors="ignore")
                    return '"status"' in body and "ok" in body.lower()   # v11: llama-server の応答だけを受け入れる
        except Exception:
            pass
        return False

    def probe_existing(self) -> Optional[str]:
        """設定済みエンドポイント (18080 / 8080 等) から稼働中の llama-server を自動検出"""
        for url in self.endpoints:
            if self._check_health(url):
                with self._lock:
                    self._active_url = url
                    self._last_fail_ts = 0.0
                return url
        return None

    def _pick(self, p: str) -> str:
        """app/models/<MODELS_SUBDIR>/<同じファイル名> があればそれ、なければ設定のパス（旧い場所）。"""
        if not p:
            return p
        c = os.path.join(BASE_DIR, "models", self.MODELS_SUBDIR, os.path.basename(p))
        return c if os.path.isfile(c) else p

    def launch_local_server(self, wait_sec: float = 3.5) -> Optional[str]:
        """手元の llama-server.exe + zenz-v3.2 GGUF をウィンドウ非表示で起動"""
        _exe, _mdl = self._pick(self.server_exe), self._pick(self.model_path)
        if not os.path.isfile(_exe) or not os.path.isfile(_mdl):
            # （R-149）神経モデルが見つからないときは、辞書だけで変換する（落ちない）。理由を残す。
            self.unavailable_reason = ("llama-server が見つからない" if not os.path.isfile(_exe)
                                       else "モデルのファイルが見つからない")
            return None
        target_url = f"http://127.0.0.1:{self.launch_port}"
        if self._check_health(target_url, timeout_sec=0.25):
            with self._lock:
                self._active_url = target_url
            return target_url

        cmd = [
            _exe,
            "-m", _mdl,
            "--host", "127.0.0.1",
            "--port", str(self.launch_port),
        ] + list(self.extra_args)
        # R-111: 鍵は、環境変数 LLAMA_API_KEY で渡す。鍵ファイルのパスを渡すと、Store 版 Python が見ている仮想の
        # %APPDATA% の場所は、llama-server（子プロセス）からは見えず、起動に失敗していた（2026-12-07 の再起動後に発覚）。
        env = None
        if self.api_key_auth:
            try:
                k = llm_api_key()
            except Exception:
                k = ""
            if not k:
                self.unavailable_reason = "API キーを用意できない"
                return None
            env = dict(os.environ)
            env["LLAMA_API_KEY"] = k

        try:
            cflags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
            cwd = os.path.dirname(_exe) or None
            self._launched_proc = subprocess.Popen(
                cmd,
                cwd=cwd,
                env=env,
                creationflags=cflags,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            deadline = time.monotonic() + wait_sec
            while time.monotonic() < deadline:
                time.sleep(0.15)
                if self._check_health(target_url, timeout_sec=0.25):
                    with self._lock:
                        self._active_url = target_url
                        self._last_fail_ts = 0.0
                    return target_url
        except Exception:
            pass
        return None

    def ensure_ready(self, allow_launch: bool = False) -> bool:
        self.reload_config()
        if not self.enabled:
            return False
        with self._lock:
            if self._active_url:
                return True
            if not allow_launch and (time.monotonic() - self._last_fail_ts) < self.FAIL_BACKOFF_SEC:
                return False

        found = self.probe_existing()
        if found:
            return True
        if allow_launch and self.auto_launch:
            launched = self.launch_local_server(wait_sec=3.0)
            if launched:
                return True
        with self._lock:
            self._last_fail_ts = time.monotonic()
        return False

    def shutdown_launched(self) -> None:
        proc = self._launched_proc
        self._launched_proc = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass

    def build_prompt(self, yomi_hira: str, left_ctx: str = "") -> str:
        ky = normalize_zenz_yomi(yomi_hira)
        lc = normalize_zenz_context(left_ctx, max_chars=48)
        if lc:
            return f"{MARK_LEFT}{lc}{MARK_YOMI}{ky}{MARK_OUT}"
        return f"{MARK_YOMI}{ky}{MARK_OUT}"

    # ---- 履歴の口（R-102）。Zenz は、履歴を持たない（何もしない）。nagamochi は、確定の列を文脈として流す ----
    supports_history = False

    def advance_commit(self, text: str, corrections=()) -> int:
        """確定（Enter・句点）を、履歴へ足す。足した記録の数を返す。"""
        return 0

    def rollback_context(self, n: int = 1) -> None:
        """直近 n 件の記録を取り消す（確定アンドゥ）。"""
        return None

    def _sanitize_output(self, raw_text: str, yomi_hira: str) -> str:
        if not raw_text:
            return ""
        s = RE_CTRL_PUA.sub("", raw_text).strip("\r\n")
        if not s:
            return ""
        if RE_BAD_GARBAGE.search(s) and not RE_BAD_GARBAGE.search(yomi_hira):
            return ""
        # 読みの長さに対して不自然に長すぎるハルシネーションを遮断
        ylen = max(1, len(yomi_hira))
        if len(s) > ylen * 2 + 4:
            return ""
        # 方言・口語終助詞の不要な漢字化を仮名へ保護
        if self.prefer_kana_dialect and yomi_hira:
            for suf in DIALECT_KANA_SUFFIXES:
                if yomi_hira.endswith(suf) and not s.endswith(suf) and len(yomi_hira) > len(suf):
                    # 末尾の漢字化が怪しい場合、語幹が一致する長さなら末尾だけ仮名優先
                    stem_y = yomi_hira[:-len(suf)]
                    if len(s) >= len(suf) and len(stem_y) >= 1:
                        # 末尾が漢字1〜2字に化けている場合のみ控えめに補正
                        tail_len = min(len(suf), len(s))
                        if re.search(r"[\u4E00-\u9FFF]", s[-tail_len:]):
                            # 語幹全体が崩れないときだけ適用（例: そう雀 → そうじゃん）
                            if s.startswith(stem_y):
                                s = stem_y + suf
        return s

    def _extract_probs_stats(self, data: dict) -> Tuple[float, float, str]:
        """
        llama-server の completion_probabilities から
        (最小1位確率 min_prob, 平均対数確率 avg_logprob, 先頭第2候補文字 alt_first_char) を抽出。
        旧ビルド (probs:[{tok_str, prob}]) と 新ビルド (top_logprobs:[{token, logprob}]) の両方に対応。
        """
        cp = data.get("completion_probabilities")
        if not isinstance(cp, list) or not cp:
            return (0.75, -0.30, "")

        min_p = 1.0
        lp_sum = 0.0
        lp_cnt = 0
        alt_first = ""

        for step_i, step in enumerate(cp):
            if not isinstance(step, dict):
                continue
            p1 = None
            lp1 = None
            alt_tok = ""

            if "probs" in step and isinstance(step["probs"], list) and step["probs"]:
                arr = step["probs"]
                p1 = float(arr[0].get("prob", 0.75))
                lp1 = math.log(max(1e-6, p1))
                if step_i == 0 and len(arr) >= 2:
                    alt_tok = str(arr[1].get("tok_str", ""))
            elif "top_logprobs" in step and isinstance(step["top_logprobs"], list) and step["top_logprobs"]:
                arr = step["top_logprobs"]
                lp1 = float(arr[0].get("logprob", -0.30))
                p1 = math.exp(max(-20.0, min(0.0, lp1)))
                if step_i == 0 and len(arr) >= 2:
                    alt_tok = str(arr[1].get("token", ""))
            elif "logprob" in step:
                lp1 = float(step.get("logprob", -0.30))
                p1 = math.exp(max(-20.0, min(0.0, lp1)))

            if p1 is not None:
                tok_s = str(step.get("content") or step.get("token") or "")
                # 停止トークン・制御トークンは迷い度計算から除外
                if tok_s and not RE_CTRL_PUA.search(tok_s):
                    min_p = min(min_p, p1)
                    lp_sum += lp1 if lp1 is not None else math.log(max(1e-6, p1))
                    lp_cnt += 1
            if step_i == 0 and alt_tok:
                alt_first = RE_CTRL_PUA.sub("", alt_tok).strip()

        avg_lp = (lp_sum / lp_cnt) if lp_cnt > 0 else -0.30
        return (max(0.01, min(0.999, min_p)), avg_lp, alt_first)

    @staticmethod
    def _slim_probs(data):
        """R-208: completion_probabilities を、(token, logprob, [(token, logprob)…]) の列に縮める（失敗は None）。"""
        try:
            out = []
            for t in (data.get("completion_probabilities") or []):
                out.append((str(t.get("token", "")), float(t.get("logprob", 0.0)),
                            [(str(z.get("token", "")), float(z.get("logprob", 0.0))) for z in (t.get("top_logprobs") or [])]))
            return out
        except Exception:
            return None

    def convert(
        self,
        yomi_hira: str,
        left_ctx: str = "",
        use_cache: bool = True,
        cache_only: bool = False,
        timeout_ms: Optional[int] = None,
    ) -> Optional[ZenzResult]:
        """
        zenz-v3.2 へ左文脈＋読みを投げて文脈最尤変換を取得する。
        cache_only=True のときは HTTP 通信を行わず LRU キャッシュだけ 0.01ms で引く（打鍵直後の即時利用用）。
        """
        self.reload_config()
        if not self.enabled:
            return None
        yh = kata_to_hira((yomi_hira or "").strip())
        if not yh or len(yh) > 160:   # v11: 読み全体を渡す（右の読みを効かせる）
            return None
        if re.search("[㐀-䶿一-鿿]", yh):
            return None   # 漢字を含む読みは、Zenz の入力の形式の外

        ctx_norm = normalize_zenz_context(left_ctx, max_chars=getattr(self, "max_ctx_chars", 48))
        cache_key = (ctx_norm, yh, getattr(self, "_hist_ver", 0))

        with self._lock:
            hit = self._cache.get(cache_key)
            if hit is not None:
                self._cache.move_to_end(cache_key)
                return ZenzResult(
                    text=hit.text,
                    min_prob=hit.min_prob,
                    avg_logprob=hit.avg_logprob,
                    neural_p_err=hit.neural_p_err,
                    alt_first_char=hit.alt_first_char,
                    latency_ms=0.0,
                    from_cache=True,
                    probs=hit.probs,
                )

        if cache_only:
            return None

        if not self.ensure_ready(allow_launch=False):
            return None

        url = self._active_url
        if not url:
            return None

        prompt = self.build_prompt(yh, ctx_norm)
        n_pred = min(256, max(8, len(yh) * 2 + 4))
        payload = json.dumps({
            "prompt": prompt,
            "n_predict": n_pred,
            "temperature": 0.0,
            "top_k": 1,
            "repeat_penalty": 1.0,
            "cache_prompt": True,
            "n_probs": 5,
            "stop": STOP_SEQS,
        }, ensure_ascii=False).encode("utf-8")

        t0 = time.perf_counter()
        try:
            req = urllib.request.Request(
                url + "/completion",
                data=payload,
                headers=self._auth_headers({"Content-Type": "application/json"}),
                method="POST",
            )
            with _LOCAL_OPENER.open(req, timeout=(timeout_ms or self.timeout_ms) / 1000.0) as resp:
                body = resp.read().decode("utf-8", errors="ignore")
            data = json.loads(body)
        except Exception as ex:
            if "timed out" in str(ex).lower() or isinstance(ex, TimeoutError):
                return None   # v11: 時間切れだけでは Zenz を止めない（接続できないときだけ止める）
            with self._lock:
                self._active_url = None
                self._last_fail_ts = time.monotonic()
            return None

        ms = (time.perf_counter() - t0) * 1000.0
        self.last_latency_ms = ms
        raw_content = str(data.get("content", ""))
        clean = self._sanitize_output(raw_content, yh)
        if not clean:
            return None

        # v11 出力の検査（モズッキー君に倣う）: 左文脈の末尾の繰り返し（反響）と、読みに無い絵文字は、採用しない
        if len(ctx_norm) >= 8 and ctx_norm[-8:] in clean:
            return None
        if _RE_EMOJI.search(clean) and not _RE_EMOJI.search(yh):
            return None

        min_p, avg_lp, alt_first = self._extract_probs_stats(data)
        p_err = max(0.0, min(0.95, (1.0 - min_p) * 1.05))
        res = ZenzResult(
            text=clean,
            min_prob=min_p,
            avg_logprob=avg_lp,
            neural_p_err=p_err,
            alt_first_char=alt_first,
            latency_ms=ms,
            from_cache=False,
            probs=self._slim_probs(data),
        )

        with self._lock:
            self._cache[cache_key] = res
            self._cache.move_to_end(cache_key)
            while len(self._cache) > self.CACHE_MAX:
                self._cache.popitem(last=False)
        return res

    def rerank_predictions(
        self,
        preds: list,
        left_ctx: str = "",
        zenz_live_text: str = "",
        cache_only: bool = False,
        max_queries: int = 2,
    ) -> Tuple[list, bool]:
        """
        予測候補リスト (List[PredCandidate]) を zenz-v3.2 の左文脈知識でリランキングする。
        戻り値: (再順位付け後リスト, 順位が変化したか)

        アルゴリズム (高速 1〜2 クエリ上限):
          1. 同音競合グループ (同じ full_yomi を持つ複数候補、例: 「かくしん」→ 革新/確信/核心) を優先検出し、
             左文脈付きで Zenzai に 1 回だけ問い合わせ。一致語に強力な文脈ブーストを与える！
          2. ライブ文脈変換結果 (zenz_live_text) と先頭一致する延長予測へ整合ブーストを与える。
          3. 上位候補の full_yomi について Zenzai の文脈一致・先頭分岐文字一致を評価し、
             左文脈に最も自然な 1 本を薄黒影字へ押し上げる。
        """
        if not self.enabled or not self.enable_pred_rerank or len(preds) < 2:
            return preds, False

        orig_order = [p.word for p in preds]
        top_slice = list(preds[:6])
        tail_slice = list(preds[6:])

        # ピン留め(固定)や計算結果は最優先を維持し、Zenzai でひっくり返さない
        if top_slice[0].source in ("固定", "計算", "右文脈"):
            return preds, False

        # 1) 同音競合グループ (同じ full_yomi が 2 件以上ある読み) を抽出
        yomi_groups: Dict[str, List[int]] = {}
        for idx, pc in enumerate(top_slice):
            fy = kata_to_hira(pc.full_yomi or "")
            if mora_len(fy) >= 3:
                yomi_groups.setdefault(fy, []).append(idx)

        homophone_yomis = [fy for fy, idxs in yomi_groups.items() if len(idxs) >= 2]
        # 問い合わせる読みを最大 max_queries 本に厳選（打鍵応答を守る）
        query_yomis: List[str] = []
        for fy in homophone_yomis:
            if fy not in query_yomis:
                query_yomis.append(fy)
            if len(query_yomis) >= max_queries:
                break
        if len(query_yomis) < max_queries:
            for pc in top_slice[:2]:
                fy = kata_to_hira(pc.full_yomi or "")
                if mora_len(fy) >= 4 and fy not in query_yomis:
                    query_yomis.append(fy)
                if len(query_yomis) >= max_queries:
                    break

        zenz_by_yomi: Dict[str, ZenzResult] = {}
        for fy in query_yomis:
            zr = self.convert(fy, left_ctx=left_ctx, cache_only=cache_only)
            if zr is not None:
                zenz_by_yomi[fy] = zr

        if not zenz_by_yomi and not zenz_live_text:
            return preds, False

        # 各候補へ Zenzai 文脈スコアを加算
        adjusted: List[Tuple[float, int, object]] = []
        for idx, pc in enumerate(top_slice):
            bonus = 0.0
            fy = kata_to_hira(pc.full_yomi or "")
            zr = zenz_by_yomi.get(fy)
            if zr is not None:
                if pc.word == zr.text:
                    # Zenzai が左文脈のもとで完全一致で選んだ本命語！
                    bonus += 1.65 + 0.45 * zr.min_prob
                    if not pc.description:
                        pc.description = "文脈"
                elif zr.text.startswith(pc.word) or pc.word.startswith(zr.text):
                    bonus += 0.55
                elif zr.alt_first_char and pc.word.startswith(zr.alt_first_char):
                    bonus += 0.25
                elif fy in homophone_yomis:
                    # 同じ読みの別語を Zenzai が明確に選んだ場合、外れた同音語を少し下げる
                    bonus -= 0.35 * zr.min_prob

            # ライブ変換の Zenzai 結果と整合する延長予測（例: 確率 -> 確率分布）を優遇
            if zenz_live_text and len(zenz_live_text) >= 2:
                if pc.full_commit.startswith(zenz_live_text) or pc.word.startswith(zenz_live_text):
                    bonus += 0.55

            adjusted.append((pc.gain + bonus, -idx, pc))

        adjusted.sort(key=lambda x: (x[0], x[1]), reverse=True)
        reranked = [item[2] for item in adjusted] + tail_slice
        changed = ([p.word for p in reranked] != orig_order)
        return reranked, changed


# ======================================================================
# nagamochi-v1（RWKV-7、azooKey）のクライアント（R-102、2026-12-06）。
# プロンプトの形式は Zenz と同じ（\uEE02 左文脈 \uEE00 カタカナの読み \uEE01）。違いは、手前に「履歴」の列を置くこと:
#   確定 = 表記 + EOS、訂正 = \uEE00 読み(カタカナ) \uEE01 表記 + EOS（azooKey の ZenzContext.appendHistory と同じ。EOS のトークン番号は 3）。
# 履歴は、文字数で上限を切り（古い順に捨てる）、データの置き場に保存する。RNN は、サーバーの側で、共通の前置きの状態を再利用する。
# ======================================================================
NAGAMOCHI_CONFIG_PATH = os.path.join(BASE_DIR, "chaski_nagamochi.json")


def _score_pair_unsupported(self, *a, **k):
    return None


ZenzClient.score_pair = _score_pair_unsupported   # R-216: nagamochi 以外は採点しない（None → 今までどおり採用）


class NagamochiClient(ZenzClient):
    supports_history = True
    MODELS_SUBDIR = "nagamochi"

    def __init__(self, config_path: str = NAGAMOCHI_CONFIG_PATH):
        self.max_ctx_chars = 100
        self.history_max_chars = 1500
        self.history_trim_target = 0   # 0: 自動（history_max_chars の 2/3）。従来どおりにするには history_trim_target>=上限 かつ history_keep_corr_chars=0
        self.history_keep_corr_chars = 250   # _trim 時に優先保持する訂正ペアの上限文字数（0 で無効）
        self.history_path: Optional[str] = None
        self._hist: List[Tuple[str, str]] = []   # (読み（訂正のときだけ。確定は空）, 表記)
        self._hist_ver = 0
        self._eos = 3
        super().__init__(config_path)
        self.endpoints = ["http://127.0.0.1:18090"]
        self.launch_port = 18090
        self.extra_args = ["-c", "8192", "-np", "1", "-t", "8", "-fa", "on"]
        self.reload_config(force=True)
        self._load_history()

    def reload_config(self, force: bool = False) -> None:
        super().reload_config(force)
        try:
            if os.path.isfile(self.config_path):
                with open(self.config_path, "r", encoding="utf-8") as f:
                    d = json.load(f)
                self.max_ctx_chars = max(0, min(400, int(d.get("max_ctx_chars", self.max_ctx_chars))))
                self.history_max_chars = max(0, min(6000, int(d.get("history_max_chars", self.history_max_chars))))
                self.history_trim_target = max(0, min(6000, int(d.get("history_trim_target", self.history_trim_target))))
                self.history_keep_corr_chars = max(0, min(2000, int(d.get("history_keep_corr_chars", self.history_keep_corr_chars))))
        except Exception:
            pass

    # ---- 履歴 ----
    def _hist_file(self) -> str:
        if self.history_path:
            return self.history_path
        try:
            import chaski_paths as _p
            return os.path.join(_p.data_dir(), "nagamochi_history.json")
        except Exception:
            return os.path.join(BASE_DIR, "nagamochi_history.json")

    def _load_history(self) -> None:
        try:
            with open(self._hist_file(), "r", encoding="utf-8") as f:
                d = json.load(f)
            self._hist = [(str(r), str(w)) for r, w in d.get("records", []) if w]
            self._trim()
        except FileNotFoundError:
            self._hist = []
        except Exception:
            self._hist = []
            try:
                from chaski_safe import preserve_unreadable
                self._save_blocked = not preserve_unreadable(self._hist_file())
            except Exception:
                self._save_blocked = True

    def _save_history(self) -> None:
        if getattr(self, "_save_blocked", False):
            return   # 読めなかった履歴の写しが残せていない: 上書きしない
        try:
            path = self._hist_file()
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                json.dump({"records": self._hist}, f, ensure_ascii=False)
            os.replace(tmp, path)
        except Exception:
            pass

    def _trim(self, added_count: int = 0) -> int:
        total = sum(len(w) + len(r) for r, w in self._hist)
        if total <= self.history_max_chars:
            return added_count
        if self.history_max_chars <= 0:
            self._hist.clear()
            return 0
        target = self.history_trim_target if self.history_trim_target > 0 else int(self.history_max_chars * 2 // 3)
        target = min(target, self.history_max_chars)
        keep_corr = min(self.history_keep_corr_chars, target)
        # 今回追加分（末尾 added_count 件）に印を付け、切り詰め後に残った件数を正確に返す
        split_at = max(0, len(self._hist) - added_count) if added_count > 0 else len(self._hist)
        tagged = [(idx >= split_at, r, w) for idx, (r, w) in enumerate(self._hist)]
        if keep_corr > 0:
            # 1. 同一読みの古い重複訂正ペアを落とす（新しい方を残す）
            seen_r = set()
            dedup = []
            for is_new, r, w in reversed(tagged):
                if r:
                    if r in seen_r:
                        continue
                    seen_r.add(r)
                dedup.append((is_new, r, w))
            dedup.reverse()
            tagged = dedup
            total = sum(len(w) + len(r) for _, r, w in tagged)
            # 2. 訂正ペア合計が keep_corr を超えていれば古い訂正ペアから落とす
            corr_total = sum(len(w) + len(r) for _, r, w in tagged if r)
            if corr_total > keep_corr:
                i = 0
                while i < len(tagged) and corr_total > keep_corr:
                    _, r, w = tagged[i]
                    if r:
                        tagged.pop(i)
                        ln = len(w) + len(r)
                        corr_total -= ln
                        total -= ln
                    else:
                        i += 1
            # 3. 全体が target を超えていれば、まず通常の確定文（r == ""）を古い方から落とす
            i = 0
            while i < len(tagged) and total > target:
                _, r, w = tagged[i]
                if not r:
                    tagged.pop(i)
                    total -= len(w)
                else:
                    i += 1
        # 4. それでも target を超えていれば先頭から落とす
        while tagged and total > target:
            _, r, w = tagged.pop(0)
            total -= len(w) + len(r)
        self._hist = [(r, w) for _, r, w in tagged]
        return sum(1 for is_new, _, _ in tagged if is_new)

    @staticmethod
    def _valid(t: str) -> bool:
        return bool(t) and not RE_CTRL_PUA.search(t) and not is_sensitive_context(t) and len(t) <= 400

    def advance_commit(self, text: str, corrections=()) -> int:
        n = 0
        with self._lock:
            for y, w in corrections:
                y2 = kata_to_hira(y or "")
                if self._valid(y2) and self._valid(w) and y2 != w and re.search("[\u4E00-\u9FFF]", w):
                    self._hist.append((hira_to_kata(y2), w)); n += 1
            if self._valid(text):
                self._hist.append(("", text)); n += 1
            if n:
                n = self._trim(added_count=n); self._hist_ver += 1; self._cache.clear()
        if n:
            self._save_history()
        return n

    def rollback_context(self, n: int = 1) -> None:
        if n <= 0:
            return
        with self._lock:
            del self._hist[-n:]
            self._hist_ver += 1
            self._cache.clear()
        self._save_history()

    def clear_history(self) -> None:
        with self._lock:
            self._hist = []; self._hist_ver += 1; self._cache.clear()
        self._save_history()

    # ---- プロンプト（トークンの列。文字列と EOS の番号を混ぜた配列。llama-server が受け付ける形） ----
    def build_prompt(self, yomi_hira: str, left_ctx: str = "") -> list:
        ky = normalize_zenz_yomi(yomi_hira)
        lc = normalize_zenz_context(left_ctx, max_chars=self.max_ctx_chars)
        q = (f"{MARK_LEFT}{lc}" if lc else "") + f"{MARK_YOMI}{ky}{MARK_OUT}"
        parts: list = []
        with self._lock:
            recs = list(self._hist)
        for r, w in recs:
            parts.append((f"{MARK_YOMI}{r}{MARK_OUT}{w}") if r else w)
            parts.append(self._eos)
        parts.append(q)
        return parts


    # R-216: 2つの表記を、nagamochi の字ごとの確率で比べる（採点）。
    #   cand_probs: 生成のときの確率（ZenzResult.probs）。cand が生成した文そのもので、1字1トークンなら、問い合わせずに使い回す。
    #   shown だけ、分岐点から後ろを、字ごとに問い合わせて採る（n_predict=1・上位8・cache_prompt）。
    #   戻り値: (shown の点, cand の点, 問い合わせの回数, 使い回したか) か、None（失敗・中断・時間切れ。呼び出し側は表示を動かさない）
    def score_pair(self, yomi_hira, left_ctx, shown, cand, cand_probs=None, cand_is_generated=False,
                   abort=None, budget_ms=1500, per_ms=600):
        import math
        yh = kata_to_hira((yomi_hira or "").strip())
        if not yh or not shown or not cand or shown == cand:
            return None
        if not self.ensure_ready(allow_launch=False):
            return None
        url = self._active_url
        if not url:
            return None
        ctx_norm = normalize_zenz_context(left_ctx, max_chars=getattr(self, "max_ctx_chars", 48))
        prompt = self.build_prompt(yh, ctx_norm)
        div = 0
        while div < len(shown) and div < len(cand) and shown[div] == cand[div]:
            div += 1
        t_start = time.perf_counter()
        nq = [0]
        memo = {}

        def lse(xs):
            m = max(xs)
            return m + math.log(sum(math.exp(x - m) for x in xs))

        def tops(prefix):
            if prefix in memo:
                return memo[prefix]
            if abort is not None and abort():
                raise _ScoreAbort()
            left = budget_ms - (time.perf_counter() - t_start) * 1000.0
            if left <= 20:
                raise _ScoreFail()
            nq[0] += 1
            body = json.dumps({
                "prompt": prompt[:-1] + [prompt[-1] + prefix], "n_predict": 1, "temperature": 0.0, "top_k": 1,
                "cache_prompt": True, "n_probs": 8,
            }, ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(url + "/completion", data=body,
                                         headers=self._auth_headers({"Content-Type": "application/json"}), method="POST")
            with _LOCAL_OPENER.open(req, timeout=min(per_ms, left) / 1000.0) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            if isinstance(data, list):
                data = data[0] if data else {}
            cp = (data.get("completion_probabilities") or [{}])[0]
            memo[prefix] = [(str(t.get("token", "")), float(t.get("logprob", -99.0))) for t in (cp.get("top_logprobs") or [])]
            return memo[prefix]

        def score(text):
            tot = 0.0
            for i in range(div, len(text)):
                xs = [lp for tk, lp in tops(text[:i]) if tk[:1] == text[i]]
                tot += lse(xs) if xs else -12.0
            xs = [lp for tk, lp in tops(text) if tk == ""]
            return tot + (lse(xs) if xs else -12.0)

        try:
            s_shown = score(shown)
            reused = False
            s_cand = None
            if cand_is_generated and cand_probs and len(cand_probs) >= len(cand) and all(len(t[0]) <= 1 for t in cand_probs[:len(cand)]):
                s_cand = sum(t[1] for t in cand_probs[div:len(cand)])
                if len(cand_probs) > len(cand) and cand_probs[len(cand)][0] == "":
                    s_cand += cand_probs[len(cand)][1]
                else:
                    s_cand = None   # 終わりの確率が無いときは、使い回さず、問い合わせる
            if s_cand is not None:
                reused = True
            else:
                s_cand = score(cand)
            return s_shown, s_cand, nq[0], reused
        except (_ScoreAbort, _ScoreFail):
            return None
        except Exception:
            return None


class _ScoreAbort(Exception):
    pass


class _ScoreFail(Exception):
    pass


class FailoverClient:
    """nagamochi を先に、つながらなければ Zenz に切り替える（設定 neural_backend = "nagamochi_zenz"）。ほかの属性は、いま使っている側へ渡す。"""
    def __init__(self, primary: "ZenzClient", secondary: "ZenzClient", on_demand: bool = True):
        self.__dict__["primary"] = primary
        self.__dict__["secondary"] = secondary
        self.__dict__["on_demand"] = bool(on_demand)   # 2026-12-14: Zenz は、nagamochi が使えないときだけ起動する（常駐させない）
        self.__dict__["_wake_busy"] = False
        self.__dict__["_wake_ts"] = 0.0

    def _wake_secondary(self) -> None:
        """nagamochi が使えないとき、背景で Zenz を起動する（1回の起動の試みが終わるまで、重ねない。失敗後は30秒あける）。"""
        d = self.__dict__
        if not d["on_demand"] or d["_wake_busy"] or (time.monotonic() - d["_wake_ts"]) < 30.0:
            return
        sec = d["secondary"]
        if sec.is_connected:
            return
        d["_wake_busy"] = True

        def _run():
            try:
                sec.ensure_ready(allow_launch=True)
            except Exception:
                pass
            finally:
                d["_wake_ts"] = time.monotonic()
                d["_wake_busy"] = False
        threading.Thread(target=_run, daemon=True).start()

    def _cur(self):
        p = self.__dict__["primary"]
        if p.enabled and (p.is_connected or p.ensure_ready(allow_launch=False)):
            return p
        self._wake_secondary()
        return self.__dict__["secondary"]

    def ensure_ready(self, allow_launch=False):
        """起動の指示（allow_launch）は、nagamochi 側（primary）へ渡す。つながらなければ、Zenz 側（secondary）で起動する。
        （2026-12-07 に直した。旧い版は、_cur() が常に secondary を選び、nagamochi のサーバーが自動起動されなかった）"""
        p = self.__dict__["primary"]
        if p.enabled and p.ensure_ready(allow_launch=allow_launch):
            # 控えの Zenz: 常駐させない（on_demand）。すでに動いていれば見つけて使えるようにするだけで、起動はしない。
            self.__dict__["secondary"].ensure_ready(allow_launch=(allow_launch and not self.__dict__["on_demand"]))
            return True
        return self.__dict__["secondary"].ensure_ready(allow_launch=allow_launch)

    def __getattr__(self, name):
        return getattr(self._cur(), name)

    def __setattr__(self, name, value):
        setattr(self._cur(), name, value)

    def advance_commit(self, text, corrections=()):
        return self.__dict__["primary"].advance_commit(text, corrections)

    def rollback_context(self, n=1):
        return self.__dict__["primary"].rollback_context(n)

    def shutdown_launched(self):
        for c in (self.__dict__["primary"], self.__dict__["secondary"]):
            c.shutdown_launched()


def make_neural_client(backend: str = "zenz", on_demand: bool = True):
    """設定 neural_backend: "zenz"（既定）／"nagamochi"／"nagamochi_zenz"（nagamochi が使えないとき Zenz）。"""
    b = (backend or "zenz").strip().lower()
    if b == "nagamochi":
        return NagamochiClient()
    if b == "nagamochi_zenz":
        return FailoverClient(NagamochiClient(), ZenzClient(), on_demand=on_demand)
    return ZenzClient()
