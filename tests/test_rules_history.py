"""规则历史版本 + 导入去重冲突 的专项测试。

用独立临时库，不污染 data/ 下的正式数据。
运行：.venv/Scripts/python tests/test_rules_history.py
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# 必须在 import app 之前指定临时库
_tmp = tempfile.NamedTemporaryFile(prefix="rules_history_", suffix=".db", delete=False)
_tmp.close()
os.environ["PLATFORM_DB"] = _tmp.name

from fastapi.testclient import TestClient  # noqa: E402

from app import rule_history, rules, store  # noqa: E402
from app.api import app  # noqa: E402

failures: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    print(("PASS " if condition else "FAIL ") + name + (f" :: {detail}" if detail and not condition else ""))
    if not condition:
        failures.append(name)


def test_history_on_update() -> None:
    store.init_db()
    rule = rules.create({
        "content": "合同金额必须逐字照抄原文，保留币种写法。",
        "fields": ["amount"], "status": "active",
    })
    rid = rule["id"]
    check("新建规则初版=1", rule_history.current_version(rid) == 1)
    check("新建后无历史", len(rule_history.list_versions(rid)) == 0)

    rules.update(rid, {"content": "合同金额按大写金额照抄，不得换算。"})
    check("改一次后版本=2", rule_history.current_version(rid) == 2)
    versions = rule_history.list_versions(rid)
    check("改一次留一条历史", len(versions) == 1, str(len(versions)))
    check("历史版本号=1", versions[0]["version"] == 1)
    check("快照是改前内容", versions[0]["snapshot"]["content"] == rule["content"],
          versions[0]["snapshot"]["content"])
    check("变更说明记录字段", "content" in versions[0]["changeNote"], versions[0]["changeNote"])

    rules.update(rid, {"priority": 99})
    check("改两次后版本=3", rule_history.current_version(rid) == 3)
    check("历史两条按版本倒序", [v["version"] for v in rule_history.list_versions(rid)] == [2, 1])
    check("最新快照是第二次改前内容",
          rule_history.list_versions(rid)[0]["snapshot"]["priority"] != 99)


def test_import_dedup() -> None:
    existing = "争议解决必须写明管辖法院，仲裁机构需具体到名称。"
    rules.create({"content": existing, "status": "active"})

    # 一条与库内完全重复 + 一条全新 → 重复的被拦，新的入库
    result = rules.import_text(
        existing + "\n\n全新规则：签署日期必须写明年月日完整格式不得省略。",
        "general", [], {"type": "manual"},
    )
    check("重复规则被跳过", len(result.skipped) == 1, str(len(result.skipped)))
    check("跳过项标注重复", result.skipped[0]["matches"][0]["kind"] == "duplicate")
    check("新规则正常入库", len(result) == 1, str(len(result)))

    # 同批次内彻底相同的两条 → 第二条按原逻辑跳过，不重复入库
    batch = "付款节点必须逐期列出比例与触发条件。\n\n付款节点必须逐期列出比例与触发条件。"
    result2 = rules.import_text(batch, "general", [], {"type": "manual"})
    check("同批次重复只入一条", len(result2) == 1, str(len(result2)))


def test_all_duplicate_no_error() -> None:
    """high 修复：重新导入一批全是重复的规则，不应抛 400，且要带回跳过明细。"""
    dup_text = "全部重复测试规则：本合同签署地约定为深圳市南山区人民法院管辖。"
    rules.create({"content": dup_text, "status": "active"})

    try:
        result = rules.import_text(dup_text, "general", [], {"type": "manual"})
        check("全部重复不报错", True)
        check("全部重复时入库数为0", len(result) == 0, str(len(result)))
        check("全部重复时跳过明细保留", len(result.skipped) == 1, str(len(result.skipped)))
    except Exception as exc:  # noqa: BLE001
        check("全部重复不报错", False, f"{type(exc).__name__}: {exc}")


def test_noop_update_no_version() -> None:
    """medium 修复：无实质变更的保存不应刷版本号、不应留快照。"""
    rule = rules.create({"content": "无变更测试规则：违约金按日万分之五计算。", "status": "active"})
    rid = rule["id"]
    before = rule_history.current_version(rid)

    rules.update(rid, {"content": "无变更测试规则：违约金按日万分之五计算。"})
    check("无实质变更版本不变", rule_history.current_version(rid) == before)
    check("无实质变更不留快照", len(rule_history.list_versions(rid)) == 0)


def test_conflict_detect() -> None:
    base = "合同金额必须逐字照抄原文，保留币种和大小写写法，不得换算或取整。"
    # 改动少量词 → 落在 0.6~0.9 区间，判疑似冲突
    near = "合同金额必须逐字照抄原文，保留币种和大小写写法，不得进行换算。"
    hits = rule_history.find_conflicts(near, [{"id": "x", "title": "金额", "content": base}])
    check("高度相似判疑似冲突", len(hits) == 1 and hits[0]["kind"] == "conflict", str(hits))

    unrelated = "争议解决条款写明仲裁机构。"
    none = rule_history.find_conflicts(unrelated, [{"id": "x", "title": "金额", "content": base}])
    check("无关文本不报冲突", len(none) == 0, str(none))


def test_version_max_and_unique() -> None:
    """review 修复：版本号用 MAX+1（不复用旧号），且 (rule_id, version) 有唯一约束。"""
    import sqlite3
    from app import store as _store

    rule = rules.create({"content": "版本号唯一约束测试规则：本条用于校验并发撞号兜底。", "status": "active"})
    rid = rule["id"]

    # 人为制造版本空洞：直接写一条 version=9 的快照，此时历史只有 1 条
    with _store.db() as connection:
        connection.execute(
            "INSERT INTO rule_versions (id, rule_id, version, snapshot_json, changed_at, change_note)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (_store.new_id("rv"), rid, 9, _store._dump(rule), _store.now(), "人为插入高版本"),
        )
    check("版本空洞时取MAX而非COUNT", rule_history.current_version(rid) == 10,
          str(rule_history.current_version(rid)))

    # 重复 (rule_id, version) 应被唯一约束拒绝
    dup_ok = False
    try:
        with _store.db() as connection:
            connection.execute(
                "INSERT INTO rule_versions (id, rule_id, version, snapshot_json, changed_at, change_note)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (_store.new_id("rv"), rid, 9, _store._dump(rule), _store.now(), "重复版本号"),
            )
    except sqlite3.IntegrityError:
        dup_ok = True
    check("重复版本号被唯一约束拒绝", dup_ok)

    # 正常记录版本应接着 MAX 走
    rules.update(rid, {"priority": 77})
    check("新版本号=MAX+1", rule_history.current_version(rid) == 11,
          str(rule_history.current_version(rid)))


def test_stage2_api() -> None:
    """第二阶段：列表版本、历史接口、导入结果提示。"""
    with TestClient(app) as client:
        created = client.post("/api/rules", json={
            "content": "接口版本测试规则：付款节点必须逐期列出比例与触发条件。",
            "status": "active", "priority": 50,
        }).json()["rule"]
        rid = created["id"]

        listed = client.get("/api/rules").json()["rules"]
        check("列表返回版本号", any(r["id"] == rid and r["version"] == 1 for r in listed), str(listed[:1]))

        client.put(f"/api/rules/{rid}", json={"priority": 77})
        listed = client.get("/api/rules").json()["rules"]
        check("更新后列表版本=2", any(r["id"] == rid and r["version"] == 2 for r in listed))

        versions = client.get(f"/api/rules/{rid}/versions").json()["versions"]
        check("历史接口返回快照", len(versions) == 1
              and versions[0]["snapshot"]["priority"] == 50
              and "priority" in versions[0]["changeNote"], str(versions))
        check("历史接口不存在规则404", client.get("/api/rules/rule-not-exists/versions").status_code == 404)

        dup_text = "接口去重测试规则：合同签署日期必须写明完整年月日。"
        client.post("/api/rules", json={"content": dup_text, "status": "active"})
        imported = client.post("/api/rules/import", json={"text": dup_text}).json()
        check("导入接口返回跳过明细", imported["count"] == 0
              and len(imported["skipped"]) == 1
              and len(imported["conflicts"]) == 0, str(imported))

        base_text = "合同金额必须逐字照抄原文，保留币种和大小写写法，不得换算或取整。"
        client.post("/api/rules", json={"content": base_text, "status": "active"})
        similar = "合同金额必须逐字照抄原文，保留币种和大小写写法"
        imported2 = client.post("/api/rules/import", json={"text": similar}).json()
        check("导入接口返回冲突明细", imported2["count"] == 1
              and len(imported2["conflicts"]) == 1, str(imported2))


class _FakeMessage:
    def __init__(self, content: str) -> None:
        self.content = content


class _FakeLLM:
    """可注入的假模型，模拟 JSON mode 调用，不真连 7b。"""

    def __init__(self, content: str) -> None:
        self.content = content

    def bind(self, **_kwargs):
        return self

    def invoke(self, _messages):
        return _FakeMessage(self.content)


def test_split_candidates() -> None:
    """#21 文档导入拆条：正常 JSON、字段过滤、来源保留、畸形降级。"""
    doc = ("违约金比例必须照抄原文不得换算。\n付款节点必须逐条列出比例与触发条件。")
    source = {"note": "采购规范 v2"}

    good_json = (
        '{"candidates":['
        '{"title":"违约金照抄","content":"违约金比例必须照抄原文不得换算。",'
        '"scope":"procurement","fields":["breach","not_a_field"],"confidence":0.92},'
        '{"content":"付款节点必须逐条列出比例与触发条件。","fields":["payment"]}'
        ']}'
    )
    result = rules.split_candidates(doc, source, llm=_FakeLLM(good_json))
    check("拆条走LLM路径", result["method"] == "llm", result["method"])
    check("拆出2条候选", len(result["candidates"]) == 2, str(len(result["candidates"])))
    first = result["candidates"][0]
    check("候选标题保留", first["title"] == "违约金照抄", first["title"])
    check("候选范围合法", first["scope"] == "procurement", first["scope"])
    check("非法字段被过滤", first["fields"] == ["breach"], str(first["fields"]))
    check("置信度保留", first["confidence"] == 0.92, str(first["confidence"]))
    check("每条候选带来源", all(c["source"].get("note") == "采购规范 v2" and
                             c["source"].get("type") == "import"
                             for c in result["candidates"]), str(result["candidates"][0]["source"]))
    check("默认标题取内容前24字", result["candidates"][1]["title"].startswith("付款节点"),
          result["candidates"][1]["title"])

    # 模型输出非 JSON → 降级按段落切分，不抛异常，仍带来源
    degraded = rules.split_candidates(doc, source, llm=_FakeLLM("抱歉，我无法处理"))
    check("畸形输出降级", degraded["method"] == "fallback", degraded["method"])
    check("降级仍拆出候选", len(degraded["candidates"]) >= 2, str(len(degraded["candidates"])))
    check("降级候选也带来源", all(c["source"].get("type") == "import"
                              for c in degraded["candidates"]))

    # 本地小模型输出重复 candidates 键（一次一条）→ 合并去重，不能只留最后一条
    dup_keys_json = (
        '{"candidates":[{"content":"合同金额必须逐字照抄原文。","fields":["amount"]}],'
        '"candidates":[{"content":"违约金比例必须按原文记载。","fields":["breach"]}],'
        '"candidates":[{"content":"付款节点必须逐条列出。","fields":["payment"]}]}'
    )
    merged = rules.split_candidates(doc, source, llm=_FakeLLM(dup_keys_json))
    check("重复键合并走LLM", merged["method"] == "llm", merged["method"])
    check("重复键合并出3条", len(merged["candidates"]) == 3, str(len(merged["candidates"])))
    check("重复键合并内容不重复",
          len({c["content"] for c in merged["candidates"]}) == 3,
          str([c["content"] for c in merged["candidates"]]))

    # 模型把 fields 输出成数字/字符串时，不能抛 TypeError 拖累整批降级
    bad_fields_json = (
        '{"candidates":['
        '{"content":"合同金额必须逐字照抄原文。","fields":1},'
        '{"content":"违约金比例必须按原文记载。","fields":"amount"}'
        ']}'
    )
    tolerant = rules.split_candidates(doc, source, llm=_FakeLLM(bad_fields_json))
    check("fields非列表仍走LLM", tolerant["method"] == "llm", tolerant["method"])
    check("fields非列表按空数组", all(c["fields"] == [] for c in tolerant["candidates"]),
          str([c["fields"] for c in tolerant["candidates"]]))

    # 逐条 create 保留用户编辑的标题与 LLM 给出的 scope/fields/source
    kept = rules.create({
        "title": "付款节点", "content": "付款节点必须逐条列出比例与触发条件。",
        "scope": "service", "fields": ["payment"],
        "source": {"type": "import", "note": "采购规范 v2"}, "status": "draft",
    })
    check("create保留编辑标题", kept["title"] == "付款节点", kept["title"])
    check("create保留scope", kept["scope"] == "service", kept["scope"])
    check("create保留fields", kept["fields"] == ["payment"], str(kept["fields"]))
    check("create保留来源", kept["source"].get("note") == "采购规范 v2", str(kept["source"]))

    # 空文档报错
    try:
        rules.split_candidates("", source, llm=_FakeLLM(good_json))
        check("空文档报错", False)
    except Exception:
        check("空文档报错", True)


def test_split_api() -> None:
    """#21 split 接口：调 mock 拆条、返回候选；空文本 400。"""
    good_json = '{"candidates":[{"content":"争议解决必须写明管辖法院。","fields":["dispute"]}]}'
    original = rules.split_candidates
    rules.split_candidates = lambda text, source=None, model=None: original(
        text, source, model, llm=_FakeLLM(good_json))
    try:
        with TestClient(app) as client:
            resp = client.post("/api/rules/split", json={
                "text": "争议解决必须写明管辖法院。", "source": {"note": "规范A"}
            })
            check("split接口200", resp.status_code == 200, str(resp.status_code))
            data = resp.json()
            check("split返回候选", len(data["candidates"]) == 1, str(data))
            check("split候选带来源", data["candidates"][0]["source"]["note"] == "规范A")
            check("split空文本400",
                  client.post("/api/rules/split", json={"text": ""}).status_code == 400)
            # 候选确认后经 import 入库，来源保留
            imported = client.post("/api/rules/import", json={
                "text": "争议解决必须写明管辖法院。",
                "source": {"type": "import", "note": "规范A"}
            }).json()
            check("候选确认入库", imported["count"] >= 1, str(imported)[:120])
    finally:
        rules.split_candidates = original


def test_search_precision() -> None:
    """#56 规则检索精度：字段关键词扩展、平滑 IDF、零命中过滤。"""
    store.init_db()
    # scope 会兼容 general 规则；临时清空 rules 表并恢复，保证用例互不污染
    with store.db() as connection:
        backup = connection.execute("SELECT * FROM rules").fetchall()
        connection.execute("DELETE FROM rules")
    try:
        for title, content, fields in rules.DEFAULT_RULES:
            rules.create({
                "title": title, "content": content, "fields": fields,
                "scope": "general", "status": "active",
            })
        breach = rules.create({
            "content": "违约金比例必须照抄原文，不得换算为金额。",
            "fields": ["breach"], "scope": "general", "status": "active",
        })

        amount_hits = rules.search(
            "合同总价为人民币2346500元（大写：贰佰叁拾肆万陆仟伍佰元整）")
        check("金额条款首位命中金额规则",
              bool(amount_hits) and amount_hits[0]["title"] == "金额照抄原文",
              str([(h["title"], h["score"]) for h in amount_hits]))
        check("金额条款区分度明显",
              len(amount_hits) > 1 and amount_hits[0]["score"] - amount_hits[1]["score"] > 3.0,
              str([(h["title"], h["score"]) for h in amount_hits]))

        breach_hits = rules.search("乙方逾期交付，按日万分之五支付违约金")
        check("违约条款首位命中违约规则",
              bool(breach_hits) and breach_hits[0]["id"] == breach["id"],
              str([(h["title"], h["score"]) for h in breach_hits]))

        # 关键词与查询统一 bigram 粒度，强关键词命中加权确实生效
        amount = next(r for r in store.list_rules(status="active") if r["title"] == "金额照抄原文")
        terms, strong, _generic = rules._rule_terms(amount, rules._custom_field_labels())
        query_set = set(rules.tokenize("合同总价为人民币2346500元"))
        check("关键词与查询粒度一致（bigram）", strong <= set(terms))
        check("金额关键词命中加权生效", len(query_set & strong) >= 2,
              str(sorted(query_set & strong)))

        check("完全无关文本返回空列表", rules.search("今天天气不错") == [],
              str([(h["title"], h["score"]) for h in rules.search("今天天气不错")]))
        check("空文本返回空列表", rules.search("   ") == [])

        with TestClient(app) as client:
            resp = client.post("/api/rules/search", json={"text": "今天天气不错"})
            check("命中测试接口过滤无关规则",
                  resp.status_code == 200 and resp.json()["rules"] == [], str(resp.status_code))
            resp = client.post("/api/rules/search", json={
                "text": "合同总价为人民币2346500元（大写：贰佰叁拾肆万陆仟伍佰元整）"})
            rules_out = resp.json()["rules"]
            check("命中测试接口金额规则第1",
                  resp.status_code == 200 and bool(rules_out) and rules_out[0]["title"] == "金额照抄原文",
                  str([(h["title"], h["score"]) for h in rules_out]))
    finally:
        with store.db() as connection:
            connection.execute("DELETE FROM rules")
            if backup:
                columns = ", ".join(backup[0].keys())
                marks = ", ".join("?" for _ in backup[0].keys())
                connection.executemany(
                    f"INSERT INTO rules ({columns}) VALUES ({marks})",
                    [tuple(row) for row in backup],
                )


def cleanup() -> None:
    try:
        os.unlink(_tmp.name)
    except OSError:
        pass


if __name__ == "__main__":
    test_history_on_update()
    test_import_dedup()
    test_all_duplicate_no_error()
    test_noop_update_no_version()
    test_conflict_detect()
    test_version_max_and_unique()
    test_stage2_api()
    test_split_candidates()
    test_split_api()
    test_search_precision()
    cleanup()
    if failures:
        print(f"FAILED: {len(failures)} 项 - {', '.join(failures)}")
        sys.exit(1)
    print("ALL PASS")
