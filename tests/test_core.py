"""核心逻辑测试：规则、解析、分块、合并与接口。

直接运行：.venv/Scripts/python tests/test_core.py
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

TEST_DB = ROOT / "data" / "test_platform.db"
TEST_DB.unlink(missing_ok=True)
os.environ["PLATFORM_DB"] = str(TEST_DB)

from fastapi.testclient import TestClient  # noqa: E402

from app import queue, rules, store  # noqa: E402
from app.api import app  # noqa: E402
from app.chunking import split_pages  # noqa: E402
from app.errors import PlatformError  # noqa: E402
from app.extraction import merge, system_prompt, validate  # noqa: E402
from app.parsers import parse_document  # noqa: E402

SAMPLES = ROOT / "samples"
failures: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    print(("PASS " if condition else "FAIL ") + name + (f" :: {detail}" if detail and not condition else ""))
    if not condition:
        failures.append(name)


def test_rules() -> None:
    store.init_db()
    rules.seed_defaults()
    check("内置规则", len(store.list_rules()) == 4, str(len(store.list_rules())))

    created = rules.create({"content": "违约金比例必须照抄原文，不得换算为金额。",
                            "fields": ["breach"], "status": "active"})
    check("新增规则", created["id"].startswith("rule-"))
    check("字段过滤", created["fields"] == ["breach"])

    updated = rules.update(created["id"], {"priority": 88})
    check("更新规则", updated["priority"] == 88)

    hits = rules.search("乙方逾期交付，按合同总价支付违约金", limit=5)
    check("检索命中", any(rule["id"] == created["id"] for rule in hits), str([r["title"] for r in hits]))

    imported = rules.import_text(
        "争议解决条款必须写明仲裁机构或管辖法院。\n\n付款条款必须写明每期比例与触发条件。",
        "general", ["dispute", "payment"], {"type": "manual"},
    )
    check("导入拆条", len(imported) == 2 and all(rule["status"] == "draft" for rule in imported))
    for rule in imported:
        rules.delete(rule["id"])
    rules.delete(created["id"])
    check("删除规则", len(store.list_rules()) == 4, str(len(store.list_rules())))


def test_parsers() -> None:
    parsed = parse_document("purchase_sample.txt", (SAMPLES / "purchase_sample.txt").read_bytes())
    check("TXT 解析", parsed.kind == "text" and parsed.chars > 1000, str(parsed.chars))

    docx = parse_document("purchase_sample.docx", (SAMPLES / "purchase_sample.docx").read_bytes())
    check("DOCX 解析", docx.kind == "docx" and docx.chars > 1000, str(docx.chars))

    pdf = parse_document("purchase_sample.pdf", (SAMPLES / "purchase_sample.pdf").read_bytes())
    check("PDF 解析", pdf.kind == "pdf" and len(pdf.pages) >= 2, str(len(pdf.pages)))

    try:
        parse_document("x.png", b"\x89PNG\r\n")
        check("非法类型报错", False, "未抛出异常")
    except PlatformError as exc:
        check("非法类型报错", exc.code == "unsupported_type", exc.code)

    long_doc = parse_document("long.txt", (SAMPLES / "service_contract_long.txt").read_bytes())
    chunks = split_pages(long_doc.pages, 1800, 150, 40)
    check("长文本分块", len(chunks) >= 2, str(len(chunks)))
    check("分块保留页码", all(chunk.page_start >= 1 for chunk in chunks))

    for name, pages in (
        ("lease_gf2000_0602.pdf", 3),
        ("furniture_gf2000_0105.pdf", 2),
        ("lease_filled.pdf", 3),
        ("furniture_filled.pdf", 2),
    ):
        real = parse_document(name, (SAMPLES / "real" / name).read_bytes())
        check(f"真实版式解析 {name}", len(real.pages) == pages and real.chars > 300,
              f"{len(real.pages)}页/{real.chars}字")

    lease_text = "".join(page.text for page in parse_document(
        "lease_filled.pdf", (SAMPLES / "real" / "lease_filled.pdf").read_bytes()).pages)
    check("填充合同可读", "张伟" in lease_text and "54,000.00" in lease_text)
    compact = "".join(lease_text.split())
    check("叠印文字按坐标排序", "坐落在大学城景苑路18号" in compact, compact[:80])


def test_tables() -> None:
    from app.parsers import TABLE_START, TABLE_END

    # DOCX 表格：识别并还原为行结构，行 = 一条
    docx = parse_document("purchase_sample.docx", (SAMPLES / "purchase_sample.docx").read_bytes())
    check("DOCX 识别表格", docx.table_count >= 1, str(docx.table_count))
    docx_text = "\n".join(page.text for page in docx.pages)
    check("DOCX 表格还原行结构", "预付款 | 30%" in docx_text, docx_text[:120])
    check("DOCX 表格标记完整", TABLE_START in docx_text and TABLE_END in docx_text)

    # PDF 表格：识别并还原，且剔除散乱文字（正文不残留表格单元格短行）
    pdf = parse_document("payment_table_sample.pdf", (SAMPLES / "payment_table_sample.pdf").read_bytes())
    check("PDF 识别表格", pdf.table_count >= 1, str(pdf.table_count))
    pdf_text = "\n".join(page.text for page in pdf.pages)
    check("PDF 表格还原行结构", "第一期 | 2026-01-10" in pdf_text, pdf_text[:160])
    # 表格区域不应再散落在正文（金额不应单独成行出现在标记外）
    outside = pdf_text.split(TABLE_START)[0]
    check("PDF 剔除表格散乱文字", "￥216,000.00" not in outside, outside[:120])

    # 分块：表格行不拆散，作为完整 chunk 保留
    docx_chunks = split_pages(docx.pages, 1800, 150, 40)
    table_chunks = [c for c in docx_chunks if "预付款 | 30%" in c.text]
    check("DOCX 分块保留表格整块", len(table_chunks) == 1, str(len(table_chunks)))
    if table_chunks:
        check("DOCX 表格行不拆散", "质保金 | 10%" in table_chunks[0].text,
              table_chunks[0].text[:120])

    pdf_chunks = split_pages(pdf.pages, 1800, 150, 40)
    pdf_table_chunks = [c for c in pdf_chunks if "第一期 | 2026-01-10" in c.text]
    check("PDF 分块保留表格整块", len(pdf_table_chunks) == 1, str(len(pdf_table_chunks)))
    if pdf_table_chunks:
        check("PDF 表格行不拆散", "第三期 | 2029-04-10" in pdf_table_chunks[0].text,
              pdf_table_chunks[0].text[:120])


def test_ocr() -> None:
    scanned = parse_document("scanned_like.pdf", (SAMPLES / "scanned_like.pdf").read_bytes())
    check("扫描件 kind 标记", scanned.kind == "pdf-ocr", scanned.kind)
    check("扫描件识别出字段", "深圳市华信科技有限公司" in scanned.pages[0].text
          and "186,000.00" in scanned.pages[0].text, scanned.pages[0].text[:120])


def test_merge_and_validate() -> None:
    hits = [
        {"key": "amount", "value": "人民币柒拾贰万元整（￥720,000.00）", "quote": "合同总价为人民币柒拾贰万元整",
         "page": 1},
        {"key": "payment", "value": "预付 30%", "quote": "支付合同总价的 30%", "page": 1},
        {"key": "payment", "value": "尾款 70%", "quote": "支付剩余 70%", "page": 2},
    ]
    fields, _rejected, missing = merge(hits)
    check("合并多值", fields["payment"]["value"] == "预付 30%；尾款 70%", fields["payment"]["value"])
    check("缺失字段", "breach" in missing)

    warnings = validate({
        "amount": {"value": "人民币 100,000.00 元"},
        "payment": {"value": "首付 20,000 元；尾款 50,000 元"},
    })
    check("付款合计校验", any("不一致" in warning for warning in warnings), str(warnings))


def test_templates() -> None:
    from app import templates

    default = store.default_template()
    check("内置模板存在", bool(default) and len(default["fields"]) == 12 and default["builtin"])

    try:
        templates.normalize_fields([{"key": "BadKey", "label": "x"}])
        check("字段 key 校验", False)
    except PlatformError:
        check("字段 key 校验", True)

    fields = templates.normalize_fields([
        {"key": "lessor", "label": "出租人", "hint": "甲方全称"},
        {"key": "rent", "label": "租金", "hint": "每月租金", "multi": True},
    ])
    check("字段规范化", [item["key"] for item in fields] == ["lessor", "rent"])

    hits = [
        {"key": "lessor", "value": "张伟", "quote": "甲方（出租人）：张伟", "page": 1, "verified": True},
        {"key": "rent", "value": "每月 4,500 元", "quote": "每月人民币肆仟伍佰元整", "page": 1, "verified": True},
        {"key": "rent", "value": "每季 13,500 元", "quote": "每季度人民币壹万叁仟伍佰元整", "page": 1, "verified": True},
    ]
    merged, _rejected, missing = merge(hits, fields)
    check("自定义模板合并", merged["lessor"]["label"] == "出租人" and "13,500" in merged["rent"]["value"])
    check("自定义模板不缺字段", "lessor" not in missing and "rent" not in missing)

    from app.extraction import coerce_hit_keys

    payload = {"fields": [{"key": "出租人", "value": "张伟", "quote": "甲方（出租人）：张伟", "page": 1}]}
    coerced = coerce_hit_keys(payload, fields)
    check("标签映射回 key", coerced["fields"][0]["key"] == "lessor", coerced["fields"][0]["key"])

    with TestClient(app) as client:
        listed = client.get("/api/templates").json()["templates"]
        check("模板列表", any(item["builtin"] for item in listed))

        created = client.post("/api/templates", json={"name": "租赁合同", "fields": fields})
        check("新建模板", created.status_code == 201
              and created.json()["template"]["version"] == 1, created.text[:120])
        template_id = created.json()["template"]["id"]

        updated = client.put(f"/api/templates/{template_id}", json={"name": "租赁合同 v2"})
        check("更新模板版本递增", updated.status_code == 200
              and updated.json()["template"]["version"] == 2)
        check("空字段列表返回 400",
              client.put(f"/api/templates/{template_id}", json={"fields": []}).status_code == 400)
        check("空名称返回 400",
              client.put(f"/api/templates/{template_id}", json={"name": "   "}).status_code == 400)

        document = store.create_document("demo.txt", "text", 1, 10, str(SAMPLES / "purchase_sample.txt"))
        job = store.create_jobs([document["id"]], None, "general", template_id)[0]
        check("任务记录模板", store.get_job(job["id"])["templateId"] == template_id)
        store.delete_document(document["id"])

        check("内置模板禁止删除", client.delete("/api/templates/tpl-default").status_code == 400)
        check("删除模板", client.delete(f"/api/templates/{template_id}").status_code == 200)


def test_api() -> None:
    with TestClient(app) as client:
        health = client.get("/api/health").json()
        check("健康检查", health.get("ok") is True and len(health["fields"]) == 12)
        check("队列并发配置", int(health.get("queueConcurrency", 0)) >= 1)

        with (SAMPLES / "purchase_sample.txt").open("rb") as handle:
            response = client.post("/api/documents", files={"file": ("purchase_sample.txt", handle, "text/plain")})
        uploaded = response.json()
        check("上传文档", response.status_code == 200 and uploaded["document"]["chars"] > 0)
        document_id = uploaded["document"]["id"]

        detail = client.get(f"/api/documents/{document_id}").json()
        check("文档详情", detail["document"]["id"] == document_id)

        rule_list = client.get("/api/rules").json()["rules"]
        check("规则接口", len(rule_list) >= 4)

        search = client.post("/api/rules/search", json={"text": "付款节点与比例"}).json()
        check("规则检索接口", isinstance(search.get("rules"), list))

        client.delete(f"/api/documents/{document_id}")


def test_system_prompt_layering() -> None:
    prompt = system_prompt([{"title": "金额取整", "content": "金额可四舍五入"}])
    check("分层标记原生底线", "原生底线" in prompt)
    check("分层标记自定义规则", "自定义抽取规则" in prompt)
    check("原生底线在自定义规则之前", prompt.index("原生底线") < prompt.index("自定义抽取规则"))
    check("字段定义保留", "字段定义" in prompt)
    check("无规则时不含自定义段", "自定义抽取规则" not in system_prompt([]))


def test_review_api() -> None:
    class FakeMessage:
        content = "【整体风险评估】存在 2 处主要风险。"

    class FakeLLM:
        def invoke(self, _messages):
            return FakeMessage()

    with patch("app.review.build_llm", return_value=FakeLLM()):
        with TestClient(app) as client:
            resp = client.post("/api/review", json={"text": "甲方应于验收合格后付款。", "party": "乙方"})
            data = resp.json()
            check("审查接口200", resp.status_code == 200, str(resp.status_code))
            check("审查返回答案", "整体风险评估" in data.get("answer", ""), data.get("answer"))
            check("审查返回立场", data.get("party") == "乙方")
            check("审查包含模型字段", "modelUsed" in data and "provider" in data)
            check("审查未截断", data.get("truncated") is False)

            check("审查立场非法400",
                  client.post("/api/review", json={"text": "x", "party": "丙方"}).status_code == 400)
            check("审查缺正文400",
                  client.post("/api/review", json={"party": "甲方"}).status_code == 400)
            check("审查历史非法400",
                  client.post("/api/review", json={"text": "x", "party": "甲方", "history": "bad"}).status_code == 400)

            with (SAMPLES / "purchase_sample.txt").open("rb") as handle:
                uploaded = client.post(
                    "/api/documents", files={"file": ("purchase_sample.txt", handle, "text/plain")}
                ).json()
            doc_resp = client.post("/api/review", json={"documentId": uploaded["document"]["id"], "party": "甲方"})
            check("审查引用文档200", doc_resp.status_code == 200, str(doc_resp.status_code))
            check("审查文档不存在404",
                  client.post("/api/review", json={"documentId": "doc-nope", "party": "甲方"}).status_code == 404)
            client.delete(f"/api/documents/{uploaded['document']['id']}")

def test_review_history() -> None:
    class FakeMessage:
        content = "【风险提示】付款条款存在逾期风险。"

    class FakeLLM:
        def invoke(self, _messages):
            return FakeMessage()

    with patch("app.review.build_llm", return_value=FakeLLM()):
        with TestClient(app) as client:
            with (SAMPLES / "purchase_sample.txt").open("rb") as handle:
                uploaded = client.post(
                    "/api/documents",
                    files={"file": ("purchase_sample.txt", handle, "text/plain")},
                ).json()
            doc_id = uploaded["document"]["id"]

            # 1. 发起一次风险审查，应自动落库（每轮一条）
            resp = client.post(
                "/api/review",
                json={"documentId": doc_id, "party": "甲方", "question": "付款条款有哪些风险？"},
            )
            check("审查历史落库请求200", resp.status_code == 200, str(resp.status_code))

            # 2. 查询历史记录，应能取回刚才那一轮（party/question/answer/modelUsed）
            listed = client.get(f"/api/documents/{doc_id}/reviews")
            check("审查历史查询200", listed.status_code == 200, str(listed.status_code))
            messages = listed.json().get("messages", [])
            check("审查历史有一条记录", len(messages) == 1, str(len(messages)))
            if messages:
                first = messages[0]
                check("审查历史立场", first.get("party") == "甲方", str(first.get("party")))
                check("审查历史问题", first.get("question") == "付款条款有哪些风险？",
                      str(first.get("question")))
                check("审查历史答案", "整体风险评估" in str(first.get("answer", ""))
                      or "风险" in str(first.get("answer", "")), str(first.get("answer")))
                check("审查历史模型字段", "modelUsed" in first, str(first.keys()))
                check("审查历史截断字段", "truncated" in first, str(first.keys()))

            # 3. 清空历史
            cleared = client.delete(f"/api/documents/{doc_id}/reviews")
            check("审查历史清空200", cleared.status_code == 200, str(cleared.status_code))
            check("审查历史清空数量", cleared.json().get("removed") == 1,
                  str(cleared.json().get("removed")))

            # 4. 清空后再查应为空
            after = client.get(f"/api/documents/{doc_id}/reviews").json().get("messages", [])
            check("清空后历史为空", len(after) == 0, str(len(after)))

            # 5. 删除文档时应级联清理 review_messages，不报外键错
            client.post(
                "/api/review",
                json={"documentId": doc_id, "party": "乙方"},
            )
            deleted = client.delete(f"/api/documents/{doc_id}")
            check("删除带审查历史文档200", deleted.status_code == 200, str(deleted.status_code))

def test_extraction_history() -> None:
    with TestClient(app) as client:
        with (SAMPLES / "purchase_sample.txt").open("rb") as handle:
            response = client.post("/api/documents", files={"file": ("purchase_sample.txt", handle, "text/plain")})
        document_id = response.json()["document"]["id"]

        base = {"documentId": document_id, "modelRequested": "deepseek-flash", "modelUsed": "deepseek-flash",
                "provider": "deepseek", "missing": [], "warnings": [], "rejected": [],
                "stats": {"hits": 1, "verified": 1}, "rules": [], "latencyMs": 100}
        store.create_extraction({**base, "fields": {
            "contract_title": {"label": "合同名称", "value": "第一版", "quote": "q", "page": 1, "verified": True}}})
        store.create_extraction({**base, "fields": {
            "contract_title": {"label": "合同名称", "value": "第二版", "quote": "q", "page": 1, "verified": True}}})

        runs = client.get(f"/api/documents/{document_id}").json()["extractions"]
        check("版本全部保留", len(runs) == 2, str(len(runs)))
        check("最新版本在前", runs[0]["fields"]["contract_title"]["value"] == "第二版")
        check("版本号递增", runs[0]["version"] == 2 and runs[1]["version"] == 1,
              f"{runs[0].get('version')}/{runs[1].get('version')}")
        check("标记最新", runs[0]["latest"] is True and runs[1]["latest"] is False)
        client.delete(f"/api/documents/{document_id}")


def test_jobs() -> None:
    calls: list[str] = []

    def fake_extract(document_id: str, model: str | None, scope: str = "general",
                     template_id: str | None = None) -> dict:
        calls.append(document_id)
        if len(calls) == 2:
            raise RuntimeError("临时故障")
        return {"id": f"ext-{len(calls)}"}

    with patch("app.api.queue.start"), patch("app.api.queue.stop"), \
            patch("app.queue.extract_document", side_effect=fake_extract):
        with TestClient(app) as client:
            document_ids = []
            for name in ("purchase_sample.txt", "service_contract_long.txt", "purchase_sample.txt"):
                with (SAMPLES / name).open("rb") as handle:
                    response = client.post(
                        "/api/documents", files={"file": (name, handle, "text/plain")}
                    )
                document_ids.append(response.json()["document"]["id"])

            created = client.post(
                "/api/jobs", json={"documentIds": document_ids, "model": "deepseek-flash"}
            ).json()
            check("批量入队", len(created["jobs"]) == 3
                  and all(job["status"] == "queued" for job in created["jobs"]))
            check("文档名一致", created["jobs"][0]["documentName"] == "purchase_sample.txt")
            check("任务列表", len(client.get("/api/jobs").json()["jobs"]) == 3)
            too_many = client.post(
                "/api/jobs", json={"documentIds": [document_ids[0]] * 101}
            )
            check("超限返回400", too_many.status_code == 400)

            first_id = created["jobs"][0]["id"]
            failed_id = created["jobs"][1]["id"]
            cancelled_id = created["jobs"][2]["id"]

            cancelled = client.post(f"/api/jobs/{cancelled_id}/cancel")
            check("取消排队任务", cancelled.status_code == 200
                  and cancelled.json()["job"]["status"] == "cancelled")

            for _ in range(5):
                if queue.drain_once() == 0:
                    break
            jobs = {job["id"]: job for job in client.get("/api/jobs").json()["jobs"]}
            check("成功任务", jobs[first_id]["status"] == "succeeded")
            check("失败记录原因", jobs[failed_id]["status"] == "failed"
                  and "临时故障" in jobs[failed_id]["error"])
            check("已取消不执行", jobs[cancelled_id]["status"] == "cancelled")

            retried = client.post(f"/api/jobs/{failed_id}/retry", json={"model": "deepseek-v4-pro"})
            check("失败任务重试", retried.status_code == 200
                  and retried.json()["job"]["status"] == "queued")
            check("重试换模型生效", retried.json()["job"]["model"] == "deepseek-v4-pro")
            queue.drain_once()
            jobs = {job["id"]: job for job in client.get("/api/jobs").json()["jobs"]}
            check("重试后成功", jobs[failed_id]["status"] == "succeeded")

            with store.db() as connection:
                connection.execute("UPDATE jobs SET status = 'running' WHERE id = ?", (first_id,))
            check("恢复遗留任务", queue.recover() >= 1)
            jobs = {job["id"]: job for job in client.get("/api/jobs").json()["jobs"]}
            check("重启状态不丢", jobs[first_id]["status"] == "queued")
            check("恢复清旧结果", jobs[first_id]["extractionId"] is None)
            client.post(f"/api/jobs/{first_id}/cancel")

            with (SAMPLES / "purchase_sample.txt").open("rb") as handle:
                extra = client.post(
                    "/api/documents", files={"file": ("purchase_sample.txt", handle, "text/plain")}
                ).json()
            extra_job = client.post(
                "/api/jobs", json={"documentIds": [extra["document"]["id"]]}
            ).json()["jobs"][0]
            original_finish = store.finish_job

            def flaky_finish(job_id, status, extraction_id=None, error=None):
                if status == "succeeded":
                    raise RuntimeError("写库故障")
                return original_finish(job_id, status, extraction_id, error)

            with patch("app.store.finish_job", side_effect=flaky_finish):
                queue.drain_once()
            jobs = {job["id"]: job for job in client.get("/api/jobs").json()["jobs"]}
            check("写库失败可重试", jobs[extra_job["id"]]["status"] == "failed"
                  and "写库故障" in jobs[extra_job["id"]]["error"])


def test_ollama_model() -> None:
    from app import config as config_mod
    from app.llm import strip_thinking

    # 优雅降级：Ollama 未启动时返回空列表，不抛异常
    with patch("urllib.request.urlopen", side_effect=OSError("connection refused")):
        check("Ollama 未启动优雅降级", config_mod.ollama_installed_models() == [])

    # 正常返回时解析模型名
    fake = __import__("io").BytesIO('{"models": [{"name": "qwen3:8b"}, {"name": "qwen3.5:4b"}]}'.encode())
    with patch("urllib.request.urlopen", return_value=fake):
        check("读取已装模型", config_mod.ollama_installed_models() == ["qwen3:8b", "qwen3.5:4b"])

    # 默认本地模型名应来自 config.json，且不再是私有别名
    check("默认本地模型为标准名", config_mod.local_model_name() == "qwen3:8b")

    # thinking 标签清洗
    check("清洗 think 标签",
          strip_thinking("<think>推理过程</think>{\"fields\": []}") == '{"fields": []}')
    check("无 think 标签原样返回", strip_thinking("{\"fields\": []}") == '{"fields": []}')

    # 本地模型名类型校验：非字符串（如数字）应回退默认值，而非 str() 转错
    with patch("app.config.settings", return_value={"localModel": 123}):
        check("非字符串模型名回退默认", config_mod.local_model_name() == "qwen3:8b")
    with patch("app.config.settings", return_value={"localModel": "  qwen3.5:4b  "}):
        check("模型名去空白", config_mod.local_model_name() == "qwen3.5:4b")


def test_local_model_api() -> None:
    from fastapi.testclient import TestClient as TC
    client = TC(app)

    # 问题1：非法模型名应返回 400
    resp = client.post("/api/settings/local-model", json={"model": "/../../etc/passwd"})
    # 超长或含空字符应被拒绝
    resp_long = client.post("/api/settings/local-model", json={"model": "a" * 300})
    check("非法模型名被拒", resp.status_code == 400)
    check("超长模型名被拒", resp_long.status_code == 400)

    # 正常模型名可保存
    ok = client.post("/api/settings/local-model", json={"model": "qwen3:8b"})
    check("正常模型名保存", ok.status_code == 200 and ok.json()["localModel"] == "qwen3:8b")

    # 问题4：retry 接口空 body 兼容（不带 body 应不报 invalid_json，而是返回 409 或正常）
    # 用一个不存在的 job id，验证空 body 不会抛 invalid_json（而是走到 job_not_retryable）
    resp_empty = client.post("/api/jobs/nonexistent/retry")
    check("retry 空 body 兼容", resp_empty.status_code == 409
          and resp_empty.json()["error"]["code"] == "job_not_retryable")


def test_deploy_files() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text("utf-8")
    check("Dockerfile 基础镜像", "python:3.12" in dockerfile)
    check("Dockerfile 非 root 用户", "USER appuser" in dockerfile and "useradd" in dockerfile)
    check("Dockerfile 动态健康检查",
          "os.environ.get('PORT'" in dockerfile and "/api/health" in dockerfile)
    check("Dockerfile 暴露端口", "EXPOSE 8100" in dockerfile)
    check("Dockerfile 白名单复制", "COPY . ." not in dockerfile
          and "COPY app/ ./app/" in dockerfile and "COPY web/ ./web/" in dockerfile)
    check("Dockerfile 不复制 samples", "COPY samples/" not in dockerfile)

    compose = (ROOT / "docker-compose.yml").read_text("utf-8")
    check("Compose 端口变量化", "${PORT:-8100}:${PORT:-8100}" in compose)
    check("Compose 容器端口变量化", "PORT: ${PORT:-8100}" in compose)
    check("Compose 数据挂载", "./data:/app/data" in compose)
    check("Compose 应用监听", "HOST: 0.0.0.0" in compose)
    check("Compose Ollama profile", "profiles:" in compose and "ollama" in compose)
    check("Compose Ollama 默认宿主地址", "host.docker.internal:11434/v1" in compose)
    check("Compose host-gateway", "host-gateway" in compose)
    check("Compose 健康检查", "healthcheck:" in compose and "/api/health" in compose)

    dockerignore = (ROOT / ".dockerignore").read_text("utf-8")
    for token in (".venv/", "data/", ".env", "*.db", ".ruff_cache/", "dist/", "build/"):
        check(f"Dockerignore 排除 {token}", token in dockerignore)

    env_example = (ROOT / ".env.example").read_text("utf-8")
    check("env 示例包含 PORT", "PORT=8100" in env_example)
    check("env 示例 Ollama 默认宿主地址", "host.docker.internal:11434/v1" in env_example)
    check("env 示例不覆盖本地 Ollama 地址",
          not any(line.strip().startswith("OLLAMA_BASE_URL=")
                  for line in env_example.splitlines()))

    for script in ("scripts/start.ps1", "scripts/start.sh", "scripts/stop.ps1", "scripts/stop.sh"):
        check(f"脚本存在 {script}", (ROOT / script).exists())

    start_ps = (ROOT / "scripts" / "start.ps1").read_text("utf-8")
    check("start.ps1 使用容器健康状态", "State.Health.Status" in start_ps)
    check("start.ps1 不依赖 Invoke-WebRequest", "Invoke-WebRequest" not in start_ps)
    check("start.ps1 处理 docker 缺失", "ProgramW6432" in start_ps)
    check("start.ps1 容器 ID 判空", "$cids.Count -eq 0" in start_ps)
    check("start.ps1 记录最后一次 inspect 输出", "$lastInspect" in start_ps
          and "Last inspect" in start_ps)
    check("start.ps1 inspect 失败继续重试",
          'throw "docker inspect failed' not in start_ps and "no health status" not in start_ps)
    check("start.ps1 捕获 inspect 异常", "PSNativeCommandUseErrorActionPreference" in start_ps
          and "catch" in start_ps)
    check("start.ps1 引号感知解析", "$value.IndexOf($first, 1)" in start_ps)
    check("start.ps1 PORT 校验防溢出", "[int]::TryParse" in start_ps
          and "$portNumber" in start_ps)

    start_sh = (ROOT / "scripts" / "start.sh").read_text("utf-8")
    check("start.sh 使用容器健康状态", "State.Health.Status" in start_sh)
    check("start.sh 不依赖 curl", "curl" not in start_sh)
    check("start.sh 引号感知解析", "clean_env_value" in start_sh
          and 'sed -E' in start_sh)
    check("start.sh 校验数据目录属主与权限", "'%u:%g'" in start_sh and "[ ! -w data ]" in start_sh)
    check("start.sh 属主不符可写时警告放行", "Warning: data/ owner" in start_sh
          and "owner=$owner (container" in start_sh)

    stop_ps = (ROOT / "scripts" / "stop.ps1").read_text("utf-8")
    check("stop.ps1 检查退出码", "LASTEXITCODE" in stop_ps)
    check("stop.ps1 处理 docker 缺失", "ProgramW6432" in stop_ps)

    stop_sh = (ROOT / "scripts" / "stop.sh").read_text("utf-8")
    check("stop.sh 检查 compose", "docker compose version" in stop_sh)

    gitattributes = (ROOT / ".gitattributes").read_text("utf-8")
    check("Shell 脚本强制 LF", "*.sh text eol=lf" in gitattributes)

    main_src = (ROOT / "app" / "main.py").read_text("utf-8")
    check("启动入口支持 HOST", '"HOST"' in main_src)
    check("启动入口校验 PORT", "Invalid PORT" in main_src)
    config_src = (ROOT / "app" / "config.py").read_text("utf-8")
    check("Ollama 地址可配置", "OLLAMA_BASE_URL" in config_src)
    check("Ollama 地址回退 .env",
          'os.environ.get("OLLAMA_BASE_URL") or FILE_ENV.get("OLLAMA_BASE_URL")' in config_src)

    from app.config import _clean_env_value, _normalize_ollama_base
    check("env 值去引号与注释", _clean_env_value('"8100" # note') == "8100")
    check("env 引号内 # 保留", _clean_env_value('"81 # 00"') == "81 # 00")
    check("env 单侧引号保留", _clean_env_value("'unmatched") == "'unmatched")
    check("env 裸 # 保留", _clean_env_value('http://x/v1#frag') == 'http://x/v1#frag')
    check("Ollama URL fragment 不追加",
          _normalize_ollama_base('http://x/v1#frag') == 'http://x/v1#frag')
    check("Ollama URL path 正确追加",
          _normalize_ollama_base('http://host/#frag') == 'http://host/v1#frag')


def test_llm_retry() -> None:
    """#5 失败重试与限流退避：429 恢复、超时有界、不可重试错误快速失败。"""
    import httpx
    from langchain_core.messages import AIMessage, HumanMessage
    from langchain_core.outputs import ChatGeneration, ChatResult
    from langchain_openai import ChatOpenAI
    from openai import APIStatusError, APITimeoutError

    from app.llm import RetryingChatOpenAI, build_llm, is_retryable_error
    from app.config import resolve_model

    def status_error(code: int) -> APIStatusError:
        response = httpx.Response(code, request=httpx.Request("POST", "https://api.example.com/v1"))
        return APIStatusError(f"Error code: {code}", response=response, body=None)

    check("429 可重试", is_retryable_error(status_error(429)))
    check("5xx 可重试", is_retryable_error(status_error(503)))
    check("超时可重试", is_retryable_error(APITimeoutError(request=httpx.Request("POST", "https://x"))))
    check("400 不可重试", not is_retryable_error(status_error(400)))
    check("401 不可重试", not is_retryable_error(status_error(401)))
    check("404 不可重试", not is_retryable_error(status_error(404)))

    def make_client() -> RetryingChatOpenAI:
        client = RetryingChatOpenAI(model="fake", api_key="local", base_url="http://127.0.0.1:1/v1")
        client._retry_max = 2
        client._retry_base_seconds = 0.5
        client._retry_max_seconds = 2.0
        return client

    sleeps: list[float] = []
    calls = {"n": 0}

    def fake_generate(self, messages, stop=None, run_manager=None, **kwargs):
        calls["n"] += 1
        if calls["n"] < 3:
            raise status_error(429)
        return ChatResult(generations=[ChatGeneration(message=AIMessage("ok"))])

    client = make_client()
    client._retry_sleep = sleeps.append
    with patch.object(ChatOpenAI, "_generate", fake_generate):
        result = client.invoke([HumanMessage("hi")])
    check("模拟429自动恢复", result.content == "ok" and calls["n"] == 3, str(calls))
    check("指数退避间隔", sleeps == [0.5, 1.0], str(sleeps))

    client = make_client()
    client._retry_sleep = sleeps.append
    sleeps.clear()
    calls["n"] = 0

    def always_timeout(self, messages, stop=None, run_manager=None, **kwargs):
        calls["n"] += 1
        raise APITimeoutError(request=httpx.Request("POST", "https://x"))

    with patch.object(ChatOpenAI, "_generate", always_timeout):
        try:
            client.invoke([HumanMessage("hi")])
            check("超时不会无限等待", False, "预期抛出超时异常")
        except APITimeoutError:
            check("超时不会无限等待", calls["n"] == 3, str(calls))
    check("退避不超过上限", sleeps == [0.5, 1.0], str(sleeps))

    client = make_client()
    calls["n"] = 0
    sleeps.clear()

    def always_unauthorized(self, messages, stop=None, run_manager=None, **kwargs):
        calls["n"] += 1
        raise status_error(401)

    with patch.object(ChatOpenAI, "_generate", always_unauthorized):
        try:
            client.invoke([HumanMessage("hi")])
            check("不可重试错误快速失败", False, "预期抛出鉴权异常")
        except APIStatusError:
            check("不可重试错误快速失败", calls["n"] == 1 and sleeps == [], str(calls))

    built = build_llm(resolve_model("local-qwen"), 100)
    check("build_llm 绑定重试策略",
          isinstance(built, RetryingChatOpenAI)
          and built._retry_max >= 0
          and built.max_retries == 0
          and built.root_client.timeout is not None)


def main() -> int:
    try:
        test_rules()
        test_parsers()
        test_tables()
        test_ocr()
        test_merge_and_validate()
        test_templates()
        test_api()
        test_system_prompt_layering()
        test_review_api()
        test_review_history()
        test_extraction_history()
        test_jobs()
        test_ollama_model()
        test_local_model_api()
        test_llm_retry()
        test_deploy_files()
    finally:
        TEST_DB.unlink(missing_ok=True)
    print("\n" + ("ALL PASS" if not failures else "FAILED: " + ", ".join(failures)))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
