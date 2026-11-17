"""规则历史版本：快照留档 + 导入去重冲突检测。

设计约束：
- 独立管理 rule_versions 表，不改 store.py 的 SCHEMA（避免与并行任务撞车）。
- 复用 store.db()/now()/new_id() 等工具，保持风格一致。
- 只依赖标准库 + 同包模块，不引入新第三方包。
"""

from __future__ import annotations

import re
from typing import Any

from . import store
from .rules import tokenize

HISTORY_SCHEMA = """
CREATE TABLE IF NOT EXISTS rule_versions (
    id TEXT PRIMARY KEY,
    rule_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    snapshot_json TEXT NOT NULL,
    changed_at TEXT NOT NULL,
    change_note TEXT,
    UNIQUE(rule_id, version)
);
CREATE INDEX IF NOT EXISTS idx_rule_versions_rule ON rule_versions(rule_id);
"""

DUP_THRESHOLD = 0.9
CONFLICT_THRESHOLD = 0.6


def init_history_table() -> None:
    """建历史表。由 extract 之外的入口显式调用，幂等。"""
    with store.db() as connection:
        connection.executescript(HISTORY_SCHEMA)


def _next_version(connection: Any, rule_id: str) -> int:
    # 用 MAX+1 而非 COUNT+1：即使历史被删过导致版本不连续，也不会复用旧版本号；
    # 配合表上的 UNIQUE(rule_id, version)，并发写入撞号时由数据库兜底报错。
    row = connection.execute(
        "SELECT COALESCE(MAX(version), 0) + 1 AS n FROM rule_versions WHERE rule_id = ?", (rule_id,)
    ).fetchone()
    return int(row["n"])


def record_version(rule_id: str, snapshot: dict[str, Any], change_note: str = "") -> dict[str, Any]:
    """在规则被改动前，把改动前的完整内容存成一条历史快照。

    参数 snapshot 是改动前的整条规则（来自 store.get_rule()）。
    返回的记录里 version 从 1 开始递增。
    """
    init_history_table()
    with store.db() as connection:
        version = _next_version(connection, rule_id)
        record_id = store.new_id("rv")
        stamp = store.now()
        connection.execute(
            "INSERT INTO rule_versions (id, rule_id, version, snapshot_json, changed_at, change_note)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (record_id, rule_id, version, store._dump(snapshot), stamp, change_note),
        )
    return {
        "id": record_id,
        "ruleId": rule_id,
        "version": version,
        "changedAt": stamp,
        "changeNote": change_note,
    }


def list_versions(rule_id: str) -> list[dict[str, Any]]:
    """按版本倒序列出某条规则的全部历史快照。"""
    init_history_table()
    with store.db() as connection:
        rows = connection.execute(
            "SELECT * FROM rule_versions WHERE rule_id = ? ORDER BY version DESC", (rule_id,)
        ).fetchall()
    return [
        {
            "id": row["id"],
            "ruleId": row["rule_id"],
            "version": row["version"],
            "snapshot": store._loads(row["snapshot_json"], {}),
            "changedAt": row["changed_at"],
            "changeNote": row["change_note"] or "",
        }
        for row in rows
    ]


def current_version(rule_id: str) -> int:
    """返回规则当前版本号：无历史时为 1，否则等于最大历史版本号 + 1。"""
    return current_versions([rule_id]).get(rule_id, 1)


def current_versions(rule_ids: list[str]) -> dict[str, int]:
    """批量返回规则当前版本号，避免列表接口逐条开库。

    与写入端 _next_version 一致用 MAX+1；版本可能不连续（历史被删过），
    不能用 COUNT 计算，否则显示的版本号会与下一版实际写入值冲突。
    """
    init_history_table()
    if not rule_ids:
        return {}
    placeholders = ",".join("?" for _ in rule_ids)
    with store.db() as connection:
        rows = connection.execute(
            f"SELECT rule_id, COALESCE(MAX(version), 0) + 1 AS n FROM rule_versions"
            f" WHERE rule_id IN ({placeholders}) GROUP BY rule_id",
            rule_ids,
        ).fetchall()
    counts = {row["rule_id"]: int(row["n"]) for row in rows}
    return {rule_id: counts.get(rule_id, 1) for rule_id in rule_ids}


def _similarity(left: str, right: str) -> float:
    """基于 rules.tokenize 的词集 Jaccard 相似度。"""
    a, b = set(tokenize(left)), set(tokenize(right))
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def find_conflicts(text: str, existing: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把一段规则文本和库内已有规则比对，返回重复/疑似冲突项。

    - similarity >= DUP_THRESHOLD     → kind = "duplicate"（判定为重复）
    - CONFLICT_THRESHOLD <= sim < dup → kind = "conflict"（疑似冲突，人工确认）
    结果按相似度从高到低排序。
    """
    hits: list[dict[str, Any]] = []
    for rule in existing:
        score = _similarity(text, str(rule.get("content") or ""))
        if score >= DUP_THRESHOLD:
            kind = "duplicate"
        elif score >= CONFLICT_THRESHOLD:
            kind = "conflict"
        else:
            continue
        hits.append({
            "ruleId": rule.get("id", ""),
            "title": rule.get("title", ""),
            "similarity": round(score, 3),
            "kind": kind,
        })
    hits.sort(key=lambda item: item["similarity"], reverse=True)
    return hits
