"""SQLite 存储：文档、抽取结果、规则、复核记录。"""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Iterator

from .config import DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    filename TEXT NOT NULL,
    kind TEXT NOT NULL,
    pages INTEGER DEFAULT 0,
    chars INTEGER DEFAULT 0,
    stored_path TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS extractions (
    id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL,
    model_requested TEXT,
    model_used TEXT,
    provider TEXT,
    fallback INTEGER DEFAULT 0,
    fields_json TEXT,
    missing_json TEXT,
    warnings_json TEXT,
    rejected_json TEXT,
    stats_json TEXT,
    rules_json TEXT,
    latency_ms INTEGER DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY (document_id) REFERENCES documents(id)
);

CREATE TABLE IF NOT EXISTS rules (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    scope TEXT DEFAULT 'general',
    fields_json TEXT,
    source_json TEXT,
    status TEXT DEFAULT 'draft',
    priority INTEGER DEFAULT 50,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reviews (
    id TEXT PRIMARY KEY,
    extraction_id TEXT NOT NULL,
    corrections_json TEXT,
    note TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (extraction_id) REFERENCES extractions(id)
);

CREATE INDEX IF NOT EXISTS idx_extractions_document ON extractions(document_id);
CREATE INDEX IF NOT EXISTS idx_reviews_extraction ON reviews(extraction_id);
"""


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}-{datetime.now():%Y%m%d%H%M%S}-{uuid.uuid4().hex[:6]}"


@contextmanager
def db() -> Iterator[sqlite3.Connection]:
    connection = sqlite3.connect(DB_PATH, timeout=15)
    connection.row_factory = sqlite3.Row
    try:
        yield connection
        connection.commit()
    finally:
        connection.close()


def init_db() -> None:
    with db() as connection:
        connection.executescript(SCHEMA)


def _loads(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except ValueError:
        return default


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _document(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "filename": row["filename"],
        "kind": row["kind"],
        "pages": row["pages"],
        "chars": row["chars"],
        "createdAt": row["created_at"],
    }


def create_document(filename: str, kind: str, pages: int, chars: int, stored_path: str) -> dict[str, Any]:
    document_id = new_id("doc")
    with db() as connection:
        connection.execute(
            "INSERT INTO documents (id, filename, kind, pages, chars, stored_path, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (document_id, filename, kind, pages, chars, stored_path, now()),
        )
    return {"id": document_id, "filename": filename, "kind": kind, "pages": pages,
            "chars": chars, "storedPath": stored_path}


def list_documents(limit: int = 100) -> list[dict[str, Any]]:
    with db() as connection:
        rows = connection.execute(
            "SELECT d.*,"
            " (SELECT COUNT(*) FROM extractions e WHERE e.document_id = d.id) AS runs,"
            " e.fields_json AS last_fields, e.missing_json AS last_missing,"
            " e.model_used AS last_model, e.created_at AS last_at"
            " FROM documents d"
            " LEFT JOIN extractions e ON e.id = ("
            "   SELECT id FROM extractions WHERE document_id = d.id"
            "   ORDER BY created_at DESC, rowid DESC LIMIT 1)"
            " ORDER BY d.created_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
    items = []
    for row in rows:
        latest = None
        if row["last_fields"] is not None:
            latest = {
                "fields": len(_loads(row["last_fields"], {})),
                "missing": len(_loads(row["last_missing"], [])),
                "model": row["last_model"],
                "createdAt": row["last_at"],
            }
        items.append({**_document(row), "runs": row["runs"], "latest": latest})
    return items


def get_document(document_id: str) -> dict[str, Any] | None:
    with db() as connection:
        row = connection.execute("SELECT * FROM documents WHERE id = ?", (document_id,)).fetchone()
    if not row:
        return None
    return {**_document(row), "storedPath": row["stored_path"]}


def delete_document(document_id: str) -> None:
    with db() as connection:
        connection.execute("DELETE FROM reviews WHERE extraction_id IN"
                           " (SELECT id FROM extractions WHERE document_id = ?)", (document_id,))
        connection.execute("DELETE FROM extractions WHERE document_id = ?", (document_id,))
        connection.execute("DELETE FROM documents WHERE id = ?", (document_id,))


def create_extraction(record: dict[str, Any]) -> dict[str, Any]:
    extraction_id = new_id("ext")
    with db() as connection:
        connection.execute(
            "INSERT INTO extractions (id, document_id, model_requested, model_used, provider, fallback,"
            " fields_json, missing_json, warnings_json, rejected_json, stats_json, rules_json,"
            " latency_ms, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                extraction_id,
                record["documentId"],
                record.get("modelRequested"),
                record.get("modelUsed"),
                record.get("provider"),
                1 if record.get("fallback") else 0,
                _dump(record.get("fields") or {}),
                _dump(record.get("missing") or []),
                _dump(record.get("warnings") or []),
                _dump(record.get("rejected") or []),
                _dump(record.get("stats") or {}),
                _dump(record.get("rules") or []),
                int(record.get("latencyMs") or 0),
                now(),
            ),
        )
    return get_extraction(extraction_id) or {}


def _extraction(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "documentId": row["document_id"],
        "modelRequested": row["model_requested"],
        "modelUsed": row["model_used"],
        "provider": row["provider"],
        "fallback": bool(row["fallback"]),
        "fields": _loads(row["fields_json"], {}),
        "missing": _loads(row["missing_json"], []),
        "warnings": _loads(row["warnings_json"], []),
        "rejected": _loads(row["rejected_json"], []),
        "stats": _loads(row["stats_json"], {}),
        "rules": _loads(row["rules_json"], []),
        "latencyMs": row["latency_ms"],
        "createdAt": row["created_at"],
    }


def get_extraction(extraction_id: str) -> dict[str, Any] | None:
    with db() as connection:
        row = connection.execute("SELECT * FROM extractions WHERE id = ?", (extraction_id,)).fetchone()
    return _extraction(row) if row else None


def list_extractions(document_id: str) -> list[dict[str, Any]]:
    with db() as connection:
        rows = connection.execute(
            "SELECT * FROM extractions WHERE document_id = ? ORDER BY created_at DESC",
            (document_id,),
        ).fetchall()
    return [_extraction(row) for row in rows]


def save_extraction(extraction: dict[str, Any]) -> None:
    with db() as connection:
        connection.execute(
            "UPDATE extractions SET fields_json = ?, missing_json = ?, warnings_json = ? WHERE id = ?",
            (_dump(extraction["fields"]), _dump(extraction["missing"]),
             _dump(extraction["warnings"]), extraction["id"]),
        )


def add_review(extraction_id: str, corrections: dict[str, Any], note: str) -> dict[str, Any]:
    review_id = new_id("rev")
    with db() as connection:
        connection.execute(
            "INSERT INTO reviews (id, extraction_id, corrections_json, note, created_at) VALUES (?, ?, ?, ?, ?)",
            (review_id, extraction_id, _dump(corrections), note, now()),
        )
    return {"id": review_id, "extractionId": extraction_id, "corrections": corrections,
            "note": note, "createdAt": now()}


def list_reviews(extraction_id: str) -> list[dict[str, Any]]:
    with db() as connection:
        rows = connection.execute(
            "SELECT * FROM reviews WHERE extraction_id = ? ORDER BY created_at",
            (extraction_id,),
        ).fetchall()
    return [{"id": row["id"], "corrections": _loads(row["corrections_json"], {}),
             "note": row["note"], "createdAt": row["created_at"]} for row in rows]


def _rule(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "title": row["title"],
        "content": row["content"],
        "scope": row["scope"],
        "fields": _loads(row["fields_json"], []),
        "source": _loads(row["source_json"], {}),
        "status": row["status"],
        "priority": row["priority"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def list_rules(scope: str | None = None, status: str | None = None) -> list[dict[str, Any]]:
    query = "SELECT * FROM rules"
    clauses, params = [], []
    if scope:
        clauses.append("(scope = ? OR scope = 'general' OR scope IS NULL)")
        params.append(scope)
    if status:
        clauses.append("status = ?")
        params.append(status)
    if clauses:
        query += " WHERE " + " AND ".join(clauses)
    query += " ORDER BY priority DESC, created_at"
    with db() as connection:
        rows = connection.execute(query, params).fetchall()
    return [_rule(row) for row in rows]


def get_rule(rule_id: str) -> dict[str, Any] | None:
    with db() as connection:
        row = connection.execute("SELECT * FROM rules WHERE id = ?", (rule_id,)).fetchone()
    return _rule(row) if row else None


def create_rule(payload: dict[str, Any]) -> dict[str, Any]:
    rule_id = new_id("rule")
    stamp = now()
    with db() as connection:
        connection.execute(
            "INSERT INTO rules (id, title, content, scope, fields_json, source_json, status, priority,"
            " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                rule_id,
                payload.get("title") or payload["content"][:24],
                payload["content"],
                payload.get("scope") or "general",
                _dump(payload.get("fields") or []),
                _dump(payload.get("source") or {}),
                payload.get("status") or "draft",
                int(payload.get("priority") or 50),
                stamp,
                stamp,
            ),
        )
    return get_rule(rule_id) or {}


def update_rule(rule_id: str, patch: dict[str, Any]) -> dict[str, Any] | None:
    rule = get_rule(rule_id)
    if not rule:
        return None
    merged = {**rule, **{key: value for key, value in patch.items() if value is not None}}
    with db() as connection:
        connection.execute(
            "UPDATE rules SET title = ?, content = ?, scope = ?, fields_json = ?, source_json = ?,"
            " status = ?, priority = ?, updated_at = ? WHERE id = ?",
            (
                merged["title"], merged["content"], merged["scope"], _dump(merged.get("fields") or []),
                _dump(merged.get("source") or {}), merged["status"], int(merged.get("priority") or 50),
                now(), rule_id,
            ),
        )
    return get_rule(rule_id)


def delete_rule(rule_id: str) -> bool:
    with db() as connection:
        cursor = connection.execute("DELETE FROM rules WHERE id = ?", (rule_id,))
    return cursor.rowcount > 0
