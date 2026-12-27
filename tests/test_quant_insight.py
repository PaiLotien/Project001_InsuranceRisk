"""定量归因证据链：总洞察文字与实际计算一致、方向不硬编码、降级如实提示。"""

import inspect
import math
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytest

from src.attribution.insights import quant_insight, same_direction_share
from src.attribution.simple_attribution import analyze, composition_compare, composition_counts
from src.dashboard.quant_panel import analyze_cells, prepare_cells, render_quantitative

ROOT = Path(__file__).resolve().parents[1]
PORTFOLIO = "全辖"


def _cells(detail_rows):
    """构造含全辖汇总与地区明细的最小 cell 表。"""
    rows = [_row(PORTFOLIO, "家用车", 100, 100, 20, 3000), _row(PORTFOLIO, "货车", 50, 50, 10, 2000)]
    rows += [dict(r) for r in detail_rows]
    return pd.DataFrame(rows)


def _row(region, vehicle, premium, exposure, count, severity):
    return {"机构": region, "车型": vehicle, "签单保费": float(premium), "承保车年": float(exposure),
            "赔案件数": count, "案均赔款_元": float(severity), "赔款": float(count) * float(severity)}


def _brazil_cells():
    df = pd.read_excel(ROOT / "data/official/brvehins_2011.xlsx", sheet_name="完整数据集")
    df = df[~df["车型"].eq("合计")]
    cells, reason = prepare_cells(df)
    assert cells is not None, reason
    return cells


def test_brazil_full_chain_matches_recomputed_numbers():
    cells = _brazil_cells()
    region = "圣保罗"
    analysis = analyze_cells(cells, region)
    insight = quant_insight(region, analysis["log"], analysis["mix"], analysis["slice"], analysis["reasons"])
    assert all(step["ok"] for step in insight["steps"]), [s["reason"] for s in insight["steps"]]
    assert "总洞察" in insight["headline"] and "圣保罗" in insight["headline"]

    # 证据1：与 factors + log_decomposition 重算的符号一致，不是模板句。
    from src.dashboard.quant_panel import factors
    base = factors(cells[(~cells["机构"].eq(PORTFOLIO)) & (~cells["机构"].eq(region))])
    cur = factors(cells[cells["机构"].eq(region)])
    contribs = {"出险频度": math.log(cur["累计出险频度"] / base["累计出险频度"]),
               "案均赔款": math.log(cur["案均赔款"] / base["案均赔款"]),
               "单均保费": -math.log(cur["单均保费_元"] / base["单均保费_元"])}
    top_name = max(contribs, key=lambda k: abs(contribs[k]))
    assert top_name in insight["steps"][0]["text"]
    for name, value in contribs.items():
        assert f"{value * 100:+.1f}" in insight["steps"][0]["text"], (name, value)

    # 证据2：同向占比与 same_direction_share 重算一致（百分点与比例口径分开）。
    mix = analysis["mix"]["result"]
    stats = same_direction_share(mix["details"]["rate"], mix["rate"])
    assert f"{stats['same']}/{stats['groups']}" in insight["steps"][1]["text"]
    assert "个百分点" in insight["steps"][1]["text"] and "比例口径" in insight["steps"][1]["text"]

    # 证据3：引用综合得分原排名第一的切片，而不是按金额重排。
    top = analysis["slice"]["slices"][0]
    label = " × ".join(f"{k}={v}" for k, v in top["dimensions"].items())
    assert label in insight["steps"][2]["text"]
    assert "原排名第一" in insight["steps"][2]["text"]


def test_direction_follows_data_not_hardcoded():
    high = [_row("北", "家用车", 100, 100, 40, 4000), _row("北", "货车", 50, 50, 20, 3000),
            _row("南", "家用车", 100, 100, 10, 1000), _row("南", "货车", 50, 50, 5, 1000)]
    cells = _cells([r for r in high if r["机构"] != PORTFOLIO])
    analysis = analyze_cells(cells, "北")
    assert analysis["mix"]["result"]["total_change"] > 0
    insight = quant_insight("北", analysis["log"], analysis["mix"], analysis["slice"], analysis["reasons"])
    assert "较其他地区高" in insight["headline"]

    # 同数据反向选择：南方应得“低”，证明方向来自计算。
    analysis_s = analyze_cells(cells, "南")
    assert analysis_s["mix"]["result"]["total_change"] < 0
    insight_s = quant_insight("南", analysis_s["log"], analysis_s["mix"], analysis_s["slice"], analysis_s["reasons"])
    assert "较其他地区低" in insight_s["headline"]
    assert "较其他地区高" not in insight_s["headline"]


def test_partial_degradation_states_available_steps():
    rows = [_row("甲", "家用车", 100, 100, 40, 4000), _row("乙", "家用车", 100, 100, 10, 1000),
            _row("丙", "家用车", 100, 100, 10, 1000),
            {"机构": "零赔地区", "车型": "家用车", "签单保费": 100.0, "承保车年": 100.0,
             "赔案件数": 0, "案均赔款_元": 0.0, "赔款": 0.0}]
    cells = _cells(rows)
    analysis = analyze_cells(cells, "零赔地区")
    insight = quant_insight("零赔地区", analysis["log"], analysis["mix"], analysis["slice"], analysis["reasons"])
    step1, step2 = insight["steps"][0], insight["steps"][1]
    assert not step1["ok"] and "无法做对数分解" in step1["reason"]
    assert step2["ok"] and "0/3" not in insight["headline"]
    usable = sum(1 for s in insight["steps"] if s["ok"])
    assert f"可用 {usable}/3" in insight["headline"]


def test_single_region_reports_no_evidence_without_fabrication():
    cells = _cells([_row("独", "家用车", 100, 100, 20, 3000)])
    analysis = analyze_cells(cells, "独")
    insight = quant_insight("独", analysis["log"], analysis["mix"], analysis["slice"], analysis["reasons"])
    assert all(not step["ok"] for step in insight["steps"])
    assert "缺少可用的定量分解证据" in insight["headline"]
    assert "不补造" in insight["headline"]


def test_demo_dataset_missing_fields_prompt_is_precise():
    demo = pd.read_excel(ROOT / "data/sample/demo_dataset.xlsx", sheet_name="完整数据集")
    cells, reason = prepare_cells(demo)
    assert cells is None
    for column in ("赔案件数", "承保车年", "案均赔款_元"):
        assert column in reason
    assert "不补造" not in reason  # 补数据禁令在面板提示中，不在缺失清单里重复
    assert "无法做" in reason


def test_composition_compare_labels_equal_missing_and_zero():
    assert composition_compare(70, 30) == "赔付占比更高"
    assert composition_compare(30, 70) == "费用占比更高"
    assert composition_compare(50, 50) == "两项基本相当"
    assert composition_compare(None, 30) == ""
    assert composition_compare(float("nan"), 30) == ""
    assert composition_compare(0, 0) == ""
    frame = pd.DataFrame({"预期赔付率": [70, 30, 50, None, 0], "成本率1": [30, 70, 50, 20, 0]})
    counts = composition_counts(frame)
    assert counts == {"total": 5, "赔付占比更高": 1, "费用占比更高": 1, "两项基本相当": 1, "无法比较": 2}
    result = analyze(pd.Series({"车型": "家用车", "预期赔付率": 50, "成本率1": 50, "预期成本率": 100}))
    assert result.cost_driver == "两项基本相当"


def test_equal_cost_components_no_primary_flag():
    result = analyze(pd.Series({"车型": "家用车", "预期赔付率": 50, "成本率1": 50, "预期成本率": 100}))
    assert not [i for i in result.items if i.dimension == "成本构成" and i.is_primary]
    assert any("两侧分别核查" in s for s in result.suggestions)


def test_quant_panel_interface_compat():
    sig = inspect.signature(render_quantitative)
    assert list(sig.parameters) == ["df"]
    assert list(inspect.signature(analyze_cells).parameters) == ["cells", "region"]


def test_attribution_page_two_top_level_tabs():
    from streamlit.testing.v1 import AppTest
    app_path = ROOT / "src/dashboard/streamlit_app.py"
    with patch("src.config.threshold_store.DB_PATH", Path("/tmp/irds_quant_test.db")):
        app = AppTest.from_file(str(app_path), default_timeout=180).run()
        app.sidebar.radio[0].set_value("归因分析").run()
    assert not app.exception, app.exception
    labels = [t.label for t in app.get("tab")]
    # 顶层两个可切换栏目（与预警中心同款 st.tabs 结构）；AppTest 展平后
    # 折叠明细内的子页签会插在第一与第二个顶层页签之间，按成员关系断言。
    assert labels[0] == "定量归因 · 对标其他地区"
    assert "单条预警规则归因" in labels
    assert "赔付率三要素分解" in labels  # 原图表页签保留在折叠明细中
    texts = []
    for kind in ("markdown", "caption", "warning", "info", "success"):
        texts += [str(e.value) for e in app.get(kind)]
    joined = "\n".join(texts)
    assert "总洞察" in joined and "三步证据链" in joined
    assert "成本构成比较" in joined and "假设费用率" in joined
    assert "赔付驱动型" not in joined and "费用驱动型" not in joined
    assert "赔付风险驱动" not in joined and "费用成本驱动" not in joined
