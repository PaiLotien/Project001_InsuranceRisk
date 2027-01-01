"""AI 风控顾问页 UI 回归（只测界面，全程 mock 模型边界，不对真实模型发问）：

- 演示问题可选择、一键发问，等级文案随当前预警动态替换，并含备选问题；
- 对话历史回溯与清空仅用 st.session_state，按“数据指纹 + 具体预警”隔离，
  绝不写入进程级全局 src/advisor/history.py；
- 空白引用片段不再渲染空卡，有内容的引用与标记保留。

注意：AppTest 以独立 __main__ 命名空间执行脚本，因此只 mock src.advisor.service /
src.advisor.archive 等函数体内延迟导入的边界；预期值用与页面相同的管线
（src.parser.excel_loader.read_excel + src.alerts.pipeline.evaluate_frame）现算。
"""

import re
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import pytest
from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "src/dashboard/streamlit_app.py"
HEALTH = {"online": True, "chat_model": True, "embed_model": True,
          "manifest": {"files": {}}, "stale": False, "stale_reasons": []}
LEVEL_WORD = re.compile(r"^这条预警为什么是(红色|橙色|黄色)？主要是什么因素导致的？$")
Q_COST = "费用率在公开数据里有吗？系统是怎么处理的？"


def _expected_alerts():
    """独立复算页面应展示的预警序列（与 get_usable_data 相同的默认数据管线）。"""
    from src.parser.excel_loader import read_excel
    from src.alerts.pipeline import evaluate_frame
    from src.dashboard.theme import LEVEL_LABELS
    raw = read_excel(ROOT / "data/official/brvehins_2011.xlsx", sheet_name="完整数据集")
    evaluated = evaluate_frame(raw)
    alerts = evaluated[evaluated["预警等级"].isin(["red", "orange", "yellow"])]
    rows = []
    for _, r in alerts.iterrows():
        row = r.to_dict()
        rows.append({
            "word": LEVEL_LABELS[str(row["预警等级"])],
            "case_ref": f"{row.get('机构')}/{row.get('车型')}/{row.get('触发规则') or row.get('预警等级')}",
        })
    return rows


def _result(raw="测试回答", hits=None, lookup=None):
    return {
        "raw": raw,
        "json": {"answer": raw, "evidence": [], "suggestions": [], "uncertainty": [], "refused": False},
        "hits": hits if hits is not None else [],
        "lookup": lookup or [],
        "citation_status": "引用可核对",
        "timing": {"total_s": 0.2, "ttft_s": 0.1},
    }


@pytest.fixture(scope="module")
def expected():
    return _expected_alerts()


@pytest.fixture()
def advisor_page(tmp_path, expected):
    """打开顾问页并返回 (AppTest, ask_advisor mock)；模型与归档全部落在 mock/临时库。"""
    assert len(expected) >= 2 and any(e["case_ref"] != expected[0]["case_ref"] for e in expected[1:])
    calls = []  # 发问快照：history 是活引用，调用时刻记录长度才能验证多轮传递

    def _ask(question, context=None, **kw):
        calls.append({"question": str(question), "history_len": len(kw.get("history") or []),
                      "use_cache": kw.get("use_cache")})
        return _result(hits=[{"source": "config/rules.yaml", "text": "   ", "cite": "K1"}])  # 空白片段
    with ExitStack() as stack:
        for p in (
            patch("src.advisor.service.advisor_health", return_value=dict(HEALTH)),
            patch("src.advisor.service.start_warmup", lambda *_a, **_k: None),
            patch("src.advisor.archive.DEFAULT_DB", tmp_path / "archive.db"),
        ):
            stack.enter_context(p)
        ask = stack.enter_context(patch("src.advisor.service.ask_advisor", side_effect=_ask))
        app = AppTest.from_file(str(APP), default_timeout=90).run()
        app.sidebar.radio[0].set_value("AI 风控顾问").run()
        app.radio(key="advisor_version").set_value("1.0").run()
        assert not app.exception
        yield app, calls


def _labels(app):
    return [b.label for b in app.button]


def _md(app):
    return "\n".join(md.value for md in app.markdown)


def _threads(app):
    """session_state 中全部顾问对话线程：键 = advisor_history_{数据指纹}_{机构/车型/规则}。"""
    return {k: list(app.session_state[k]) for k in app.session_state.filtered_state.keys()
            if k.startswith("advisor_history_")}


def _key_for(app, case_ref):
    hits = [k for k in _threads(app) if k.endswith("_" + case_ref)]
    assert len(hits) == 1, f"未找到唯一隔离线程: {case_ref} -> {hits}"
    return hits[0]


def _select_alert(app, i):
    next(s for s in app.selectbox if s.label == "选择一条规则预警").set_value(i).run()
    assert not app.exception


def test_demo_questions_one_click_level_dynamic_and_session_isolated_history(advisor_page, expected):
    from src.advisor import history as global_history
    app, calls = advisor_page

    # 演示问题：首条即当前预警等级动态问法，另含费用率问法与备选，全部可一键点击
    labels = _labels(app)
    q_level = f"这条预警为什么是{expected[0]['word']}？主要是什么因素导致的？"
    assert q_level in labels
    assert Q_COST in labels
    assert len([l for l in labels if l.endswith("？")]) >= 3
    # 空白引用片段不渲染空卡
    assert "引用的知识片段" not in [e.label for e in app.expander]
    assert "系统查表结果" not in [e.label for e in app.expander]

    # 一键发问，无需再敲聊天框
    next(b for b in app.button if b.label == q_level).click().run()
    assert len(calls) == 1 and calls[0]["question"] == q_level and calls[0]["history_len"] == 0
    assert q_level in _md(app) and "测试回答" in _md(app)
    key0 = _key_for(app, expected[0]["case_ref"])
    assert _threads(app)[key0] == [
        {"role": "user", "content": q_level}, {"role": "assistant", "content": "测试回答"}]

    # 聊天框继续追问：带历史上下文，绕过缓存
    app.chat_input[0].set_value("再核查什么？").run()
    assert len(calls) == 2 and calls[1]["history_len"] == 2
    assert calls[1]["use_cache"] is False

    # 切换到另一条预警：等级问法动态变化、历史按“数据指纹+具体预警”隔离，旧会话仍可回溯
    j = next(i for i in range(1, len(expected))
             if expected[i]["case_ref"] != expected[0]["case_ref"] and expected[i]["word"] != expected[0]["word"])
    _select_alert(app, j)
    q_level1 = f"这条预警为什么是{expected[j]['word']}？主要是什么因素导致的？"
    assert q_level1 in _labels(app)
    assert LEVEL_WORD.match(q_level1) and q_level1 != q_level  # 动态替换按当前等级
    assert q_level not in _md(app) and "再核查什么？" not in _md(app)
    key1 = _key_for(app, expected[j]["case_ref"])
    assert key1 != key0
    assert _threads(app)[key1] == []            # 新线程不受上一条预警会话影响
    assert len(_threads(app)[key0]) == 4        # 旧线程完整保留在 st.session_state
    next(b for b in app.button if b.label == Q_COST).click().run()
    assert _threads(app)[key1][0]["content"] == Q_COST

    # 切回第一条预警：会话原样回溯（含等级动态问法）
    _select_alert(app, 0)
    assert q_level in _labels(app) and q_level in _md(app) and "再核查什么？" in _md(app)

    # 清空只影响当前预警线程
    next(b for b in app.button if b.label == "清空当前对话").click().run()
    assert _threads(app)[key0] == []
    assert len(_threads(app)[key1]) == 2

    # 全程未使用进程级全局 history.py
    assert global_history.threads() == []


def test_citation_fragments_kept_and_blank_hidden(advisor_page):
    app, _ = advisor_page
    with patch("src.advisor.service.ask_advisor", return_value=_result(hits=[
        {"source": "docs/行业口径.md", "text": "R005 黄色阈值：预期成本率超过阈值即判级", "cite": "K1"},
        {"source": "docs/空白.md", "cite": "K2"},   # 无 text，不得渲染空卡
    ], lookup=[{"label": "", "value": "空"}])):
        next(b for b in app.button if b.label == Q_COST).click().run()
    assert not app.exception
    assert "引用的知识片段" in [e.label for e in app.expander]
    body = _md(app)
    assert "公开行业统计与口径（K1）" in body        # 引用标题与标记保留
    assert "R005 黄色阈值" in body
    assert "K2" not in body                         # 无内容片段整卡隐藏
    assert "系统查表结果" not in [e.label for e in app.expander]
