"""单条预警归因详情展示（由 streamlit_app.render_attribution 在 analyze 之后调用）。

会议重排后的单条顺序：结论及整改建议 → 三列并排（成本构成占比图 / 阈值触发说明 /
同车型正常分支对比）→ 原始输入数据 → 触发规则。文案不使用因果驱动类表述，
成本占比只描述构成；原有证据（条件表、下载、规则链、三要素卡）全部保留。
"""

import re

import pandas as pd
import plotly.express as px
import streamlit as st

from src.dashboard.theme import (
    BRAND_ACCENT, MUTED, LEVEL_COLORS, LEVEL_LABELS, plot_template, section,
)
from src.dashboard.export import present_frame

PLOT_FONT = "#334155"
PLOT_TEMPLATE = plot_template()
ACCENT = BRAND_ACCENT
TEXT_MUTED = MUTED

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


def render_case_detail(selected, df, result, source_label, yellow_threshold,
                       frequency_threshold, premium_threshold):
    from src.attribution.simple_attribution import _match_vehicle_type, get_rules
    from src.attribution.evidence import condition_evidence
    from src.advisor.context import monitoring_context

    vehicle_class = _match_vehicle_type(str(selected.get("车型", "")))
    loss_ratio = pd.to_numeric(selected.get("预期赔付率"), errors="coerce")
    cost_ratio = pd.to_numeric(selected.get("成本率1"), errors="coerce")
    total_cost = pd.to_numeric(selected.get("预期成本率"), errors="coerce")
    level_color = LEVEL_COLORS[selected["预警等级"]]
    deviation = total_cost - yellow_threshold
    claim_freq = selected.get("累计出险频度", None)
    avg_premium = selected.get("单均保费_元", None)

    def _num(v):
        v = pd.to_numeric(pd.Series([v]), errors="coerce").iloc[0]
        return v if pd.notna(v) else None

    claim_freq, avg_premium = _num(claim_freq), _num(avg_premium)

    # ---- 一、结论及整改建议（最先展示） ----
    col_left, col_right = st.columns([3, 2])
    with col_left:
        if result.loss_ratio_pct or result.cost_ratio_pct:
            if result.loss_ratio_pct > result.cost_ratio_pct:
                headline = "成本构成中赔付占比更高"
            elif result.cost_ratio_pct > result.loss_ratio_pct:
                headline = "成本构成中费用占比更高"
            else:
                headline = "两项成本构成占比持平"
        else:
            headline = "成本构成字段缺失，暂无法计算占比"
        vc_label = f"车型大类: {vehicle_class}" if vehicle_class else "车型未匹配专属规则"
        st.markdown(f"""
        <div class="ds-attribution-card" style="border-left:3px solid {level_color};background:#ffffff;">
            <h3>结论</h3>
            <p style="font-size:0.85rem;color:{TEXT_MUTED};margin:0 0 8px 0;">{vc_label}</p>
            <p style="font-size:0.95rem;line-height:1.8;color:#334155;margin:0;">
                <strong style="color:{ACCENT};">【{headline}】</strong>
                {selected['机构']} · {selected['车型']}
                预期成本率: <strong style="color:{level_color};font-size:1.1rem;">{total_cost:.1f}%</strong>
            </p>
            <p style="font-size:0.85rem;color:{TEXT_MUTED};margin:6px 0 0;">
                偏离黄色预警阈值({yellow_threshold:g}%): {deviation:+.1f}pp；
                预期赔付率 {loss_ratio:.1f}% / 成本率1 {cost_ratio:.1f}%（占比描述构成，不代表异常原因）
            </p>
        </div>
        """, unsafe_allow_html=True)
        if headline.startswith("成本构成字段缺失"):
            st.caption("预期赔付率或成本率1缺失：演示预留，可补充数据后计算构成占比。")

        if result.matched_dimensions:
            st.markdown('<div class="ds-section-title">风险维度映射</div>', unsafe_allow_html=True)
            dim_html = '<div style="display:flex;flex-wrap:wrap;gap:8px;margin-bottom:12px;">'
            for d in result.matched_dimensions[:8]:
                dim_html += (
                    f'<div style="background:#f2f8f8;border:1px solid #cfe3e1;'
                    f'border-radius:6px;padding:6px 12px;font-size:0.78rem;color:#334155;">'
                    f'<strong style="color:{ACCENT};">{d["name"]}</strong>'
                    f'<br><span style="font-size:0.7rem;color:{TEXT_MUTED};">{d["detail"]}</span></div>'
                )
            dim_html += '</div>'
            st.markdown(dim_html, unsafe_allow_html=True)

    with col_right:
        st.markdown('<div class="ds-section-title">预警详情</div>', unsafe_allow_html=True)
        st.markdown(f"""
        <div class="ds-info-card">
            <table>
                <tr><td>机构</td><td><strong>{selected['机构']}</strong></td></tr>
                <tr><td>车型</td><td><strong>{selected['车型']}</strong></td></tr>
                <tr><td>车型大类</td><td><strong>{vehicle_class or '未匹配'}</strong></td></tr>
                <tr><td>预警等级</td><td><strong style="color:{level_color};">{LEVEL_LABELS[selected['预警等级']]}</strong></td></tr>
                <tr><td>预期成本率</td><td><strong style="color:{level_color};">{total_cost:.1f}%</strong></td></tr>
                <tr><td>预期赔付率</td><td>{f'{loss_ratio:.1f}%' if pd.notna(loss_ratio) else '—'}</td></tr>
                <tr><td>成本率1</td><td>{f'{cost_ratio:.1f}%' if pd.notna(cost_ratio) else '—'}</td></tr>
                <tr><td>出险频度</td><td>{f'{claim_freq:g}%' if claim_freq is not None else '—'}</td></tr>
                <tr><td>单均保费</td><td>{f'{avg_premium:g}（源数据金额）' if avg_premium is not None else '—'}</td></tr>
            </table>
        </div>
        """, unsafe_allow_html=True)
        missing = [name for name, v in (("累计出险频度", claim_freq), ("单均保费_元", avg_premium)) if v is None]
        if missing:
            st.caption(f"{'、'.join(missing)} 为演示预留字段，可补充数据后参与阈值判断。")

        if result.suggestions:
            st.markdown('<div class="ds-section-title" style="margin-top:16px;">整改建议</div>', unsafe_allow_html=True)
            for i, sug in enumerate(result.suggestions, 1):
                st.markdown(
                    f'<p style="font-size:0.83rem;color:#334155;margin:4px 0;line-height:1.5;">'
                    f'<span style="color:{ACCENT};font-weight:600;">{i}.</span> {sug}</p>',
                    unsafe_allow_html=True,
                )

    st.divider()

    # ---- 二、三列并排：成本构成占比图 / 阈值触发说明 / 同车型正常分支对比 ----
    col_a, col_b, col_c = st.columns(3, gap="medium")

    with col_a:
        st.markdown('<div class="ds-section-title" style="margin-top:4px;">成本构成占比图</div>', unsafe_allow_html=True)
        plot_data = [{"因子": i.factor_name, "构成占比(%)": i.contribution_pct, "维度": i.dimension}
                     for i in result.items if i.dimension == "成本构成"]
        if plot_data:
            fig_attr = px.bar(
                pd.DataFrame(plot_data), x="因子", y="构成占比(%)",
                color="维度", text="构成占比(%)",
                color_discrete_sequence=["#5eead4", "#a78bfa"],
            )
            fig_attr.update_traces(textposition="outside", textfont_color=PLOT_FONT)
            fig_attr.update_layout(template=PLOT_TEMPLATE, height=280, margin=dict(l=8, r=8, t=8, b=8),
                                   showlegend=True,
                                   legend=dict(orientation="h", yanchor="bottom", y=1.02, font=dict(color=PLOT_FONT)))
            st.plotly_chart(fig_attr, use_container_width=True, config={"displayModeBar": False})
        else:
            st.caption("构成占比图暂无数据：相关字段为演示预留，可补充数据后生成。")
        st.markdown('<div class="ds-section-title">归因因子明细</div>', unsafe_allow_html=True)
        items_data = []
        for item in result.items:
            items_data.append({
                "维度": item.dimension,
                "因子": item.factor_name,
                "成本构成占比(%)": item.contribution_pct if item.dimension == "成本构成" else None,
                "说明": item.description,
                "主项": "🔴" if item.is_primary else "",
            })
        _show(pd.DataFrame(items_data), use_container_width=True, hide_index=True)

    with col_b:
        st.markdown('<div class="ds-section-title" style="margin-top:4px;">阈值触发说明</div>', unsafe_allow_html=True)
        triggered = total_cost > yellow_threshold
        st.markdown(
            f'<div style="background:#fff6f5;border:1px solid #f1c9c4;border-radius:8px;'
            f'padding:10px 14px;margin-bottom:8px;font-size:0.85rem;color:#334155;">'
            f'<strong style="color:{level_color};">黄色预警线</strong>　预期成本率 {total_cost:.1f}% '
            f'{"大于" if triggered else "不大于"} {yellow_threshold:g}%，偏离 {deviation:+.1f}pp，'
            f'{"已触发" if triggered else "未触发"}黄色预警。</div>', unsafe_allow_html=True)
        if claim_freq is not None:
            freq_hit = claim_freq > frequency_threshold
            st.markdown(
                f'<div style="background:#f2f8f8;border:1px solid #cfe3e1;border-radius:8px;'
                f'padding:10px 14px;margin-bottom:8px;font-size:0.85rem;color:#334155;">'
                f'<strong style="color:{ACCENT};">出险频度参考阈值</strong>　当前 {claim_freq:g}% '
                f'{"大于" if freq_hit else "不大于"} {frequency_threshold:g}%，'
                f'{"满足“出险频度偏高”提示条件" if freq_hit else "不满足偏高提示条件"}。</div>', unsafe_allow_html=True)
        else:
            st.caption("出险频度字段缺失：演示预留，可补充数据后判断是否越过参考阈值。")
        if avg_premium is not None:
            prem_hit = avg_premium < premium_threshold
            st.markdown(
                f'<div style="background:#f2f8f8;border:1px solid #cfe3e1;border-radius:8px;'
                f'padding:10px 14px;margin-bottom:8px;font-size:0.85rem;color:#334155;">'
                f'<strong style="color:{ACCENT};">单均保费参考阈值</strong>　当前 {avg_premium:g}（金额单位随数据源） '
                f'{"小于" if prem_hit else "不小于"} {premium_threshold:g}，'
                f'{"满足“单均保费偏低”提示条件" if prem_hit else "不满足偏低提示条件"}。</div>', unsafe_allow_html=True)
        else:
            st.caption("单均保费字段缺失：演示预留，可补充数据后判断是否低于参考阈值。")
        st.caption("参考阈值未确认业务口径，仅作触发条件说明，不据此宣称同比变化。")

    with col_c:
        st.markdown('<div class="ds-section-title" style="margin-top:4px;">同车型正常分支对比</div>', unsafe_allow_html=True)
        comparisons = monitoring_context(df, selected)
        count = comparisons.get("同车型正常对比分支数", 0)
        peer_rows = [_parse_peer(k, v) for k, v in comparisons.items()
                     if k.startswith("同车型正常分支")]
        if peer_rows:
            peer_rows, branch_note = _parse_counts(peer_rows)
            st.caption(f"正常同车型分支 {count} 家，剔除全辖与本机构{branch_note}。")
            _show(pd.DataFrame(peer_rows)[["指标", "同口径基准（签单保费加权）", "差额（本机构−基准）", "备注"]]
                  .rename(columns={"备注": "标注"}), use_container_width=True, hide_index=True)
        else:
            st.caption("该车型无可比较的正常分支或缺少有效保费权重。")

    st.divider()

    # ---- 三、原始输入数据（触发规则在其下方） ----
    section("原始输入数据")
    st.caption(f"来源：{source_label}；以下为当前加载表的完整记录，非保单原件。预警等级由当前规则引擎重新计算。")
    input_view = selected.to_frame().T
    if "原表预期成本率" in selected.index:
        old, new = pd.to_numeric(selected.get("原表预期成本率"), errors="coerce"), pd.to_numeric(selected.get("预期成本率"), errors="coerce")
        if pd.notna(old) and pd.notna(new) and abs(old - new) > .01:
            st.warning("表内成本率与公式不一致，系统使用重算值。")
        else:
            input_view = input_view.drop(columns=["原表预期成本率"])
    _show(input_view, use_container_width=True, hide_index=True)
    st.download_button("下载当前记录 CSV", selected.to_frame().T.to_csv(index=False).encode("utf-8-sig"),
                       file_name="attribution_input.csv", mime="text/csv")
    missing_cols = [c for c in ("累计出险频度", "单均保费_元") if c not in selected.index or _num(selected.get(c)) is None]
    if missing_cols:
        st.caption(f"{'、'.join(missing_cols)}：演示预留，可补充数据。")

    section("触发条件与归因依据")
    evidence_rows = []
    for rule in get_rules().get("attribution_rules", {}).get(vehicle_class, []):
        for condition in rule.get("conditions", []):
            evidence = condition_evidence(condition, selected)
            evidence.pop("matched")
            evidence_rows.append({"规则": rule["id"], **evidence})
    if evidence_rows:
        _show(pd.DataFrame(evidence_rows), use_container_width=True, hide_index=True)
    else:
        st.info("该车型尚无专属归因条件。")
    st.caption("规则内全部条件满足才生成专属结论；缺少维度或比较基准时标为无法判断。成本占比说明构成，不作为异常变化的原因表述。")

    if result.triggered_rules:
        st.markdown('<div class="ds-section-title">触发规则链</div>', unsafe_allow_html=True)
        for rule in result.triggered_rules:
            st.markdown(f"""
            <div style="background:#fffaf0;color:#1f2a37;border:1px solid #f0dfb0;
                        border-radius:8px;padding:14px;margin-bottom:10px;">
                <strong style="color:#9a7b12;">[{rule['rule_id']}]</strong>
                <span style="color:#334155;font-size:0.85rem;">{rule['conclusion']}</span>
            </div>
            """, unsafe_allow_html=True)

    if result.tri_factor_analysis:
        tf = result.tri_factor_analysis
        sev_color = {"高": "#f87171", "中": "#fbbf24", "极高": "#f87171"}.get(tf.get("severity", ""), "#fbbf24")
        st.markdown(f"""
        <div style="background:#fff6f5;color:#1f2a37;border:1px solid #f1c9c4;
                    border-radius:8px;padding:14px;margin-bottom:10px;">
            <strong style="color:{sev_color};">三要素联动分析 · 严重度:{tf.get('severity','-')}</strong>
            <p style="color:#334155;font-size:0.85rem;margin:6px 0 0;">{tf.get('summary','')}</p>
            <p style="color:{TEXT_MUTED};font-size:0.8rem;margin:4px 0 0;">{tf.get('detail','')}</p>
        </div>
        """, unsafe_allow_html=True)
