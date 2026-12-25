"""模型客户端：直连 OpenAI 兼容接口，带可配置的指数退避重试。"""

from __future__ import annotations

import logging
import time
from typing import Any

from langchain_core.messages import BaseMessage
from langchain_core.outputs import ChatResult
from langchain_openai import ChatOpenAI
from openai import APIConnectionError, APIStatusError, APITimeoutError
from pydantic import PrivateAttr

from .config import ModelChoice, retry_policy

logger = logging.getLogger(__name__)

_RETRYABLE_STATUS = {408, 409, 429, 500, 502, 503, 504}
_RETRYABLE_HINTS = ("429", "rate limit", "timeout", "timed out", "temporarily unavailable", "connection")


def is_retryable_error(exc: BaseException) -> bool:
    """区分可重试（限流/5xx/超时/连接抖动）与不可重试（鉴权/参数/模型不存在）错误。"""
    if isinstance(exc, (TimeoutError, ConnectionError, APITimeoutError, APIConnectionError)):
        return True
    status = getattr(exc, "status_code", None)
    if isinstance(exc, APIStatusError):
        # 4xx 除 408/409/429 外均为请求本身问题，重试无意义
        return int(status) in _RETRYABLE_STATUS if status is not None else False
    if status is not None:
        try:
            return int(status) in _RETRYABLE_STATUS
        except (TypeError, ValueError):
            pass
    text = str(exc).lower()
    if any(code in text for code in ("400", "401", "403", "404", "422")):
        return False
    return any(hint in text for hint in _RETRYABLE_HINTS)


class RetryingChatOpenAI(ChatOpenAI):
    """ChatOpenAI 子类：在请求层做指数退避重试并记录每次尝试日志。"""

    _retry_max: int = PrivateAttr(default=0)
    _retry_base_seconds: float = PrivateAttr(default=1.0)
    _retry_max_seconds: float = PrivateAttr(default=20.0)
    _retry_provider: str = PrivateAttr(default="")
    _retry_sleep: Any = PrivateAttr(default=time.sleep)

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        attempts = self._retry_max + 1
        for attempt in range(1, attempts + 1):
            logger.info("模型调用尝试 %d/%d：model=%s provider=%s",
                        attempt, attempts, self.model_name, self._retry_provider)
            try:
                return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)
            except Exception as exc:  # noqa: BLE001 - 需按错误类型决定是否重试
                if attempt >= attempts or not is_retryable_error(exc):
                    logger.error("模型调用失败（不再重试）：model=%s attempt=%d/%d %s: %s",
                                 self.model_name, attempt, attempts, type(exc).__name__, str(exc)[:200])
                    raise
                delay = min(self._retry_base_seconds * (2 ** (attempt - 1)), self._retry_max_seconds)
                logger.warning("模型调用失败（可重试）：model=%s attempt=%d/%d %s，%.2fs 后重试",
                               self.model_name, attempt, attempts, type(exc).__name__, delay)
                self._retry_sleep(delay)
        raise RuntimeError("unreachable")  # pragma: no cover


def build_llm(choice: ModelChoice, max_tokens: int) -> RetryingChatOpenAI:
    policy = retry_policy()
    extra_body = {"reasoning_effort": "none"} if choice.provider_name == "ollama" else None
    client = RetryingChatOpenAI(
        base_url=choice.provider["baseUrl"],
        api_key=choice.api_key or "local",
        model=choice.upstream,
        temperature=0,
        max_tokens=max_tokens,
        timeout=policy["timeout"],
        # 关闭 SDK 内置重试，统一由 RetryingChatOpenAI 控制退避与日志
        max_retries=0,
        extra_body=extra_body,
    )
    client._retry_max = policy["max_retries"]
    client._retry_base_seconds = policy["base_seconds"]
    client._retry_max_seconds = policy["max_seconds"]
    client._retry_provider = choice.provider_name
    return client
