"""AI 顾问专项回归：知识库索引假预警修复（真实失效仍告警）、知识片段空白、
重复读取/推理开销削减、会话内历史回溯与数据源/预警隔离、行业化演示提问（只预置提问）。

独立文件，避免与并发任务的测试互相干扰。
"""

import json
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from src.advisor import rag as rc
from src.advisor import service
from src.advisor import history as th
from src.advisor.cache import _KB_MEMO, _SKILL_MEMO
from src.advisor.context import deterministic_answer, verified_context
from src.advisor.questions import DEMO_EXPENSE, DEMO_ORANGE, demo_questions

ALERT_YAML = """rules:
  - id: R005
    metric: 预期成本率
    operator: gt
    threshold: 90
    level: yellow
    enabled: true
    description: "预期成本率超过90%，触发黄色预警。"
    source: "预警规则配置表.xlsx R005"
    note: "备注文字"
"""
ATTR_YAML = """attribution_rules:
  私家车:
    - id: A1
      conclusion: 新能源车案均赔款偏高
      suggestions: [核对三电维修成本]
"""


@pytest.fixture(autouse=True)
def clean_history_leak():
    """进程级 history 状态在测试前后必须清空：并发任务的 UI 测试断言全局线程为空，
    同进程 pytest 运行时不能互相泄漏。"""
    th.reset()
    yield
    th.reset()


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    """全部缓存 / 记忆化状态隔离，测试之间互不影响，也不影响真实索引。"""
    rc._QUERY_VECS.clear()
    rc._FILE_HASH_MEMO.clear()
    service._RULES_MEMO.clear()
    service._SYSTEM_MEMO.clear()
    _KB_MEMO.clear()
    _SKILL_MEMO.clear()
    th.reset()
    root = tmp_path / "repo"
    (root / "config").mkdir(parents=True)
    (root / "config/alert_rules.yaml").write_text(ALERT_YAML, encoding="utf-8")
    (root / "config/attribution_rules.yaml").write_text(ATTR_YAML, encoding="utf-8")
    knowledge = tmp_path / "knowledge"
    index = tmp_path / "index"
    skills = tmp_path / "skills"
    (knowledge / "平台规则").mkdir(parents=True)
    (knowledge / "平台规则/核心指标口径速查.md").write_text("# 频度\nR008 出险频度口径", encoding="utf-8")
    skills.mkdir()
    (skills / "s.md").write_text("---\nname: S\n---\n你是顾问", encoding="utf-8")
    monkeypatch.setattr(rc, "ROOT", root)
    monkeypatch.setattr(rc, "KNOWLEDGE_DIR", knowledge)
    monkeypatch.setattr(rc, "INDEX_DIR", index)
    monkeypatch.setattr(rc, "SKILLS_DIR", skills)
    monkeypatch.setattr(service, "sync_knowledge", lambda: _real_sync(knowledge))
    yield root, knowledge, index


def _real_sync(knowledge):
    """走真实渲染逻辑（_rules_markdown 已按 rc.ROOT 解析），只负责落盘。"""
    md = service._rules_markdown()
    if md is None:
        raise FileNotFoundError("规则配置缺失")
    folder = knowledge / "平台规则"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "系统业务规则.md").write_text(md, encoding="utf-8")


def vectors(texts, **kwargs):
    return np.array([[1.0, 0.0] if "R008" in t else [0.0, 1.0] for t in texts], dtype=np.float32)


def rebuild(knowledge, index):
    with patch.object(rc, "embed", side_effect=vectors):
        service.rebuild_index()


# ------------------------------------------------------------------ 假预警修复


def test_comment_only_config_edit_no_false_alarm(isolate):
    """并发任务给归因 / 预警 YAML 加注释，不得再触发“知识库未构建或已过期”假预警。"""
    _, knowledge, index = isolate
    rebuild(knowledge, index)
    health = service.advisor_health()
    assert not health["stale"], health["stale_reasons"]
    attr = Path(rc.ROOT) / "config/attribution_rules.yaml"
    attr.write_text(attr.read_text(encoding="utf-8") + "\n# 归因任务注释，不影响知识内容\n", encoding="utf-8")
    alert = Path(rc.ROOT) / "config/alert_rules.yaml"
    alert.write_text(alert.read_text(encoding="utf-8") + "# note/source 字段之外的行内改动\n", encoding="utf-8")
    health = service.advisor_health()
    assert not health["stale"], health["stale_reasons"]


def test_real_rule_content_change_still_alarms(isolate):
    _, knowledge, index = isolate
    rebuild(knowledge, index)
    alert = Path(rc.ROOT) / "config/alert_rules.yaml"
    alert.write_text(alert.read_text(encoding="utf-8").replace("触发黄色预警", "触发黄色预警（修订）"), encoding="utf-8")
    health = service.advisor_health()
    assert health["stale"]
    assert any("规则" in r for r in health["stale_reasons"])
    # 重建后告警消除
    rebuild(knowledge, index)
    assert not service.advisor_health()["stale"]


def test_attrition_conclusion_change_still_alarms(isolate):
    _, knowledge, index = isolate
    rebuild(knowledge, index)
    attr = Path(rc.ROOT) / "config/attribution_rules.yaml"
    attr.write_text(attr.read_text(encoding="utf-8").replace("案均赔款偏高", "案均赔款显著偏高"), encoding="utf-8")
    assert service.advisor_health()["stale"]


def test_knowledge_file_edit_alarms(isolate):
    _, knowledge, index = isolate
    rebuild(knowledge, index)
    (knowledge / "平台规则/核心指标口径速查.md").write_text("# 频度\nR008 口径修改", encoding="utf-8")
    health = service.advisor_health()
    assert health["stale"] and any("知识文件" in r for r in health["stale_reasons"])


def test_unapproved_or_private_files_never_alarm(isolate):
    _, knowledge, index = isolate
    rebuild(knowledge, index)
    (knowledge / "内部调研.md").write_text("未白名单文件", encoding="utf-8")
    (Path(rc.ROOT) / "docs").mkdir(exist_ok=True)
    (Path(rc.ROOT) / "docs/private.md").write_text("私有文档", encoding="utf-8")
    (knowledge / ".DS_Store").write_bytes(b"x")
    assert not service.advisor_health()["stale"]


# ------------------------------------------------------------------ 真实失效告警保留


def test_missing_index_alarms(isolate):
    _, knowledge, index = isolate
    health = service.advisor_health()
    assert health["stale"] and any("构建" in r for r in health["stale_reasons"])


def test_incomplete_index_files_alarm(isolate):
    _, knowledge, index = isolate
    rebuild(knowledge, index)
    (index / "chunks.jsonl").unlink()
    health = service.advisor_health()
    assert health["stale"] and any("不完整" in r for r in health["stale_reasons"])


def test_corrupt_manifest_alarm(isolate):
    _, knowledge, index = isolate
    rebuild(knowledge, index)
    (index / "manifest.json").write_text("{broken", encoding="utf-8")
    health = service.advisor_health()
    assert health["stale"] and any("损坏" in r for r in health["stale_reasons"])


def test_embed_model_and_policy_alarm(isolate):
    _, knowledge, index = isolate
    rebuild(knowledge, index)
    original = rc.EMBED_MODEL
    rc.EMBED_MODEL = "other-model"
    try:
        health = service.advisor_health()
        assert health["stale"] and any("向量模型" in r for r in health["stale_reasons"])
    finally:
        rc.EMBED_MODEL = original
    manifest = json.loads((index / "manifest.json").read_text(encoding="utf-8"))
    manifest["policy"] = "legacy-policy"
    (index / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    health = service.advisor_health()
    assert health["stale"] and any("策略" in r for r in health["stale_reasons"])
    assert health["manifest"] == {}  # 旧策略索引内容不展示


def test_old_manifest_without_signature_falls_back(isolate):
    """旧版索引（无 rule_signature）：配置未变不误报，配置真变了仍能发现。"""
    _, knowledge, index = isolate
    rebuild(knowledge, index)
    manifest = json.loads((index / "manifest.json").read_text(encoding="utf-8"))
    del manifest["rule_signature"]
    (index / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    assert not service.advisor_health()["stale"]
    attr = Path(rc.ROOT) / "config/attribution_rules.yaml"
    attr.write_bytes(attr.read_bytes() + b"# x\n")
    assert service.advisor_health()["stale"]  # 回退旧哈希比较，宁可多提示一次重建


# ------------------------------------------------------------------ 知识片段空白


def test_readme_excerpt_keeps_business_text():
    """含内部路径的片段不再整行删除而显示为空白；路径就地打码，业务内容保留。"""
    text = "更新：2026-11-11。规则文件：config/alert_rules.yaml；判级代码：src/alerts/thresholds.py。"
    out = service.readable_excerpt(text)
    assert "规则文件" in out and "判级代码" in out
    assert "config/" not in out and "src/" not in out and "内部文件" in out


def test_readme_excerpt_real_chunks_not_blank():
    """真实知识库里的全部片段：除“出处”行外均有可读内容，不再出现空白片段。"""
    kb = Path(__file__).resolve().parents[1] / "knowledge"
    chunks = [c for c in rc.iter_chunks(kb) if c["source"].startswith("平台规则")]
    assert chunks
    for c in chunks:
        out = service.readable_excerpt(c["text"])
        assert out and not out.startswith("该片段为系统内部配置"), (c["source"], c["section"], c["text"])


def test_readme_excerpt_drops_engineering_and_provenance_lines():
    out = service.readable_excerpt("operator: gt\nenabled: true\n出处：某内部文档（仅路径）\n业务口径：预期成本率=预期赔付率+成本率1")
    assert "operator" not in out and "出处" not in out
    assert "预期赔付率" in out


def test_readme_excerpt_fallback_only_when_nothing_left():
    assert service.readable_excerpt("operator: gt").startswith("该片段为系统内部配置")


# ------------------------------------------------------------------ 重复读取 / 推理开销


def test_file_hash_memoized_by_stat(isolate, monkeypatch):
    p = Path(rc.ROOT) / "config/alert_rules.yaml"
    reads = []
    orig = Path.read_bytes

    def counting(self):
        reads.append(str(self))
        return orig(self)

    monkeypatch.setattr(Path, "read_bytes", counting)
    first = rc.file_hash(p)
    second = rc.file_hash(p)
    assert first == second and reads.count(str(p)) == 1  # 重复健康检查不再读文件
    p.write_text(p.read_text(encoding="utf-8") + "\n# changed\n", encoding="utf-8")
    third = rc.file_hash(p)
    assert third != first and reads.count(str(p)) == 2


def test_rebuild_reuses_vectors_without_bm25(isolate):
    """增量重建只需 manifest/chunks/向量，不再构建 BM25（KnowledgeIndex 不参与重建路径）。"""
    _, knowledge, index = isolate
    rebuild(knowledge, index)
    with (
        patch.object(rc, "KnowledgeIndex", side_effect=AssertionError("重建不应加载完整索引")),
        patch.object(rc, "embed", side_effect=vectors) as embed,
    ):
        manifest = service.rebuild_index()
    assert manifest["reembedded"] == 0 and not embed.called


def test_query_embedding_cached(isolate):
    """同一问题重复检索只调用一次向量模型（重复点击演示提问不再重复推理）。"""
    _, knowledge, index = isolate
    rebuild(knowledge, index)
    with patch.object(rc, "embed", side_effect=vectors) as embed:
        idx = rc.KnowledgeIndex(index)
        idx.search("R008 出险频度口径是什么")
        idx.search("R008 出险频度口径是什么")
    assert embed.call_count == 1


def test_system_prompt_cached(isolate):
    with patch.object(rc, "load_skills", wraps=rc.load_skills) as loader:
        service._system_prompt()
        service._system_prompt()
    assert loader.call_count == 1


def test_kb_version_cached(isolate):
    from src.advisor.cache import kb_version

    rebuild(*isolate[1:])
    first = kb_version(rc.INDEX_DIR)
    with patch.object(Path, "read_text", side_effect=AssertionError("不应重复读取 manifest")):
        assert kb_version(rc.INDEX_DIR) == first


# ------------------------------------------------------------------ 流内的索引告警文案


def test_stream_index_warning_is_accurate(isolate):
    with (
        patch.object(service, "get_index", side_effect=FileNotFoundError("旧知识索引未通过业务白名单，请重新构建")),
        patch.object(rc, "chat_stream", return_value=iter([{"message": {"content": "答案 [系统]"}}])),
    ):
        meta = service.ask_advisor("随便问点什么", use_cache=False)
    assert "白名单" in meta["index_warning"]  # 不再一律误报为“尚未构建”


# ------------------------------------------------------------------ 会话历史：回溯与隔离


def test_history_isolation_between_sources_and_alerts():
    th.reset()
    k1 = th.thread_key("默认公开数据（SUSEP）", "大连/家用车/R011")
    k2 = th.thread_key("上传：渤海报表", "大连/家用车/R011")
    k3 = th.thread_key("默认公开数据（SUSEP）", "北京/营业货车/R005")
    m1 = th.open_thread(k1, source_label="默认公开数据（SUSEP）", case_ref="大连/家用车/R011")
    m1.append({"role": "user", "content": "为什么是橙色"})
    th.record_answer(k2, "换数据源追问", "答", source_label="上传：渤海报表", case_ref="大连/家用车/R011")
    th.record_answer(k3, "换预警追问", "答", source_label="默认公开数据（SUSEP）", case_ref="北京/营业货车/R005")
    assert [m["content"] for m in th.messages(k1)] == ["为什么是橙色"]
    assert len(th.messages(k2)) == 2 and len(th.messages(k3)) == 2
    index = th.threads()
    assert len(index) == 3  # 回溯索引覆盖全部线程
    assert {(t["source_label"], t["case_ref"]) for t in index} == {
        ("默认公开数据（SUSEP）", "大连/家用车/R011"),
        ("上传：渤海报表", "大连/家用车/R011"),
        ("默认公开数据（SUSEP）", "北京/营业货车/R005"),
    }
    assert all(t["turns"] == 1 for t in index)
    assert th.clear(k1) == 1 and th.messages(k1) == []
    assert th.clear() == 2 and th.threads() == []


def test_history_records_answer_summary_for_review():
    th.reset()
    key = th.thread_key("SUSEP", "大连/家用车/R011")
    summary = th.record_answer(
        key, DEMO_ORANGE, "系统判定橙色 [系统]",
        meta={"citation_status": "引用编号有效（仍需业务复核）", "timing": {"total_s": 2.5},
              "hits": [{"cite": "K1", "source": "平台规则/三级预警阈值规则.md"}]},
    )
    assert summary["citation_status"].startswith("引用编号有效")
    assert summary["sources"] == ["K1:平台规则/三级预警阈值规则.md"]
    assert th.threads()[0]["summaries"][0]["total_s"] == 2.5


# ------------------------------------------------------------------ 演示提问


def test_demo_questions_required_ones_present():
    qs = demo_questions()
    assert DEMO_ORANGE in qs and DEMO_EXPENSE in qs
    assert all(isinstance(q, str) and q.strip() for q in qs)
    assert len(qs) >= 6
    assert len(set(qs)) == len(qs)  # 无重复


def test_demo_questions_adapt_to_row_and_source():
    qs = demo_questions({"预警等级": "red", "赔案件数": 0}, source_label="默认公开数据（SUSEP 2011）")
    assert "这条预警为什么是红色？主要是什么因素导致的？" in qs
    assert DEMO_ORANGE in qs  # 需求点名的示例始终保留
    assert any("赔案件数为零" in q for q in qs)
    assert any("巴西" in q for q in qs)


def test_demo_questions_do_not_carry_answers():
    """只预置提问：模块内不存在任何“问题 → 答案”映射，答案必须由链路现场生成。"""
    import src.advisor.questions as q

    dicts = {k: v for k, v in vars(q).items() if isinstance(v, dict) and not k.startswith("__")}
    assert set(dicts) == {"LEVEL_LABELS"}  # 仅有等级名映射，无任何答案字典
    assert deterministic_answer(DEMO_ORANGE, verified_context(
        {"机构": "大连", "车型": "家用车", "预警等级": "orange", "预期成本率": 96.0, "触发规则": "R011"},
        {"yellow": 90, "orange": 95, "red": 100})) is not None  # 由系统上下文现场推导
    assert deterministic_answer(DEMO_EXPENSE, {"机构": "大连", "车型": "家用车", "预警等级": "orange"}) is None  # 交给知识库+模型
