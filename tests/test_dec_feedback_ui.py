"""2026-12 反馈专项回归：导航更名与旧路由兼容、上传契约摘要、预警中心异常合并与趋势示意、邮件样式预览、跟踪节点记录。

全部使用模拟运行；不发送任何邮件，不改动原始数据文件。
"""
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest
from streamlit.runtime.uploaded_file_manager import UploadedFile, UploadedFileRec
from streamlit.proto.Common_pb2 import FileURLs

from src.alerts.lifecycle import AlertLifecycle
from src.dashboard import cases_panel
from src.dashboard.nav_compat import LEGACY_PAGE_ALIASES, NAV_PAGES, nav_index, resolve_page
from src.monitoring.anomaly import deviation_signals

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "src/dashboard/streamlit_app.py"

PASS_CSV = "机构,车型,签单保费_万元,预期赔付率,成本率1\n湖北,家用车,100,60,25\n湖北,企业车,50,55,30\n"
FAIL_CSV = "机构,车型,签单保费_万元,预期赔付率,成本率1\n湖北,家用车,100,60,25\n湖北,企业车,50,-5,30\n"


def _uploaded(content, name="org.csv"):
    rec = UploadedFileRec("file-1", name, "text/csv", content.encode("utf-8"))
    return UploadedFile(rec, FileURLs())


def _texts(app):
    out = []
    for kind in ("markdown", "caption", "info", "warning", "success", "error", "subheader", "header", "title"):
        out += [str(e.value) for e in app.get(kind)]
    return out


# ---- 导航更名与旧路由兼容 ----

def test_legacy_page_names_resolve_to_new_pages():
    assert "批量预警通知" in NAV_PAGES and "重点事项跟踪" in NAV_PAGES
    assert "预警通知" not in NAV_PAGES and "处置跟踪" not in NAV_PAGES
    assert resolve_page("预警通知") == "批量预警通知"
    assert resolve_page("处置跟踪") == "重点事项跟踪"
    assert resolve_page("监测总览") == "监测总览"
    assert nav_index("处置跟踪") == NAV_PAGES.index("重点事项跟踪")
    assert nav_index("不存在的页", default=0) == 0
    assert set(LEGACY_PAGE_ALIASES.values()) <= set(NAV_PAGES)


def test_navigation_uses_new_names_and_legacy_session_routes():
    app = AppTest.from_file(APP, default_timeout=180)
    app.session_state["nav_page"] = "处置跟踪"
    app.run()
    assert not app.exception
    # 旧路由名进入会话后被重映射为新页面，页面正常渲染。
    assert app.sidebar.radio[0].value == "重点事项跟踪"
    assert list(app.sidebar.radio[0].options) == NAV_PAGES
    assert any("重点事项跟踪" in m.value for m in app.markdown)
    # 查询参数兼容入口存在于导航代码中（AppTest 无法直接注入 query params，这里验证接线）。
    source = APP.read_text(encoding="utf-8")
    assert 'st.query_params.get("page")' in source
    assert "PAGE_MAP.update({legacy: PAGE_MAP[renamed] for legacy, renamed in LEGACY_PAGE_ALIASES.items()})" in source


def test_notification_page_title_renamed():
    app = AppTest.from_file(APP, default_timeout=180).run()
    app.sidebar.radio[0].set_value("批量预警通知").run()
    assert not app.exception
    joined = "\n".join(_texts(app))
    assert "批量预警通知" in joined
    assert "发送通知请前往" not in joined  # 预警中心提示语在别的页；本页不出现跳转残留


# ---- 上传页底部契约摘要 ----

def test_upload_contract_pass_shows_small_text_only():
    with patch("streamlit.delta_generator.DeltaGenerator.file_uploader", return_value=_uploaded(PASS_CSV)):
        app = AppTest.from_file(APP, default_timeout=180).run()
        app.sidebar.radio[1].set_value("上传机构数据").run()
        assert not app.exception
        captions = [c.value for c in app.sidebar.caption]
        assert any("上传数据契约：通过" in c for c in captions)
        assert not any("上传数据契约" in w.value for w in app.sidebar.warning)
        assert not any(e.label == "展开异常详情" for e in app.sidebar.expander)
        assert not any("上传数据契约" in s.value for s in app.sidebar.success)


def test_upload_contract_failure_summary_expandable_without_bypassing_block():
    with patch("streamlit.delta_generator.DeltaGenerator.file_uploader", return_value=_uploaded(FAIL_CSV)):
        app = AppTest.from_file(APP, default_timeout=180).run()
        app.sidebar.radio[1].set_value("上传机构数据").run()
        assert not app.exception
        warnings = [w.value for w in app.sidebar.warning]
        flagged = [w for w in warnings if "上传数据契约：待核查｜" in w]
        assert flagged, warnings
        # 摘要只有一句（异常项本身），完整详情折叠在“展开异常详情”里。
        assert len(flagged[0].split("｜")[1]) <= 60
        assert any(e.label == "展开异常详情" for e in app.sidebar.expander)
        assert any("不能小于0" in m.value for m in app.markdown)
        # 不绕过阻断：契约未通过仍持续警示（无“通过”小字），也不冒充校验成功。
        assert not any("上传数据契约：通过" in c.value for c in app.sidebar.caption)
        assert not any("上传数据契约" in s.value for s in app.sidebar.success)


def test_upload_read_error_still_blocks_analysis():
    broken = _uploaded("", "broken.csv")
    with patch("streamlit.delta_generator.DeltaGenerator.file_uploader", return_value=broken):
        app = AppTest.from_file(APP, default_timeout=180).run()
        app.sidebar.radio[1].set_value("上传机构数据").run()
        assert not app.exception
        # 读取失败仍走阻断路径：侧栏给出可读错误、主区维持无数据提示，而不是静默放行。
        assert any("无法读取文件" in e.value for e in app.sidebar.error)
        assert any("请在侧栏上传机构报表" in i.value for i in app.info)


# ---- 预警中心：合并异常视图、潜在风险口径、折叠全量与趋势示意 ----

def test_deviation_signals_signed_value_unit_and_baseline():
    frame = pd.DataFrame([
        {"机构": f"甲{i}", "车型": "A", "预期成本率": v, "预警等级": lvl}
        for i, (v, lvl) in enumerate(zip([80, 82, 79, 81, 80, 83, 120], ["normal"] * 6 + ["normal"]))
    ])
    out = deviation_signals(frame)
    assert list(out.columns) >= ["机构", "车型", "预警等级", "偏离方向", "偏离值（个百分点）", "偏离单位", "比较基准", "偏离强度（σ）"]
    outlier = out[out["机构"] == "甲6"].iloc[0]
    assert outlier["偏离方向"] == "偏高"
    assert outlier["偏离值（个百分点）"].startswith("+")
    assert outlier["偏离单位"] == "个百分点"
    assert "均值" in outlier["比较基准"] and "%" in outlier["比较基准"]
    assert outlier["偏离强度（σ）"] >= 2
    below = deviation_signals(pd.DataFrame([
        {"机构": "乙1", "车型": "A", "预期成本率": 80, "预警等级": "normal"},
        {"机构": "乙2", "车型": "A", "预期成本率": 82, "预警等级": "normal"},
        {"机构": "乙3", "车型": "A", "预期成本率": 79, "预警等级": "normal"},
        {"机构": "乙4", "车型": "A", "预期成本率": 81, "预警等级": "normal"},
        {"机构": "乙5", "车型": "A", "预期成本率": 80, "预警等级": "normal"},
        {"机构": "乙6", "车型": "A", "预期成本率": 83, "预警等级": "normal"},
        {"机构": "乙7", "车型": "A", "预期成本率": 40, "预警等级": "normal"},
    ]))
    low = below[below["机构"] == "乙7"].iloc[0]
    assert low["偏离方向"] == "偏低" and low["偏离值（个百分点）"].startswith("-")


def test_alert_center_merges_anomalies_separates_potential_and_marks_sketch():
    app = AppTest.from_file(APP, default_timeout=180).run()
    app.sidebar.radio[0].set_value("预警中心").run()
    assert not app.exception
    tab_labels = [t.label for t in app.get("tab")]
    assert tab_labels[0] == "异常总览"
    joined = "\n".join(_texts(app))
    assert "已出现异常（规则预警已触发，默认合并展示）" in joined
    assert "潜在风险需关注（预警等级为正常、未触发规则但偏离基准）" in joined
    assert "趋势示意（非实际数据）" in joined
    assert "仅示意趋势形态" in joined  # 明确标注非真实数据
    assert any("正常记录全量" in e.label and "默认折叠" in e.label for e in app.expander)
    potential = [d.value for d in app.dataframe
                 if {"偏离值（个百分点）", "预警等级"} <= set(getattr(d.value, "columns", []))]
    for table in potential:
        # 仅正常记录纳入潜在风险；已触警条目不重复出现。
        assert set(table["预警等级"]) <= {"normal"}
        if not table.empty:
            assert table["偏离值（个百分点）"].str.match(r"^[+-]\d+(\.\d+)?$").all()
            assert (table["偏离单位"] == "个百分点").all()
            assert table["比较基准"].str.contains("均值").all()
    # 预警中心不再有批量发送控件（合并的是异常视图，不是发送入口）。
    assert not any(b.label == "发送所选预警通知" for b in app.button)


# ---- 通知：可视化邮件样式预览，不发信 ----

def test_email_style_preview_renders_without_sending():
    from src.notification import email_sender
    email_sender.clear_send_history()
    sentinel = AssertionError("测试期间禁止发送任何邮件")
    with patch("src.notification.email_sender.send_email", side_effect=sentinel), \
            patch("src.notification.batch.send_email", side_effect=sentinel):
        app = AppTest.from_file(APP, default_timeout=180).run()
        app.sidebar.radio[0].set_value("批量预警通知").run()
        next(b for b in app.button if b.label == "查看收件人清单").click().run()
        assert not app.exception
        assert any("邮件样式预览" in e.label for e in app.expander)
        joined = "\n".join(_texts(app))
        for token in ("发件人", "收件人", "抄送", "主题", "不会发送任何邮件"):
            assert token in joined
        assert not email_sender.get_send_history()  # 仅预览，未触发投递
        email_sender.clear_send_history()


# ---- 重点事项跟踪：节点记录人 · 时间 · 状态 ----

def test_tracking_nodes_record_owner_time_status(tmp_path):
    life = AlertLifecycle(tmp_path / "cases.db")
    ident = life.create("张经理", 100, now=1000)
    first = life.get(ident)["records"][0]
    assert {"status", "at", "owner", "note"} <= set(first)
    assert first["owner"] == "张经理" and first["status"] == "新建" and first["at"] == 1000
    life.transition(ident, "已确认", "已核实数据口径", now=2000)
    rows = cases_panel._track_rows(life.get(ident)["records"])
    assert list(rows.columns) == ["状态", "时间", "记录人", "记录"]
    assert rows.iloc[0]["记录人"] == "张经理" and rows.iloc[1]["记录人"] == "张经理"
    assert rows.iloc[0]["状态"] == "新建" and rows.iloc[1]["状态"] == "已确认"
    assert rows["时间"].str.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$").all()
    # 历史遗留记录缺记录人时显示“—”，不回填伪造。
    legacy = cases_panel._track_rows([{"status": "新建", "at": 1000, "note": "创建"}])
    assert legacy.iloc[0]["记录人"] == "—"
