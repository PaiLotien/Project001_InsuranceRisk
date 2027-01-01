"""单条归因：原始记录、规则、结论与四项对照证据。"""

import re

import pandas as pd
import plotly.express as px
import streamlit as st

from src.dashboard.theme import (
    LEVEL_LABELS, plot_template, section,
)
from src.dashboard.export import present_frame

PLOT_TEMPLATE = plot_template()

# 同车型对比值形如：
# "12.34%；当前高于基准，差额 1.23 个百分点；有效分支 5"
_PEER_RE = re.compile(
    r"^(?P<mean>[\d.]+)(?P<munit>（金额单位随数据源）|%)；当前(?P<dir>高于|低于|等于)基准，"
    r"差额\s*(?P<diff>[\d.]+)\s*(?P<unit>.+?)；有效分支\s*(?P<n>\d+)\s*$"
)


def _show(data, *args, **kwargs):
    if isinstance(data, pd.DataFrame):
        data = present_frame(data)
    return st.dataframe(data, *args, **kwargs)


def _parse_peer(key, value):
    """把同车型对比串解析为带符号差额与有效分支数；解析失败时回退原文。"""
    m = _PEER_RE.match(value)
    if not m:
        return {"指标": key, "同口径基准（签单保费加权）": value,
                "差额（本机构−基准）": "—", "有效分支": None, "备注": "格式回退，展示原文"}
    diff = float(m["diff"])
    if m["dir"] == "高于":
        signed = f"+{diff:.2f}"
    elif m["dir"] == "低于":
        signed = f"-{diff:.2f}"
    else:
        signed = f"{diff:.2f}"
    label = key.replace("同车型正常分支", "").replace("（签单保费加权）", "")
    return {"指标": label,
            "同口径基准（签单保费加权）": f"{m['mean']}{m['munit']}",
            "差额（本机构−基准）": f"{signed} {m['unit']}",
            "有效分支": int(m["n"]), "备注": ""}


def _parse_counts(rows):
    """有效分支数只呈现一次：取众数；与众数不一致的行才在备注中额外标注。"""
    counts = [r["有效分支"] for r in rows if r["有效分支"] is not None]
    mode_n = None
    if counts:
        mode_n = max(sorted(set(counts)), key=counts.count)
        st_ = f"；有效分支 {mode_n} 家（按有效签单保费权重，各行口径一致）" if len(set(counts)) == 1 else \
              f"；有效分支多为 {mode_n} 家，个别指标口径不同已在行内标注"
    else:
        st_ = ""
    for r in rows:
        if mode_n is not None and r["有效分支"] is not None and r["有效分支"] != mode_n:
            r["备注"] = (r["备注"] + f"；该指标有效分支 {r['有效分支']} 家，与多数不一致").lstrip("；")
        r["有效分支"] = None
    return rows, st_


def render_case_detail(selected, df, result, source_label,
                       frequency_threshold, premium_threshold, rule_legend, official):
    from src.advisor.context import monitoring_context
    from src.alerts.thresholds import record_thresholds
    from src.config.threshold_store import save_tri_thresholds

    def value(key):
        return pd.to_numeric(selected.get(key), errors="coerce")

    loss, fee, total = map(value, ("预期赔付率", "成本率1", "预期成本率"))
    level = selected["预警等级"]
    label = LEVEL_LABELS[level]
    section("原始输入数据")
    st.caption(source_label)
    _show(selected.to_frame().T, use_container_width=True, hide_index=True)
    old = value("原表预期成本率")
    if pd.notna(old) and abs(old - total) > .01:
        st.warning(f"原表 {old:g}%，按赔付率与费用率重算为 {total:g}%。")
    rule_legend()
    st.download_button("下载当前记录 CSV", selected.to_frame().T.to_csv(index=False).encode("utf-8-sig"),
                       file_name="attribution_input.csv", mime="text/csv")
    st.divider()
    left, right = st.columns(2)
    with left:
        section("归因结论")
        st.write(f"{selected['机构']} · {selected['车型']} ｜ {label}")
        st.write("触发规则：" + str(selected.get("触发规则") or "见规则说明"))
        for rule in result.triggered_rules:
            st.write(f"{rule['rule_id']} · {rule['conclusion']}")
        if not result.triggered_rules:
            st.write(result.cost_driver or "暂无匹配的车型专属结论。")
    with right:
        section("整改建议")
        for i, suggestion in enumerate(result.suggestions, 1):
            st.write(f"{i}. {suggestion}")
        if not result.suggestions:
            st.write("核对原表期间、成本构成与同车型基准，再决定是否调整。")

    left, right = st.columns(2)
    with left:
        section("成本构成占比图")
        if pd.notna(loss) and pd.notna(fee) and min(loss, fee) >= 0 and loss + fee > 0:
            shares = [100 * loss / (loss + fee), 100 * fee / (loss + fee)]
            fig = px.bar(x=["赔付", "费用"], y=shares, text=[f"{x:.1f}%" for x in shares])
            fig.update_traces(textposition="outside", cliponaxis=False, marker_color=["#147d78", "#587eaa"])
            fig.update_layout(template=PLOT_TEMPLATE, height=235, margin=dict(t=25,b=20,l=5,r=5),
                              xaxis_title=None, yaxis_title=None, yaxis_range=[0,120], yaxis_ticksuffix="%")
            st.plotly_chart(fig, use_container_width=True)
            limit = record_thresholds(selected).get(level)
            comparison = ""
            if limit is not None and pd.notna(total):
                op = ">" if total > limit else "=" if total == limit else "<"
                comparison = f"（预期成本率 {total:g}% {op} {limit:g}%）"
            color = {"orange":"orange", "yellow":"orange", "red":"red"}.get(level,"blue")
            st.markdown(f"赔付 {loss:g}% + 费用 {fee:g}% = {loss+fee:g}% {comparison} · :{color}[{label}]")
        else:
            st.caption("两项成本不完整或合计无效，无法计算占比。")
    with right:
        section("阈值触发说明")
        if official:
            st.caption("巴西数据按承保车年统计，金额为雷亚尔，不套用国内单均保费和频度阈值。")
        else:
            with st.expander("三要素参考阈值设置"):
                freq = st.number_input("出险频度参考阈值（%）", min_value=0.0,
                                       value=float(frequency_threshold), key="tri_frequency")
                premium = st.number_input("单均保费参考阈值（元）", min_value=0.0,
                                          value=float(premium_threshold), key="tri_premium")
                save_tri_thresholds({"claim_frequency_percent":freq, "average_premium_yuan":premium})
            for key, unit, threshold, op in [("累计出险频度","%",freq,">"), ("单均保费_元","元",premium,"<")]:
                actual = value(key)
                name = key.removesuffix("_元")
                if pd.isna(actual):
                    st.caption(f"{name}：未提供，无法判断。")
                elif (actual > threshold if op == ">" else actual < threshold):
                    st.warning(f"{name}不合格：{actual:g}{unit} {op} {threshold:g}{unit}（参考线）")
                else:
                    st.write(f"{name}：合格")
        severity = value("案均赔款_元")
        if pd.isna(severity):
            severity = value("案均赔款")
        st.caption("未提供案均赔款，无法判断损失程度。" if pd.isna(severity) else
                   f"案均赔款 {severity:,.2f}（原币），暂未设定参考阈值。")

    left, right = st.columns(2)
    with left:
        section("风险维度映射")
        for item in result.matched_dimensions:
            st.markdown(f"**{item['name']}**　{item['detail']}")
        if not result.matched_dimensions:
            st.caption("该车型暂无专属维度映射。")
    with right:
        section("同车型正常分支对比")
        peers = monitoring_context(df, selected)
        rows = [_parse_peer(k,v) for k,v in peers.items() if k.startswith("同车型正常分支")]
        if not rows:
            st.caption("没有同车型正常分支或有效保费权重。")
            return
        rows, note = _parse_counts(rows)
        st.caption("签单保费加权，剔除全辖与本机构" + note + "。")
        table = pd.DataFrame(rows).drop(columns="有效分支")
        if not table["备注"].any():
            table = table.drop(columns="备注")
        table = table.rename(columns={"同口径基准（签单保费加权）":"基准", "差额（本机构−基准）":"本机构 − 基准"})
        st.table(table.set_index("指标"))
