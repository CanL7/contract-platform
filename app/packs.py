"""场景包（Domain Pack）加载与契约定义：冻结 PackConfig 与 CheckResult。"""

from __future__ import annotations

import json
import logging
import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from .config import BASE
from .errors import PlatformError

logger = logging.getLogger(__name__)
DEFAULT_PACK_ID = "contract"


def packs_dir() -> Path:
    return Path(os.environ.get("PLATFORM_PACKS_DIR") or (BASE / "packs")).resolve()


class FieldSpec(BaseModel):
    key: str
    label: str
    hint: str = ""
    multi: bool = False
    generic: bool = False
    keywords: list[str] = Field(default_factory=list)


class TemplateSpec(BaseModel):
    id: str
    name: str
    fields: list[FieldSpec]


class ExtractPromptSpec(BaseModel):
    role: str
    docLabel: str = "文档"
    baselineRules: list[str] = Field(default_factory=list)


class CheckRuleSpec(BaseModel):
    id: str
    title: str
    kind: Literal["deterministic", "llm"]
    severity: Literal["high", "medium", "low"] = "medium"
    config: dict[str, Any] = Field(default_factory=dict)
    prompt: str = ""
    keywords: list[str] = Field(default_factory=list)
    useKb: bool = False


class ReviewSpec(BaseModel):
    enabled: bool = True
    perspectiveLabel: str = "审查立场"
    stances: list[str] = Field(default_factory=list)
    defaultQuestion: str = "请对这份文档做整体合规与风险审查，指出主要问题并给出修改建议。"
    systemPromptFile: str | None = None


class ScopeSpec(BaseModel):
    key: str
    label: str


class ExtractRuleSeed(BaseModel):
    title: str
    content: str
    fields: list[str] = Field(default_factory=list)


class ChunkingSpec(BaseModel):
    separators: list[str] = Field(
        default_factory=lambda: ["\n\n", "\n# ", "\n", "。", "；", "！", "？", "，", ""]
    )


class KBSourceSpec(BaseModel):
    dir: str
    kind: str = "core"
    weight: float = 0.0


class KBSpec(BaseModel):
    root: str
    sources: list[KBSourceSpec] = Field(default_factory=list)
    categoryHints: dict[str, list[str]] = Field(default_factory=dict)


class UISpec(BaseModel):
    brandTitle: str = "文档智能核查台"
    brandSubtitle: str = "卷宗工作台"
    docNoun: str = "文档"
    uploadLabel: str = "批量上传文档"


class PackConfig(BaseModel):
    id: str
    name: str
    version: str = "1.0.0"
    description: str = ""
    defaultTemplate: TemplateSpec
    extractPrompt: ExtractPromptSpec
    checkRules: list[CheckRuleSpec] = Field(default_factory=list)
    review: ReviewSpec = Field(default_factory=ReviewSpec)
    scopes: list[ScopeSpec] = Field(default_factory=lambda: [ScopeSpec(key="general", label="通用")])
    defaultExtractRules: list[ExtractRuleSeed] = Field(default_factory=list)
    chunking: ChunkingSpec = Field(default_factory=ChunkingSpec)
    knowledgeBase: KBSpec | None = None
    ui: UISpec = Field(default_factory=UISpec)


class EvidenceRef(BaseModel):
    quote: str = ""
    page: int | None = None
    offsetStart: int | None = None
    offsetEnd: int | None = None
    verified: bool = False


class CheckResult(BaseModel):
    """统一核查清单项契约（确定性校验与 LLM 核查共用，前后端与评测对齐此结构）。"""

    id: str = ""
    ruleId: str | None = None
    ruleTitle: str
    kind: Literal["deterministic", "llm"]
    status: Literal["pass", "warn", "fail", "missing", "unsure", "skip", "error"]
    severity: Literal["high", "medium", "low"] = "medium"
    message: str
    suggestion: str = ""
    evidence: EvidenceRef = Field(default_factory=EvidenceRef)
    kbSources: list[dict[str, str]] = Field(default_factory=list)
    meta: dict[str, Any] = Field(default_factory=dict)


def _packs_fingerprint(root: Path) -> tuple[tuple[str, int], ...]:
    if not root.is_dir():
        return ()
    entries: list[tuple[str, int]] = []
    for child in sorted(root.iterdir()):
        manifest = child / "pack.json"
        if child.is_dir() and manifest.is_file():
            try:
                entries.append((child.name, manifest.stat().st_mtime_ns))
            except OSError:
                continue
    return tuple(entries)


@lru_cache(maxsize=8)
def _load_packs_cached(
    root_str: str, _fingerprint: tuple[tuple[str, int], ...]
) -> tuple[dict[str, PackConfig], dict[str, str]]:
    root = Path(root_str)
    loaded: dict[str, PackConfig] = {}
    errors: dict[str, str] = {}
    if not root.is_dir():
        return loaded, errors
    for child in sorted(root.iterdir()):
        manifest = child / "pack.json"
        if not child.is_dir() or not manifest.is_file():
            continue
        try:
            raw = json.loads(manifest.read_text("utf-8"))
            pack = PackConfig.model_validate(raw)
        except Exception as exc:  # noqa: BLE001 - 单个坏包降级跳过，绝不拖垮 /api/health 与其余好包
            logger.warning("场景包「%s」配置无效，已跳过：%s", child.name, exc)
            errors[child.name] = str(exc)
            continue
        loaded[pack.id] = pack
    return loaded, errors


def _loaded_packs_and_errors() -> tuple[dict[str, PackConfig], dict[str, str]]:
    root = packs_dir()
    return _load_packs_cached(str(root), _packs_fingerprint(root))


def reload_packs() -> None:
    _load_packs_cached.cache_clear()


def pack_errors() -> dict[str, str]:
    _, errors = _loaded_packs_and_errors()
    return dict(errors)


def list_packs() -> list[PackConfig]:
    loaded, _ = _loaded_packs_and_errors()
    packs = list(loaded.values())
    packs.sort(key=lambda item: (0 if item.id == DEFAULT_PACK_ID else 1, item.id))
    return packs


def get_pack(pack_id: str | None = None) -> PackConfig:
    target = (pack_id or DEFAULT_PACK_ID).strip() or DEFAULT_PACK_ID
    loaded, errors = _loaded_packs_and_errors()
    pack = loaded.get(target)
    if pack:
        return pack
    if target in errors:
        raise PlatformError(500, "pack_invalid", f"场景包「{target}」配置无效：{errors[target]}")
    raise PlatformError(404, "pack_not_found", f"场景包「{target}」不存在")


def pack_summary(pack: PackConfig) -> dict[str, Any]:
    return {
        "id": pack.id,
        "name": pack.name,
        "version": pack.version,
        "description": pack.description,
        "defaultTemplateId": pack.defaultTemplate.id,
        "fieldCount": len(pack.defaultTemplate.fields),
        "checkRuleCount": len(pack.checkRules),
        "stances": list(pack.review.stances),
        "perspectiveLabel": pack.review.perspectiveLabel,
        "hasKnowledgeBase": pack.knowledgeBase is not None,
        "ui": pack.ui.model_dump(),
    }


def pack_detail(pack: PackConfig) -> dict[str, Any]:
    return pack.model_dump()
