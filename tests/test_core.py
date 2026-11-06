"""核心逻辑测试：规则、解析、分块、证据回查、接口。

直接运行：.venv/Scripts/python tests/test_core.py
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

TEST_DB = ROOT / "data" / "test_platform.db"
TEST_DB.unlink(missing_ok=True)
os.environ["PLATFORM_DB"] = str(TEST_DB)

from fastapi.testclient import TestClient  # noqa: E402

from app import rules, store  # noqa: E402
from app.api import app  # noqa: E402
from app.chunking import split_pages  # noqa: E402
from app.errors import PlatformError  # noqa: E402
from app.extraction import merge, validate, verify_quote  # noqa: E402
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
        parse_document("scanned_like.pdf", (SAMPLES / "scanned_like.pdf").read_bytes())
        check("扫描件报错", False, "未抛出异常")
    except PlatformError as exc:
        check("扫描件报错", exc.code == "scanned_pdf_unsupported", exc.code)

    try:
        parse_document("x.png", b"\x89PNG\r\n")
        check("非法类型报错", False, "未抛出异常")
    except PlatformError as exc:
        check("非法类型报错", exc.code == "unsupported_type", exc.code)

    long_doc = parse_document("long.txt", (SAMPLES / "service_contract_long.txt").read_bytes())
    chunks = split_pages(long_doc.pages, 1800, 150, 40)
    check("长文本分块", len(chunks) >= 2, str(len(chunks)))
    check("分块保留页码", all(chunk.page_start >= 1 for chunk in chunks))


def test_evidence_and_merge() -> None:
    source = "乙方逾期交付的，每逾期一日按合同总价的 0.5‰ 支付违约金。"
    check("证据命中", verify_quote("按合同总价的 0.5‰ 支付违约金", source)[0])
    check("证据回查拒绝改写", not verify_quote("按合同总价的百分之一支付违约金", source)[0])
    check("证据回查拒绝过短", not verify_quote("违约金", source)[0])

    hits = [
        {"key": "amount", "value": "人民币柒拾贰万元整（￥720,000.00）", "quote": "合同总价为人民币柒拾贰万元整",
         "page": 1, "verified": True},
        {"key": "payment", "value": "预付 30%", "quote": "支付合同总价的 30%", "page": 1, "verified": True},
        {"key": "payment", "value": "尾款 70%", "quote": "支付剩余 70%", "page": 2, "verified": True},
        {"key": "amount", "value": "编造的金额", "quote": "原文没有这句", "page": 1, "verified": False},
    ]
    fields, rejected, missing = merge(hits)
    check("合并多值", fields["payment"]["value"] == "预付 30%；尾款 70%", fields["payment"]["value"])
    check("丢弃未回查候选", len(rejected) == 1)
    check("缺失字段", "breach" in missing)

    warnings = validate({
        "amount": {"value": "人民币 100,000.00 元"},
        "payment": {"value": "首付 20,000 元；尾款 50,000 元"},
    })
    check("付款合计校验", any("不一致" in warning for warning in warnings), str(warnings))


def test_api() -> None:
    with TestClient(app) as client:
        health = client.get("/api/health").json()
        check("健康检查", health.get("ok") is True and len(health["fields"]) == 12)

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


def main() -> int:
    try:
        test_rules()
        test_parsers()
        test_evidence_and_merge()
        test_api()
    finally:
        TEST_DB.unlink(missing_ok=True)
    print("\n" + ("ALL PASS" if not failures else "FAILED: " + ", ".join(failures)))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
