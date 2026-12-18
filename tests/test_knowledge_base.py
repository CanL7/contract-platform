"""知识库检索最小验收：不依赖真实 124 份文档，用临时目录跑。"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import knowledge_base as kb  # noqa: E402


class KnowledgeBaseTest(unittest.TestCase):
    def setUp(self) -> None:
        self._root = kb.KB_ROOT
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / kb._CORE).mkdir(parents=True)
        (root / kb._TEMPLATE / "建设工程").mkdir(parents=True)
        (root / kb._CASE).mkdir(parents=True)
        # 备份目录：必须被忽略
        bad = root / ".quality_fix" / kb._CORE
        bad.mkdir(parents=True)
        (bad / "dirty.md").write_text("# 备份\n背靠背付款 验收无期限 单方解除", "utf-8")
        (root / kb._CORE / "rules.md").write_text(
            "# 通用风险清单\n\n## 风险模块三：验收陷阱\n\n"
            "### 1. 验收无期限\n- 风险特征：付款取决于采购方验收，但未规定完成验收的期限和逾期后果。\n"
            "- 修改建议：写明收到完整交付物后多少日内完成验收，逾期书面异议的具体要求。\n\n"
            "## 风险模块四：背靠背付款\n\n"
            "### 2. 背靠背付款条款\n- 风险特征：约定收到上游款项后再向乙方支付，回款风险转嫁给供应方。\n",
            "utf-8",
        )
        (root / kb._TEMPLATE / "建设工程" / "demo.md").write_text(
            "# 建设工程施工合同示范文本\n\n## 付款与验收\n\n"
            "### 工程竣工验收\n发包人应在收到竣工验收报告后28天内组织验收，逾期按约定处理。\n",
            "utf-8",
        )
        (root / kb._CASE / "case.md").write_text(
            "# 实务案例合同\n\n## 结算\n本案按实际工程量结算，争议提交项目所在地法院。\n", "utf-8"
        )
        kb.KB_ROOT = root
        kb.reload()

    def tearDown(self) -> None:
        kb.KB_ROOT = self._root
        kb.reload()
        self.tmp.cleanup()

    def test_stats_counts_clean_sources_only(self) -> None:
        s = kb.stats()
        self.assertEqual(s["core"], 2)
        self.assertEqual(s["template"], 1)
        self.assertEqual(s["case"], 1)

    def test_returns_source_content_shape(self) -> None:
        rows = kb.retrieve("验收无期限 背靠背付款", top_k=3)
        self.assertTrue(rows)
        self.assertTrue(all(set(row) == {"source", "content"} for row in rows))
        self.assertTrue(all(row["content"] for row in rows))

    def test_core_priority(self) -> None:
        rows = kb.retrieve("验收无期限 背靠背付款", top_k=4)
        self.assertTrue(rows[0]["source"].startswith(kb._CORE))

    def test_ignores_backup_dir(self) -> None:
        rows = kb.retrieve("背靠背付款 验收无期限", top_k=10)
        self.assertFalse(any(".quality_fix" in row["source"] for row in rows))

    def test_empty_and_missing_safe(self) -> None:
        self.assertEqual(kb.retrieve(""), [])
        with tempfile.TemporaryDirectory() as empty:
            kb.KB_ROOT = Path(empty)
            kb.reload()
            self.assertEqual(kb.retrieve("任意合同"), [])

    def test_review_entrypoint(self) -> None:
        from app.review import retrieve_review_context
        rows = retrieve_review_context("验收无期限的付款条款", "甲方应于验收合格后付款", "甲方")
        self.assertTrue(rows)
        self.assertTrue(all("source" in row and "content" in row for row in rows))

    def test_long_heading_does_not_empty_body(self) -> None:
        """超长标题/文件名不得把正文挤空（回归机器人 high bug）。"""
        text = (
            "# 文档标题\n\n"
            "## " + "长章节标题" * 300 + "\n"
            + "发包人应在收到竣工验收报告后28天内组织验收并支付款项。" * 20 + "\n"
        )
        chunks = kb._chunk_markdown(
            text,
            "knowledge_base/templates/建设工程出示合同示范文本.md",
            "template",
            "建设工程",
            max_chars=300,
        )
        self.assertTrue(chunks)
        for c in chunks:
            self.assertIn("28天", c["content"])
            self.assertLessEqual(len(c["content"]), 300)


if __name__ == "__main__":
    unittest.main(verbosity=2)
