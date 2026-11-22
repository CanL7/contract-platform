# 抽取评测报告

- 生成时间：2026-11-22 15:45:44
- 模型：deepseek-flash
- 用例数：7（参与计分 6）

## 汇总

| 指标 | 数值 |
| --- | --- |
| 字段准确率 | 63/63 = 100.0% |
| 文档全对率 | 6/6 |
| 引用校验通过率 | 84/84 = 100.0% |
| 证据定位率 | 84/84 |
| 平均耗时 | 15.2s |

## 用例明细

| 用例 | 类型 | 状态 | 字段准确率 | 引用校验 | 耗时 |
| --- | --- | --- | --- | --- | --- |
| purchase-pdf | pdf | ok | 12/12 = 100% | 14/14 | 10.4s |
| payment-table | pdf-table | ok | 9/9 = 100% | 5/5 | 6.7s |
| purchase-docx | docx | ok | 6/6 = 100% | 17/17 | 25.4s |
| service-txt | txt | ok | 12/12 = 100% | 17/17 | 25.9s |
| lease-filled | docx-filled | ok | 12/12 = 100% | 15/15 | 9.0s |
| furniture-filled | docx-filled | ok | 12/12 = 100% | 16/16 | 13.8s |
| scanned-pdf | pdf-scan | skipped（scanned_pdf_unsupported: PDF 中没有可提取的文字，可能是扫描件。当前版本尚未接入 OCR，请提供电子版或先做文字识别。） | - | - | 0.1s |

## 典型错误

无。
## 与基线对比

| 用例 | 基线 | 本次 | 变化 |
| --- | --- | --- | --- |
| purchase-pdf | 100% | 100% | +0% |
| payment-table | 100% | 100% | +0% |
| purchase-docx | 100% | 100% | +0% |
| service-txt | 100% | 100% | +0% |
| lease-filled | 100% | 100% | +0% |
| furniture-filled | 100% | 100% | +0% |
| **合计** | 100.0% | 100.0% | +0.0% |
