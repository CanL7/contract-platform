"""把 docs/issues.md 批量创建为 GitHub Issue。

用法：
    GITHUB_TOKEN=ghp_xxx python scripts/create_issues.py --dry-run
    GITHUB_TOKEN=ghp_xxx python scripts/create_issues.py

仅使用标准库；需要 token 具备 repo 权限。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ISSUES_FILE = ROOT / "docs" / "issues.md"
REPO = os.environ.get("GITHUB_REPO", "CanL7/contract-platform")


def parse_issues(text: str) -> list[dict[str, str]]:
    sections = re.split(r"^## ", text, flags=re.MULTILINE)[1:]
    issues = []
    for section in sections:
        lines = section.strip().splitlines()
        if not lines:
            continue
        title = lines[0].strip()
        if not re.match(r"^\d+\.\s", title):
            continue
        title = re.sub(r"^\d+\.\s*", "", title)
        body = "\n".join(lines[1:]).strip()
        issues.append({"title": title, "body": body})
    return issues


def create_issue(token: str, issue: dict[str, str]) -> tuple[int, str]:
    request = urllib.request.Request(
        f"https://api.github.com/repos/{REPO}/issues",
        data=json.dumps({"title": issue["title"], "body": issue["body"]}).encode("utf-8"),
        method="POST",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "contract-platform-issue-sync",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.loads(response.read().decode("utf-8"))
            return response.status, payload.get("html_url", "")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "ignore")[:200]
        return exc.code, detail


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="只打印，不创建")
    args = parser.parse_args()

    issues = parse_issues(ISSUES_FILE.read_text("utf-8"))
    if not issues:
        print("没有解析到 Issue，检查 docs/issues.md 的二级标题格式")
        return 1

    if args.dry_run:
        for index, issue in enumerate(issues, start=1):
            print(f"{index:02d}. {issue['title']}")
        print(f"\n共 {len(issues)} 条（dry-run，未创建）")
        return 0

    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token:
        print("缺少 GITHUB_TOKEN。先在 GitHub → Settings → Developer settings → Personal access tokens 生成（勾选 repo），再运行：")
        print("  GITHUB_TOKEN=xxx python scripts/create_issues.py")
        return 1

    created = 0
    for index, issue in enumerate(issues, start=1):
        status, detail = create_issue(token, issue)
        if status == 201:
            created += 1
            print(f"[{index:02d}] 创建成功 {detail}")
        elif status == 422 and "already_exists" in detail:
            print(f"[{index:02d}] 已存在，跳过：{issue['title']}")
        else:
            print(f"[{index:02d}] 失败 {status}：{detail}")
    print(f"\n完成：{created}/{len(issues)} 条创建成功")
    return 0 if created else 1


if __name__ == "__main__":
    sys.exit(main())
