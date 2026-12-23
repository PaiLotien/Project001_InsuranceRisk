"""车险智能风控平台（IRDS · Insurance Risk Dynamic Surveillance）— Streamlit 前端。

默认加载 data/official/brvehins_2011.xlsx（车险经营监测数据集，SUSEP 公开统计 2011 年）。
另提供中国行业监测视图（国家统计局 / 金融监管总局 / 中国精算师协会公开统计）与机构数据上传。
"""

import os
import sys
import logging
from pathlib import Path

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

# 加载 .env（如有）
_PROJECT_ROOT = Path(__file__).parent.parent.parent
_env_file = _PROJECT_ROOT / ".env"
if _env_file.exists():
    with open(_env_file, encoding="utf-8") as _f:
        for _line in _f:
            _line = _line.strip()
            if _line and not _line.startswith("#") and "=" in _line:
                _k, _v = _line.split("=", 1)
                os.environ.setdefault(_k.strip(), _v.strip().strip("\"'"))

# 确保项目根目录在 sys.path 中
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from src.alerts.thresholds import apply_alert_rules, configured_thresholds, validation_summary, quality_details
from src.dashboard.history_panel import render_history_panel
from src.dashboard.batch_panel import render_batch_status
from src.parser.upload_data import UploadReadError, read_uploaded_data, list_upload_sheets
from src.validation.cross_report import run_dq002

logger = logging.getLogger(__name__)

st.set_page_config(
    page_title="车险智能风控平台",
    page_icon=None,
    layout="wide",
    initial_sidebar_state="expanded",
)

from src.dashboard import theme
from src.dashboard.theme import kpi_row, note, page_title, section, LEVEL_COLORS, LEVEL_LABELS, LEVEL_TINTS

theme.inject_css()
# 兼容保留页面中的旧样式类名
st.markdown("""
<style>
.ds-section-title { font-size:1.02rem; font-weight:650; margin:16px 0 10px; padding-left:10px; border-left:3px solid #0f766e; }
.ds-info-card { background:#ffffff; color:#1f2a37; border:1px solid #dfe5eb; border-radius:6px; padding:14px 18px; }
.ds-info-card table { width:100%; border-collapse:collapse; font-size:.88rem; }
.ds-info-card table td { padding:5px 6px; border-bottom:1px solid #eef2f5; color:#1f2a37; }
.ds-info-card table td:first-child { color:#5b6b7b; width:96px; white-space:nowrap; }
.ds-attribution-card { padding:16px 20px; border-radius:6px; border:1px solid #dfe5eb; margin-bottom:14px; color:#1f2a37; }
.ds-attribution-card h3 { margin:0 0 10px; font-size:1.05rem; font-weight:650; color:#1f2a37; }
</style>
""", unsafe_allow_html=True)

from src.utils.helpers import detail_frame
from src.alerts.pipeline import evaluate_frame
from src.dashboard.export import display_frame, mask_missing, present_frame, build_report_xlsx, build_report_html, metric_explanations
from src.dashboard.region_map import render_region_map, _risk_by_branch
from src.dashboard.quant_panel import render_quantitative
from src.dashboard.industry_panel import render_industry
from src.dashboard.cases_panel import render_cases, open_case_count
from src.config.threshold_store import save_user_thresholds, reset_thresholds

# 数据源
SOURCE_OFFICIAL = "车险经营监测数据集（SUSEP 2011）"
SOURCE_CHINA = "中国行业监测视图（国家统计局 / 金融监管总局 / 精算师协会公开统计）"
SOURCE_UPLOAD = "上传机构数据"
OFFICIAL_PATH = _PROJECT_ROOT / "data" / "official" / "brvehins_2011.xlsx"
OFFICIAL_LABEL = "车险经营监测数据集（SUSEP 公开统计，2011 年）"
OFFICIAL_SOURCE = "CASdatasets brvehins1 / 巴西保险监管局 SUSEP AUTOSEG 公开统计（GPL-2+）"
OFFICIAL_SCOPE = ("27 个州及联邦区保持巴西真实地名；“全辖”为全国合计口径。签单保费、承保车年、赔案件数、案均赔款、"
                  "经验赔付率来自公开统计；金额单位为巴西雷亚尔（字段名沿用平台“元 / 万元”）；预期赔付率为公开数据拟合的 GLM 估计，"
                  "成本率1 为假设费用率（待业务校准），详见 docs/data_sources.md。")
CHINA_SOURCE = "国家统计局《中国统计年鉴》、国家金融监督管理总局月度统计、中国精算师协会基准纯风险保费表（2020 版）"
CHINA_SCOPE = "省级为财产险全险种已付口径（非车险单独口径），省份不含计划单列市；基准纯风险保费为 2020 版，已去掉车上人员责任险。"

# 颜色常量（与 theme 一致）
ACCENT = theme.BRAND_ACCENT
ACCENT_MUTED = theme.BRAND_ACCENT
ALERT_COLORS = dict(LEVEL_COLORS)
ALERT_LABELS = dict(LEVEL_LABELS)
TEXT_MUTED = theme.MUTED
PLOT_FONT = "#334155"
PLOT_TEMPLATE = theme.plot_template()


@st.cache_data
def load_official_dataset() -> pd.DataFrame:
    if not OFFICIAL_PATH.exists():
        return pd.DataFrame()
    from src.parser.excel_loader import read_excel
    return read_excel(OFFICIAL_PATH, sheet_name="完整数据集")


@st.cache_data
def load_uploaded_dataset(uploaded_file, source_sheet=None) -> pd.DataFrame:
    return read_uploaded_data(uploaded_file, source_sheet)


@st.cache_data
def get_dataset_stats(df: pd.DataFrame) -> dict:
    df = detail_frame(df)
    return {
        "total_records": len(df),
        "branch_count": df["机构"].nunique() if "机构" in df.columns else 0,
        "vehicle_count": df["车型"].nunique() if "车型" in df.columns else 0,
        "red_alerts": int((df.get("预警等级") == "red").sum()),
        "orange_alerts": int((df.get("预警等级") == "orange").sum()),
        "yellow_alerts": int((df.get("预警等级") == "yellow").sum()),
        "total_alerts": int(df.get("预警等级").isin(["yellow", "orange", "red"]).sum()),
    }


# 侧边栏
NAV_PAGES = ["监测总览", "数据质量", "预警中心", "归因分析", "预警通知", "处置跟踪", "行业对标", "AI 风控顾问", "系统设置"]

with st.sidebar:
    st.markdown(
        f'<div class="irds-side-brand"><div class="t">{theme.PRODUCT_NAME}</div>'
        f'<div class="s">{theme.PRODUCT_SUBTITLE}</div></div>',
        unsafe_allow_html=True,
    )
    st.markdown('<div class="irds-side-label">功能导航</div>', unsafe_allow_html=True)
    page = st.radio("导航", NAV_PAGES, index=0, key="nav_page", label_visibility="collapsed")

    st.divider()
    st.markdown('<div class="irds-side-label">数据来源</div>', unsafe_allow_html=True)
    data_source = st.radio("选择数据源", [SOURCE_OFFICIAL, SOURCE_CHINA, SOURCE_UPLOAD], label_visibility="collapsed")
    uploaded_file = None
    if data_source == SOURCE_UPLOAD:
        uploaded_file = st.sidebar.file_uploader(
            "上传 Excel 或 CSV 文件", type=["xlsx", "csv"], key="main_upload", label_visibility="collapsed",
        )

    st.divider()
    thresholds = configured_thresholds()
    with st.expander("预警阈值（预期成本率）", expanded=False):
        yellow_threshold = st.number_input(
            "黄色阈值（%）", min_value=0.0, max_value=200.0, value=float(thresholds["yellow"]), step=0.5,
            key="yellow_alert_threshold", help="黄色、橙色、红色须严格递增；超过阈值才触发。",
        )
        orange_threshold = st.number_input("橙色阈值（%）", min_value=0.0, max_value=200.0, value=float(thresholds["orange"]), step=0.5, key="orange_alert_threshold")
        red_threshold = st.number_input("红色阈值（%）", min_value=0.0, max_value=200.0, value=float(thresholds["red"]), step=0.5, key="red_alert_threshold")
        valid_thresholds = yellow_threshold < orange_threshold < red_threshold
        if valid_thresholds:
            save_user_thresholds(dict(yellow=yellow_threshold, orange=orange_threshold, red=red_threshold))
        if st.button("恢复默认", key="reset_thresholds"):
            reset_thresholds()
            for key in ("yellow_alert_threshold", "orange_alert_threshold", "red_alert_threshold"):
                del st.session_state[key]
            st.rerun()
        st.caption("橙色 95% 为默认参考值，待业务确认。红色严格大于阈值，等于红色阈值不判红。")
    st.caption(f"黄 {yellow_threshold:g}% · 橙 {orange_threshold:g}% · 红 {red_threshold:g}%")
    if not valid_thresholds:
        st.error("阈值须满足黄色＜橙色＜红色，当前输入未保存。")
        st.stop()
    st.markdown(f'<div style="font-size:.7rem;color:#7c8b99;margin-top:14px;">内部版本 {theme.VERSION} · 本地部署</div>', unsafe_allow_html=True)


def show_dataframe(data, *args, **kwargs):
    if isinstance(data, pd.DataFrame): data = present_frame(data)
    elif hasattr(data, 'data') and isinstance(data.data, pd.DataFrame): data = present_frame(data.data)
    return st.dataframe(data, *args, **kwargs)


def level_table(frame, columns, **kwargs):
    """等级中文化后按等级加克制色底，保留排序与筛选。"""
    view = mask_missing(display_frame(frame[[c for c in columns if c in frame.columns]]))
    tint = {LEVEL_LABELS[k]: v for k, v in LEVEL_TINTS.items() if v}
    color = {LEVEL_LABELS[k]: v for k, v in LEVEL_COLORS.items()}

    def paint(row):
        level = row.get("预警等级", "")
        styles = [f"background-color: {tint[level]}" if level in tint else "" for _ in row.index]
        if "预警等级" in row.index and level in color:
            styles[list(row.index).index("预警等级")] += f"; color: {color[level]}; font-weight: 600"
        return styles

    formats = {c: "{:.1f}" for c in view.columns if view[c].dtype.kind == "f"}
    return st.dataframe(view.style.apply(paint, axis=1).format(formats, na_rep="—"), **kwargs)


def portfolio_rate(df, metric):
    """全辖口径：有“全辖”行时只用全辖行，否则按签单保费加权全部明细。"""
    if df.empty or metric not in df:
        return None
    view = df[df["机构"].eq("全辖")] if "机构" in df and df["机构"].eq("全辖").any() else df
    values = pd.to_numeric(view[metric], errors="coerce")
    weights = pd.to_numeric(view.get("签单保费_万元", pd.Series(1.0, index=view.index)), errors="coerce").fillna(0)
    weights = weights.where(values.notna(), 0)
    if weights.sum() > 0:
        return float((values.fillna(0) * weights).sum() / weights.sum())
    return float(values.mean()) if values.notna().any() else None


@st.cache_data(show_spinner=False)
def validate_raw_quality(raw_records, tolerance):
    from src.validation.schema import validate_frame
    return validate_frame(pd.DataFrame(raw_records), "主数据", share_tolerance=tolerance)


def quality_issue_frame(df):
    from src.validation.schema import ISSUE_COLUMNS
    tolerance = st.session_state.get("dq_share_tolerance")
    if tolerance is not None:
        raw_records = df.attrs.get("raw_validation_rows", df.to_dict("records"))
        return validate_raw_quality(raw_records, tolerance)
    issues = df.attrs.get("smart_validation")
    if isinstance(issues, list):
        return pd.DataFrame(issues, columns=ISSUE_COLUMNS)
    return validate_raw_quality(df.to_dict("records"), None)


@st.cache_data(show_spinner=False)
def cached_evaluation(frame, thresholds_key, config_key, attrs_key):
    return evaluate_frame(frame, thresholds_key[0])


def evaluate_current(frame):
    import hashlib
    revisions = tuple((p.name,p.stat().st_mtime_ns) for p in sorted((_PROJECT_ROOT/"config").glob("*.yaml")))
    cfg = configured_thresholds()
    attrs_key = hashlib.sha256(repr(frame.attrs).encode()).hexdigest()
    return cached_evaluation(frame, (st.session_state.get("yellow_alert_threshold",cfg["yellow"]),cfg["orange"],cfg["red"]), revisions, attrs_key)


# 通用数据加载
def get_usable_data() -> tuple[pd.DataFrame, str]:
    if data_source == SOURCE_OFFICIAL:
        df = load_official_dataset()
        if df.empty:
            st.error("未找到车险经营监测数据集，请检查 data/official/brvehins_2011.xlsx。")
            return pd.DataFrame(), ""
        return evaluate_current(df), OFFICIAL_LABEL
    if data_source == SOURCE_CHINA:
        return pd.DataFrame(), ""
    uploaded = uploaded_file
    if uploaded:
        try:
            sheets = list_upload_sheets(uploaded)
            selected_sheet = st.sidebar.selectbox("主数据源（只读取所选Sheet）", sheets, key="main_source_sheet")
            df = load_uploaded_dataset(uploaded, selected_sheet)
        except UploadReadError as exc:
            st.sidebar.error(str(exc))
            return pd.DataFrame(), ""
        except Exception:
            logger.exception("处理上传明细时发生内部异常")
            st.sidebar.error("数据处理异常，请联系维护人员查看程序日志。")
            return pd.DataFrame(), ""
        if not df.empty:
            if all(c not in df or df[c].isna().all() for c in ("预期赔付率","成本率1","预期成本率")):
                st.sidebar.warning("文件可能为未填数模板，仅可查看结构与质量缺项。")
            for warning in df.attrs.get("unit_warnings", []):
                st.sidebar.warning(warning)
            if df.attrs.get("blocks"):
                st.sidebar.dataframe(pd.DataFrame(df.attrs["blocks"]), hide_index=True)
            st.sidebar.caption("当日、当年及同比环比均已保留供规则计算；明细默认展示优先绝对期间。其他工作表未参与当前分析。")
            info = df.attrs.get("source_info", {})
            st.sidebar.caption(f"主数据源：{info.get('主数据源', '')}；忽略其他Sheet {info.get('忽略其他Sheet数', 0)} 张；排除细分区块 {info.get('排除细分区块数', 0)} 个。")
            if "统计日期" in df and df["统计日期"].notna().any():
                dates = sorted(pd.to_datetime(df["统计日期"], errors="coerce").dropna().dt.strftime("%Y-%m-%d").unique(), reverse=True)
                if dates:
                    selected_day = st.sidebar.selectbox("业务日期", dates, key="main_business_day")
                    df = df[pd.to_datetime(df["统计日期"], errors="coerce").dt.strftime("%Y-%m-%d").eq(selected_day)].copy()
            if "数据校验状态" in df.columns:
                status = str(df["数据校验状态"].iloc[0])
                message = str(df["数据校验信息"].iloc[0])
                if status == "通过":
                    st.sidebar.success("上传数据契约：通过")
                else:
                    st.sidebar.warning(f"上传数据契约：{status}")
                st.sidebar.caption(message)
            return evaluate_current(df), f"上传文件：{uploaded.name}"
    return pd.DataFrame(), ""


def no_data_hint():
    if data_source == SOURCE_UPLOAD:
        st.info("请在侧栏上传机构报表（Excel / CSV）。上传后将自动识别报表结构并计算预警。")
    else:
        st.warning("当前数据源不可用，请在侧栏切换数据来源。")


def _bar_layout(fig, height=360, **kwargs):
    fig.update_traces(cliponaxis=False)
    fig.update_layout(template=PLOT_TEMPLATE, height=height, margin=dict(t=40, b=10, l=10, r=10), **kwargs)
    return fig


# 页面：监测总览
def render_home():
    df, source_label = get_usable_data()
    page_title("监测总览", source_label or "")
    if df.empty:
        no_data_hint()
        return
    stats = get_dataset_stats(df)
    loss = portfolio_rate(df, "预期赔付率")
    cost = portfolio_rate(df, "预期成本率")
    issues = quality_issue_frame(df)
    fmt = lambda v: "—" if v is None else f"{v:.1f}"
    kpi_row([
        ("预期赔付率", fmt(loss), "%", "", "全辖 · 签单保费加权"),
        ("预期成本率", fmt(cost), "%", "red" if cost and cost > red_threshold else ("orange" if cost and cost > orange_threshold else ""), f"全辖 · 红色阈值 {red_threshold:g}%"),
        ("红色预警", stats["red_alerts"], "件", "red", "机构 × 车型"),
        ("橙色预警", stats["orange_alerts"], "件", "orange", "机构 × 车型"),
        ("黄色预警", stats["yellow_alerts"], "件", "yellow", "机构 × 车型"),
        ("待处置", open_case_count(), "件", "slate", "未关闭处置单"),
        ("数据质量问题", len(issues), "项", "slate", "智能校验"),
    ])

    left, right = st.columns([2, 3])
    with left:
        section("风险等级分布")
        regional = df[df["机构"].ne("全辖")] if df["机构"].ne("全辖").any() else df
        dist = regional["预警等级"].value_counts()
        st.caption(f"地区明细 {len(regional)} 个监测单元；另有 {len(df)-len(regional)} 条全辖汇总，不重复计数。")
        frame = pd.DataFrame([{"等级": LEVEL_LABELS[k], "数量": int(dist.get(k, 0))} for k in ["normal", "yellow", "orange", "red"]])
        fig = px.pie(frame, names="等级", values="数量", hole=0.58, color="等级",
                     color_discrete_map={LEVEL_LABELS[k]: LEVEL_COLORS[k] for k in LEVEL_COLORS})
        fig.update_traces(textinfo="value+percent", sort=False)
        fig.update_layout(template=PLOT_TEMPLATE, height=380, margin=dict(t=30, b=10, l=10, r=10),
                          annotations=[dict(text=f"{len(regional)}<br><span style='font-size:11px'>监测单元</span>", showarrow=False, font=dict(size=20))])
        st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})
    with right:
        branches = _risk_by_branch(df)
        branches = branches[branches["机构"].ne("全辖")].dropna(subset=["风险值"])
        if data_source == SOURCE_UPLOAD:
            section("机构风险地图")
            render_region_map(df, height=380)
        else:
            section("地区风险排行（预期成本率，签单保费加权）")
            top = branches.sort_values("风险值", ascending=False).head(12).sort_values("风险值")
            colors = [LEVEL_COLORS["red"] if v > red_threshold else LEVEL_COLORS["orange"] if v > orange_threshold
                      else LEVEL_COLORS["yellow"] if v > yellow_threshold else "#5b8fa8" for v in top["风险值"]]
            fig = go.Figure(go.Bar(x=top["风险值"], y=top["机构"], orientation="h", marker_color=colors,
                                   text=top["风险值"].map("{:.1f}%".format), textposition="outside",
                                   customdata=top["预警数"], hovertemplate="%{y}<br>预期成本率 %{x:.1f}%<br>预警 %{customdata} 件<extra></extra>"))
            fig.add_vline(x=red_threshold, line_dash="dot", line_color=LEVEL_COLORS["red"], annotation_text=f"红色阈值 {red_threshold:g}%", annotation_position="top")
            _bar_layout(fig, height=380, xaxis_title="预期成本率（%）",
                        xaxis_range=[min(60, float(top["风险值"].min()) - 5) if not top.empty else 0, max(red_threshold, float(top["风险值"].max()) if not top.empty else 100) * 1.12])
            st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})
            st.caption("巴西 27 个州及联邦区按原地名展示，不映射为中国省份。")

    section("重点关注（预期成本率前 10）")
    alerts = df[df["预警等级"].isin(["red", "orange", "yellow"])]
    focus = alerts[alerts["机构"].ne("全辖")] if "机构" in alerts else alerts
    level_table(focus.sort_values("预期成本率", ascending=False).head(10),
                ["机构", "车型", "签单保费_万元", "预期赔付率", "成本率1", "预期成本率", "预警等级", "触发规则"],
                hide_index=True, use_container_width=True)

    c1, c2, c3 = st.columns([1, 1, 4])
    # 按需生成，避免页面重跑时重复构建报告。
    import hashlib
    report_key = hashlib.sha256((df.to_json(force_ascii=False) + issues.to_json(force_ascii=False) +
                                 str(df.attrs.get("rule_evidence")) + str(configured_thresholds())).encode()).hexdigest()
    for col, label, extension, builder, mime in (
        (c1, "一键导出", "xlsx", build_report_xlsx, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
        (c2, "打印版", "html", build_report_html, "text/html"),
    ):
        key = f"report_{extension}"
        if col.button(f"生成{label}", key=f"generate_{extension}"):
            with st.spinner("正在生成报告"):
                st.session_state[key] = (report_key, builder(df, checks=display_frame(issues)))
        saved = st.session_state.get(key)
        if saved and saved[0] == report_key:
            col.download_button(label, saved[1], f"车险风控报告.{extension}", mime=mime, key=f"download_{extension}")
    from src.rules.rule_engine import load_alert_rules
    c3.caption(f"已启用规则 {sum(r.get('enabled', True) for r in load_alert_rules())} 条；触发情况见预警中心“触发规则”列。"
               "一键导出生成 Excel 报告（概览、预警明细、触发规则、数据质量、阈值说明），打印版为可直接打印的 HTML。")
    if data_source == SOURCE_OFFICIAL:
        note(f"<b>数据来源</b>：{OFFICIAL_SOURCE}。{OFFICIAL_SCOPE} 当前公开数据只有 2011 年一个期间，不生成同比环比。")

    with st.expander("指标口径与核心公式"):
        st.markdown("ECR（预期成本率）＝ELR（预期赔付率）＋CR1（成本率1）")
        st.markdown("CF（出险频度）＝〔已决案件数＋RBNR（已发生未报案案件数）〕÷承保件数")
        st.markdown("AP（单均保费）＝签单保费÷承保件数；PS（保费占比）＝车型签单保费÷总签单保费")
        st.caption("阈值作用：识别成本、同比及环比风险，组合条件成立时升级。红色采用严格大于边界。")
        show_dataframe(metric_explanations(), hide_index=True)


def rule_legend():
    from src.rules.rule_engine import load_alert_rules
    with st.expander("规则说明（编号、含义、阈值和等级）"):
        thresholds = configured_thresholds()
        rows = []
        for r in load_alert_rules():
            limit = thresholds.get(r["level"]) if r.get("metric") == "预期成本率" else r.get("threshold")
            rows.append({"编号":r["id"], "含义":f"预期成本率严格大于 {limit:g}% 时触发" if r.get("metric")=="预期成本率" and limit is not None else r.get("description",""), "阈值":limit,
                         "等级":ALERT_LABELS.get(r["level"],r["level"]), "启用":r.get("enabled",True)})
        rows.append({"编号":"C001","含义":"组合条件成立时升级，以当前系统证据为准","阈值":"组合条件","等级":"依规则","启用":True})
        show_dataframe(pd.DataFrame(rows),hide_index=True)


def render_metrics_table(df, source_label):
    col_filter1, col_filter2, col_filter3 = st.columns(3)
    with col_filter1:
        sel_branch = st.selectbox("机构", ["全部"] + sorted(df["机构"].unique().tolist()), key="metrics_branch")
    with col_filter2:
        levels = ["全部"] + sorted(df["预警等级"].unique().tolist())
        sel_level = st.selectbox("预警等级", levels, format_func=lambda x: ALERT_LABELS.get(x, x), key="metrics_level")
    with col_filter3:
        search = st.text_input("车型搜索", placeholder="输入车型关键词", key="metrics_search")
    view = df.copy()
    if sel_branch != "全部":
        view = view[view["机构"] == sel_branch]
    if sel_level != "全部":
        view = view[view["预警等级"] == sel_level]
    if search:
        view = view[view["车型"].str.contains(search, case=False, na=False)]
    st.caption(f"显示 {len(view)} / {len(df)} 条记录 · 预警等级由规则引擎自动计算")
    level_table(view, ["机构", "车型", "保费占比", "签单保费_万元", "预期赔付率", "成本率1", "预期成本率", "累计出险频度",
                       "单均保费_元", "预警等级", "触发规则", "规则类型"], use_container_width=True, height=500, hide_index=True)


# 页面：预警中心
def render_alert_center():
    render_batch_status()
    yellow = st.session_state.get("yellow_alert_threshold", configured_thresholds()["yellow"])
    df, source_label = get_usable_data()
    page_title("预警中心", "规则预警 · 指标明细 · 统计异常 · 批量通知")
    if df.empty:
        no_data_hint()
        return
    stats = get_dataset_stats(df)
    kpi_row([
        ("红色预警", stats["red_alerts"], "件", "red", f"预期成本率 > {red_threshold:g}%"),
        ("橙色预警", stats["orange_alerts"], "件", "orange", f"> {orange_threshold:g}%（待业务确认）"),
        ("黄色预警", stats["yellow_alerts"], "件", "yellow", f"> {yellow_threshold:g}%"),
        ("正常", stats["total_records"] - stats["total_alerts"], "件", "", ""),
    ])
    alert_df = df[df["预警等级"].isin(["red", "orange", "yellow"])].copy()
    tabs = st.tabs(["预警清单", "指标明细", "统计异常与历史趋势"])

    with tabs[0]:
        if alert_df.empty:
            st.success("当前所有指标均在正常范围内。")
        else:
            c1, c2, c3 = st.columns(3)
            level = c1.selectbox("预警等级", ["全部", "red", "orange", "yellow"], format_func=lambda x: ALERT_LABELS.get(x, x), key="alert_level_filter")
            branch = c2.selectbox("机构 / 地区", ["全部", *sorted(alert_df["机构"].unique())], key="alert_branch_filter")
            order = c3.selectbox("排序", ["预警等级", "预期成本率", "预期赔付率", "签单保费_万元"], key="alert_sort")
            view = alert_df.copy()
            if level != "全部":
                view = view[view["预警等级"].eq(level)]
            if branch != "全部":
                view = view[view["机构"].eq(branch)]
            view["_sort"] = view["预警等级"].map({"red": 0, "orange": 1, "yellow": 2})
            if order == "预警等级" or order not in view:
                view = view.sort_values(["_sort", "预期成本率"], ascending=[True, False])
            else:
                view = view.sort_values(order, ascending=False)
            st.caption(f"共 {len(view)} 条预警；表头可再次排序。")
            level_table(view, ["机构", "车型", "签单保费_万元", "预期赔付率", "成本率1", "预期成本率", "累计出险频度",
                               "单均保费_元", "预警等级", "触发规则"], use_container_width=True, height=420, hide_index=True)

            col1, col2 = st.columns(2)
            with col1:
                section("机构预警排行")
                by_branch = alert_df.groupby("机构").size().sort_values(ascending=False).reset_index(name="数量").head(10)
                fig = px.bar(by_branch, x="机构", y="数量", text="数量")
                fig.update_traces(marker_color=theme.BRAND, textposition="outside", textfont_color=PLOT_FONT)
                _bar_layout(fig, 360, xaxis_title="", yaxis_title="预警数量", yaxis_range=[0, max(1, float(by_branch["数量"].max())) * 1.25])
                st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})
            with col2:
                section("车型预警排行")
                by_vehicle = alert_df.groupby("车型").size().sort_values(ascending=False).reset_index(name="数量").head(10)
                fig = px.bar(by_vehicle, x="车型", y="数量", text="数量")
                fig.update_traces(marker_color=ACCENT, textposition="outside", textfont_color=PLOT_FONT)
                _bar_layout(fig, 360, xaxis_title="", yaxis_title="预警数量", yaxis_range=[0, max(1, float(by_vehicle["数量"].max())) * 1.25])
                st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})

    with tabs[1]:
        render_metrics_table(df, source_label)

    with tabs[2]:
        note("统计异常仅补充规则预警和质量校验，基于预期成本率的同车型偏离；不是因果贡献，不改变业务等级。偏低异常也可能是数据问题。")
        from src.monitoring.anomaly import score_anomalies
        reference = df[df["机构"].ne("全辖")].drop_duplicates(["机构","车型"])
        if reference.empty:
            reference = df.drop_duplicates(["机构","车型"])
        try:
            scored = score_anomalies(reference, ["预期成本率"], group_standardize=True)
            show_dataframe(scored[["机构","车型","anomaly_score","direction","baseline_scope"]].rename(columns={"anomaly_score":"异常强度","direction":"偏离方向","baseline_scope":"比较基准"}).sort_values("异常强度", ascending=False), hide_index=True)
        except ValueError as exc:
            st.info(f"本次无法执行统计异常分析：{exc}")
        section("经营趋势与历史快照")
        render_history_panel(df, source_label)
    rule_legend()
    st.caption("发送通知请前往左侧“预警通知”。")
    st.session_state["alert_df"] = alert_df
    st.session_state["full_df"] = df


# 页面：数据质量
def render_quality_page():
    page_title("数据质量", "智能校验 · 问题定位 · 报表接入识别")
    df, source_label = get_usable_data()
    tabs = st.tabs(["质量校验", "数据接入与报表识别"])
    with tabs[0]:
        if df.empty:
            no_data_hint()
        else:
            render_quality(df)
    with tabs[1]:
        render_upload_and_sheets()


def render_quality(df):
    from src.validation.schema import top3
    tolerance = st.number_input("保费占比容忍误差（百分点）", 0.0, 10.0, st.session_state.get("dq_share_tolerance",1.0), 0.1, key="premium_tolerance")
    st.session_state["dq_share_tolerance"] = tolerance
    issues = quality_issue_frame(df)
    raw = pd.DataFrame(df.attrs.get("raw_validation_rows", df.to_dict("records")))
    checks = issues[issues["rule_id"].eq("DQ001")].copy()
    from src.validation.schema import rule_coverage
    coverage = rule_coverage(raw)
    if not coverage.empty:
        with st.expander("未执行的规则（缺少适用口径）"):
            show_dataframe(coverage, hide_index=True)
    errors = int((issues["severity"] == "error").sum()) if not issues.empty else 0
    failed = len(checks)
    kpi_row([
        ("智能校验问题", len(issues), "项", "orange" if len(issues) else "", "按行列定位"),
        ("其中错误级", errors, "项", "red" if errors else "", ""),
        ("涉及字段", issues["column"].nunique() if not issues.empty else 0, "个", "slate", ""),
        ("DQ001 未通过分组", failed, "组", "red" if failed else "", f"容忍 ±{tolerance:g} 个百分点"),
    ])
    section("主要三项问题（TOP3）")
    top = top3(issues)
    if not top:
        st.success("未发现智能校验问题。")
    else:
        cols = st.columns(3)
        for col, item in zip(cols, top):
            from html import escape
            col.markdown(f'<div class="irds-card"><h4>{escape(str(item["rule_id"]))} · {item["count"]} 处</h4>'
                         f'<p>{escape(str(item["message"]))}</p></div>', unsafe_allow_html=True)
    section("问题明细（定位到行和字段）")
    if issues.empty:
        st.caption("无问题明细。")
    else:
        sev_color = {"错误": "rgba(192,57,43,0.12)", "提示": "rgba(201,162,39,0.14)"}
        view = mask_missing(display_frame(issues))
        st.dataframe(view.style.apply(lambda r: [f"background-color: {sev_color.get(r.get('严重程度'), '')}" if c == "严重程度" else "" for c in r.index], axis=1).format(na_rep="—"),
                     hide_index=True, use_container_width=True, height=300)
        located = _issue_cells(raw, issues)
        if located is not None:
            section("问题单元格高亮")
            frame, marks = located
            st.dataframe(mask_missing(frame).style.apply(lambda col: ["background-color: rgba(192,57,43,0.18); font-weight:600" if (i, col.name) in marks else "" for i in col.index]).format(na_rep="—"),
                         use_container_width=True, height=280)
    section("DQ001 保费占比合计校验（与总览、导出同一校验明细）")
    if checks.empty:
        if "保费占比" in raw and len(raw):
            st.success("未发现 DQ001 异常分组。")
        else:
            st.info("当前没有保费占比列，无法执行 DQ001。")
    else:
        show_dataframe(checks, hide_index=True)
        st.download_button("下载 DQ001 异常明细", display_frame(checks).to_csv(index=False).encode("utf-8-sig"), "数据质量异常.csv", "text/csv")
    st.caption("DQ001 只汇总主表明细，不重复加入细分表或合计行；±1 个百分点暂为参考设置。DQ002 只在同时具备 T2 与 T7 时执行。")


def _issue_cells(df, issues):
    """把问题行号映射回当前表格，返回仅含问题行的表与需高亮的 (行, 列) 集合。"""
    if "来源行" in df.columns or "来源行号" in df.columns:
        key = "来源行号" if "来源行号" in df.columns else "来源行"
        index = {str(v): i for i, v in zip(df.index, df[key])}
    else:
        index = {str(pos + 2): i for pos, i in enumerate(df.index)}
    marks = set()
    for _, row in issues.iterrows():
        if pd.isna(row.get("row")):
            continue
        target = index.get(str(row.get("row")).split(".")[0])
        if target is not None and row.get("column") in df.columns:
            marks.add((target, row["column"]))
    if not marks:
        return None
    rows = sorted({r for r, _ in marks})
    cols = [c for c in df.columns if c in {"机构", "车型"} or any(c == m for _, m in marks)]
    return df.loc[rows, cols], marks

# 页面：归因分析
def render_attribution():
    page_title("归因分析", "定量分解 · 规则归因 · 同业对比")

    df, source_label = get_usable_data()
    if df.empty:
        st.warning("请选择数据源以进行归因分析。")
        return

    render_quantitative(df)
    rule_legend()
    section("单条预警规则归因")

    alert_df = df[df["预警等级"].isin(["red", "orange", "yellow"])].copy()
    if alert_df.empty:
        st.success("无预警触发，无需归因分析。")
        return

    col1, col2 = st.columns(2)
    with col1:
        sel_branch = st.selectbox(
            "机构", ["全部"] + sorted(alert_df["机构"].unique().tolist()), key="attr_branch",
        )
    with col2:
        sel_level = st.selectbox(
            "预警等级", ["全部", "红色预警", "橙色预警", "黄色预警"], key="attr_level",
        )

    candidate = alert_df.copy()
    if sel_branch != "全部":
        candidate = candidate[candidate["机构"] == sel_branch]
    level_map = {"红色预警": "red", "橙色预警": "orange", "黄色预警": "yellow"}
    if sel_level != "全部":
        candidate = candidate[candidate["预警等级"] == level_map[sel_level]]

    if candidate.empty:
        st.info("无匹配的预警记录。")
        return

    alert_options = []
    for _, row in candidate.iterrows():
        alert_options.append(
            f"{row['机构']} | {row['车型']} | "
            f"预期成本率={row['预期成本率']:.1f}% | "
            f"赔付率={row['预期赔付率']:.1f}% | 费用率={row['成本率1']:.1f}%"
        )

    selected_idx = st.selectbox(
        "选择预警记录以查看归因分析",
        range(len(alert_options)),
        format_func=lambda i: alert_options[i],
    )
    selected = candidate.iloc[selected_idx]
    st.divider()

    # ---- 调用新归因引擎 ----
    from src.attribution.simple_attribution import analyze, _match_vehicle_type, get_rules
    from src.config.threshold_store import load_tri_thresholds, save_tri_thresholds
    reference = {**get_rules().get("tri_factor_analysis", {}).get("reference_thresholds", {}), **load_tri_thresholds()}
    with st.expander("三要素参考阈值设置"):
        frequency_limit = st.number_input("出险频度参考阈值（%）", min_value=0.0,
                                         value=float(reference.get("claim_frequency_percent", 25)), key="tri_frequency")
        premium_limit = st.number_input("单均保费参考阈值（元）", min_value=0.0,
                                       value=float(reference.get("average_premium_yuan", 2000)), key="tri_premium")
        save_tri_thresholds({"claim_frequency_percent":frequency_limit,"average_premium_yuan":premium_limit})
        st.caption("25% 和 2000 元暂为参考值，未找到已确认的业务口径；可按调研结论调整，不据此宣称同比恶化。")
    yellow_threshold = st.session_state.get("yellow_alert_threshold", configured_thresholds()["yellow"])
    analysis_row = selected.copy()
    if data_source == SOURCE_OFFICIAL:
        st.info("公开巴西数据的单均保费和频度以承保车年为分母、金额为巴西雷亚尔，不适用国内件均阈值。")
        analysis_row["单均保费_元"] = None
        analysis_row["累计出险频度"] = None
    result = analyze(analysis_row, df, yellow_threshold=yellow_threshold,
                     frequency_threshold=frequency_limit, premium_threshold=premium_limit)

    # 先展示输入证据，再展示解释，避免将规则推测误认为原始事实。
    from src.attribution.evidence import condition_evidence
    section("原始输入数据")
    st.caption(f"来源：{source_label}；以下为当前加载表的完整记录，非保单原件。预警等级由当前规则引擎重新计算。")
    input_view = selected.to_frame().T
    if "原表预期成本率" in selected.index:
        old, new = pd.to_numeric(selected.get("原表预期成本率"), errors="coerce"), pd.to_numeric(selected.get("预期成本率"), errors="coerce")
        if pd.notna(old) and pd.notna(new) and abs(old-new) > .01:
            st.warning("表内成本率与公式不一致，系统使用重算值。")
        else:
            input_view = input_view.drop(columns=["原表预期成本率"])
    show_dataframe(input_view, use_container_width=True, hide_index=True)
    st.download_button("下载当前记录 CSV", selected.to_frame().T.to_csv(index=False).encode("utf-8-sig"),
                       file_name="attribution_input.csv", mime="text/csv")
    section("触发条件与归因依据")
    evidence_rows = []
    category = _match_vehicle_type(str(selected.get("车型", "")))
    for rule in get_rules().get("attribution_rules", {}).get(category, []):
        for condition in rule.get("conditions", []):
            evidence = condition_evidence(condition, selected)
            evidence.pop("matched")
            evidence_rows.append({"规则": rule["id"], **evidence})
    if evidence_rows:
        show_dataframe(pd.DataFrame(evidence_rows), use_container_width=True, hide_index=True)
    else:
        st.info("该车型尚无专属归因条件。")
    st.caption("规则内全部条件满足才生成专属结论；缺少维度或比较基准时标为无法判断。成本占比说明构成，不代表异常变化的因果贡献。")

    vehicle_class = _match_vehicle_type(str(selected.get("车型", "")))
    loss_ratio = selected["预期赔付率"]
    cost_ratio = selected["成本率1"]
    total_cost = selected["预期成本率"]
    deviation = total_cost - yellow_threshold
    level_color = ALERT_COLORS[selected["预警等级"]]
    claim_freq = selected.get("累计出险频度", None)
    avg_premium = selected.get("单均保费_元", None)

    # ---- 左侧：归因分析主体 ----
    col_left, col_right = st.columns([3, 2])

    with col_left:
        # 车型识别 + 归因结论
        vc_label = f"车型大类: {vehicle_class}" if vehicle_class else "车型未匹配专属规则"
        st.markdown(f"""
        <div class="ds-attribution-card" style="border-left:3px solid {level_color};background:#ffffff;">
            <h3>归因结论</h3>
            <p style="font-size:0.85rem;color:{TEXT_MUTED};margin:0 0 8px 0;">{vc_label}</p>
            <p style="font-size:0.95rem;line-height:1.8;color:#334155;margin:0;">
                <strong style="color:{ACCENT};">【{result.cost_driver}】</strong>
                {selected['机构']} · {selected['车型']}
                预期成本率: <strong style="color:{level_color};font-size:1.1rem;">{total_cost:.1f}%</strong>
            </p>
            <p style="font-size:0.85rem;color:{TEXT_MUTED};margin:6px 0 0;">
                偏离黄色预警阈值({yellow_threshold:g}%): {deviation:+.1f}pp
            </p>
        </div>
        """, unsafe_allow_html=True)

        # 风险维度映射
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

        # 归因因子明细
        st.markdown('<div class="ds-section-title">归因因子明细</div>', unsafe_allow_html=True)
        items_data = []
        for item in result.items:
            items_data.append({
                "维度": item.dimension,
                "因子": item.factor_name,
                "成本构成占比(%)": item.contribution_pct if item.dimension == "成本构成" else None,
                "说明": item.description,
                "主因": "🔴" if item.is_primary else "",
            })
        show_dataframe(pd.DataFrame(items_data), use_container_width=True, hide_index=True)

        # 贡献度柱状图
        st.markdown('<div class="ds-section-title">成本构成占比</div>', unsafe_allow_html=True)
        plot_data = [{"因子": i.factor_name, "构成占比(%)": i.contribution_pct, "维度": i.dimension}
                     for i in result.items if i.dimension == "成本构成"]
        if plot_data:
            fig_attr = px.bar(
                pd.DataFrame(plot_data), x="因子", y="构成占比(%)",
                color="维度", text="构成占比(%)",
                color_discrete_sequence=["#5eead4", "#a78bfa"],
            )
            fig_attr.update_traces(textposition="outside", textfont_color=PLOT_FONT)
            fig_attr.update_layout(template=PLOT_TEMPLATE, height=350,
                                   showlegend=True,
                                   legend=dict(orientation="h", yanchor="bottom", y=1.02, font=dict(color=PLOT_FONT)))
            st.plotly_chart(fig_attr, use_container_width=True, config={"displayModeBar": False})

        # 车型专属规则链结果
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

        # 三要素联动分析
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

    # ---- 右侧 ----
    with col_right:
        section("预警详情")
        st.markdown(f"""
        <div class="ds-info-card">
            <table>
                <tr><td>机构</td><td><strong>{selected['机构']}</strong></td></tr>
                <tr><td>车型</td><td><strong>{selected['车型']}</strong></td></tr>
                <tr><td>车型大类</td><td><strong>{vehicle_class or '未匹配'}</strong></td></tr>
                <tr><td>预警等级</td><td><strong style="color:{level_color};">{ALERT_LABELS[selected['预警等级']]}</strong></td></tr>
                <tr><td>预期成本率</td><td><strong style="color:{level_color};">{total_cost:.1f}%</strong></td></tr>
                <tr><td>预期赔付率</td><td>{loss_ratio:.1f}%</td></tr>
                <tr><td>成本率1</td><td>{cost_ratio:.1f}%</td></tr>
                <tr><td>出险频度</td><td>{f'{claim_freq:g}%' if pd.notna(claim_freq) else '—'}</td></tr>
                <tr><td>单均保费</td><td>{f'{avg_premium:g}（源数据金额）' if pd.notna(avg_premium) else '—'}</td></tr>
            </table>
        </div>
        """, unsafe_allow_html=True)

        # 整改建议
        if result.suggestions:
            st.markdown('<div class="ds-section-title" style="margin-top:16px;">整改建议</div>', unsafe_allow_html=True)
            for i, sug in enumerate(result.suggestions, 1):
                st.markdown(
                    f'<p style="font-size:0.83rem;color:#334155;margin:4px 0;line-height:1.5;">'
                    f'<span style="color:{ACCENT};font-weight:600;">{i}.</span> {sug}</p>',
                    unsafe_allow_html=True,
                )

        # 同车型正常分支对比
        st.divider()
        st.markdown('<div class="ds-section-title">同车型正常分支对比</div>', unsafe_allow_html=True)
        from src.advisor.context import monitoring_context
        comparisons = monitoring_context(df, selected)
        count = comparisons.get("同车型正常对比分支数", 0)
        peer_rows = [{"指标":k.removeprefix("同车型正常分支").split("（")[0], "同口径基准与差异":v}
                     for k,v in comparisons.items() if k.startswith("同车型正常分支")]
        if peer_rows:
            st.caption(f"正常同车型分支 {count} 家，剔除全辖与本机构；每项指标仅使用有效保费权重。")
            show_dataframe(pd.DataFrame(peer_rows), hide_index=True)
        else:
            st.caption("该车型无可比较的正常分支或缺少有效保费权重。")

    # ---- 批量归因摘要 ----
    st.divider()
    st.markdown('<div class="ds-section-title">全量预警归因摘要</div>', unsafe_allow_html=True)

    batch_alerts = alert_df.copy()
    loss_driven = sum(1 for _, r in batch_alerts.iterrows() if r["预期赔付率"] > r["成本率1"])
    cost_driven = len(batch_alerts) - loss_driven

    col_d1, col_d2, col_d3 = st.columns(3)
    with col_d1:
        st.metric("预警总数", len(batch_alerts))
    with col_d2:
        pct = round(loss_driven / len(batch_alerts) * 100) if len(batch_alerts) > 0 else 0
        st.metric("赔付驱动型", loss_driven, f"{pct}%")
    with col_d3:
        pct = round(cost_driven / len(batch_alerts) * 100) if len(batch_alerts) > 0 else 0
        st.metric("费用驱动型", cost_driven, f"{pct}%")

    st.caption(f"数据来源: {source_label}")


# 数据上传与报表识别
def render_upload_and_sheets():
    section("数据接入与报表识别")

    sheet_info = [
        ("T1", "车型日成本率", "出单日期", "深度解析"),
        ("T2", "日/月/年成本率", "出单日期", "深度解析"),
        ("T3", "全周期出险频度进度", "生效日期", "结构识别"),
        ("T4", "团车车型跟踪", "出单日期", "结构识别"),
        ("T5", "费用进度监控", "生效日期", "结构识别"),
        ("T6", "商业车单均保费进度", "生效日期", "结构识别"),
        ("T7", "机构日平台", "出单日期", "结构识别"),
        ("T8", "全周期赔付率日跟踪", "生效日期", "结构识别"),
        ("T9", "私家车新续转", "出单日期", "结构识别"),
    ]
    wb = None
    source_label = ""

    if data_source == SOURCE_UPLOAD:
        uploaded = uploaded_file
        if uploaded:
            if uploaded.name.lower().endswith(".csv"):
                st.info("CSV 为单表输入，仅上传单表时，不触发跨表一致性校验。")
                try:
                    show_dataframe(read_uploaded_data(uploaded), hide_index=True, use_container_width=True)
                except ValueError as exc:
                    st.error(str(exc))
                return
            import openpyxl
            try:
                uploaded.seek(0)
                wb = openpyxl.load_workbook(uploaded, data_only=True)
                source_label = f"上传文件：{uploaded.name}"
            except Exception as e:
                logger.exception("读取上传报表结构失败")
                st.error(f"文件读取失败：{e}")
    else:
        st.info(
            "当前为“车险经营监测数据集（SUSEP 2011）”。接入机构报表时，请在侧栏数据来源中选择“上传机构数据”，"
            "系统将自动识别以下 9 类报表结构。"
        )
        st.divider()
        section("支持的报表类型（9 类）")

        show_dataframe(
            pd.DataFrame(sheet_info, columns=["编号", "报表名称", "时间口径", "解析状态"]),
            use_container_width=True, hide_index=True,
        )
        return

    if wb is None:
        st.info("请在侧栏上传机构报表（Excel / CSV）以开始识别。")
        st.divider()
        show_dataframe(
            pd.DataFrame(sheet_info, columns=["编号", "报表名称", "时间口径", "解析状态"]),
            use_container_width=True, hide_index=True,
        )
        return

    st.success(f"文件已加载：{source_label}")

    from src.parser.excel_loader import get_sheet_names
    from src.parser.sheet_detector import analyze_all_sheets

    sheet_names = get_sheet_names(wb)
    sheet_metas = analyze_all_sheets(wb)

    st.markdown(f'<div class="ds-section-title">报表概览（共 {len(sheet_names)} 张）</div>', unsafe_allow_html=True)
    overview_data = []
    for meta in sheet_metas:
        overview_data.append({
            "报表名称": meta.sheet_name,
            "报表类型": meta.report_type.value,
            "物理行数": wb[meta.sheet_name].max_row,
            "非空行数": meta.row_count,
            "列数": meta.col_count,
            "可解析": "是" if meta.is_parseable else "部分",
            "说明": meta.parse_note,
        })
    show_dataframe(pd.DataFrame(overview_data), use_container_width=True, hide_index=True)

    st.markdown('<div class="ds-section-title">跨表数据质量校验 / 跨表校验</div>', unsafe_allow_html=True)
    inputs, dq002_result = run_dq002(wb)
    if inputs.ready:
        from src.validation.cross_report import cross_report_issues
        from src.validation.schema import top3
        cross_issues=cross_report_issues(inputs.t2,inputs.t7)
        st.write('跨表主要三项问题',top3(cross_issues))
        with st.expander('跨表问题定位'): show_dataframe(cross_issues,hide_index=True)
    if inputs.ready:
        st.caption("DQ002：只比较 T2 的“签单保费-当月”与 T7 的“月签单保费”；抽取不到这两个明确时间口径时不会臆造结论。")
        show_dataframe(dq002_result, use_container_width=True, hide_index=True)
    else:
        st.info("仅上传单表时，不触发跨表一致性校验。DQ002 需要同口径的 T2 当月签单保费和 T7 月签单保费。")
    for note in inputs.notes:
        st.caption(f"校验说明：{note}")

    st.markdown('<div class="ds-section-title">报表详情</div>', unsafe_allow_html=True)
    for meta in sheet_metas:
        status_icon = "✓" if meta.is_parseable else "○"
        with st.expander(f"{status_icon} {meta.sheet_name} ({meta.row_count} 行 × {meta.col_count} 列)"):
            col1, col2 = st.columns(2)
            with col1:
                st.write(f"**报表类型**：{meta.report_type.value}")
                st.write(f"**可深度解析**：{'是' if meta.is_parseable else '否'}")
                st.write(f"**说明**：{meta.parse_note}")
            with col2:
                if meta.metadata:
                    st.write("**元数据**：")
                    for k, v in meta.metadata.items():
                        st.write(f"- {k}: {v}")
            if meta.report_type.value in ("T1", "T2"):
                from src.parser.table_blocks import read_table_blocks
                blocks = read_table_blocks(wb[meta.sheet_name])
                st.caption(f"识别到 {len(blocks)} 个数据区块；物理行数包含标题、空白和注释，不等于数据记录数。")
                for number, block in enumerate(blocks, 1):
                    if not block.empty:
                        st.markdown(f"**区块 {number} · {block.iloc[0]['表类型']}**")
                        show_dataframe(block, hide_index=True, use_container_width=True)
            # 非 T1/T2 表不强行套用核心指标规则，但允许用户查看前几行，
            # 这样“结构识别”和“可用数据预览”是两个清晰边界。
            if meta.report_type.value not in ("T1", "T2"):
                from src.parser.excel_loader import read_excel
                preview = read_excel(uploaded, sheet_name=meta.sheet_name, header=None, nrows=12)
                st.caption("该报表当前为结构识别模式，以下为原始前 12 行预览。")
                show_dataframe(preview, use_container_width=True, hide_index=True)


# 页面：预警通知
def render_notification_center():
    page_title("预警通知", "单条与批量统一通知 · 核对收件人后发送")
    render_batch_status()
    df, source_label = get_usable_data()
    if df.empty:
        no_data_hint()
        return
    alerts = df[df["预警等级"].isin(["red","orange","yellow"])]
    if alerts.empty:
        st.success("当前没有预警，无需通知。")
        return
    from src.dashboard.batch_panel import render_batch_panel
    render_batch_panel(alerts, configured_thresholds()["yellow"])
    from src.notification.email_sender import get_send_history
    history = get_send_history()
    if history:
        section("发送记录")
        show_dataframe(pd.DataFrame(history), hide_index=True)
    with st.expander("多渠道推送演练（仅本机记录，不发送）"):
        if st.button("生成多渠道演练记录"):
            import yaml
            from src.notification.channels import dispatch
            cfg = yaml.safe_load((_PROJECT_ROOT/"config/notification_rules.yaml").read_text(encoding="utf-8"))["delivery"]
            cfg["dry_run"] = True
            items = [{"branch":r["机构"],"batch":"本机演练","object":r["车型"],"level":r["预警等级"]} for _,r in alerts.iterrows()]
            show_dataframe(pd.DataFrame(dispatch(items,config=cfg)), hide_index=True)
    st.caption(f"数据来源：{source_label}；处置单管理见处置跟踪。")


# AI 风控顾问

def render_ai_advisor():
    from src.advisor.context import verified_context, monitoring_context
    from src.advisor.service import advisor_health, rebuild_index, stream_advisor, ask_advisor, cache_stats, clear_cache
    from src.advisor import rag

    page_title("AI 风控顾问", "本地模型 · 知识库检索 · 引用溯源 · 数据不出本机")
    health = advisor_health()
    state = lambda ok: "在线" if ok else "未就绪"
    kpi_row([
        ("本地模型服务", state(health["online"]), "", "" if health["online"] else "orange", rag.CHAT_MODEL),
        ("对话模型", state(health["chat_model"]), "", "" if health["chat_model"] else "orange", ""),
        ("向量模型", state(health["embed_model"]), "", "" if health["embed_model"] else "orange", ""),
        ("知识库索引", "需更新" if health["stale"] else "最新", "", "orange" if health["stale"] else "", f"{len(health['manifest'].get('files', {}))} 个文件"),
    ])
    if not health["online"]:
        st.warning(f"本机模型服务未连接（{rag.OLLAMA_BASE}）：请先在本机运行 ollama serve；规则预警、看板和导出不受影响。")
    elif not (health["chat_model"] and health["embed_model"]):
        missing = [m for m, ok in [(rag.CHAT_MODEL, health["chat_model"]), (rag.EMBED_MODEL, health["embed_model"])] if not ok]
        st.warning("本机未安装模型：" + "、".join(missing) + "（ollama pull / ollama create 安装后刷新页面）")
    if health["stale"]:
        st.warning("知识库未构建或已过期")
        if st.button("重建知识库"):
            try:
                with st.status("构建本地知识库"):
                    rebuild_index()
                st.rerun()
            except Exception as exc:
                st.error(f"本地索引构建失败：{exc}")
    with st.expander("管理员：Skill 与知识文件"):
        st.json(health["manifest"], expanded=False)
        st.json(rag.load_skills()[1])
        st.write(sorted(health["manifest"].get("files", {})))
        stats = cache_stats()
        st.caption(f"本地答案缓存：{stats['entries']} 条，累计命中 {stats['hits']} 次（知识库、Skill、模型或系统数据变化后自动失效）")
        if st.button("清空答案缓存"):
            clear_cache()
            st.rerun()
    df, source_label = get_usable_data()
    if df.empty:
        st.info("请选择数据源")
        return
    alerts = df[df["预警等级"].isin(["red", "orange", "yellow"])]
    if alerts.empty:
        st.success("当前没有预警记录")
        return
    idx = st.selectbox(
        "选择一条规则预警",
        range(len(alerts)),
        format_func=lambda i: f"{alerts.iloc[i]['机构']} | {alerts.iloc[i]['车型']}",
    )
    import re
    from src.advisor.cache import data_fingerprint
    from src.advisor.archive import ExplanationArchive
    from src.advisor.service import source_title, readable_excerpt
    from src.alerts.lifecycle import AlertLifecycle
    row = alerts.iloc[idx].to_dict()
    context = verified_context(row, configured_thresholds(), monitoring_context(df, row), source_label)
    show_dataframe(pd.DataFrame(context.items(), columns=["系统依据", "值"]), hide_index=True)
    case_ref = f"{row.get('机构')}/{row.get('车型')}/{row.get('触发规则') or row.get('预警等级')}"
    ref = f"{case_ref}/{row.get('统计日期', row.get('期间', '未标注期间'))}/{source_label}"
    fingerprint = data_fingerprint(context)
    archive = ExplanationArchive()
    clean = lambda value: re.sub(r"\[(K\d+|系统查表|系统)\]", "", str(value))

    def show_meta(meta):
        if meta.get("error"):
            st.warning("本次模型调用未完成。")
        else:
            status = meta.get("citation_status", "未标注来源")
            st.info(f"溯源校验：{status}")
        if meta.get("index_warning"):
            st.caption(meta["index_warning"])
        with st.expander("引用的知识片段"):
            for hit in meta.get("hits", []):
                st.markdown(f"**{source_title(hit['source'])}（{hit.get('cite','')}）**")
                st.markdown(readable_excerpt(hit["text"]))
        if meta.get("lookup"):
            with st.expander("系统查表结果"):
                for fact in meta["lookup"]:
                    st.write(f"{fact['label']}：{fact['value']}（系统查表）")
        if meta.get("untraced_numbers") or meta.get("lookup_mismatch"):
            st.warning("有数字未通过校验，请以系统结果为准")
        timing = meta.get("timing", {})
        label = "缓存命中" if meta.get("cached") else f"首字 {timing.get('ttft_s', '-')} 秒"
        st.caption(f"用时：{timing.get('total_s', '-')} 秒（{label}）")

    if st.button("生成预警解读"):
        with st.spinner("正在生成规则证据解读…"):
            result = ask_advisor("请解释这条预警的原因并给出核查建议", context, json_mode=True, frame=df)
        if result.get("error"):
            st.error(result["error"])
        else:
            archive.save(ref, fingerprint, result)
            lifecycle = AlertLifecycle()
            for case in lifecycle.list_cases():
                if case.get("alert_ref") == case_ref and case["status"] not in ("已关闭", "已作废"):
                    lifecycle.append_note(case["id"], f"AI 解读已归档（{fingerprint}），请在顾问页查看。")
        show_meta(result)
    records = archive.list(ref)
    if records:
        selected = st.selectbox("历史解读", range(len(records)), format_func=lambda i: records[i][0] + ("（当前数据）" if records[i][0] == fingerprint else "（历史数据）"))
        result = records[selected][2]
        data = result["json"]
        st.markdown("**结论**")
        st.markdown(clean(data["answer"]))
        lines = [clean(data["answer"])]
        for label, field in (("依据","evidence"),("建议","suggestions"),("待核查","uncertainty")):
            st.markdown("**" + label + "**")
            lines.append("## " + label)
            for value in data[field]:
                line = value["claim"] + "（来源：" + value["source"] + "）" if isinstance(value, dict) else clean(value)
                st.markdown("- " + line)
                lines.append("- " + line)
        show_meta(result)
        st.download_button("导出解读", "\n".join(lines), "预警解读.md", "text/markdown")

    key = f"advisor_history_{fingerprint}"
    history = st.session_state.setdefault(key, [])
    if st.button("清空当前对话"):
        history.clear()
    for message in history:
        with st.chat_message(message["role"]):
            st.markdown(clean(message["content"]))
    question = st.chat_input("输入你的问题……")
    if question:
        with st.chat_message("user"):
            st.write(question)
        with st.chat_message("assistant"):
            with st.spinner("正在核对系统数据及本地业务知识…"):
                result = ask_advisor(question, context, history=history, frame=df, use_cache=not history)
            answer = result.get("error") or result.get("raw", "")
            st.markdown(clean(answer))
            show_meta(result)
        if not result.get("error"):
            history.extend([{"role": "user", "content": question}, {"role": "assistant", "content": answer}])


# 页面：处置跟踪
def render_cases_page():
    df, _ = get_usable_data()
    alerts = df[df["预警等级"].isin(["red", "orange", "yellow"])] if not df.empty else None
    render_cases(alerts)


# 页面：系统设置
def render_settings():
    page_title("系统设置", "版本信息 · 数据源登记 · 指标口径 · 通知配置")
    from src.notification.email_sender import is_smtp_available
    t = configured_thresholds()
    kpi_row([
        ("内部版本", theme.VERSION, "", "slate", "本地部署"),
        ("预警阈值", f"{t['yellow']:g} / {t['orange']:g} / {t['red']:g}", "%", "", "黄 / 橙 / 红，侧栏可调整"),
        ("邮件服务", "已配置" if is_smtp_available() else "未配置", "", "" if is_smtp_available() else "orange", "未配置时按模拟方式记录"),
    ])
    section("数据源登记")
    show_dataframe(pd.DataFrame([
        {"数据源": SOURCE_OFFICIAL, "文件": "data/official/brvehins_2011.xlsx", "发布机构": OFFICIAL_SOURCE, "用途": "默认明细监测（州 × 车型）"},
        {"数据源": "中国行业监测视图", "文件": "data/official/china/*.csv", "发布机构": CHINA_SOURCE, "用途": "行业对标（宏观与基准）"},
        {"数据源": SOURCE_UPLOAD, "文件": "侧栏上传 Excel / CSV", "发布机构": "机构内部报表", "用途": "机构 × 车型监测"},
    ]), hide_index=True, use_container_width=True)
    st.caption("每份数据的字段、许可与缺口见 docs/data_sources.md。")
    section("指标口径与预警规则")
    show_dataframe(metric_explanations(), hide_index=True, use_container_width=True)


# 主路由
PAGE_MAP = {
    "监测总览": render_home,
    "预警中心": render_alert_center,
    "归因分析": render_attribution,
    "数据质量": render_quality_page,
    "处置跟踪": render_cases_page,
    "预警通知": render_notification_center,
    "行业对标": render_industry,
    "AI 风控顾问": render_ai_advisor,
    "系统设置": render_settings,
}

if data_source == SOURCE_CHINA or page == "行业对标":
    theme.topbar("中国行业监测视图", "2020 – 2026.9", "国家统计局 / 金融监管总局 / 中国精算师协会")
elif data_source == SOURCE_UPLOAD:
    theme.topbar("机构上传数据", uploaded_file.name if uploaded_file else "待上传", "机构内部报表（本机处理，不出本机）")
else:
    theme.topbar("车险经营监测数据集", "2011 年度", "SUSEP AUTOSEG 公开统计 · CASdatasets")

DETAIL_PAGES = {"监测总览", "预警中心", "归因分析", "预警通知", "AI 风控顾问"}
if data_source == SOURCE_CHINA and page in DETAIL_PAGES:
    note("当前数据来源为“中国行业监测视图”，只含省级与全国公开统计，不含机构 × 车型明细，已切换为行业对标视图。"
         "如需查看明细预警，请在侧栏选择“车险经营监测数据集（SUSEP 2011）”或“上传机构数据”。")
    render_fn = render_industry
else:
    render_fn = PAGE_MAP.get(page)
# 后台预热本地 AI 顾问（每个进程一次；模型常驻，首问不再等加载）
try:
    from src.advisor.service import start_warmup

    if page == "AI 风控顾问":
        start_warmup()
except Exception:
    pass

if render_fn:
    render_fn()

if data_source == SOURCE_CHINA or page == "行业对标":
    theme.footer(CHINA_SOURCE, CHINA_SCOPE)
elif data_source == SOURCE_UPLOAD:
    theme.footer("机构上传报表", "以报表表头标注的单位与期间为准；合计行不参与预警判级与 DQ001 求和。")
else:
    theme.footer(OFFICIAL_SOURCE, OFFICIAL_SCOPE)
