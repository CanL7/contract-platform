"""PR-0 底座单测：场景包加载、CheckResult 契约、老库平滑迁移、外键级联与队列多任务类型。"""

from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# 独立临时库，不污染开发库
_TMP = tempfile.TemporaryDirectory()
os.environ["PLATFORM_DB"] = str(Path(_TMP.name) / "packs_base.db")

from fastapi.testclient import TestClient  # noqa: E402

from app import packs, queue, store  # noqa: E402
from app.api import app  # noqa: E402


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"[FAIL] {name}: {detail}")
    print(f"[PASS] {name}")


def test_packs_loader_and_api() -> None:
    items = packs.list_packs()
    ids = [item.id for item in items]
    check("加载默认合同包与演示包", "contract" in ids and "demo" in ids, str(ids))
    check("默认合同包排首位", ids[0] == "contract", str(ids))

    contract = packs.get_pack("contract")
    demo = packs.get_pack("demo")
    check("合同包 12 字段", len(contract.defaultTemplate.fields) == 12)
    check("演示包 3 字段且无知识库", len(demo.defaultTemplate.fields) == 3 and demo.knowledgeBase is None)

    sample = packs.CheckResult(
        ruleId="chk-demo-required",
        ruleTitle="必填校验",
        kind="deterministic",
        status="pass",
        severity="high",
        message="字段齐全",
    )
    check("CheckResult 契约校验", sample.evidence.verified is False and sample.status == "pass")

    with TestClient(app) as client:
        health = client.get("/api/health").json()
        check("health 返回 defaultPack 与 packs",
              health.get("defaultPack") == "contract" and len(health.get("packs") or []) >= 2)
        check("health 保留 12 字段向后兼容", len(health.get("fields") or []) == 12)

        listed = client.get("/api/packs")
        check("GET /api/packs 200", listed.status_code == 200)
        detail = client.get("/api/packs/demo")
        check("GET /api/packs/demo 200", detail.status_code == 200 and detail.json()["pack"]["id"] == "demo")
        missing = client.get("/api/packs/nonexistent")
        check("GET /api/packs/nonexistent 404", missing.status_code == 404)


def test_old_db_migration_and_cascade() -> None:
    """构造无 pack_id/kind/check_runs 的旧库，验证 init_db 平滑升级且删文档不报外键错。"""
    legacy_db = Path(_TMP.name) / "legacy.db"
    conn = sqlite3.connect(legacy_db)
    conn.executescript(
        """
        CREATE TABLE documents (
            id TEXT PRIMARY KEY, filename TEXT NOT NULL, kind TEXT NOT NULL,
            pages INTEGER DEFAULT 0, chars INTEGER DEFAULT 0, stored_path TEXT, created_at TEXT NOT NULL
        );
        CREATE TABLE extractions (
            id TEXT PRIMARY KEY, document_id TEXT NOT NULL, model_requested TEXT, model_used TEXT,
            provider TEXT, fallback INTEGER DEFAULT 0, fields_json TEXT, missing_json TEXT,
            warnings_json TEXT, rejected_json TEXT, stats_json TEXT, rules_json TEXT,
            latency_ms INTEGER DEFAULT 0, created_at TEXT NOT NULL
        );
        CREATE TABLE rules (
            id TEXT PRIMARY KEY, title TEXT NOT NULL, content TEXT NOT NULL, scope TEXT DEFAULT 'general',
            fields_json TEXT, source_json TEXT, status TEXT DEFAULT 'draft', priority INTEGER DEFAULT 50,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE reviews (
            id TEXT PRIMARY KEY, extraction_id TEXT NOT NULL, corrections_json TEXT, note TEXT, created_at TEXT NOT NULL
        );
        CREATE TABLE jobs (
            id TEXT PRIMARY KEY, document_id TEXT NOT NULL, model TEXT, scope TEXT DEFAULT 'general',
            status TEXT NOT NULL DEFAULT 'queued', error TEXT, extraction_id TEXT,
            created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT
        );
        CREATE TABLE templates (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1,
            fields_json TEXT NOT NULL, builtin INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        INSERT INTO documents VALUES ('doc-old', 'old.txt', 'text', 1, 20, '', '2026-01-01T00:00:00');
        INSERT INTO rules VALUES ('rule-old', '旧规则', '旧规则正文至少四个字', 'general', '[]', '{}', 'active', 50, '2026-01-01T00:00:00', '2026-01-01T00:00:00');
        """
    )
    conn.commit()
    conn.close()

    with patch.object(store, "DB_PATH", legacy_db):
        store.init_db()
        doc = store.get_document("doc-old")
        check("旧库文档默认 packId=contract", doc is not None and doc["packId"] == "contract")
        old_rules = store.list_rules()
        check("旧库规则默认 kind=extract 且可查", len(old_rules) == 1 and old_rules[0]["packId"] == "contract")

        run = store.create_check_run({"documentId": "doc-old", "packId": "demo", "summary": {"pass": 1}})
        saved = store.save_check_results(run["id"], "doc-old", [
            {
                "ruleId": "chk-demo-required",
                "ruleTitle": "关键字段齐全性",
                "kind": "deterministic",
                "status": "pass",
                "severity": "high",
                "message": "齐全",
                "evidence": {"quote": "PO-001", "page": 1, "offsetStart": 0, "offsetEnd": 6, "verified": True},
            }
        ])
        check("核查结果落库可查", len(saved) == 1 and saved[0]["evidence"]["verified"] is True)

        # 同文档允许同时排队 extract 与 check 两类任务；check 不阻塞 extract 判重
        j_chk = queue.enqueue_check(["doc-old"], "deepseek-flash", pack_id="demo")
        check("check 任务不阻塞 extract 活跃检测", queue.active_job("doc-old") is None)
        check("按 job_type=check 可查到活跃核查任务", queue.active_job("doc-old", job_type="check") is not None)
        j_ext = queue.enqueue(["doc-old"], "deepseek-flash")
        check("同文档并行排队 extract 与 check", len(j_ext) == 1 and len(j_chk) == 1)

        with patch("app.queue.run_check_job", return_value={"id": run["id"]}):
            with patch("app.queue.extract_document", return_value={"id": "ext-fake"}):
                queue.drain_once()
                queue.drain_once()
        check("check 任务正确回写 checkRunId",
              store.get_job(j_chk[0]["id"])["checkRunId"] == run["id"])

        # 删带核查记录的文档不报外键错误
        store.delete_document("doc-old")
        check("删除带核查记录的文档级联清理",
              store.get_document("doc-old") is None and store.list_check_runs("doc-old") == [])


def test_checks_skeleton_api() -> None:
    with TestClient(app) as client:
        doc = store.create_document("demo.txt", "text", 1, 10, "", pack_id="demo")
        try:
            runs = client.get(f"/api/documents/{doc['id']}/checks")
            check("GET /api/documents/{id}/checks 200", runs.status_code == 200 and runs.json()["runs"] == [])
            post = client.post(f"/api/documents/{doc['id']}/checks", json={"packId": "demo"})
            check("POST /api/documents/{id}/checks 骨架返回 501", post.status_code == 501)
            bad_pack = client.post(f"/api/documents/{doc['id']}/checks", json={"packId": "nope"})
            check("POST /api/documents/{id}/checks 未知 pack 404", bad_pack.status_code == 404)
            not_found = client.get("/api/checks/chk-nope")
            check("GET /api/checks/chk-nope 404", not_found.status_code == 404)
        finally:
            store.delete_document(doc["id"])


def main() -> int:
    test_packs_loader_and_api()
    test_old_db_migration_and_cascade()
    test_checks_skeleton_api()
    print("\nALL PR-0 BASE TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
