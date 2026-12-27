"""SQLite 存储：文档、抽取结果、规则、复核记录。"""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Iterator

from .config import DB_PATH

MAX_JOBS_PER_BATCH = 100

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

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL,
    model TEXT,
    scope TEXT DEFAULT 'general',
    status TEXT NOT NULL DEFAULT 'queued',
    error TEXT,
    extraction_id TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    FOREIGN KEY (document_id) REFERENCES documents(id)
);

CREATE TABLE IF NOT EXISTS templates (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    fields_json TEXT NOT NULL,
    builtin INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS review_messages (
    id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL,
    party TEXT NOT NULL,
    question TEXT NOT NULL,
    answer TEXT NOT NULL,
    model_used TEXT,
    truncated INTEGER DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY (document_id) REFERENCES documents(id)
);

CREATE INDEX IF NOT EXISTS idx_review_messages_document ON review_messages(document_id);
CREATE INDEX IF NOT EXISTS idx_extractions_document ON extractions(document_id);
CREATE INDEX IF NOT EXISTS idx_reviews_extraction ON reviews(extraction_id);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status, created_at);
"""


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}-{datetime.now():%Y%m%d%H%M%S}-{uuid.uuid4().hex[:6]}"


@contextmanager
def db() -> Iterator[sqlite3.Connection]:
    connection = sqlite3.connect(DB_PATH, timeout=15)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA foreign_keys=ON")
    try:
        yield connection
        connection.commit()
    finally:
        connection.close()


def init_db() -> None:
    with db() as connection:
        connection.executescript(SCHEMA)
        _migrate_columns(connection)
        _seed_default_template(connection)


def _migrate_columns(connection: sqlite3.Connection) -> None:
    """老库平滑升级：补模板相关列。"""
    wanted = {
        "extractions": ("template_id TEXT", "template_name TEXT", "template_version INTEGER"),
        "jobs": ("template_id TEXT",),
    }
    for table, columns in wanted.items():
        existing = {
            row["name"]
            for row in connection.execute(f"PRAGMA table_info({table})").fetchall()
        }
        for column in columns:
            name = column.split()[0]
            if name not in existing:
                connection.execute(f"ALTER TABLE {table} ADD COLUMN {column}")


def _seed_default_template(connection: sqlite3.Connection) -> None:
    from . import templates

    exists = connection.execute(
        "SELECT 1 FROM templates WHERE id = ?", (templates.DEFAULT_TEMPLATE_ID,)
    ).fetchone()
    if exists:
        return
    stamp = now()
    connection.execute(
        "INSERT INTO templates (id, name, version, fields_json, builtin, created_at, updated_at)"
        " VALUES (?, ?, 1, ?, 1, ?, ?)",
        (
            templates.DEFAULT_TEMPLATE_ID,
            templates.DEFAULT_TEMPLATE_NAME,
            _dump(templates.default_fields()),
            stamp,
            stamp,
        ),
    )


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
        connection.execute(
            "DELETE FROM review_messages WHERE document_id = ?",
            (document_id,),
        )
        connection.execute("DELETE FROM reviews WHERE extraction_id IN"
                           " (SELECT id FROM extractions WHERE document_id = ?)", (document_id,))
        connection.execute("DELETE FROM extractions WHERE document_id = ?", (document_id,))
        connection.execute("DELETE FROM jobs WHERE document_id = ?", (document_id,))
        connection.execute("DELETE FROM documents WHERE id = ?", (document_id,))


def create_extraction(record: dict[str, Any]) -> dict[str, Any]:
    extraction_id = new_id("ext")
    with db() as connection:
        connection.execute(
            "INSERT INTO extractions (id, document_id, model_requested, model_used, provider, fallback,"
            " fields_json, missing_json, warnings_json, rejected_json, stats_json, rules_json,"
            " latency_ms, template_id, template_name, template_version, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
                record.get("templateId"),
                record.get("templateName"),
                record.get("templateVersion"),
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
        "templateId": row["template_id"],
        "templateName": row["template_name"],
        "templateVersion": row["template_version"],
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
            "SELECT * FROM extractions WHERE document_id = ? ORDER BY created_at DESC, rowid DESC",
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

def add_review_message(document_id: str, party: str, question: str, answer: str,
                       model_used: str | None = None, truncated: bool = False) -> dict[str, Any]:
    message_id = new_id("msg")
    stamp = now()
    with db() as connection:
        connection.execute(
            "INSERT INTO review_messages (id, document_id, party, question, answer,"
            " model_used, truncated, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (message_id, document_id, party, question, answer, model_used,
             1 if truncated else 0, stamp),
        )
    return {
        "id": message_id,
        "documentId": document_id,
        "party": party,
        "question": question,
        "answer": answer,
        "modelUsed": model_used,
        "truncated": bool(truncated),
        "createdAt": stamp,
    }


def list_review_messages(document_id: str) -> list[dict[str, Any]]:
    with db() as connection:
        rows = connection.execute(
            "SELECT * FROM review_messages WHERE document_id = ? ORDER BY created_at ASC, rowid ASC",
            (document_id,),
        ).fetchall()
    return [
        {
            "id": row["id"],
            "documentId": row["document_id"],
            "party": row["party"],
            "question": row["question"],
            "answer": row["answer"],
            "modelUsed": row["model_used"],
            "truncated": bool(row["truncated"]),
            "createdAt": row["created_at"],
        }
        for row in rows
    ]


def clear_review_messages(document_id: str) -> int:
    with db() as connection:
        cursor = connection.execute(
            "DELETE FROM review_messages WHERE document_id = ?",
            (document_id,),
        )
    return cursor.rowcount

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


def _template(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "version": row["version"],
        "fields": _loads(row["fields_json"], []),
        "builtin": bool(row["builtin"]),
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def list_templates() -> list[dict[str, Any]]:
    with db() as connection:
        rows = connection.execute(
            "SELECT * FROM templates ORDER BY builtin DESC, created_at ASC"
        ).fetchall()
    return [_template(row) for row in rows]


def get_template(template_id: str) -> dict[str, Any] | None:
    with db() as connection:
        row = connection.execute(
            "SELECT * FROM templates WHERE id = ?", (template_id,)
        ).fetchone()
    return _template(row) if row else None


def default_template() -> dict[str, Any] | None:
    from . import templates

    return get_template(templates.DEFAULT_TEMPLATE_ID)


def create_template(name: str, fields: list[dict[str, Any]]) -> dict[str, Any]:
    template_id = new_id("tpl")
    stamp = now()
    with db() as connection:
        connection.execute(
            "INSERT INTO templates (id, name, version, fields_json, builtin, created_at, updated_at)"
            " VALUES (?, ?, 1, ?, 0, ?, ?)",
            (template_id, name, _dump(fields), stamp, stamp),
        )
    return get_template(template_id) or {}


def update_template(template_id: str, name: str, fields: list[dict[str, Any]]) -> dict[str, Any] | None:
    with db() as connection:
        row = connection.execute(
            "SELECT version FROM templates WHERE id = ?", (template_id,)
        ).fetchone()
        if not row:
            return None
        connection.execute(
            "UPDATE templates SET name = ?, fields_json = ?, version = ?, updated_at = ? WHERE id = ?",
            (name, _dump(fields), int(row["version"]) + 1, now(), template_id),
        )
    return get_template(template_id)


def delete_template(template_id: str) -> bool:
    with db() as connection:
        cursor = connection.execute(
            "DELETE FROM templates WHERE id = ? AND builtin = 0", (template_id,)
        )
    return cursor.rowcount > 0


def _job(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "documentId": row["document_id"],
        "model": row["model"],
        "scope": row["scope"],
        "templateId": row["template_id"],
        "status": row["status"],
        "error": row["error"],
        "extractionId": row["extraction_id"],
        "createdAt": row["created_at"],
        "startedAt": row["started_at"],
        "finishedAt": row["finished_at"],
    }


def _job_with_name(row: sqlite3.Row) -> dict[str, Any]:
    item = _job(row)
    item["documentName"] = row["document_name"] or row["document_id"]
    return item


def document_names(document_ids: list[str]) -> dict[str, str]:
    if not document_ids:
        return {}
    placeholders = ",".join("?" for _ in document_ids)
    with db() as connection:
        rows = connection.execute(
            f"SELECT id, filename FROM documents WHERE id IN ({placeholders})",
            tuple(document_ids),
        ).fetchall()
    return {row["id"]: row["filename"] for row in rows}


def create_jobs(document_ids: list[str], model: str | None, scope: str,
                template_id: str | None = None,
                limit: int = MAX_JOBS_PER_BATCH) -> list[dict[str, Any]]:
    if len(document_ids) > limit:
        raise ValueError(f"一次最多入队 {limit} 份文档")
    created: list[dict[str, Any]] = []
    stamp = now()
    with db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        for document_id in document_ids:
            active = connection.execute(
                "SELECT 1 FROM jobs WHERE document_id = ?"
                " AND status IN ('queued', 'running') LIMIT 1",
                (document_id,),
            ).fetchone()
            if active:
                continue
            job_id = new_id("job")
            connection.execute(
                "INSERT INTO jobs (id, document_id, model, scope, template_id, status, created_at)"
                " VALUES (?, ?, ?, ?, ?, 'queued', ?)",
                (job_id, document_id, model, scope or "general", template_id, stamp),
            )
            created.append({
                "id": job_id,
                "documentId": document_id,
                "model": model,
                "scope": scope or "general",
                "templateId": template_id,
                "status": "queued",
                "error": None,
                "extractionId": None,
                "createdAt": stamp,
                "startedAt": None,
                "finishedAt": None,
                "documentName": document_id,
            })
    names = document_names(document_ids)
    for item in created:
        item["documentName"] = names.get(item["documentId"], item["documentId"])
    return created


def list_jobs(limit: int = 200) -> list[dict[str, Any]]:
    with db() as connection:
        rows = connection.execute(
            "SELECT j.*, d.filename AS document_name FROM jobs j"
            " LEFT JOIN documents d ON d.id = j.document_id"
            " ORDER BY j.created_at DESC, j.rowid DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [_job_with_name(row) for row in rows]


def active_job(document_id: str) -> dict[str, Any] | None:
    with db() as connection:
        row = connection.execute(
            "SELECT j.*, d.filename AS document_name FROM jobs j"
            " LEFT JOIN documents d ON d.id = j.document_id"
            " WHERE j.document_id = ? AND j.status IN ('queued', 'running')"
            " ORDER BY j.created_at DESC, j.rowid DESC LIMIT 1",
            (document_id,),
        ).fetchone()
    return _job_with_name(row) if row else None


def clear_finished_jobs() -> int:
    with db() as connection:
        count = connection.execute(
            "SELECT COUNT(*) FROM jobs WHERE status IN ('succeeded', 'failed', 'cancelled')"
        ).fetchone()[0]
        connection.execute(
            "DELETE FROM jobs WHERE status IN ('succeeded', 'failed', 'cancelled')"
        )
        return int(count)


def get_job(job_id: str) -> dict[str, Any] | None:
    with db() as connection:
        row = connection.execute(
            "SELECT j.*, d.filename AS document_name FROM jobs j"
            " LEFT JOIN documents d ON d.id = j.document_id WHERE j.id = ?",
            (job_id,),
        ).fetchone()
    return _job_with_name(row) if row else None


def claim_job() -> dict[str, Any] | None:
    stamp = now()
    with db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT * FROM jobs WHERE status = 'queued' ORDER BY created_at, rowid LIMIT 1"
        ).fetchone()
        if not row:
            connection.commit()
            return None
        cursor = connection.execute(
            "UPDATE jobs SET status = 'running', started_at = ?, finished_at = NULL, error = NULL"
            " WHERE id = ? AND status = 'queued'",
            (stamp, row["id"]),
        )
        connection.commit()
        if cursor.rowcount != 1:
            return None
    item = _job(row)
    item["status"] = "running"
    item["startedAt"] = stamp
    return item


def finish_job(job_id: str, status: str, extraction_id: str | None = None,
               error: str | None = None) -> dict[str, Any] | None:
    stamp = now()
    with db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if not row or row["status"] != "running":
            connection.rollback()
            return None
        connection.execute(
            "UPDATE jobs SET status = ?, error = ?, extraction_id = ?, finished_at = ? WHERE id = ?",
            (status, error[:1000] if error else None, extraction_id, stamp, job_id),
        )
        connection.commit()
    return get_job(job_id)


def retry_job(job_id: str, model: str | None = None) -> dict[str, Any] | None:
    with db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if not row or row["status"] != "failed":
            connection.rollback()
            return None
        # 状态与模型在一条 UPDATE 中一并更新，避免中途崩溃导致状态不一致
        connection.execute(
            "UPDATE jobs SET model = COALESCE(?, model), status = 'queued', error = NULL,"
            " extraction_id = NULL, started_at = NULL, finished_at = NULL WHERE id = ?",
            (model or None, job_id),
        )
        connection.commit()
    return get_job(job_id)


def cancel_job(job_id: str) -> dict[str, Any] | None:
    with db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if not row or row["status"] != "queued":
            connection.rollback()
            return None
        connection.execute(
            "UPDATE jobs SET status = 'cancelled', finished_at = ? WHERE id = ?",
            (now(), job_id),
        )
        connection.commit()
    return get_job(job_id)


def recover_jobs() -> int:
    recovered = 0
    with db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        rows = connection.execute("SELECT id FROM jobs WHERE status = 'running'").fetchall()
        for row in rows:
            connection.execute(
                "UPDATE jobs SET status = 'queued', error = ?, extraction_id = NULL,"
                " started_at = NULL, finished_at = NULL WHERE id = ?",
                ("服务重启，已重新排队", row["id"]),
            )
            recovered += 1
        connection.commit()
    return recovered
