# 抽取评测报告

- 生成时间：2026-11-19 17:43:11
- 模型：deepseek-flash
- 用例数：7（参与计分 6）

## 汇总

| 指标 | 数值 |
| --- | --- |
| 字段准确率 | 63/63 = 100.0% |
| 文档全对率 | 6/6 |
| 引用校验通过率 | 83/83 = 100.0% |
| 证据定位率 | 83/83 |
| 平均耗时 | 20.9s |

## 用例明细

| 用例 | 类型 | 状态 | 字段准确率 | 引用校验 | 耗时 |
| --- | --- | --- | --- | --- | --- |
| purchase-pdf | pdf | ok | 12/12 = 100% | 14/14 | 17.7s |
| payment-table | pdf-table | ok | 9/9 = 100% | 5/5 | 9.8s |
| purchase-docx | docx | ok | 6/6 = 100% | 17/17 | 9.8s |
| service-txt | txt | ok | 12/12 = 100% | 17/17 | 38.0s |
| lease-filled | docx-filled | ok | 12/12 = 100% | 13/13 | 19.2s |
| furniture-filled | docx-filled | ok | 12/12 = 100% | 17/17 | 30.8s |
| scanned-pdf | pdf-scan | skipped（scanned_pdf_unsupported: PDF 中没有可提取的文字，可能是扫描件。当前版本尚未接入 OCR，请提供电子版或先做文字识别。） | - | - | 0.4s |

## 典型错误

无。
