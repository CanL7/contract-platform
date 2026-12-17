"""合同风险审查：检索入口。

这一层只做一件事：把待审合同文本送进清洗版知识库，返回
[{source, content}] 形式的「已检索资料」，供合并组-2 注入审查上下文。

约定（和合并组-2 对齐，勿改函数签名与返回结构）：
- 函数名 / 参数 / 返回值固定：retrieve_review_context(contract_text) -> list[dict]
- 本文件由合并组-1 负责，审查/对话接口在别的模块，互不覆盖。
"""

from __future__ import annotations

from typing import Any

from . import knowledge_base


def retrieve_review_context(contract_text: str, top_k: int = 6, **kwargs: Any) -> list[dict[str, str]]:
    """返回 [{source, content}]，供审查上下文当作「已检索资料」注入。

    - contract_text：待审合同正文（或当前要审查的段落）。
    - top_k：最多返回几条片段。
    - kwargs.kinds：可选，限定只检索 core / template / case。
    知识库不存在或未命中时返回 []，由上层自行决定是否提示用户。
    """
    kinds = kwargs.get("kinds")
    return knowledge_base.retrieve(contract_text, top_k=top_k, kinds=kinds)
