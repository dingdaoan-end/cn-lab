"""
brain_api.py — AI 大脑（GLM API 接入）+ 本地语音播报 + 成员 6 指数退避与熔断降级

视觉问答：抓拍帧 -> GLM-4V-Flash 多模态 API -> 结果文本
语音播报：pyttsx3 本地 TTS（Windows SAPI5，离线免费）

成员 6 增强：
  1. 带全抖动（Full Jitter）的指数退避重试（针对 HTTP 429 / 1113 / 503 / 超时）；
  2. 三态熔断器（CLOSED -> OPEN -> HALF_OPEN），连续故障超阈值自动短路降级至本地安全提示，
     避免拥塞雪崩阻塞 AR 主控线程；
  3. 支持自定义 REST 端点（如 S2 本地可控 Mock GLM 429 节点）用于可复现实验测试。
"""

from __future__ import annotations

import base64
import random
import threading
import time

import cv2

import config

_client = None
_speak_lock = threading.Lock()


class CloudRateLimitError(RuntimeError):
    """Raised on HTTP 429 / GLM error 1113 rate-limit responses."""


class CloudUnavailableError(RuntimeError):
    """Raised on 5xx / timeout / connection failures."""


class CircuitBreaker:
    """Three-state circuit breaker: CLOSED -> OPEN -> HALF_OPEN."""

    CLOSED = "CLOSED"
    OPEN = "OPEN"
    HALF_OPEN = "HALF_OPEN"

    def __init__(self, failure_threshold: int = 3, recovery_timeout_s: float = 5.0):
        self.failure_threshold = max(1, int(failure_threshold))
        self.recovery_timeout_s = float(recovery_timeout_s)
        self._lock = threading.Lock()
        self.state = self.CLOSED
        self.consecutive_failures = 0
        self.opened_at = 0.0
        self.total_trips = 0
        self.short_circuited = 0
        self.transitions: list[dict] = []

    def _set_state_locked(self, new_state: str, now: float) -> None:
        if new_state != self.state:
            self.transitions.append({"t": now, "from": self.state, "to": new_state})
            self.state = new_state

    def allow_request(self, now: float | None = None) -> bool:
        now = time.perf_counter() if now is None else now
        with self._lock:
            if self.state == self.CLOSED:
                return True
            if self.state == self.OPEN:
                if (now - self.opened_at) >= self.recovery_timeout_s:
                    self._set_state_locked(self.HALF_OPEN, now)
                    return True
                self.short_circuited += 1
                return False
            # HALF_OPEN allows a single probe
            return True

    def record_success(self, now: float | None = None) -> None:
        now = time.perf_counter() if now is None else now
        with self._lock:
            self.consecutive_failures = 0
            self._set_state_locked(self.CLOSED, now)

    def record_failure(self, now: float | None = None) -> None:
        now = time.perf_counter() if now is None else now
        with self._lock:
            self.consecutive_failures += 1
            if self.state == self.HALF_OPEN or self.consecutive_failures >= self.failure_threshold:
                self.opened_at = now
                self.total_trips += 1
                self._set_state_locked(self.OPEN, now)

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "state": self.state,
                "consecutive_failures": self.consecutive_failures,
                "total_trips": self.total_trips,
                "short_circuited": self.short_circuited,
                "transitions": list(self.transitions),
            }


def is_retryable_error(exc: Exception) -> bool:
    if isinstance(exc, (CloudRateLimitError, CloudUnavailableError, TimeoutError)):
        return True
    s = str(exc)
    return any(tok in s for tok in ("429", "1113", "503", "502", "504", "timeout", "timed out"))


def call_with_resilience(
    fn,
    *,
    fallback_fn=None,
    breaker: CircuitBreaker | None = None,
    max_retries: int = 3,
    base_delay_s: float = 0.2,
    max_delay_s: float = 3.2,
    degraded_value="[本地降级] 云端限流熔断中，已切换离线安全提示",
    rng: random.Random | None = None,
    sleep_fn=time.sleep,
) -> dict:
    """Execute a cloud transaction with exponential backoff + jitter + circuit breaker.

    Returns a structured dict:
      {"ok", "result", "degraded", "used_fallback", "attempts", "backoff_s", "latency_s", "error", "breaker_state"}
    """
    t0 = time.perf_counter()
    rand = rng or random.Random()
    if breaker is not None and not breaker.allow_request():
        return {
            "ok": False,
            "result": degraded_value,
            "degraded": True,
            "used_fallback": False,
            "attempts": 0,
            "backoff_s": 0.0,
            "latency_s": time.perf_counter() - t0,
            "error": "circuit_open",
            "breaker_state": breaker.state,
        }

    total_backoff = 0.0
    last_err = None
    attempts = 0
    for attempt in range(max_retries + 1):
        attempts += 1
        try:
            val = fn()
            if breaker is not None:
                breaker.record_success()
            return {
                "ok": True,
                "result": val,
                "degraded": False,
                "used_fallback": False,
                "attempts": attempts,
                "backoff_s": total_backoff,
                "latency_s": time.perf_counter() - t0,
                "error": None,
                "breaker_state": breaker.state if breaker else None,
            }
        except Exception as exc:
            last_err = exc
            s = str(exc)
            # On 429 / 1113 rate limit, try fallback model once before exhausting retries
            if fallback_fn is not None and ("429" in s or "1113" in s or isinstance(exc, CloudRateLimitError)):
                try:
                    val = fallback_fn()
                    if breaker is not None:
                        breaker.record_success()
                    return {
                        "ok": True,
                        "result": val,
                        "degraded": False,
                        "used_fallback": True,
                        "attempts": attempts,
                        "backoff_s": total_backoff,
                        "latency_s": time.perf_counter() - t0,
                        "error": None,
                        "breaker_state": breaker.state if breaker else None,
                    }
                except Exception as fb_exc:
                    last_err = fb_exc

            if attempt < max_retries and is_retryable_error(last_err):
                cap = min(max_delay_s, base_delay_s * (2 ** attempt))
                delay = rand.uniform(cap * 0.5, cap)
                total_backoff += delay
                sleep_fn(delay)
                continue
            break

    if breaker is not None:
        breaker.record_failure()
    return {
        "ok": False,
        "result": degraded_value,
        "degraded": True,
        "used_fallback": False,
        "attempts": attempts,
        "backoff_s": total_backoff,
        "latency_s": time.perf_counter() - t0,
        "error": str(last_err),
        "breaker_state": breaker.state if breaker else None,
    }


default_breaker = CircuitBreaker(failure_threshold=3, recovery_timeout_s=5.0)


def get_client():
    """懒加载智谱客户端；Key 未配置时给出明确提示。"""
    global _client
    if _client is None:
        if not config.API_KEY or "填入" in config.API_KEY:
            raise SystemExit("请先在 config.py 填入 API Key，或设置环境变量 ZHIPU_API_KEY")
        from zhipuai import ZhipuAI
        _client = ZhipuAI(api_key=config.API_KEY)
    return _client


def chat_complete(messages, breaker: CircuitBreaker | None = None):
    """文本对话统一入口：主力 TEXT_MODEL → 429/1113 自动回退 + 指数退避 + 熔断保护。"""
    client = get_client()
    outcome = call_with_resilience(
        lambda: client.chat.completions.create(model=config.TEXT_MODEL, messages=messages),
        fallback_fn=lambda: client.chat.completions.create(model=config.TEXT_FALLBACK, messages=messages),
        breaker=breaker or default_breaker,
    )
    if not outcome["ok"]:
        raise CloudUnavailableError(outcome["error"] or "chat_complete failed")
    return outcome["result"]


def ask_vision_http(
    endpoint_url: str,
    frame_bgr,
    question: str = "用一句简短中文说明画面里有什么",
    *,
    model: str = config.VISION_MODEL,
    fallback_model: str = config.TEXT_FALLBACK,
    timeout_s: float = 2.0,
    breaker: CircuitBreaker | None = None,
    max_retries: int = 3,
    base_delay_s: float = 0.08,
    max_delay_s: float = 0.8,
) -> dict:
    """Call a REST/Mock GLM endpoint (such as S2 testbed node) with backoff + circuit breaker."""
    import requests

    ok, buf = cv2.imencode(".jpg", frame_bgr, [cv2.IMWRITE_JPEG_QUALITY, 80])
    if not ok:
        return {"ok": False, "result": "图像编码失败", "degraded": True, "attempts": 0}
    b64 = base64.b64encode(buf.tobytes()).decode()

    def _post(m: str):
        resp = requests.post(
            endpoint_url,
            json={"model": m, "question": question, "image_b64_len": len(b64)},
            timeout=timeout_s,
        )
        if resp.status_code == 429:
            raise CloudRateLimitError(f"HTTP 429 rate limit ({m})")
        if resp.status_code >= 500:
            raise CloudUnavailableError(f"HTTP {resp.status_code} ({m})")
        resp.raise_for_status()
        payload = resp.json()
        return payload.get("answer", "")

    return call_with_resilience(
        lambda: _post(model),
        fallback_fn=(lambda: _post(fallback_model)) if fallback_model else None,
        breaker=breaker or default_breaker,
        max_retries=max_retries,
        base_delay_s=base_delay_s,
        max_delay_s=max_delay_s,
    )


def ask_vision(frame_bgr, question="用一句简短中文说明画面里有什么"):
    """把一帧 BGR 图发给 GLM 视觉模型，返回回答文本。"""
    ok, buf = cv2.imencode(".jpg", frame_bgr,
                           [cv2.IMWRITE_JPEG_QUALITY, 80])
    if not ok:
        return "图像编码失败"
    b64 = base64.b64encode(buf.tobytes()).decode()

    def _call():
        resp = get_client().chat.completions.create(
            model=config.VISION_MODEL,
            messages=[{
                "role": "user",
                "content": [
                    {"type": "image_url",
                     "image_url": {"url": "data:image/jpeg;base64," + b64}},
                    {"type": "text", "text": question},
                ],
            }],
        )
        return resp.choices[0].message.content.strip()

    outcome = call_with_resilience(_call, breaker=default_breaker)
    return outcome["result"]


def speak(text):
    """本地 TTS 播报（后台线程，避免阻塞图传）。"""
    def _run():
        with _speak_lock:  # 防止多句话重叠
            try:
                import pyttsx3
                engine = pyttsx3.init()
                engine.setProperty("rate", config.TTS_RATE)
                engine.say(text)
                engine.runAndWait()
                engine.stop()
            except Exception as e:
                print("[TTS 失败]", e)
    threading.Thread(target=_run, daemon=True).start()
