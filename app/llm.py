"""模型客户端：直连 OpenAI 兼容接口。"""

from __future__ import annotations

import re

from langchain_openai import ChatOpenAI

from .config import ModelChoice

# Ollama 的 OpenAI 兼容层支持通过 extra_body 透传原生参数。
# Qwen3 默认会输出 <think> 推理片段，既浪费上下文又易截断抽取结果，这里一并关闭并放宽上下文。
_OLLAMA_NUM_CTX = 8192

_THINK_TAG = re.compile(r"<think>.*?</think>", re.DOTALL)


def strip_thinking(text: str) -> str:
    """剥掉 Qwen3 可能输出的 <think>...</think> 推理片段，避免污染结构化 JSON。"""
    return _THINK_TAG.sub("", text or "").strip()


def build_llm(choice: ModelChoice, max_tokens: int) -> ChatOpenAI:
    is_ollama = choice.provider_name == "ollama"
    # Ollama：关闭 thinking 干扰并放宽上下文；云端渠道保持默认。
    extra_body = {"think": False, "num_ctx": _OLLAMA_NUM_CTX} if is_ollama else None
    return ChatOpenAI(
        base_url=choice.provider["baseUrl"],
        api_key=choice.api_key or "local",
        model=choice.upstream,
        temperature=0,
        max_tokens=max_tokens,
        timeout=240,
        max_retries=1,
        extra_body=extra_body,
    )
