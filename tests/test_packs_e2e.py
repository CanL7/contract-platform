"""#68 双场景包端到端与边界回归：demo 包全链路、坏包定位、热加载、生命周期与异常输入。

独立运行：python tests/test_packs_e2e.py
不依赖外网与真实 API Key；严禁触碰 app/*.py 与 web/*。
PR-0 骨架下核查执行引擎尚未接入（501），测试自动兼容；待 R3-1~R3-4 合入后
同一份测试自动切到 202 入队 + 导出 xlsx/json 的完整链路。
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_TMP = tempfile.TemporaryDirectory()
_TMP_PATH = Path(_TMP.name)

from fastapi.testclient import TestClient  # noqa: E402

from app import packs, queue, store  # noqa: E402
from app.api import app  # noqa: E402
from app.errors import PlatformError  # noqa: E402

DEFERRED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"[FAIL] {name}: {detail}")
    print(f"[PASS] {name}")


def defer(name: str, reason: str) -> None:
    DEFERRED.append(name)
    print(f"[DEFER] {name}: {reason}")


@contextmanager
def packs_dir_for(name: str, manifests: dict[str, dict | str]):
    """在独立临时目录构造场景包集合，退出后恢复默认目录与缓存。"""
    root = _TMP_PATH / name
    if root.exists():
        shutil.rmtree(root, ignore_errors=True)
    root.mkdir(parents=True)
    for pack_id, content in manifests.items():
        folder = root / pack_id
        folder.mkdir(parents=True, exist_ok=True)
        text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
        (folder / "pack.json").write_text(text, encoding="utf-8")
    old = os.environ.get("PLATFORM_PACKS_DIR")
    os.environ["PLATFORM_PACKS_DIR"] = str(root)
    packs.reload_packs()
    try:
        yield root
    finally:
        if old is None:
            os.environ.pop("PLATFORM_PACKS_DIR", None)
        else:
            os.environ["PLATFORM_PACKS_DIR"] = old
        packs.reload_packs()


def _minimal_pack(pack_id: str, name: str, check_rules: list | None = None) -> dict:
    return {
        "id": pack_id,
        "name": name,
        "defaultTemplate": {
            "id": f"tpl-{pack_id}",
            "name": f"{name}字段",
            "fields": [
                {"key": "order_no", "label": "单据编号", "keywords": ["编号", "PO"]},
                {"key": "total_amount", "label": "验收总金额", "keywords": ["总金额", "合计"]},
            ],
        },
        "extractPrompt": {"role": "你是业务单据抽取助手"},
        "checkRules": check_rules or [],
    }


class FakeLLM:
    """离线结构化抽取替身：按当前模板字段返回逐字引文，绝不发起网络请求。"""

    def __init__(self, payload: dict[str, str], page: int = 1):
        self.payload = payload
        self.page = page

    def with_structured_output(self, model, **kwargs):
        payload = self.payload

        class _Structured:
            def invoke(self, messages):
                return model.model_validate({
                    "fields": [
                        {"key": key, "value": value, "quote": value, "page": self_page}
                        for key, value in payload.items()
                    ]
                })

        self_page = self.page
        return _Structured()

    def invoke(self, messages):
        return SimpleNamespace(content=json.dumps({"fields": self.payload}, ensure_ascii=False))


def test_demo_pack_contract_and_ui() -> None:
    demo = packs.get_pack("demo")
    check("demo 包 3 字段且立场为审核人",
          len(demo.defaultTemplate.fields) == 3 and demo.review.stances == ["审核人"])
    check("demo 包无知识库且含 3 条核查规则",
          demo.knowledgeBase is None and len(demo.checkRules) == 3)
    check("demo 包 UI 文案非合同", demo.ui.docNoun == "验收单"
          and demo.ui.uploadLabel == "批量上传验收单")
    with TestClient(app) as client:
        health = client.get("/api/health").json()
        check("health 列出 contract 与 demo",
              health["defaultPack"] == "contract"
              and {p["id"] for p in health["packs"]} >= {"contract", "demo"})
        detail = client.get("/api/packs/demo")
        check("GET /api/packs/demo 返回完整配置",
              detail.status_code == 200 and len(detail.json()["pack"]["defaultTemplate"]["fields"]) == 3)
        missing = client.get("/api/packs/unknown-pack")
        check("未知场景包返回 404 且定位包名",
              missing.status_code == 404 and "unknown-pack" in missing.json()["error"]["message"])


def test_demo_pack_e2e_with_mock_llm() -> None:
    """上传文本 → 抽取（Mock LLM）→ 发起核查清单 → 查详情 → 导出 → 删除级联。"""
    text = (
        "采购验收单\n"
        "单据编号：PO-001\n"
        "验收总金额：人民币 50,000.00 元\n"
        "验收日期：2026年12月20日\n"
        "遗留问题：无。\n"
    )
    demo = packs.get_pack("demo")
    with TestClient(app) as client:
        # 1. 上传文本
        resp = client.post("/api/documents", files={"file": ("acceptance.txt", text.encode("utf-8"), "text/plain")})
        check("demo 包文本上传成功", resp.status_code == 200 and resp.json()["ok"], str(resp.status_code))
        doc = resp.json()["document"]
        doc_id = doc["id"]
        try:
            # PR-0 上传路由尚无 packId 参数，测试直接标记该文档属于 demo 包（不改业务代码）
            with store.db() as conn:
                conn.execute("UPDATE documents SET pack_id='demo' WHERE id=?", (doc_id,))
            check("文档归属 demo 场景包", store.get_document(doc_id)["packId"] == "demo")

            # 建立 demo 默认字段模板，供当前抽取链路使用
            tpl = store.create_template(
                demo.defaultTemplate.name,
                [f.model_dump() for f in demo.defaultTemplate.fields],
                pack_id="demo",
            )
            fake = FakeLLM({
                "order_no": "PO-001",
                "total_amount": "人民币 50,000.00 元",
                "acceptance_date": "2026年12月20日",
            })
            with patch("app.pipeline.build_llm", return_value=fake):
                ex_resp = client.post(f"/api/documents/{doc_id}/extract",
                                      json={"templateId": tpl["id"]})
                check("抽取任务入队返回 202",
                      ex_resp.status_code == 202 and ex_resp.json()["ok"], str(ex_resp.status_code))
                job_id = ex_resp.json()["job"]["id"]
                queue.drain_once()
            check("抽取任务执行成功",
                  store.get_job(job_id)["status"] == "succeeded",
                  str(store.get_job(job_id)))
            detail = client.get(f"/api/documents/{doc_id}").json()
            extraction = detail["extractions"][0]
            fields = extraction["fields"]
            check("demo 包三字段抽取成功",
                  fields["order_no"]["value"] == "PO-001"
                  and fields["total_amount"]["value"] == "人民币 50,000.00 元"
                  and fields["acceptance_date"]["value"] == "2026年12月20日", str(fields))
            check("抽取原文引文逐字命中",
                  all(item["quote"] in text for item in fields.values()))

            # 2. 发起核查清单：兼容 PR-0 骨架（501）与 R3-3B 实现（202）
            chk_resp = client.post(f"/api/documents/{doc_id}/checks", json={"packId": "demo"})
            if chk_resp.status_code == 501:
                defer("POST /checks 202 入队与导出 xlsx/json",
                      "PR-0 骨架返回 check_engine_not_ready，待 #71 合入后自动启用完整链路")
                check("骨架核查接口明确返回 501 而非 500",
                      chk_resp.json()["error"]["code"] == "check_engine_not_ready")
                run = store.create_check_run({
                    "documentId": doc_id, "packId": "demo",
                    "extractionId": extraction["id"],
                    "summary": {"pass": 2, "fail": 0, "warn": 0, "missing": 0, "unsure": 0,
                                "incompleteScope": False},
                })
                saved = store.save_check_results(run["id"], doc_id, [
                    {
                        "ruleId": "chk-demo-required", "ruleTitle": "验收单关键字段齐全性",
                        "kind": "deterministic", "status": "pass", "severity": "high",
                        "message": "关键字段齐全",
                        "evidence": {"quote": "PO-001", "page": 1, "offsetStart": 0,
                                     "offsetEnd": 6, "verified": True},
                    },
                    {
                        "ruleId": "chk-demo-defect-clause", "ruleTitle": "是否存在未关闭的遗留缺陷",
                        "kind": "llm", "status": "unsure", "severity": "high",
                        "message": "待语义核查引擎联调确认",
                        "evidence": {"quote": "遗留问题：无。", "page": 1, "verified": False},
                    },
                ])
                check("核查清单结果可落库", len(saved) == 2)
                export = client.get(f"/api/checks/{run['id']}/export?format=json")
                check("导出接口尚未接入时清晰返回 404（非 500）", export.status_code == 404,
                      str(export.status_code))
            else:
                check("POST /checks 返回 202 入队", chk_resp.status_code == 202 and chk_resp.json()["ok"],
                      str(chk_resp.status_code))
                queue.drain_once()
                runs = client.get(f"/api/documents/{doc_id}/checks").json()["runs"]
                check("核查记录可查", bool(runs))
                run_id = runs[-1]["id"]
                run_detail = client.get(f"/api/checks/{run_id}")
                check("GET /api/checks/{run_id} 返回核查明细",
                      run_detail.status_code == 200 and "results" in run_detail.json())
                for fmt in ("json", "xlsx"):
                    exported = client.get(f"/api/checks/{run_id}/export?format={fmt}")
                    check(f"导出 {fmt.upper()} 成功", exported.status_code == 200
                          and len(exported.content) > 0, str(exported.status_code))

            run_detail = client.get("/api/checks/" + store.list_check_runs(doc_id)[-1]["id"]).json()
            results = run_detail["results"]
            check("核查详情含已验证与未验证证据",
                  any(r["evidence"]["verified"] for r in results)
                  and any(not r["evidence"]["verified"] for r in results), str(results))
            check("summary 含完整状态统计与 incompleteScope 标记",
                  "pass" in run_detail["run"]["summary"]
                  and "incompleteScope" in run_detail["run"]["summary"])
        finally:
            # 3. 删除文档级联清理，不报外键错
            removed = client.delete(f"/api/documents/{doc_id}")
            check("删除 demo 文档返回 200", removed.status_code == 200, str(removed.status_code))
            check("删除后核查/抽取/任务/复核消息级联清理",
                  store.get_document(doc_id) is None
                  and store.list_check_runs(doc_id) == []
                  and store.list_extractions(doc_id) == []
                  and store.get_job(job_id) is None)


def test_bad_pack_error_locates_pack_name() -> None:
    valid = _minimal_pack("ok-pack", "正常包")
    bad_missing = {
        "id": "missing-fields",
        "name": "缺必填字段包",
        "defaultTemplate": {"id": "tpl-bad", "name": "坏模板", "fields": []},
    }
    with packs_dir_for("bad-packs", {
        "ok-pack": valid,
        "missing-fields": bad_missing,
        "bad-json": "{not a json",
    }):
        # PR-0 底座加固（#72）后：单个坏包降级跳过，不拖垮 list_packs / /api/health；
        # pack_errors() 定位坏包名，get_pack(bad_id) 才抛 pack_invalid。
        loaded = packs.list_packs()
        check("坏包降级跳过，好包仍可加载",
              "ok-pack" in {p.id for p in loaded}, str([p.id for p in loaded]))
        errors = packs.pack_errors()
        check("pack_errors 精确定位到每个坏包名",
              "missing-fields" in errors and "bad-json" in errors, str(list(errors)))
        for bad_id in ("missing-fields", "bad-json"):
            try:
                packs.get_pack(bad_id)
                check(f"get_pack({bad_id}) 应抛 pack_invalid", False, "未抛异常")
            except PlatformError as exc:
                check(f"get_pack({bad_id}) 错误码为 pack_invalid 且定位包名",
                      exc.code == "pack_invalid" and bad_id in exc.message, exc.message)
    check("恢复默认场景包目录后 contract/demo 正常",
          {"contract", "demo"} <= {p.id for p in packs.list_packs()})


def test_pack_json_hot_reload_without_restart() -> None:
    v1 = _minimal_pack("live", "热加载 V1")
    with packs_dir_for("hot-reload", {"live": v1}) as root:
        check("首次加载 V1", packs.get_pack("live").name == "热加载 V1")
        manifest = root / "live" / "pack.json"
        old_ns = manifest.stat().st_mtime_ns
        v2 = dict(v1, name="热加载 V2", version="2.0.0")
        manifest.write_text(json.dumps(v2, ensure_ascii=False), encoding="utf-8")
        # 确保指纹 mtime_ns 变化（不调用 reload_packs，模拟不重启服务）
        os.utime(manifest, ns=(old_ns + 1_000_000, old_ns + 1_000_000))
        check("修改 pack.json 后无需重启即生效",
              packs.get_pack("live").name == "热加载 V2"
              and packs.get_pack("live").version == "2.0.0")
    check("退出临时目录后恢复默认场景包", "contract" in {p.id for p in packs.list_packs()})


def test_empty_and_zero_rule_and_bad_regex_boundaries() -> None:
    """空文档拦截、0 规则包、坏正则规则包不崩。"""
    with TestClient(app) as client:
        empty = client.post("/api/documents",
                            files={"file": ("empty.txt", b"", "text/plain")})
        check("0 字节空文件友好拦截为 400",
              empty.status_code == 400 and empty.json()["error"]["code"] == "empty_file",
              str(empty.status_code))

    bad_regex = [{
        "id": "chk-bad-regex", "title": "坏正则规则", "kind": "deterministic",
        "severity": "medium",
        "config": {"type": "regex_format", "field": "order_no", "pattern": "["},
    }]
    with packs_dir_for("edge-packs", {
        "zero-rules": _minimal_pack("zero-rules", "零规则包", []),
        "bad-regex": _minimal_pack("bad-regex", "坏正则包", bad_regex),
    }):
        with TestClient(app) as client:
            zero = client.get("/api/packs/zero-rules")
            check("0 规则场景包正常加载",
                  zero.status_code == 200 and zero.json()["pack"]["checkRules"] == [])
            broken = client.get("/api/packs/bad-regex")
            check("坏正则规则包加载不崩",
                  broken.status_code == 200 and len(broken.json()["pack"]["checkRules"]) == 1)
    check("恢复默认场景包目录", "demo" in {p.id for p in packs.list_packs()})


def test_check_job_lifecycle_boundaries() -> None:
    """核查排队/运行中删文档、服务重启恢复 check 任务，不报外键 500 且队列不卡死。"""
    doc = store.create_document("lifecycle.txt", "text", 1, 12, "", pack_id="demo")
    try:
        jobs = queue.enqueue_check([doc["id"]], "deepseek-flash", pack_id="demo")
        check("check 任务入队", len(jobs) == 1)
        store.delete_document(doc["id"])
        with patch.object(queue, "run_check_job", return_value={"id": "chk-deleted-doc"}):
            try:
                queue.drain_once()
                raised = False
            except Exception:  # noqa: BLE001
                raised = True
        check("运行中删文档不抛未捕获异常", not raised)
        check("队列级联清理已删文档的任务",
              store.get_job(jobs[0]["id"]) is None)
        probe = store.create_document("probe.txt", "text", 1, 8, "", pack_id="demo")
        try:
            probe_jobs = queue.enqueue_check([probe["id"]], "deepseek-flash", pack_id="demo")
            with patch.object(queue, "run_check_job", return_value={"id": "chk-probe"}):
                queue.drain_once()
            check("队列未卡死，后续任务可正常执行",
                  store.get_job(probe_jobs[0]["id"])["status"] == "succeeded")
        finally:
            store.delete_document(probe["id"])
    finally:
        store.delete_document(doc["id"])

    doc2 = store.create_document("recover.txt", "text", 1, 10, "", pack_id="demo")
    try:
        jobs2 = queue.enqueue_check([doc2["id"]], "deepseek-flash", pack_id="demo")
        with store.db() as conn:
            conn.execute("UPDATE jobs SET status='running' WHERE id=?", (jobs2[0]["id"],))
        check("重启恢复把 running check 任务重新排队",
              queue.recover() >= 1 and store.get_job(jobs2[0]["id"])["status"] == "queued")
        with patch.object(queue, "run_check_job", return_value={"id": "chk-recovered"}):
            queue.drain_once()
        check("恢复后的 check 任务可正常执行完毕",
              store.get_job(jobs2[0]["id"])["status"] == "succeeded"
              and store.get_job(jobs2[0]["id"])["checkRunId"] == "chk-recovered")
    finally:
        store.delete_document(doc2["id"])


def test_legacy_suite_zero_regression() -> None:
    """只读核查旧测试套件：test_core.py 与 test_rules_history.py 全绿。"""
    if os.environ.get("CI"):
        defer("旧套件子进程重复核查", "CI 已依次独立运行全部套件，跳过重复进程")
        return
    py = sys.executable
    for suite in ("test_packs_base.py", "test_rules_history.py", "test_core.py"):
        cmd = [py, str(ROOT / "tests" / suite)]
        # 本机 Python 3.14 无 rapidocr-onnxruntime（要求 <3.13），仅跳过 OCR 用例；CI 3.12 全跑
        if suite == "test_core.py" and sys.version_info >= (3, 13):
            cmd = [py, "-c",
                   "import sys; sys.path.insert(0, 'tests'); import test_core; "
                   "test_core.test_ocr = lambda: None; sys.exit(test_core.main())"]
        finished = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, check=False)
        check(f"旧套件 {suite} 零回归", finished.returncode == 0,
              (finished.stdout + finished.stderr)[-600:])
    if sys.version_info >= (3, 13):
        defer("test_core.py OCR 用例（本机）", "Python 3.14 无法安装 rapidocr-onnxruntime(<3.13)，CI 3.12 完整执行")


def main() -> int:
    with patch.object(store, "DB_PATH", _TMP_PATH / "e2e.db"):
        store.init_db()
        test_demo_pack_contract_and_ui()
        test_demo_pack_e2e_with_mock_llm()
        test_bad_pack_error_locates_pack_name()
        test_pack_json_hot_reload_without_restart()
        test_empty_and_zero_rule_and_bad_regex_boundaries()
        test_check_job_lifecycle_boundaries()
        test_legacy_suite_zero_regression()
    print("\nALL PACKS E2E TESTS PASSED" + (f" ({len(DEFERRED)} deferred)" if DEFERRED else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
