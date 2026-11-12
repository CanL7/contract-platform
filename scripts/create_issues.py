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


def api_get(token: str, path: str) -> tuple[int, dict]:
    request = urllib.request.Request(
        f"https://api.github.com{path}",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "User-Agent": "contract-platform-issue-sync",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "ignore")[:200]
        return exc.code, {"error": detail}
    except urllib.error.URLError as exc:
        return 0, {"error": str(exc.reason)}


def check(token: str) -> int:
    status, user = api_get(token, "/user")
    if status != 200:
        print(f"token 校验失败（HTTP {status}）：{user.get('error')}")
        print("可能已过期或被撤销，请重新生成。")
        return 1
    print(f"token 有效，账号：{user.get('login')}")

    status, repo = api_get(token, f"/repos/{REPO}")
    if status == 404:
        print(f"看不到仓库 {REPO}（HTTP 404）。常见原因：")
        print("  1. 仓库名或所有者写错（区分大小写）")
        print("  2. 私有仓库，但 token 没有 repo 权限")
        print("  3. 细粒度 token 没有把该仓库加入授权列表")
        return 1
    print(f"仓库可访问：{repo.get('full_name')}，私有：{bool(repo.get('private'))}，Issues 开启：{bool(repo.get('has_issues'))}")
    if not repo.get("has_issues"):
        print("仓库的 Issues 功能是关闭的，去 Settings → Features 勾选 Issues。")
        return 1
    return 0


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="只打印，不创建")
    parser.add_argument("--check", action="store_true", help="检查 token 与仓库权限")
    args = parser.parse_args()

    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")

    if args.check:
        if not token:
            print("缺少 GITHUB_TOKEN。")
            return 1
        return check(token)

    issues = parse_issues(ISSUES_FILE.read_text("utf-8"))
    if not issues:
        print("没有解析到 Issue，检查 docs/issues.md 的二级标题格式")
        return 1

    if args.dry_run:
        for index, issue in enumerate(issues, start=1):
            print(f"{index:02d}. {issue['title']}")
        print(f"\n共 {len(issues)} 条（dry-run，未创建）")
        return 0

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
        elif status == 404:
            print(f"[{index:02d}] 失败 404：GitHub 看不到仓库 {REPO}。")
            print("      先运行 --check 排查：仓库名、私有仓库权限、Issues 是否开启。")
            break
        elif status == 403:
            print(f"[{index:02d}] 失败 403：token 对 Issues 没有写权限。")
            print("      细粒度 token 需要 Permissions → Issues → Read and write。")
            break
        else:
            print(f"[{index:02d}] 失败 {status}：{detail}")
    print(f"\n完成：{created}/{len(issues)} 条创建成功")
    return 0 if created else 1


if __name__ == "__main__":
    sys.exit(main())
