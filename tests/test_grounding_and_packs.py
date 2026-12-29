"""#65 原文引用 grounding、自定义字段绑规则与抽取/审查场景包解耦专项测试。

独立运行：python tests/test_grounding_and_packs.py
不依赖外网与真实 API Key（模型调用一律 mock），使用独立临时库。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_TMP = tempfile.TemporaryDirectory()
os.environ["PLATFORM_DB"] = str(Path(_TMP.name) / "issue65.db")

from fastapi.testclient import TestClient  # noqa: E402

from app import grounding, packs, review, rules, store, templates  # noqa: E402
from app.api import app  # noqa: E402
from app.chunking import Chunk  # noqa: E402
from app.config import resolve_model  # noqa: E402
from app.extraction import Extractor, merge, system_prompt, user_prompt  # noqa: E402
from app.llm import review_max_chars  # noqa: E402
from app.pipeline import extract_document  # noqa: E402

failures: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    print(("PASS " if condition else "FAIL ") + name + (f" :: {detail}" if detail and not condition else ""))
    if not condition:
        failures.append(name)


class _FakeStructuredLLM:
    """离线结构化抽取替身：按传入字段返回指定 value/quote/page。"""

    def __init__(self, hits: list[dict[str, object]]):
        self.hits = hits

    def with_structured_output(self, model, **_kwargs):
        hits = self.hits

        class _Structured:
            def invoke(self, _messages):
                return model.model_validate({"fields": hits})

        return _Structured()

    def invoke(self, _messages):
        return SimpleNamespace(content=json.dumps({"fields": self.hits}, ensure_ascii=False))


def test_grounding_locate_quote() -> None:
    page = "合同总价为人民币 720,000.00 元\n甲方：深圳市华信科技有限公司。"
    pages = {1: "其他无关内容", 2: page}
    # NFKC + 去空白后应精确命中，且偏移相对原始页面文本
    exact = grounding.locate_quote("合同总价为人民币720,000.00元", pages, hint_page=1)
    check("去空白子串定位成功且校准页码", exact["verified"] and exact["page"] == 2, str(exact))
    check("偏移命中原文", page[exact["offsetStart"]:exact["offsetEnd"]].replace(" ", "") ==
          "合同总价为人民币720,000.00元", str(exact))
    check("结果键齐全", set(exact) == {"verified", "page", "offsetStart", "offsetEnd"})

    # 轻微改写 → difflib 模糊匹配命中（阈值 0.85）
    fuzzy = grounding.locate_quote("合同总价为人民币720,000.00元整", pages, hint_page=2)
    check("轻微改写模糊命中", fuzzy["verified"] and fuzzy["page"] == 2, str(fuzzy))

    absent = grounding.locate_quote("完全不存在的特别约定条款XYZ", pages)
    check("不存在条款判未验证", absent == {
        "verified": False, "page": None, "offsetStart": None, "offsetEnd": None,
    }, str(absent))
    check("空输入判未验证", grounding.locate_quote("", pages)["verified"] is False
          and grounding.locate_quote("x", {})["verified"] is False)


def test_extraction_grounding_and_merge() -> None:
    page_text = "采购验收单\n单据编号：PO-001\n验收总金额：人民币 50,000.00 元"
    demo_fields = templates.default_fields("demo")
    fake = _FakeStructuredLLM([
        {"key": "order_no", "value": "PO-001", "quote": "PO-001", "page": 1},
        {"key": "total_amount", "value": "人民币 99,000.00 元",
         "quote": "人民币 99,000.00 元", "page": 1},
    ])
    extractor = Extractor(fake, {1: page_text}, demo_fields, pack_id="demo")
    chunk = Chunk(index=0, page_start=1, page_end=1, text=page_text)
    hits = extractor.extract_chunk(chunk, [])
    by_key = {item["key"]: item for item in hits}
    check("真实引文 verified=True 且带偏移",
          by_key["order_no"]["verified"] is True
          and page_text[by_key["order_no"]["offsetStart"]:by_key["order_no"]["offsetEnd"]] == "PO-001",
          str(by_key["order_no"]))
    check("伪造引文保留字段但 verified=False",
          by_key["total_amount"]["verified"] is False and by_key["total_amount"]["offsetStart"] is None,
          str(by_key["total_amount"]))

    merged, _rejected, _missing = merge(hits, demo_fields)
    check("merge 透传证据字段",
          merged["order_no"]["verified"] is True
          and merged["total_amount"]["verified"] is False
          and "offsetStart" in merged["order_no"], str(merged))


def test_custom_fields_and_pack_prompts() -> None:
    demo_fields = templates.default_fields("demo")
    check("demo 字段含 keywords/generic",
          any(item["key"] == "order_no" and item.get("generic") is True
              and "PO" in item.get("keywords", []) for item in demo_fields), str(demo_fields))
    normalized = templates.normalize_fields([
        {"key": "order_no", "label": "单据编号", "keywords": ["编号", "PO"], "generic": True},
    ])
    check("normalize_fields 保留 keywords/generic",
          normalized[0]["keywords"] == ["编号", "PO"] and normalized[0]["generic"] is True)
    check("keywords_for 优先字段自身关键词",
          templates.keywords_for("order_no", normalized) == ("编号", "PO"))

    created = rules.create({
        "packId": "demo", "content": "单据编号必须照抄 PO 单号，不得改写。",
        "fields": ["order_no", "not_a_field"], "status": "active",
    })
    check("自定义字段绑规则不被 FIELD_LABELS 清空", created["fields"] == ["order_no"], str(created["fields"]))
    try:
        candidates = rules._normalize_candidates(
            [{"content": "单据编号必须照抄 PO 单号。",
              "fields": ["order_no", "total_amount", "not_a_field"]}],
            {"type": "manual"}, pack_id="demo",
        )
        check("_normalize_candidates 保留 demo 字段",
              candidates[0]["fields"] == ["order_no", "total_amount"], str(candidates))
        demo_rules = rules.search("单据编号 PO-001", pack_id="demo")
        check("规则检索按 pack_id 隔离",
              any(r["id"] == created["id"] for r in demo_rules)
              and all(r["packId"] == "demo" for r in demo_rules), str(demo_rules))
        prompt = system_prompt([], pack_id="demo")
        check("system_prompt 读取 pack.extractPrompt",
              "业务单据信息抽取助手" in prompt and "单据编号" in prompt)
        chunk = Chunk(index=0, page_start=1, page_end=1, text="PO-001")
        check("user_prompt 使用 pack.docLabel", "单据第 1 页" in user_prompt(chunk, pack_id="demo"))
    finally:
        rules.delete(created["id"])


def test_pipeline_reads_document_pack() -> None:
    text = "采购验收单\n单据编号：PO-002\n验收总金额：人民币 50,000.00 元\n验收日期：2026年12月20日"
    target = Path(_TMP.name) / "demo_acceptance.txt"
    target.write_text(text, encoding="utf-8")
    doc = store.create_document("demo_acceptance.txt", "text", 1, len(text), str(target), pack_id="demo")
    fake = _FakeStructuredLLM([
        {"key": "order_no", "value": "PO-002", "quote": "PO-002", "page": 1},
        {"key": "acceptance_date", "value": "不存在的日期",
         "quote": "2026年99月99日", "page": 1},
    ])
    try:
        captured: dict[str, object] = {}
        original_search = rules.search

        def spy_search(*args, **kwargs):
            captured["pack_id"] = kwargs.get("pack_id")
            return original_search(*args, **kwargs)

        from app.parsers import Page, ParsedDocument

        parsed = ParsedDocument(
            filename="demo_acceptance.txt",
            kind="text",
            pages=[Page(number=1, text=text)],
        )
        with patch("app.pipeline.parse_document", return_value=parsed), \
             patch("app.pipeline.build_llm", return_value=fake), \
             patch.object(rules, "search", side_effect=spy_search):
            record = extract_document(doc["id"], None)
        fields = record["fields"]
        check("pipeline 按 document.packId 使用 demo 模板字段",
              set(fields) >= {"order_no", "acceptance_date"} and "amount" not in fields, str(fields))
        check("pipeline 规则检索仅搜所属 pack",
              captured.get("pack_id") == "demo", str(captured))
        check("pipeline 抽取结果带真实 grounding 判定",
              fields["order_no"]["verified"] is True
              and fields["acceptance_date"]["verified"] is False, str(fields))
    finally:
        store.delete_document(doc["id"])


def test_review_pack_and_ollama_truncation() -> None:
    class _FakeMessage:
        content = "【审核意见】存在待确认事项。"

    class _FakeReviewLLM:
        def __init__(self):
            self.messages: list = []

        def invoke(self, messages):
            self.messages = messages
            return _FakeMessage()

    fake = _FakeReviewLLM()
    text = "采购验收单\n单据编号：PO-003\n验收总金额：人民币 50,000.00 元\n"
    result = review.review_contract(text, "审核人", pack_id="demo", llm=fake)
    check("demo 包审核人立场通过且 systemPromptFile=None 回退",
          result["packId"] == "demo" and result["party"] == "审核人"
          and "【审核意见】" in result["answer"])
    system_text = str(fake.messages[0].content)
    user_text = str(fake.messages[-1].content)
    check("demo 使用内置通用审查提示词",
          "通用文档风险审查助手" in system_text and "验收单" in user_text)
    check("demo 使用 pack.defaultQuestion", "整体合规核查" in user_text, user_text[-160:])
    check("demo 无知识库时检索返回空",
          review.retrieve_review_context("核查异常", text, "审核人", pack_id="demo") == [])

    # 契约包短 query：不把整份正文塞进 BM25
    long_text = "第一条 付款方式\n" + ("合同条款正文内容。" * 400)
    captured_query: dict[str, str] = {}

    def fake_retrieve(query: str, **_kwargs):
        captured_query["query"] = query
        return []

    with patch.object(review.knowledge_base, "retrieve", side_effect=fake_retrieve):
        review.retrieve_review_context("付款风险", long_text, "甲方", pack_id="contract")
    check("审查检索 query 不再塞入整份正文",
          len(captured_query.get("query", "")) < 2000, str(len(captured_query.get("query", ""))))

    # HTTP 层：动态 PARTIES 让审核人通过 api.py 校验
    with patch("app.review.build_llm", return_value=_FakeReviewLLM()):
        with TestClient(app) as client:
            resp = client.post("/api/review", json={"text": text, "party": "审核人"})
            check("POST /api/review 接受审核人立场", resp.status_code == 200, str(resp.status_code))
            check("非法立场仍返回 400",
                  client.post("/api/review", json={"text": text, "party": "丙方"}).status_code == 400)

    # Ollama 按 num_ctx 收缩审查正文并如实标 truncated
    choice = resolve_model("local-qwen")
    max_chars = review_max_chars(choice)
    check("Ollama 审查上限收缩至 4000~5000", 4000 <= max_chars <= 5000, str(max_chars))
    fake_ollama = _FakeReviewLLM()
    ollama_result = review.review_contract("甲" * 6000, "甲方", model_alias="local-qwen", llm=fake_ollama)
    check("Ollama 审查截断如实上报",
          ollama_result["truncated"] is True and ollama_result["truncatedChars"] == max_chars,
          str({k: ollama_result[k] for k in ("truncated", "truncatedChars")}))


def test_rule_conflicts_and_pack_isolation() -> None:
    with TestClient(app) as client:
        base = client.post("/api/rules", json={
            "packId": "demo", "content": "验收总金额允许按汇率换算后列示。",
            "fields": ["total_amount"], "status": "active",
        }).json()["rule"]
        check("POST /api/rules 返回 conflicts 键", "conflicts" in base, str(base.keys()))
        try:
            opposing = client.post("/api/rules", json={
                "packId": "demo", "content": "验收总金额不得按汇率换算后列示。",
                "fields": ["total_amount"], "status": "active",
            }).json()["rule"]
            check("同字段互斥信号降级 draft 且返回 conflicts",
                  opposing["status"] == "draft" and bool(opposing["conflicts"]), str(opposing))
            try:
                updated = client.put(f"/api/rules/{opposing['id']}", json={"status": "active"}).json()["rule"]
                check("PUT /api/rules/{id} 返回 conflicts 并保持 draft",
                      "conflicts" in updated and updated["status"] == "draft", str(updated))
            finally:
                rules.delete(opposing["id"])

            isolated = client.post("/api/rules", json={
                "packId": "contract", "content": "合同金额字段以正文币种标注为准。",
                "fields": ["amount"], "status": "active",
            }).json()["rule"]
            check("不同 pack_id 规则互不冲突",
                  isolated["status"] == "active"
                  and all(item["ruleId"] != base["id"] for item in isolated["conflicts"]),
                  str(isolated))
            rules.delete(isolated["id"])
        finally:
            rules.delete(base["id"])


def main() -> int:
    store.init_db()
    test_grounding_locate_quote()
    test_extraction_grounding_and_merge()
    test_custom_fields_and_pack_prompts()
    test_pipeline_reads_document_pack()
    test_review_pack_and_ollama_truncation()
    test_rule_conflicts_and_pack_isolation()
    print("ALL #65 TESTS PASSED" if not failures else f"FAILED: {failures}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
