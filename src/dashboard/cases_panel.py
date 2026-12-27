"""处置跟踪：预警处置单状态机（新建→已确认→处置中→已关闭）、责任人、时限与超时升级。"""

import time
from datetime import datetime

import pandas as pd
import streamlit as st

from src.alerts.lifecycle import STATES, TERMINAL, AlertLifecycle
from src.dashboard.theme import kpi_row, note, page_title, section
from src.dashboard.export import present_frame


def _fmt(ts):
    return datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M")


def _track_rows(records):
    """跟踪节点统一列：状态、时间、记录人、记录；历史缺字段显示“—”。"""
    return pd.DataFrame([
        {"状态": r.get("status", ""), "时间": _fmt(r["at"]), "记录人": r.get("owner") or "—", "记录": r.get("note", "")}
        for r in records
    ])


def open_case_count():
    try:
        return sum(1 for c in AlertLifecycle().list_cases() if c["status"] not in TERMINAL)
    except Exception:
        return 0


def render_cases(alert_df=None):
    page_title("重点事项跟踪", "预警处置闭环 · 责任到人 · 超时升级")
    lifecycle = AlertLifecycle()
    lifecycle.check_and_notify()
    cases = lifecycle.list_cases()
    now = time.time()
    open_cases = [c for c in cases if c["status"] not in TERMINAL]
    overdue = [c for c in open_cases if c["deadline"] < now]
    kpi_row([
        ("处置单总数", len(cases), "件", "slate", ""),
        ("未结案（含处置中）", len(open_cases), "件", "orange" if open_cases else "", "新建、已确认、处置中"),
        ("已超时", len(overdue), "件", "red" if overdue else "", "超过处置时限且未关闭"),
        ("关闭 / 作废", len(cases) - len(open_cases), "件", "", ""),
    ])

    left, right = st.columns([3, 2])
    with left:
        section("处置单列表")
        if cases:
            table = pd.DataFrame([{
                "处置单号": c["id"][:8],
                "关联预警": c.get("alert_ref", ""),
                "责任人": c["owner"],
                "状态": c["status"],
                "处置时限": _fmt(c["deadline"]),
                "是否超时": "是" if c["status"] not in TERMINAL and c["deadline"] < now else "否",
                "已升级": "是" if c["escalated"] else "否",
                "最近记录": c["records"][-1].get("note", "") if c["records"] else "",
            } for c in cases])
            status_filter = st.multiselect("按状态筛选", sorted(table["状态"].unique()))
            owner_filter = st.text_input("按责任人或预警关键词筛选")
            if status_filter:
                table = table[table["状态"].isin(status_filter)]
            if owner_filter:
                table = table[table["责任人"].str.contains(owner_filter, regex=False) | table["关联预警"].str.contains(owner_filter, regex=False)]
            limit = st.selectbox("每页条数",[20,50,100])
            page_count = max(1,(len(table)+limit-1)//limit)
            page_no = st.number_input("页码",1,page_count,1)
            st.dataframe(present_frame(table.iloc[(page_no-1)*limit:page_no*limit]), hide_index=True, use_container_width=True, height=360)
            st.download_button("导出处置单", table.to_csv(index=False).encode("utf-8-sig"), "处置跟踪.csv", "text/csv")
        else:
            st.info("暂无处置单。可在右侧根据预警新建。")
    with right:
        section("新建处置单")
        options = []
        if alert_df is not None and not alert_df.empty:
            options = [f"{r['机构']}/{r['车型']}/{r.get('触发规则', '') or r.get('预警等级', '')}" for _, r in alert_df.iterrows()]
        alert_ref = st.selectbox("关联预警", options, key="case_alert_ref") if options else st.text_input("关联预警（机构/车型/规则）", key="case_alert_ref_text")
        owner = st.text_input("责任人", key="case_owner")
        hours = st.number_input("处置时限（小时）", min_value=1, value=24, key="case_hours")
        supervisor = st.text_input("超时升级上级邮箱（选填）",key="case_supervisor")
        auto_notice = st.checkbox("确认上述邮箱，并在超时后自动通知",key="case_auto_notice")
        if st.button("新建处置单", type="primary", key="case_create"):
            try:
                ident = lifecycle.create(owner, time.time() + hours * 3600, alert_ref=alert_ref or "", supervisor_email=supervisor, auto_escalation=auto_notice)
                st.success(f"已新建处置单 {ident[:8]}")
                st.rerun()
            except ValueError as exc:
                st.error(str(exc))

    section("状态流转")
    if open_cases:
        labels = {c["id"]: f"{c['id'][:8]} · {c.get('alert_ref', '')} · {c['status']}" for c in open_cases}
        ident = st.selectbox("选择处置单", list(labels), format_func=labels.get, key="case_select")
        current = next(c for c in open_cases if c["id"] == ident)
        nxt = STATES[STATES.index(current["status"]) + 1]
        c1, c2 = st.columns([3, 1])
        record = c1.text_input(f"处置记录（流转至“{nxt}”）", key="case_note")
        c2.write("")
        if c2.button(f"流转至{nxt}", key="case_transition"):
            try:
                lifecycle.transition(ident, nxt, record)
                st.rerun()
            except (ValueError, KeyError) as exc:
                st.error(str(exc))
        with st.expander("补充记录、改派、改期、回退或作废"):
            change = st.selectbox("操作", ["追加记录","改派","改期","回退","作废"], key="case_change")
            reason = st.text_input("变更原因或处置结论", key="case_reason")
            new_owner = st.text_input("新责任人", current["owner"], key="case_new_owner") if change=="改派" else None
            hours = st.number_input("新的剩余时限（小时）", min_value=1, value=24, key="case_new_hours") if change=="改期" else None
            confirmed = st.checkbox("确认本次变更", key="case_change_confirm")
            if st.button("保存变更", disabled=not confirmed):
                try:
                    lifecycle.revise(ident,reason,owner=new_owner,deadline=time.time()+hours*3600 if hours else None,
                                     rollback=change=="回退",void=change=="作废")
                    st.rerun()
                except (ValueError,KeyError) as exc:
                    st.error(str(exc))
        with st.expander("处置轨迹（节点记录人 · 时间 · 状态）"):
            st.dataframe(present_frame(_track_rows(current["records"])), hide_index=True, use_container_width=True)
            st.caption("每个跟踪节点固定记录记录人、时间与当前状态；更早的历史记录缺少记录人字段时显示“—”，不回填。")
    else:
        st.caption("当前没有未关闭的处置单。")
    closed = [c for c in cases if c["status"] in TERMINAL]
    if closed:
        with st.expander("已结案历史"):
            labels = {c["id"]:f"{c['id'][:8]} · {c['status']} · {c.get('alert_ref','')}" for c in closed}
            chosen = st.selectbox("历史处置单",list(labels),format_func=labels.get)
            st.dataframe(present_frame(_track_rows(lifecycle.get(chosen)["records"])), hide_index=True)
    @st.fragment(run_every="60s")
    def monitor():
        count = lifecycle.check_and_notify()
        st.caption(f"处置时限自动检查中（每分钟，当前新增升级 {count} 件）；关闭应用后不会继续运行。")
    monitor()
    if st.button("检查超时并升级", key="case_escalate"):
        st.success(f"本次升级 {lifecycle.check_and_notify()} 件")
    notices = lifecycle.escalation_notices()
    if notices:
        section("超时升级通知待办")
        st.dataframe(present_frame(pd.DataFrame(notices).assign(at=lambda x:x["at"].map(_fmt)).rename(columns={"case_id":"处置单号","at":"升级时间","recipient":"上级收件人","status":"通知状态"})), hide_index=True)
        pending=[n for n in notices if n["status"]=="待核对上级收件人"]
        if pending:
            chosen=st.selectbox("选择待确认升级通知",range(len(pending)),format_func=lambda i:pending[i]["case_id"][:8])
            entry=pending[chosen]
            address=st.text_input("上级收件邮箱",entry["recipient"],key="escalation_address")
            confirmed=st.checkbox("已核对升级通知收件人",key="escalation_confirm")
            if st.button("发送升级通知",disabled=not confirmed):
                try:
                    st.success(lifecycle.send_escalation_notice(entry["case_id"],entry["at"],address,confirmed=True))
                except ValueError as exc:
                    st.error(str(exc))
    note("已配置并确认的上级邮箱可自动通知，未配置邮件服务时为模拟记录；其他通知须人工核对收件人。已关闭或作废的单保留历史。")
