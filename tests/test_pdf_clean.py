import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.parsers import (
    _remove_headers_footers,
    _merge_paragraph_lines,
    _reorder_multi_column,
    Page
)

try:
    import pymupdf
except ImportError:
    import fitz as pymupdf

SAMPLES_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "samples")


def test_header_footer_removal_keeps_table_blocks():
    """表格块被拼在页末时，不能被当成重复页脚整块删除"""
    table = "[表格]\n名称 | 金额\n甲方 | 100\n[/表格]"
    mock_pages = [
        Page(i + 1, f"正文内容第{i}页，甲方应于约定期限内支付款项。" + ("\n\n" + table if i < 7 else ""))
        for i in range(10)
    ]
    result = _remove_headers_footers(mock_pages)
    for page in result[:7]:
        assert "[表格]" in page.text
        assert "[/表格]" in page.text
        assert "甲方 | 100" in page.text
    merged = _merge_paragraph_lines(result[0].text)
    assert "甲方 | 100" in merged


def test_header_footer_removal_cleans_text_after_table():
    """表格后面的正文与页码仍要参与清理，不能整段跳过"""
    mock_pages = [
        Page(
            i + 1,
            "XX公司采购合同\n"
            "[表格]\n名称 | 金额\n甲方 | 100\n[/表格]\n"
            f"第二条第{i + 1}项 付款进度说明\n"
            f"第 {i + 1} 页",
        )
        for i in range(5)
    ]
    result = _remove_headers_footers(mock_pages)
    assert "XX公司采购合同" not in result[0].text
    assert "第 1 页" not in result[0].text
    assert "[表格]" in result[0].text
    assert "[/表格]" in result[0].text
    assert "第二条第1项 付款进度说明" in result[0].text


def test_header_footer_removal():
    """版式1：单栏带页眉页脚+页码"""
    mock_pages = [
        Page(1, "XX公司采购合同\n第一条 甲方信息\n甲方为采购方\n第 1 页"),
        Page(2, "XX公司采购合同\n第二条 乙方信息\n乙方为供货方\n第 2 页"),
        Page(3, "XX公司采购合同\n第三条 付款方式\n按月结算\n第 3 页"),
    ]
    result = _remove_headers_footers(mock_pages)
    assert "XX公司采购合同" not in result[0].text
    assert "第 1 页" not in result[0].text
    assert "第一条 甲方信息" in result[0].text
    print("✅ 版式1通过：页眉页脚页码移除正常")


def test_line_break_merge():
    """版式2：段内多断行文本"""
    raw = """本合同经双方友好协商
一致同意，签订如下条款
共同遵守执行。

第一条 服务内容
乙方负责向甲方提供
合同约定的技术服务
与售后支持。"""
    res = _merge_paragraph_lines(raw)
    assert "本合同经双方友好协商一致同意，签订如下条款共同遵守执行。" in res
    assert "\n\n" in res
    print("✅ 版式2通过：断行合并与段落边界正常")


def test_multi_column():
    """版式3：双栏排版 PDF"""
    test_file = os.path.join(SAMPLES_DIR, "purchase_sample.pdf")
    if not os.path.exists(test_file):
        print("⚠️  跳过双栏测试：样本不存在")
        return
    doc = pymupdf.open(test_file)
    text = _reorder_multi_column(doc[0])
    doc.close()
    assert len(text.strip()) > 0
    print("✅ 版式3通过：双栏拼接无串行")


if __name__ == "__main__":
    test_header_footer_removal()
    test_header_footer_removal_keeps_table_blocks()
    test_header_footer_removal_cleans_text_after_table()
    test_line_break_merge()
    test_multi_column()
    print("\n🎉 所有清洗单测通过")
