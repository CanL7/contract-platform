"""模型客户端：直连 OpenAI 兼容接口。"""

from __future__ import annotations

from langchain_openai import ChatOpenAI

from .config import ModelChoice


def build_llm(choice: ModelChoice, max_tokens: int) -> ChatOpenAI:
    extra_body = {"reasoning_effort": "none"} if choice.provider_name == "ollama" else None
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
