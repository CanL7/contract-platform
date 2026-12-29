"""确定性校验引擎验收：6 种原语正反例、双场景包实跑、脏配置与能力边界。"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.packs import CheckResult, CheckRuleSpec, get_pack  # noqa: E402
from app.validators import run_deterministic_rule, run_deterministic_rules  # noqa: E402


def field(value: str, label: str = "", quote: str = "", page: int | None = None) -> dict:
    return {"label": label, "value": value, "quote": quote or value, "page": page, "candidates": 1}


def make_rule(rule_id: str, config: dict, title: str = "测试规则", severity: str = "medium") -> dict:
    return {"id": rule_id, "title": title, "kind": "deterministic", "severity": severity, "config": config}


class DeterministicValidatorsTest(unittest.TestCase):
    # ---------------- 1. required_fields ----------------
    def test_required_fields_pass_and_missing(self) -> None:
        rule = make_rule("r-req", {"type": "required_fields", "fields": ["party_a", "amount"]}, "必填")
        ok = run_deterministic_rule(rule, {"party_a": field("甲公司"), "amount": field("¥100.00")})
        self.assertEqual(ok.status, "pass")
        self.assertIsInstance(ok, CheckResult)
        self.assertEqual(ok.ruleId, "r-req")
        self.assertEqual(ok.kind, "deterministic")

        bad = run_deterministic_rule(rule, {"party_a": field("甲公司")})
        self.assertEqual(bad.status, "missing")
        self.assertIn("amount", bad.message)

    def test_required_fields_incomplete_scope_downgrades_to_unsure(self) -> None:
        rule = make_rule("r-req", {"type": "required_fields", "fields": ["party_a", "amount"]})
        a = run_deterministic_rule(rule, {"party_a": field("甲公司")}, incomplete_scope=True)
        b = run_deterministic_rule(
            rule, {"party_a": field("甲公司"), "amount": field("¥100")}, incomplete_scope=True
        )
        self.assertEqual(a.status, "unsure")
        self.assertEqual(b.status, "unsure")
        self.assertIn("解析范围不完整", a.message)
        self.assertIn("解析范围不完整", b.message)

    # ---------------- 2. regex_format ----------------
    def test_regex_format_pass_warn_skip(self) -> None:
        rule = make_rule(
            "r-fmt",
            {
                "type": "regex_format",
                "field": "signed_date",
                "pattern": r"\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日|\d{4}[-/.]\d{1,2}[-/.]\d{1,2}",
                "message": "签署日期格式不常见",
            },
        )
        self.assertEqual(
            run_deterministic_rule(rule, {"signed_date": field("2026年12月18日")}).status, "pass"
        )
        warn = run_deterministic_rule(rule, {"signed_date": field("二〇二六年十二月十八日")})
        self.assertEqual(warn.status, "warn")
        self.assertIn("签署日期格式不常见", warn.message)
        self.assertEqual(run_deterministic_rule(rule, {}).status, "skip")

    # ---------------- 3. money_consistency ----------------
    def test_money_consistency_chinese_uppercase_and_thousands(self) -> None:
        rule = make_rule("r-money", {"type": "money_consistency", "field": "amount"}, "金额一致性", "high")
        ok = run_deterministic_rule(
            rule, {"amount": field("人民币壹佰零陆万元整（¥1,060,000.00）")}
        )
        self.assertEqual(ok.status, "pass", ok.message)

        ok2 = run_deterministic_rule(rule, {"amount": field("RMB 1,060,000.00 元 / 壹佰零陆万元整")})
        self.assertEqual(ok2.status, "pass", ok2.message)

    def test_money_consistency_fail_on_same_basis_mismatch(self) -> None:
        rule = make_rule("r-money", {"type": "money_consistency", "field": "amount"}, "金额一致性", "high")
        bad = run_deterministic_rule(rule, {"amount": field("¥1,060,000.00；人民币壹佰万元整")})
        self.assertEqual(bad.status, "fail", bad.message)

    def test_money_consistency_tax_basis_not_false_positive(self) -> None:
        rule = make_rule("r-money", {"type": "money_consistency", "field": "amount"}, "金额一致性", "high")
        res = run_deterministic_rule(
            rule, {"amount": field("含税总价 ¥1,060,000.00，不含税价 ¥1,000,000.00")}
        )
        self.assertEqual(res.status, "unsure", res.message)
        self.assertIn("含税", res.message)

    # ---------------- 4. sum_compare ----------------
    def test_sum_compare_pass_and_fail(self) -> None:
        rule = make_rule(
            "r-sum",
            {"type": "sum_compare", "totalField": "amount", "partsField": "payment", "tolerance": 0.01},
            "分期合计",
            "high",
        )
        ok = run_deterministic_rule(
            rule,
            {
                "amount": field("¥1,000,000.00"),
                "payment": field("第一期 ¥300,000.00；第二期 ¥700,000.00"),
            },
        )
        self.assertEqual(ok.status, "pass", ok.message)
        bad = run_deterministic_rule(
            rule,
            {
                "amount": field("¥1,000,000.00"),
                "payment": field("第一期 ¥300,000.00；第二期 ¥600,000.00"),
            },
        )
        self.assertEqual(bad.status, "fail", bad.message)

    def test_sum_compare_cumulative_percent_and_actual_settlement_not_false_positive(self) -> None:
        rule = make_rule(
            "r-sum",
            {"type": "sum_compare", "totalField": "amount", "partsField": "payment"},
            "分期合计",
            "high",
        )
        cumulative = run_deterministic_rule(
            rule, {"amount": field("¥1,000,000.00"), "payment": field("累计付至 95% 后支付尾款")}
        )
        self.assertEqual(cumulative.status, "unsure", cumulative.message)
        percent = run_deterministic_rule(
            rule, {"amount": field("¥1,000,000.00"), "payment": field("首期 30%；尾款 70%")}
        )
        self.assertEqual(percent.status, "unsure", percent.message)
        actual = run_deterministic_rule(
            rule, {"amount": field("暂估价 ¥1,000,000.00"), "payment": field("据实结算")}
        )
        self.assertEqual(actual.status, "unsure", actual.message)

    # ---------------- 5. date_order ----------------
    def test_date_order_pass_fail_and_relative_skip(self) -> None:
        rule = make_rule("r-date", {"type": "date_order", "field": "term"}, "期限顺序")
        ok = run_deterministic_rule(rule, {"term": field("自2026年1月1日至2026年12月31日")})
        self.assertEqual(ok.status, "pass", ok.message)
        bad = run_deterministic_rule(rule, {"term": field("自2026年12月31日至2026年1月1日")})
        self.assertEqual(bad.status, "fail", bad.message)
        relative = run_deterministic_rule(rule, {"term": field("签署后 30 个工作日内交付")})
        self.assertEqual(relative.status, "skip", relative.message)

    # ---------------- 6. keyword_rule ----------------
    def test_keyword_rule_must_include_and_forbid(self) -> None:
        must = make_rule("r-must", {"type": "keyword_rule", "mustInclude": ["验收", "付款"]})
        self.assertEqual(run_deterministic_rule(must, {}, "验收合格后付款").status, "pass")
        self.assertEqual(run_deterministic_rule(must, {}, "仅约定交付").status, "fail")

        forbid = make_rule("r-forbid", {"type": "keyword_rule", "forbid": ["最终解释权归甲方"]})
        self.assertEqual(run_deterministic_rule(forbid, {}, "最终解释权归甲方").status, "fail")
        neg = run_deterministic_rule(forbid, {}, "本合同不得约定最终解释权归甲方")
        self.assertEqual(neg.status, "pass", neg.message)
        neg2 = run_deterministic_rule(forbid, {}, "最终解释权归甲方的条款无效")
        self.assertEqual(neg2.status, "pass", neg2.message)

    # ---------------- 7. 脏配置隔离与能力边界 ----------------
    def test_invalid_regex_isolated(self) -> None:
        bad = make_rule("r-bad-regex", {"type": "regex_format", "field": "signed_date", "pattern": "["})
        res = run_deterministic_rule(bad, {"signed_date": field("2026年1月1日")})
        self.assertEqual(res.status, "error")
        self.assertIn("正则非法", res.message)

    def test_unknown_field_and_empty_rule_set(self) -> None:
        unknown = make_rule("r-unknown", {"type": "regex_format", "field": "no_such_key", "pattern": r"\d+"})
        res = run_deterministic_rule(unknown, {"amount": field("¥100")})
        self.assertEqual(res.status, "skip")
        self.assertIn("no_such_key", res.message)
        self.assertEqual(run_deterministic_rules([], {}), [])

    def test_unknown_primitive_and_cross_reference_unsure(self) -> None:
        unknown = make_rule("r-other", {"type": "magic_ai_guess"})
        self.assertEqual(run_deterministic_rule(unknown, {}).status, "error")

        cross = make_rule("r-cross", {"type": "money_consistency", "field": "amount"})
        res = run_deterministic_rule(cross, {"amount": field("按第 3.2 条总价计算")})
        self.assertEqual(res.status, "unsure", res.message)
        self.assertIn("跨条款", res.message)

    def test_batch_isolation_never_crashes(self) -> None:
        rules = [
            make_rule("r1", {"type": "required_fields", "fields": ["amount"]}),
            make_rule("r2", {"type": "regex_format", "field": "amount", "pattern": "["}),
            make_rule("r3", {"type": "unknown_primitive"}),
            make_rule("r4", {"type": "money_consistency", "field": "amount"}),
        ]
        results = run_deterministic_rules(rules, {"amount": field("人民币壹佰万元整")})
        self.assertEqual(len(results), 4)
        self.assertEqual([r.status for r in results], ["pass", "error", "error", "pass"])

    # ---------------- 8. appliesWhen 条件触发 ----------------
    def test_applies_when_scope_and_field_present(self) -> None:
        rule = make_rule(
            "r-scope",
            {
                "type": "required_fields",
                "fields": ["subject"],
                "appliesWhen": {"scope": "procurement"},
            },
        )
        self.assertEqual(
            run_deterministic_rule(rule, {"__scope__": "service"}).status, "skip"
        )
        self.assertEqual(
            run_deterministic_rule(rule, {"__scope__": "procurement"}).status, "missing"
        )

        rule2 = make_rule(
            "r-present",
            {
                "type": "money_consistency",
                "field": "amount",
                "appliesWhen": {"fieldPresent": "payment"},
            },
        )
        skipped = run_deterministic_rule(rule2, {"amount": field("¥100；¥200")})
        self.assertEqual(skipped.status, "skip")
        self.assertIn("payment", skipped.message)
        triggered = run_deterministic_rule(
            rule2, {"amount": field("¥100；¥200"), "payment": field("¥100")}
        )
        self.assertEqual(triggered.status, "fail")

    def test_applies_when_min_max_amount(self) -> None:
        rule = make_rule(
            "r-amount-range",
            {
                "type": "required_fields",
                "fields": ["breach"],
                "appliesWhen": {"minAmount": 100000, "maxAmount": 1000000},
            },
        )
        low = run_deterministic_rule(rule, {"amount": field("¥50,000.00")})
        self.assertEqual(low.status, "skip")
        self.assertIn("低于下限", low.message)
        in_range = run_deterministic_rule(rule, {"amount": field("¥500,000.00")})
        self.assertEqual(in_range.status, "missing")
        high = run_deterministic_rule(rule, {"amount": field("¥2,000,000.00")})
        self.assertEqual(high.status, "skip")
        self.assertIn("高于上限", high.message)

    # ---------------- 9. 双场景包真实 deterministic 规则全跑通 ----------------
    def test_real_packs_deterministic_rules_run(self) -> None:
        for pack_id in ("contract", "demo"):
            pack = get_pack(pack_id)
            det_rules = [r for r in pack.checkRules if r.kind == "deterministic"]
            self.assertTrue(det_rules, f"{pack_id} 应包含确定性规则")
            specs = [CheckRuleSpec.model_validate(r.model_dump()) for r in det_rules]
            results = run_deterministic_rules(specs, {}, "")
            self.assertEqual(len(results), len(det_rules))
            for item in results:
                self.assertEqual(item.kind, "deterministic")
                self.assertIn(item.status, {"pass", "warn", "fail", "missing", "unsure", "skip", "error"})
                self.assertTrue(item.message)
                self.assertIsNotNone(item.ruleId)

    def test_real_pack_json_files_load(self) -> None:
        for name in ("contract", "demo"):
            path = ROOT / "packs" / name / "pack.json"
            raw = json.loads(path.read_text("utf-8"))
            rules = [r for r in raw["checkRules"] if r["kind"] == "deterministic"]
            results = run_deterministic_rules(rules, {})
            self.assertEqual(len(results), len(rules))

    # ---------------- 10. 人民币大写金额分节换算回归 ----------------
    def test_chinese_uppercase_amount_multi_section(self) -> None:
        from app.validators import _cn_int_to_number

        cases = {
            "壹亿贰仟万": 120_000_000,          # 1.2 亿，亿后「贰仟」归万节再升位
            "壹亿贰仟": 100_002_000,            # 亿后无万节，直接并入高位
            "壹亿贰仟万零叁佰": 120_000_300,
            "贰亿壹仟万": 210_000_000,
            "壹万亿": 1_000_000_000_000,        # 连续大单位升位
            "壹万亿贰仟万": 1_000_020_000_000,
            "壹万贰仟": 12_000,
            "壹亿零伍万": 100_050_000,
        }
        for text, expected in cases.items():
            self.assertEqual(_cn_int_to_number(text), expected, f"{text} 应按分节换算")

    def test_money_consistency_chinese_uppercase_multi_section(self) -> None:
        rule = make_rule(
            "r-money-cn",
            {"type": "money_consistency", "field": "amount", "tolerance": 0.01},
            "大小写金额一致",
        )
        # 1.2 亿的大写与阿拉伯数字一致 -> pass
        same = run_deterministic_rule(
            rule, {"amount": field("人民币壹亿贰仟万元整（小写：120000000元）")}
        )
        self.assertEqual(same.status, "pass")
        # 大写 1.2 亿 vs 小写 12 亿 -> fail
        diff = run_deterministic_rule(
            rule, {"amount": field("人民币壹亿贰仟万元整（小写：1200000000元）")}
        )
        self.assertEqual(diff.status, "fail")


if __name__ == "__main__":
    unittest.main(verbosity=2)
