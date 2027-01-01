"""归因定量分解面板：先给一句总洞察与三步证据链，图表与公式放折叠明细。

单期数据以“全辖同车型”为比较基准；需要件数、暴露与赔款字段，缺失时如实降级。
计算集中在 analyze_cells，文字组装在 src.attribution.insights，界面与导出共用同一口径。
"""

import math

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from src.attribution.decomposition import additive_drilldown, log_decomposition, mix_rate_decomposition
from src.attribution.insights import quant_insight
from src.dashboard.theme import kpi_row, note, plot_template
from src.dashboard.export import present_frame

REQUIRED = ("机构", "车型", "签单保费_万元", "赔案件数", "承保车年", "案均赔款_元")
PORTFOLIO = "全辖"


def prepare_cells(df):
    """返回含赔款与保费（元）的明细；不满足条件时返回 None 与原因。"""
    missing = [c for c in REQUIRED if c not in df.columns]
    if missing:
        return None, f"当前数据缺少 {'、'.join(missing)}，无法做件数 × 暴露口径的定量分解。"
    cells = df[list(REQUIRED)].copy()
    for column in REQUIRED[2:]:
        cells[column] = pd.to_numeric(cells[column], errors="coerce")
    # 零赔案允许零赔款；缺失赔案件数或非零案件的案均赔款不能填零。
    cells.loc[cells["赔案件数"].eq(0), "案均赔款_元"] = 0
    cells = cells.dropna(subset=["赔案件数", "案均赔款_元"])
    cells = cells[cells["赔案件数"].ge(0) & cells["案均赔款_元"].ge(0)]
    cells["赔款"] = cells["案均赔款_元"] * cells["赔案件数"]
    cells["签单保费"] = cells["签单保费_万元"] * 10000
    cells = cells.dropna(subset=["签单保费", "承保车年"])
    cells = cells[(cells["签单保费"] > 0) & (cells["承保车年"] > 0)]
    return cells, ""


def factors(frame):
    premium, exposure = float(frame["签单保费"].sum()), float(frame["承保车年"].sum())
    count, claims = float(frame["赔案件数"].sum()), float(frame["赔款"].sum())
    if min(premium, exposure, count, claims) <= 0:
        return None
    freq = count / exposure * 100
    severity = claims / count
    avg_premium = premium / exposure
    return {"累计出险频度": freq, "案均赔款": severity, "单均保费_元": avg_premium,
            "预期赔付率": freq * severity / avg_premium}


def analyze_cells(cells, region):
    """对选定地区集中计算三步证据，返回载荷与降级原因；不在这里生成结论文字。"""
    current = cells[cells["机构"].eq(region)]
    portfolio = cells[cells["机构"].ne(PORTFOLIO) & cells["机构"].ne(region)]
    analysis = {"region": region, "current": current, "portfolio": portfolio,
                "log": None, "mix": None, "slice": None, "slice_base": None, "reasons": {}}
    base, cur = factors(portfolio), factors(current)
    analysis["base"], analysis["cur"] = base, cur
    if portfolio.empty:
        analysis["reasons"] = {"log": "当前只有一个地区，无同业基准", "mix": "当前只有一个地区，无同业基准",
                               "slice": "当前只有一个地区，无同业基准"}
        return analysis
    if base is None or cur is None:
        analysis["reasons"]["log"] = "该地区或其他地区的赔案件数、赔款或保费为零/缺失，无法做对数分解"
    else:
        analysis["log"] = {"result": log_decomposition(base, cur), "base": base, "cur": cur, "region": region}
    try:
        analysis["mix"] = {"result": mix_rate_decomposition(portfolio, current, dimensions=("车型",),
                                                            numerator="赔款", denominator="签单保费")}
    except (ValueError, KeyError) as exc:
        analysis["reasons"]["mix"] = f"无法计算结构效应：{exc}"
    states = cells[cells["机构"].ne(PORTFOLIO)].copy()
    sums = states.groupby("车型")[["赔款", "签单保费"]].transform("sum")
    own = states.groupby(["机构", "车型"])[["赔款", "签单保费"]].transform("sum")
    peer_prem = sums["签单保费"] - own["签单保费"]
    states["其他地区赔付率"] = (sums["赔款"] - own["赔款"]) / peer_prem.where(peer_prem.gt(0))
    excluded = int(states["其他地区赔付率"].isna().sum())
    states = states.dropna(subset=["其他地区赔付率"])
    expected = states.assign(赔款=states["签单保费"] * states["其他地区赔付率"])
    analysis["slice_base"] = {"states": states, "expected": expected, "excluded": excluded}
    try:
        if states.empty or (expected["赔款"] - states["赔款"]).abs().sum() <= 1e-8:
            raise ValueError("无可比较基准或没有可分解的赔款差异")
        slices = additive_drilldown(expected, states, "赔款", dimensions=("机构", "车型"),
                                    top_n=max(10, len(states) * 3))
        delta = states["赔款"] - expected["赔款"]
        changes = delta[states["机构"].eq(region)].groupby(states["车型"]).sum()
        analysis["slice"] = {"slices": slices, "excluded": excluded, "vehicle_changes": changes.to_dict()}
    except ValueError as exc:
        analysis["reasons"]["slice"] = f"无法定位异常切片：{exc}"
    return analysis


def _waterfall(contributions, total):
    labels = list(contributions) + ["总变化"]
    values = [v * 100 for v in contributions.values()] + [total * 100]
    fig = go.Figure(go.Waterfall(
        x=labels, y=values, measure=["relative"] * len(contributions) + ["total"],
        text=[f"{v:+.1f}" for v in values], textposition="outside",
        increasing=dict(marker_color="#c0392b"), decreasing=dict(marker_color="#2f855a"),
        totals=dict(marker_color="#12313f"), connector=dict(line=dict(color="#9aa8b4")),
    ))
    fig.update_layout(template=plot_template(), height=330, yaxis_title="对数贡献 ×100", margin=dict(t=40), showlegend=False)
    return fig


def render_quantitative(df):
    """方案B布局：总洞察 + 三步证据链置顶，原图表、数据表与公式说明放折叠明细。"""
    cells, reason = prepare_cells(df)
    if cells is None:
        note(reason + " 不补造案件数或车年；“单条预警规则归因”栏目仍可查看原规则、成本构成对比与触发证据。")
        return
    regions = sorted(r for r in cells["机构"].unique() if r != PORTFOLIO)
    if not regions:
        note("当前数据只有全辖汇总，没有可对标的地区。")
        return
    default = int(np.argmax([float(cells[cells["机构"].eq(r)]["赔款"].sum()) for r in regions]))
    region = st.selectbox("对标地区", regions, index=default, key="quant_region")
    analysis = analyze_cells(cells, region)
    if analysis["portfolio"].empty:
        st.info("当前只有一个地区，无同业基准。")
        return
    insight = quant_insight(region, analysis["log"], analysis["mix"], analysis["slice"], analysis["reasons"])
    st.markdown(
        f'<div class="ds-attribution-card" style="border-left:3px solid #0f766e;background:#ffffff;">'
        f'<h3>总洞察</h3><p style="font-size:0.92rem;line-height:1.8;color:#334155;margin:0;">{insight["headline"].removeprefix("总洞察：")}</p></div>',
        unsafe_allow_html=True)
    st.markdown('<div class="ds-section-title">三步证据链</div>', unsafe_allow_html=True)
    for step in insight["steps"]:
        if step["ok"]:
            with st.expander(step["title"]):
                st.write(step["text"])
        else:
            st.warning(f"{step['title']} 不可用：{step['reason']}")
    with st.expander("明细：图表、数据表与公式口径", expanded=False):
        _render_detail_tabs(analysis)


def _render_detail_tabs(analysis):
    region, portfolio, current = analysis["region"], analysis["portfolio"], analysis["current"]
    base, cur, log = analysis["base"], analysis["cur"], analysis["log"]
    tab1, tab2, tab3 = st.tabs(["赔付率三要素分解", "结构效应与自身效应", "异常切片定位（Adtributor）"])

    with tab1:
        if base is None or cur is None:
            st.info(analysis["reasons"].get("log", "该地区赔案件数或赔款为零，无法做对数分解。"))
        elif not log or log["result"].get("fallback"):
            st.info("；".join((log or {}).get("result", {}).get("warning", [])) or "无法分解")
        else:
            result = log["result"]
            contributions, total = result["contributions"], result["total_change"]
            kpi_row([
                (f"{region} 已决经验赔付率", f"{cur['预期赔付率']:.1f}", "%", "", "赔款÷签单保费"),
                ("其他地区已决经验赔付率", f"{base['预期赔付率']:.1f}", "%", "slate", "同口径基准"),
                ("相对差异（对数）", f"{total * 100:+.1f}", "%", "red" if total > 0 else "", "对数×100，近似相对百分比，非百分点"),
            ])
            left, right = st.columns([3, 2])
            with left:
                st.plotly_chart(_waterfall(contributions, total), use_container_width=True, config={"displayModeBar": False})
            with right:
                table = pd.DataFrame([
                    {"要素": "出险频度", "其他地区": f"{base['累计出险频度']:.2f}%", region: f"{cur['累计出险频度']:.2f}%",
                     "对数贡献×100": round(contributions["出险频度"] * 100, 2)},
                    {"要素": "案均赔款", "其他地区": f"{base['案均赔款']:,.0f} 元", region: f"{cur['案均赔款']:,.0f} 元",
                     "对数贡献×100": round(contributions["案均赔款"] * 100, 2)},
                    {"要素": "单均保费（反向）", "其他地区": f"{base['单均保费_元']:,.0f} 元", region: f"{cur['单均保费_元']:,.0f} 元",
                     "对数贡献×100": round(contributions["单均保费"] * 100, 2)},
                ])
                st.dataframe(present_frame(table), hide_index=True, use_container_width=True)
                check = math.fsum(contributions.values())
                st.caption(f"三项之和 {check * 100:+.4f} ＝ 总变化 {total * 100:+.4f}（对数恒等式，无残差）。")
            note("赔付率＝出险频度 × 案均赔款 ÷ 单均保费；ln(地区/其他地区) 可精确拆为三项之和。"
                 "单均保费上升会压低赔付率，因此取负号。口径：赔款＝案均赔款 × 赔案件数，频度与单均保费均以承保车年为分母；金额单位与源数据一致（默认数据集为巴西雷亚尔）。这是已决经验赔付率，不是预期成本率的直接归因。")

    with tab2:
        if not analysis["mix"]:
            st.info(analysis["reasons"].get("mix", "无法计算结构效应"))
        else:
            result = analysis["mix"]["result"]
            kpi_row([
                ("赔付率差异", f"{result['total_change'] * 100:+.2f}", "个百分点", "", f"{region} − 其他地区（直接相减）"),
                ("自身效应", f"{result['rate'] * 100:+.2f}", "个百分点", "red" if result["rate"] > 0 else "", "同车型赔付水平差异（主指标）"),
                ("结构效应", f"{result['mix'] * 100:+.2f}", "个百分点", "slate", "业务组合差异，不构成经营评价"),
            ])
            detail = result["details"].rename(columns={"mix": "结构效应(百分点)", "rate": "自身效应(百分点)"})
            detail[["结构效应(百分点)", "自身效应(百分点)"]] = (detail[["结构效应(百分点)", "自身效应(百分点)"]] * 100).round(2)
            st.dataframe(present_frame(detail.sort_values("自身效应(百分点)", ascending=False)), hide_index=True, use_container_width=True)
            st.caption("结构效应 ＋ 自身效应 ＝ 赔付率差异（对称分解，按车型分组）。")

    with tab3:
        if not analysis["slice_base"]:
            st.info(analysis["reasons"].get("slice", "无法定位异常切片"))
            return
        states, expected = analysis["slice_base"]["states"], analysis["slice_base"]["expected"]
        if analysis["slice_base"]["excluded"]:
            st.caption(f"{analysis['slice_base']['excluded']} 条记录无同车型其他地区基准，未参与异常切片。")
        top_n = st.slider("显示切片数", 5, 20, 10, key="quant_topn")
        if not analysis["slice"]:
            st.info(analysis["reasons"].get("slice", "无法定位异常切片"))
            return
        rows = [{
            "切片": " × ".join(f"{k}={v}" for k, v in s["dimensions"].items()),
            "超额赔款(万元)": round(s["change"] / 10000, 1),
            "解释力（绝对叶子变化占比）": f"{s['explanatory_power']*100:.1f}%",
            "方向": "超额" if s["change"] > 0 else "节余" if s["change"] < 0 else "无变化",
            "层级": len(s["dimensions"]),
        } for s in analysis["slice"]["slices"]]
        table = pd.DataFrame(rows)
        for level in (1, 2):
            st.markdown(f"**{level} 维切片（按综合得分排序）**")
            st.dataframe(present_frame(table[table["层级"].eq(level)].head(top_n).drop(columns="层级")), hide_index=True, use_container_width=True)
        st.caption("基准为其他地区同车型赔付率推算的期望赔款，与实际已决赔款比较。解释力为绝对叶子差额占比，同层或跨层重叠切片不能相加。")
