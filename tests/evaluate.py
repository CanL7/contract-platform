"""评测基线：字段级准确率、证据命中率、平均耗时。

用法：
    python tests/evaluate.py                     # 跑全部用例，报告写入 reports/
    python tests/evaluate.py --model deepseek-v4-pro
    python tests/evaluate.py --case purchase-pdf --case service-txt
    python tests/evaluate.py --baseline reports/eval-20261119-201500.json
    python tests/evaluate.py --check-labels      # 只校验标注是否真的出现在原文里

标注文件：tests/eval/cases.json；每个字段给一组必须全部命中的片段（比较前统一去空白）。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import rules as rule_engine  # noqa: E402
from app.chunking import split_pages  # noqa: E402
from app.config import CONFIG, resolve_model  # noqa: E402
from app.errors import PlatformError  # noqa: E402
from app.extraction import Extractor, merge, validate  # noqa: E402
from app.llm import build_llm  # noqa: E402
from app.parsers import parse_document  # noqa: E402

CASES_FILE = Path(__file__).resolve().parent / "eval" / "cases.json"


def normalize(text: str) -> str:
    """与抽取结果比较口径一致：NFKC + 去空白。"""
    return "".join(unicodedata.normalize("NFKC", text or "").split())


def match_field(actual: str, expected: list[str]) -> bool:
    value = normalize(actual)
    return bool(value) and all(normalize(piece) in value for piece in expected)


@dataclass
class CaseResult:
    case_id: str
    file: str
    kind: str
    status: str = "ok"
    error: str = ""
    elapsed: float = 0.0
    labeled: int = 0
    matched: int = 0
    missing: list[str] = field(default_factory=list)
    mismatches: list[tuple[str, list[str], str]] = field(default_factory=list)
    hits: int = 0
    verified: int = 0
    located: int = 0
    chunks: int = 0

    @property
    def accuracy(self) -> float:
        return self.matched / self.labeled if self.labeled else 0.0

    def as_dict(self) -> dict:
        return {
            "case": self.case_id,
            "file": self.file,
            "kind": self.kind,
            "status": self.status,
            "error": self.error,
            "elapsed": round(self.elapsed, 2),
            "labeled": self.labeled,
            "matched": self.matched,
            "accuracy": round(self.accuracy, 4),
            "missing": self.missing,
            "mismatches": [
                {"key": key, "expected": exp, "actual": act}
                for key, exp, act in self.mismatches
            ],
            "hits": self.hits,
            "verified": self.verified,
            "located": self.located,
            "chunks": self.chunks,
        }


def parse_case(path: Path, filename: str):
    return parse_document(filename, path.read_bytes())


def run_case(case: dict, extractor_factory) -> CaseResult:
    result = CaseResult(
        case_id=case["id"],
        file=case["file"],
        kind=case.get("kind", ""),
    )
    path = ROOT / case["file"]
    started = time.time()
    try:
        parsed = parse_case(path, path.name)
    except PlatformError as exc:
        result.status = "parse_error"
        result.error = f"{exc.code}: {exc.message}"
        result.elapsed = time.time() - started
        return result

    try:
        chunks = split_pages(
            parsed.pages,
            int(CONFIG["chunkChars"]),
            int(CONFIG["chunkOverlap"]),
            int(CONFIG["maxChunks"]),
        )
        pages_by_number = {page.number: page.text for page in parsed.pages}
        extractor = extractor_factory(pages_by_number)

        hits: list[dict] = []
        for chunk in chunks:
            rules = rule_engine.search(chunk.text, scope="general", limit=int(CONFIG["rulesPerChunk"]))
            hits.extend(extractor.extract_chunk(chunk, rules))
    except PlatformError as exc:
        # 单条用例失败不能中断整轮评测，否则前面的结果和报告都会丢
        result.status = "extract_error"
        result.error = f"{exc.code}: {exc.message}"
        result.elapsed = time.time() - started
        return result
    except Exception as exc:  # noqa: BLE001 - 评测要跑完全部用例
        result.status = "error"
        result.error = f"{type(exc).__name__}: {str(exc)[:200]}"
        result.elapsed = time.time() - started
        return result

    result.hits = len(hits)
    result.verified = sum(1 for hit in hits if hit["verified"])
    result.located = sum(1 for hit in hits if hit["offsetStart"] is not None)
    result.chunks = len(chunks)

    fields, _rejected, _missing = merge(hits)
    validate(fields)

    for key, expected in case["fields"].items():
        result.labeled += 1
        actual = (fields.get(key) or {}).get("value", "")
        if match_field(actual, expected):
            result.matched += 1
        else:
            if not actual:
                result.missing.append(key)
            result.mismatches.append((key, expected, actual))

    # 原文没有的字段必须留空，凭空补全同样算错
    for key in case.get("absent", []):
        result.labeled += 1
        actual = (fields.get(key) or {}).get("value", "")
        if not actual:
            result.matched += 1
        else:
            result.mismatches.append((key, ["（不应输出）"], actual))

    result.elapsed = time.time() - started
    return result


def check_labels(case: dict) -> list[str]:
    """确认标注片段确实出现在原文里，避免把错标当成模型问题。"""
    path = ROOT / case["file"]
    try:
        parsed = parse_case(path, path.name)
    except PlatformError as exc:
        return [f"{exc.code}: {exc.message}"] if not case.get("expect_parse_error") else []
    text = normalize("\n".join(page.text for page in parsed.pages))
    problems = []
    for key, expected in case["fields"].items():
        for piece in expected:
            if normalize(piece) not in text:
                problems.append(f"{key}: 原文中找不到 {piece!r}")
    return problems


def render_markdown(
    results: list[CaseResult],
    meta: dict,
    baseline: dict | None,
) -> str:
    scored = [r for r in results if r.status == "ok"]
    total_labeled = sum(r.labeled for r in scored)
    total_matched = sum(r.matched for r in scored)
    total_hits = sum(r.hits for r in scored)
    total_verified = sum(r.verified for r in scored)
    total_located = sum(r.located for r in scored)
    avg_elapsed = sum(r.elapsed for r in scored) / len(scored) if scored else 0.0

    lines = [
        "# 抽取评测报告",
        "",
        f"- 生成时间：{meta['generated_at']}",
        f"- 模型：{meta['model']}",
        f"- 用例数：{len(results)}（参与计分 {len(scored)}）",
        "",
        "## 汇总",
        "",
        "| 指标 | 数值 |",
        "| --- | --- |",
        f"| 字段准确率 | {total_matched}/{total_labeled} = {total_matched / total_labeled:.1%} |"
        if total_labeled
        else "| 字段准确率 | - |",
        f"| 文档全对率 | {sum(1 for r in scored if r.matched == r.labeled)}/{len(scored)} |",
        f"| 引用校验通过率 | {total_verified}/{total_hits} = {total_verified / total_hits:.1%} |"
        if total_hits
        else "| 引用校验通过率 | - |",
        f"| 证据定位率 | {total_located}/{total_verified} |" if total_verified else "| 证据定位率 | - |",
        f"| 平均耗时 | {avg_elapsed:.1f}s |",
        "",
        "## 用例明细",
        "",
        "| 用例 | 类型 | 状态 | 字段准确率 | 引用校验 | 耗时 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for r in results:
        status = r.status if r.status == "ok" else f"{r.status}（{r.error or '-'}）"
        if r.status == "ok":
            acc = f"{r.matched}/{r.labeled} = {r.accuracy:.0%}"
            verify = f"{r.verified}/{r.hits}" if r.hits else "-"
        else:
            acc = "-"
            verify = "-"
        lines.append(f"| {r.case_id} | {r.kind} | {status} | {acc} | {verify} | {r.elapsed:.1f}s |")

    errors = [r for r in scored if r.mismatches]
    lines += ["", "## 典型错误", ""]
    if not errors:
        lines.append("无。")
    for r in errors:
        lines.append(f"### {r.case_id}")
        lines.append("")
        for key, expected, actual in r.mismatches:
            shown = actual.replace("\n", " ")[:120] or "（空）"
            if expected == ["（不应输出）"]:
                lines.append(f"- `{key}`：原文没有该字段，却输出了 {shown}")
            else:
                lines.append(f"- `{key}`：期望包含 {' / '.join(expected)}，实际为 {shown}")
        lines.append("")

    if baseline:
        lines += ["## 与基线对比", "", "| 用例 | 基线 | 本次 | 变化 |", "| --- | --- | --- | --- |"]
        base_cases = {c["case"]: c for c in baseline.get("cases", [])}
        for r in scored:
            base = base_cases.get(r.case_id)
            if not base:
                continue
            delta = r.accuracy - base["accuracy"]
            sign = "+" if delta >= 0 else ""
            lines.append(
                f"| {r.case_id} | {base['accuracy']:.0%} | {r.accuracy:.0%} | {sign}{delta:.0%} |"
            )
        base_total = baseline.get("summary", {}).get("field_accuracy")
        if base_total is not None and total_labeled:
            cur = total_matched / total_labeled
            sign = "+" if cur - base_total >= 0 else ""
            lines.append(f"| **合计** | {base_total:.1%} | {cur:.1%} | {sign}{cur - base_total:.1%} |")

    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="合同字段抽取评测")
    parser.add_argument("--model", default=None, help="模型别名，默认取 config.json defaultModel")
    parser.add_argument("--case", action="append", default=None, help="只跑指定用例，可重复")
    parser.add_argument("--baseline", default=None, help="上一轮报告的 JSON，用于对比")
    parser.add_argument("--outdir", default="reports", help="报告输出目录")
    parser.add_argument("--check-labels", action="store_true", help="只校验标注是否出现在原文中")
    args = parser.parse_args()

    data = json.loads(CASES_FILE.read_text("utf-8"))
    cases = data["cases"]
    if args.case:
        wanted = set(args.case)
        cases = [c for c in cases if c["id"] in wanted]
        if not cases:
            print(f"没有匹配的用例：{sorted(wanted)}")
            return 2

    if args.check_labels:
        failed = False
        for case in cases:
            problems = check_labels(case)
            if problems:
                failed = True
                print(f"[FAIL] {case['id']}")
                for problem in problems:
                    print("  -", problem)
            else:
                print(f"[OK] {case['id']}")
        return 1 if failed else 0

    try:
        choice = resolve_model(args.model)
    except PlatformError as exc:
        print(f"模型配置错误：{exc.code} {exc.message}")
        return 2

    def extractor_factory(pages):
        return Extractor(build_llm(choice, int(CONFIG["maxTokens"])), pages)

    results: list[CaseResult] = []
    for case in cases:
        print(f"[run] {case['id']} ({case['file']})", flush=True)
        result = run_case(case, extractor_factory)
        if result.status == "parse_error" and case.get("expect_parse_error"):
            result.status = "skipped"
        print(
            f"      -> {result.status} {result.matched}/{result.labeled} "
            f"{result.elapsed:.1f}s",
            flush=True,
        )
        results.append(result)

    scored = [r for r in results if r.status == "ok"]
    summary = {
        "field_accuracy": (
            sum(r.matched for r in scored) / sum(r.labeled for r in scored)
            if any(r.labeled for r in scored)
            else 0.0
        ),
        "cases": len(results),
        "scored": len(scored),
        "avg_elapsed": round(sum(r.elapsed for r in scored) / len(scored), 2) if scored else 0.0,
    }
    meta = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "model": choice.alias,
    }
    baseline = None
    if args.baseline:
        try:
            baseline = json.loads(Path(args.baseline).read_text("utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"基线读取失败，本次不做对比：{exc}")

    outdir = ROOT / args.outdir
    outdir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    md_path = outdir / f"eval-{stamp}.md"
    json_path = outdir / f"eval-{stamp}.json"
    md_path.write_text(render_markdown(results, meta, baseline), "utf-8")
    json_path.write_text(
        json.dumps(
            {"meta": meta, "summary": summary, "cases": [r.as_dict() for r in results]},
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        "utf-8",
    )

    print()
    print(f"字段准确率 {summary['field_accuracy']:.1%}，平均耗时 {summary['avg_elapsed']}s")
    print(f"报告：{md_path}")
    print(f"数据：{json_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
