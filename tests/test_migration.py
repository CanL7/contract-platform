"""#68 老库平滑迁移回归：旧版 6 表 + 历史数据升级、回填、可读可改与幂等。

独立运行：python tests/test_migration.py
不依赖外网与真实 API Key，不修改任何业务代码，只操作独立临时 SQLite 库。
"""

from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_TMP = tempfile.TemporaryDirectory()
_DB_PATH = Path(_TMP.name) / "migration.db"

from app import queue, store  # noqa: E402

STAMP = "2026-01-01T00:00:00"

# 升级前的真实旧库结构（无 pack_id / kind / job_type / check_runs / check_results / review_messages）
LEGACY_SCHEMA = """
CREATE TABLE documents (
    id TEXT PRIMARY KEY, filename TEXT NOT NULL, kind TEXT NOT NULL,
    pages INTEGER DEFAULT 0, chars INTEGER DEFAULT 0, stored_path TEXT, created_at TEXT NOT NULL
);
CREATE TABLE extractions (
    id TEXT PRIMARY KEY, document_id TEXT NOT NULL, model_requested TEXT, model_used TEXT,
    provider TEXT, fallback INTEGER DEFAULT 0, fields_json TEXT, missing_json TEXT,
    warnings_json TEXT, rejected_json TEXT, stats_json TEXT, rules_json TEXT,
    latency_ms INTEGER DEFAULT 0, created_at TEXT NOT NULL,
    FOREIGN KEY (document_id) REFERENCES documents(id)
);
CREATE TABLE rules (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, content TEXT NOT NULL, scope TEXT DEFAULT 'general',
    fields_json TEXT, source_json TEXT, status TEXT DEFAULT 'draft', priority INTEGER DEFAULT 50,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE reviews (
    id TEXT PRIMARY KEY, extraction_id TEXT NOT NULL, corrections_json TEXT, note TEXT, created_at TEXT NOT NULL,
    FOREIGN KEY (extraction_id) REFERENCES extractions(id)
);
CREATE TABLE jobs (
    id TEXT PRIMARY KEY, document_id TEXT NOT NULL, model TEXT, scope TEXT DEFAULT 'general',
    status TEXT NOT NULL DEFAULT 'queued', error TEXT, extraction_id TEXT,
    created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT,
    FOREIGN KEY (document_id) REFERENCES documents(id)
);
CREATE TABLE templates (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1,
    fields_json TEXT NOT NULL, builtin INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
"""

# 新增列（与 store._migrate_columns 契约对齐）
EXPECTED_COLUMNS = {
    "documents": ("pack_id",),
    "templates": ("pack_id",),
    "rules": ("pack_id", "kind", "severity", "check_config_json"),
    "extractions": ("template_id", "template_name", "template_version", "pack_id"),
    "jobs": ("template_id", "pack_id", "job_type", "check_run_id", "payload_json"),
}
EXPECTED_NEW_TABLES = ("review_messages", "check_runs", "check_results")


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"[FAIL] {name}: {detail}")
    print(f"[PASS] {name}")


@contextmanager
def _connect(path: Path):
    """with sqlite3.connect() 只提交事务不关闭句柄，Windows 下会占用临时文件。"""
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _snapshot(conn: sqlite3.Connection) -> dict[str, list[tuple]]:
    tables = ("documents", "extractions", "rules", "reviews", "jobs", "templates")
    return {
        name: conn.execute(f"SELECT * FROM {name} ORDER BY 1").fetchall()
        for name in tables
    }


def build_legacy_db(path: Path) -> None:
    """构造含完整历史数据的旧库。"""
    conn = sqlite3.connect(path)
    conn.executescript(LEGACY_SCHEMA)
    conn.executemany(
        "INSERT INTO documents VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            ("doc-old-1", "老合同A.txt", "text", 2, 180, "", STAMP),
            ("doc-old-2", "老合同B.txt", "text", 1, 90, "", STAMP),
        ],
    )
    conn.execute(
        "INSERT INTO extractions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("ext-old-1", "doc-old-1", "deepseek-flash", "deepseek-flash", "deepseek", 0,
         json.dumps({"fields": [{"key": "party_a", "value": "甲方公司", "quote": "甲方公司"}]}),
         "[]", "[]", "[]", "{}", "[]", 120, STAMP),
    )
    conn.executemany(
        "INSERT INTO rules VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("rule-old-1", "旧抽取规则", "金额必须照抄原文不得换算", "general",
             json.dumps(["amount"]), "{}", "active", 50, STAMP, STAMP),
            ("rule-old-2", "旧草稿规则", "付款方式按分期逐条输出", "general",
             "[]", "{}", "draft", 30, STAMP, STAMP),
        ],
    )
    conn.execute(
        "INSERT INTO reviews VALUES (?, ?, ?, ?, ?)",
        ("rev-old-1", "ext-old-1", json.dumps({"amount": "人民币 100,000.00 元"}), "老复核记录", STAMP),
    )
    conn.execute(
        "INSERT INTO jobs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("job-old-1", "doc-old-1", "deepseek-flash", "general", "succeeded", None,
         "ext-old-1", STAMP, STAMP, STAMP),
    )
    conn.execute(
        "INSERT INTO templates VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("tpl-old-1", "旧自定义模板", 2,
         json.dumps([{"key": "party_a", "label": "甲方", "hint": ""},
                     {"key": "amount", "label": "金额", "hint": ""}]),
         0, STAMP, STAMP),
    )
    conn.commit()
    conn.close()


def test_migration_columns_and_backfill() -> None:
    legacy = Path(_TMP.name) / "legacy.db"
    build_legacy_db(legacy)
    with patch.object(store, "DB_PATH", legacy):
        store.init_db()
        with _connect(legacy) as conn:
            conn.row_factory = sqlite3.Row
            for table, cols in EXPECTED_COLUMNS.items():
                actual = _table_columns(conn, table)
                check(f"老表 {table} 补齐新列", set(cols) <= actual,
                      f"missing={set(cols) - actual}")
            tables = {r["name"] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            check("新表全部建齐", set(EXPECTED_NEW_TABLES) <= tables,
                  str(set(EXPECTED_NEW_TABLES) - tables))

            # 逐表校验历史数据回填默认值
            docs = conn.execute("SELECT id, pack_id FROM documents ORDER BY id").fetchall()
            check("老文档回填 pack_id=contract",
                  len(docs) == 2 and all(r["pack_id"] == "contract" for r in docs), str([dict(r) for r in docs]))
            rules = conn.execute("SELECT id, pack_id, kind, severity FROM rules ORDER BY id").fetchall()
            check("老规则回填 pack_id=contract 与 kind=extract",
                  len(rules) == 2 and all(r["pack_id"] == "contract" and r["kind"] == "extract"
                                          and r["severity"] == "medium" for r in rules),
                  str([dict(r) for r in rules]))
            exts = conn.execute("SELECT id, pack_id FROM extractions").fetchall()
            check("老抽取回填 pack_id=contract",
                  len(exts) == 1 and exts[0]["pack_id"] == "contract")
            jobs = conn.execute("SELECT id, pack_id, job_type FROM jobs").fetchall()
            check("老任务回填 pack_id=contract 与 job_type=extract",
                  len(jobs) == 1 and jobs[0]["pack_id"] == "contract" and jobs[0]["job_type"] == "extract")
            tpls = conn.execute("SELECT id, pack_id FROM templates WHERE id='tpl-old-1'").fetchall()
            check("老模板回填 pack_id=contract", len(tpls) == 1 and tpls[0]["pack_id"] == "contract")

            before = _snapshot(conn)

        # 重复 init_db 幂等：不报错，不改历史数据
        store.init_db()
        store.init_db()
        with _connect(legacy) as conn:
            conn.row_factory = sqlite3.Row
            after = _snapshot(conn)
        check("重复 init_db 幂等且历史数据不变", before == after)


def test_legacy_data_readable_and_writable() -> None:
    legacy = Path(_TMP.name) / "legacy-rw.db"
    build_legacy_db(legacy)
    with patch.object(store, "DB_PATH", legacy):
        store.init_db()
        check("老文档可读", store.get_document("doc-old-1")["filename"] == "老合同A.txt")
        check("老抽取可读", store.get_extraction("ext-old-1")["documentId"] == "doc-old-1")
        check("老复核可读", len(store.list_reviews("ext-old-1")) == 1
              and store.list_reviews("ext-old-1")[0]["note"] == "老复核记录")
        check("老模板可读", store.get_template("tpl-old-1")["name"] == "旧自定义模板")
        check("老任务可读", store.get_job("job-old-1")["status"] == "succeeded")

        active = store.list_rules(status="active")
        check("老规则可按 pack 与状态查询",
              len(active) == 1 and active[0]["id"] == "rule-old-1"
              and active[0]["content"] == "金额必须照抄原文不得换算", str(active))
        patched = store.update_rule("rule-old-1", {"priority": 80})
        check("老规则可修改", patched is not None and patched["priority"] == 80)
        store.save_extraction({
            "id": "ext-old-1", "documentId": "doc-old-1", "fields": [
                {"key": "party_a", "value": "甲方公司（已复核）", "quote": "甲方公司", "page": 1, "verified": True}
            ], "missing": [], "warnings": [], "rejected": [], "stats": {}, "rules": [],
        })
        check("老抽取可覆盖更新",
              store.get_extraction("ext-old-1")["fields"][0]["value"] == "甲方公司（已复核）")
        renamed = store.update_template("tpl-old-1", "升级后模板", [
            {"key": "party_a", "label": "甲方"}, {"key": "amount", "label": "金额"}])
        check("老模板可修改", renamed is not None and renamed["name"] == "升级后模板")


def test_legacy_check_lifecycle_and_cascade() -> None:
    legacy = Path(_TMP.name) / "legacy-check.db"
    build_legacy_db(legacy)
    with patch.object(store, "DB_PATH", legacy):
        store.init_db()
        run = store.create_check_run({"documentId": "doc-old-1", "packId": "demo",
                                      "summary": {"pass": 1, "fail": 0}})
        results = store.save_check_results(run["id"], "doc-old-1", [
            {
                "ruleId": "chk-demo-required", "ruleTitle": "关键字段齐全性",
                "kind": "deterministic", "status": "pass", "severity": "high",
                "message": "齐全",
                "evidence": {"quote": "PO-001", "page": 1, "offsetStart": 0,
                             "offsetEnd": 6, "verified": True},
            }
        ])
        check("老库新增核查记录可落库", len(results) == 1
              and store.get_check_run(run["id"])["packId"] == "demo")
        detail = store.list_check_results(run["id"])
        check("核查证据结构完整且 verified=True",
              len(detail) == 1 and detail[0]["evidence"]["verified"] is True
              and detail[0]["evidence"]["page"] == 1)

        check_jobs = queue.enqueue_check(["doc-old-1"], "deepseek-flash", pack_id="demo")
        check("老库可入队 check 任务", len(check_jobs) == 1
              and queue.active_job("doc-old-1", job_type="check") is not None)
        with patch.object(queue, "run_check_job", return_value={"id": run["id"]}):
            queue.drain_once()
        check("check 任务回写 checkRunId",
              store.get_job(check_jobs[0]["id"])["checkRunId"] == run["id"])

        # 删除带核查记录与历史抽取/复核/任务的文档，外键级联不报错
        store.delete_document("doc-old-1")
        check("删除老文档级联清理干净",
              store.get_document("doc-old-1") is None
              and store.list_check_runs("doc-old-1") == []
              and store.get_extraction("ext-old-1") is None
              and store.list_reviews("ext-old-1") == []
              and store.get_job("job-old-1") is None)
        check("另一条老文档未受影响", store.get_document("doc-old-2") is not None)


def main() -> int:
    with patch.object(store, "DB_PATH", _DB_PATH):
        test_migration_columns_and_backfill()
        test_legacy_data_readable_and_writable()
        test_legacy_check_lifecycle_and_cascade()
    print("\nALL MIGRATION TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
