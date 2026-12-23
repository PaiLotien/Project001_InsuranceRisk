"""归因定量分解面板：对数三要素、结构/自身效应与 Adtributor 切片。

单期数据以“全辖同车型”为比较基准；需要件数、暴露与赔款字段，缺失时如实降级。
"""

import math

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from src.attribution.decomposition import additive_drilldown, log_decomposition, mix_rate_decomposition
from src.dashboard.theme import kpi_row, note, plot_template, section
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
    cells = cells.dropna(subset=["赔案件数","案均赔款_元"])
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
    section("定量归因 · 对标其他地区")
    cells, reason = prepare_cells(df)
    if cells is None:
        note(reason + " 不补造案件数或车年。下方仍提供预期赔付率与费用率的成本构成及规则证据。")
        if {"机构","车型","预期赔付率","成本率1"}.issubset(df):
            st.dataframe(present_frame(df[["机构","车型","预期赔付率","成本率1"]]), hide_index=True, height=220)
        return
    regions = sorted(r for r in cells["机构"].unique() if r != PORTFOLIO)
    if not regions:
        note("当前数据只有全辖汇总，没有可对标的地区。")
        return
    default = int(np.argmax([float(cells[cells["机构"].eq(r)]["赔款"].sum()) for r in regions]))
    region = st.selectbox("对标地区", regions, index=default, key="quant_region")
    current = cells[cells["机构"].eq(region)]
    portfolio = cells[cells["机构"].ne(PORTFOLIO) & cells["机构"].ne(region)]
    if portfolio.empty:
        st.info("当前只有一个地区，无同业基准。")
        return
    base, cur = factors(portfolio), factors(current)
    tab1, tab2, tab3 = st.tabs(["赔付率三要素分解", "结构效应与自身效应", "异常切片定位（Adtributor）"])

    with tab1:
        if base is None or cur is None:
            st.info("该地区赔案件数或赔款为零，无法做对数分解。")
        else:
            result = log_decomposition(base, cur)
            if result.get("fallback"):
                st.info("；".join(result.get("warning", [])) or "无法分解")
            else:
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
        try:
            result = mix_rate_decomposition(portfolio, current, dimensions=("车型",), numerator="赔款", denominator="签单保费")
        except (ValueError, KeyError) as exc:
            st.info(f"无法计算结构效应：{exc}")
        else:
            kpi_row([
                ("赔付率差异", f"{result['total_change'] * 100:+.2f}", "个百分点", "", f"{region} − 其他地区（直接相减）"),
                ("自身效应", f"{result['rate'] * 100:+.2f}", "个百分点", "red" if result["rate"]>0 else "", "同车型赔付水平差异（主指标）"),
                ("结构效应", f"{result['mix'] * 100:+.2f}", "个百分点", "slate", "业务组合差异，不构成经营评价"),
            ])
            detail = result["details"].rename(columns={"mix": "结构效应(百分点)", "rate": "自身效应(百分点)"})
            detail[["结构效应(百分点)", "自身效应(百分点)"]] = (detail[["结构效应(百分点)", "自身效应(百分点)"]] * 100).round(2)
            st.dataframe(present_frame(detail.sort_values("自身效应(百分点)", ascending=False)), hide_index=True, use_container_width=True)
            st.caption("结构效应 ＋ 自身效应 ＝ 赔付率差异（对称分解，按车型分组）。")

    with tab3:
        states = cells[cells["机构"].ne(PORTFOLIO)].copy()
        sums = states.groupby("车型")[["赔款","签单保费"]].transform("sum")
        own = states.groupby(["机构","车型"])[["赔款","签单保费"]].transform("sum")
        peer_prem = sums["签单保费"] - own["签单保费"]
        states["其他地区赔付率"] = (sums["赔款"] - own["赔款"]) / peer_prem.where(peer_prem.gt(0))
        excluded = int(states["其他地区赔付率"].isna().sum())
        states = states.dropna(subset=["其他地区赔付率"])
        if excluded:
            st.caption(f"{excluded} 条记录无同车型其他地区基准，未参与异常切片。")
        expected = states.assign(赔款=states["签单保费"] * states["其他地区赔付率"])
        top_n = st.slider("显示切片数", 5, 20, 10, key="quant_topn")
        try:
            if states.empty or (expected["赔款"]-states["赔款"]).abs().sum() <= 1e-8:
                raise ValueError("无可比较基准或没有可分解的赔款差异")
            slices = additive_drilldown(expected, states, "赔款", dimensions=("机构", "车型"), top_n=max(top_n,len(states)*3))
        except ValueError as exc:
            st.info(f"无法定位异常切片：{exc}")
        else:
            rows = [{
                "切片": " × ".join(f"{k}={v}" for k, v in s["dimensions"].items()),
                "超额赔款(万元)": round(s["change"] / 10000, 1),
                "解释力（绝对叶子变化占比）": f"{s['explanatory_power']*100:.1f}%",
                "方向": "超额" if s["change"]>0 else "节余" if s["change"]<0 else "无变化",
                "层级": len(s["dimensions"]),
            } for s in slices]
            table = pd.DataFrame(rows)
            for level in (1, 2):
                st.markdown(f"**{level} 维切片（按综合得分排序）**")
                st.dataframe(present_frame(table[table["层级"].eq(level)].head(top_n).drop(columns="层级")), hide_index=True, use_container_width=True)
            st.caption("基准为其他地区同车型赔付率推算的期望赔款，与实际已决赔款比较。解释力为绝对叶子差额占比，同层或跨层重叠切片不能相加。")
