"""配置、模型解析与密钥来源。"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from .errors import PlatformError

BASE = Path(__file__).resolve().parent.parent
DATA_DIR = BASE / "data"
UPLOAD_DIR = DATA_DIR / "uploads"
EXPORT_DIR = DATA_DIR / "exports"
DB_PATH = Path(os.environ.get("PLATFORM_DB") or DATA_DIR / "platform.db")
SETTINGS_FILE = DATA_DIR / "settings.json"

for directory in (DATA_DIR, UPLOAD_DIR, EXPORT_DIR):
    directory.mkdir(parents=True, exist_ok=True)

def _clean_env_value(raw: str) -> str:
    value = raw.strip()
    if not value:
        return ""
    if value[0] in ("'", '"'):
        closing = value.find(value[0], 1)
        if closing < 0:
            return value
        return value[1:closing]
    if value.startswith("#"):
        return ""
    return re.sub(r"\s+#.*$", "", value).strip()


def _normalize_ollama_base(value: str) -> str:
    value = value.strip()
    parts = urlsplit(value)
    if not parts.scheme or not parts.netloc:
        base = value.rstrip("/")
        return base if base.endswith("/v1") else f"{base}/v1"
    path = parts.path.rstrip("/")
    if not path.endswith("/v1"):
        path = f"{path}/v1" if path else "/v1"
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, parts.fragment))


def load_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text("utf-8").splitlines():
        match = re.match(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$", line)
        if match:
            values[match.group(1)] = _clean_env_value(match.group(2))
    return values


FILE_ENV = load_env(BASE / ".env")

CONFIG: dict[str, Any] = json.loads((BASE / "config.json").read_text("utf-8"))
for _name, _provider in CONFIG["providers"].items():
    _provider["name"] = _name

_ollama_base = os.environ.get("OLLAMA_BASE_URL") or FILE_ENV.get("OLLAMA_BASE_URL")
if _ollama_base and "ollama" in CONFIG["providers"]:
    CONFIG["providers"]["ollama"]["baseUrl"] = _normalize_ollama_base(_ollama_base)


def settings() -> dict[str, Any]:
    if not SETTINGS_FILE.exists():
        return {}
    try:
        return json.loads(SETTINGS_FILE.read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def save_settings(patch: dict[str, Any]) -> dict[str, Any]:
    current = settings()
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(current.get(key), dict):
            current[key].update(value)
        else:
            current[key] = value
    SETTINGS_FILE.write_text(json.dumps(current, ensure_ascii=False, indent=2), "utf-8")
    return current


def ollama_installed_models() -> list[str]:
    """读取本机 Ollama 已安装模型名列表；Ollama 未启动或请求失败时优雅降级为空列表。"""
    import urllib.request

    base = CONFIG.get("providers", {}).get("ollama", {}).get("baseUrl", "")
    # baseUrl 形如 http://127.0.0.1:11434/v1，剥掉 /v1 得到原生 API 根路径
    root = re.sub(r"/v1/?$", "", base.rstrip("/"))
    try:
        with urllib.request.urlopen(f"{root}/api/tags", timeout=2) as response:
            payload = json.loads(response.read().decode("utf-8"))
        return [item.get("name", "") for item in payload.get("models", []) if item.get("name")]
    except Exception:  # noqa: BLE001 - Ollama 未启动属于正常情况，不报错
        return []


def local_model_name() -> str:
    """返回用户在设置页选定的本地模型名，未设置或类型非法时回退到 config.json 默认值。"""
    saved = settings().get("localModel")
    if isinstance(saved, str) and saved.strip():
        return saved.strip()
    return CONFIG["models"]["local-qwen"]["model"]


def provider_key(provider: dict[str, Any]) -> tuple[str, str]:
    """返回 (key, 来源)。设置文件优先，其次环境变量/`.env`。"""
    override = settings().get("providers", {}).get(provider["name"], {}).get("apiKey")
    if override:
        return override, "settings"
    env_name = provider.get("apiKeyEnv")
    if not env_name:
        return "", "none"
    for source, value in (("env", os.environ.get(env_name, "")), ("env_file", FILE_ENV.get(env_name, ""))):
        if value:
            return value, source
    return "", "none"


@dataclass
class ModelChoice:
    alias: str
    model: dict[str, Any]
    provider: dict[str, Any]
    api_key: str
    requested: str
    fallback: bool

    @property
    def upstream(self) -> str:
        return self.model["model"]

    @property
    def provider_name(self) -> str:
        return self.provider["name"]


def resolve_model(requested: str | None) -> ModelChoice:
    alias = (requested or CONFIG.get("defaultModel") or "local-qwen").strip()
    if alias not in CONFIG["models"]:
        raise PlatformError(404, "model_not_found", f"未知模型：{alias}")

    chain = [alias]
    fallback = CONFIG.get("fallbackModel")
    if fallback and fallback != alias:
        chain.append(fallback)

    missing: list[str] = []
    for candidate in chain:
        model = CONFIG["models"][candidate]
        provider = CONFIG["providers"][model["provider"]]
        key, _source = provider_key(provider)
        if provider.get("requiresKey") and not key:
            missing.append(candidate)
            continue
        # 本地模型：尊重用户在设置页选定的模型名，避免覆盖全局配置
        if provider.get("name") == "ollama":
            model = {**model, "model": local_model_name()}
        return ModelChoice(candidate, model, provider, key, alias, candidate != alias)

    raise PlatformError(
        400, "provider_key_missing",
        f"{'、'.join(missing)} 的 API Key 未配置。请在「设置」中填写，或改用本地模型。",
    )


def retry_policy() -> dict[str, Any]:
    """模型调用重试策略：次数、基础间隔、退避上限、单次超时（秒）。"""
    return {
        "max_retries": max(0, int(CONFIG.get("llmRetryMax", 3))),
        "base_seconds": max(0.0, float(CONFIG.get("llmRetryBaseSeconds", 1.0))),
        "max_seconds": max(0.0, float(CONFIG.get("llmRetryMaxSeconds", 20.0))),
        "timeout": max(1.0, float(CONFIG.get("llmTimeoutSeconds", 240))),
    }


def model_list() -> list[dict[str, Any]]:
    items = []
    for alias, model in CONFIG["models"].items():
        provider = CONFIG["providers"][model["provider"]]
        key, _source = provider_key(provider)
        items.append({
            "alias": alias,
            "label": model.get("label", alias),
            "provider": provider["name"],
            "upstream": model["model"],
            "available": bool(key) or not provider.get("requiresKey"),
            "recommended": bool(model.get("recommended")),
        })
    return items
