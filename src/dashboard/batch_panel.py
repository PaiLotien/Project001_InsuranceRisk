"""批量通知预览与可中断的任务面板。"""

import os
from html import escape

import pandas as pd
import streamlit as st

from src.notification.batch import BatchJob, batch_signature, prepare_batch, recipient_preview, send_batch_item
from src.dashboard.export import present_frame


def _sender_display():
    """预览头部显示的发件人；未配置 SMTP 时明确标注模拟，不投递。"""
    from src.notification.email_sender import is_smtp_available
    if is_smtp_available():
        name = os.environ.get("SMTP_FROM_NAME", "").strip()
        addr = os.environ.get("SMTP_FROM", "") or os.environ.get("SMTP_USER", "")
        return f"{name} <{addr}>" if name and addr else (addr or "已配置 SMTP 的发件账号")
    return "IRDS 车险智能风控平台 <irds@local>（模拟发件人，不投递）"


@st.fragment(run_every="1s")
def render_batch_status():
    job = st.session_state.get("notification_job")
    if job is None:
        return
    state = job.snapshot()
    completed = len(state["结果"])
    st.progress(completed / max(1, state["总数"]), text=f"{state['状态']}：已处理 {completed}/{state['总数']}")
    left, middle, right = st.columns(3)
    if left.button("暂停发送", disabled=state["状态"] != "运行中", key="pause_notification"):
        job.pause()
        st.rerun(scope="fragment")
    if middle.button("继续发送", disabled=state["状态"] != "已暂停", key="resume_notification"):
        job.resume()
        st.rerun(scope="fragment")
    if right.button("终止发送", disabled=state["状态"] in ("已完成", "已终止"), key="stop_notification"):
        job.cancel()
        st.rerun(scope="fragment")
    st.caption("暂停和终止作用于尚未开始的邮件；正在提交的一封可能仍会完成，不会自动重试。")
    if state["结果"]:
        st.dataframe(present_frame(pd.DataFrame(state["结果"])), hide_index=True, use_container_width=True)


def render_batch_panel(df, threshold):
    st.subheader("批量预警通知")
    from src.notification.batch import unique_alerts
    from src.notification.email_sender import is_smtp_available
    from src.notification.recipient_mapper import _CONFIG_PATH
    import hashlib
    candidates = unique_alerts(df).reset_index(drop=True)
    choices = list(range(len(candidates)))
    selected = st.multiselect("选择发送范围（单条或多条）", choices, default=choices,
                              format_func=lambda i: f"{candidates.iloc[i]['机构']} | {candidates.iloc[i]['车型']} | {candidates.iloc[i]['预警等级']}", key="notification_selected")
    target = candidates.iloc[selected] if selected else candidates.iloc[:0]
    override = st.text_input("单发收件人（可覆盖默认地址）", disabled=len(selected)!=1, key="notification_override")
    if len(selected)!=1:
        override = ""
    additional_cc = st.text_input("本次追加抄送（逗号或分号分隔）", key="notification_cc")
    st.caption("正式 SMTP 已配置" if is_smtp_available() else "模拟发送：未配置 SMTP，不投递真实邮件。")
    config_version = _CONFIG_PATH.stat().st_mtime_ns
    signature = hashlib.sha256((batch_signature(target, threshold)+override+additional_cc+str(config_version)+str(is_smtp_available())).encode()).hexdigest()
    plan = st.session_state.get("notification_plan")
    if st.button("重新生成清单" if plan else "查看收件人清单", key="preview_recipients", disabled=not selected):
        try:
            with st.spinner("正在生成收件人清单…"):
                items = prepare_batch(target, threshold, to_override=override, additional_cc=additional_cc)
            st.session_state["notification_plan"] = {"signature": signature, "items": items, "used": False}
            st.session_state["notification_confirm"] = False
            plan = st.session_state["notification_plan"]
        except (ValueError, OSError) as exc:
            st.session_state.pop("notification_plan", None)
            plan = None
            st.error(f"收件人清单生成失败：{exc}")
    valid = plan is not None and plan["signature"] == signature and not plan["used"]
    if plan is not None and plan["signature"] == signature:
        preview = recipient_preview(plan["items"])
        recipients = {address for item in plan["items"] for address in [*item["to"], *item["cc"]]}
        branches = {item["record"]["机构"] for item in plan["items"]}
        st.caption(f"本次 {len(preview)} 封通知，覆盖 {len(branches)} 家机构、{len(recipients)} 个收件或抄送地址。合计行不单独发送，每机构车型保留一条；数据变化后须重新准备清单。")
        st.dataframe(present_frame(pd.DataFrame(preview)), hide_index=True, use_container_width=True)
        with st.expander("邮件样式预览（仅核对显示效果，不发送邮件）"):
            from src.notification.batch import build_batch_message
            import streamlit.components.v1 as components
            i = st.selectbox("预览邮件", range(len(plan["items"])),
                             format_func=lambda i: f"{plan['items'][i]['record']['机构']} | {plan['items'][i]['record']['车型']}",
                             key="email_preview_pick")
            item = plan["items"][i]
            subject, body = build_batch_message(item)
            st.markdown(
                '<div style="border:1px solid #dfe5eb;border-bottom:none;border-radius:6px 6px 0 0;'
                'background:#f8fafc;padding:10px 14px;font-size:.82rem;color:#334155;">'
                '<div style="display:grid;grid-template-columns:56px 1fr;gap:3px 10px;">'
                f'<span style="color:#7c8b99;">发件人</span><span>{escape(_sender_display())}</span>'
                f'<span style="color:#7c8b99;">收件人</span><span>{escape("; ".join(item["to"]))}</span>'
                f'<span style="color:#7c8b99;">抄送</span><span>{escape("; ".join(item["cc"]) or "无")}</span>'
                f'<span style="color:#7c8b99;">主题</span><strong>{escape(subject)}</strong>'
                '</div></div>',
                unsafe_allow_html=True,
            )
            components.html(body, height=420, scrolling=True)
            st.caption("以上为邮件样式可视化预览，不会发送任何邮件；正式投递须在下方面板核对收件人并手动点击发送。")
    confirmed = st.checkbox("已核对本次收件人与抄送清单", key="notification_confirm")
    batch_size = st.number_input("每批发送数量", 1, 50, 5, key="notification_batch_size")
    job = st.session_state.get("notification_job")
    running = job is not None and job.snapshot()["状态"] not in ("已完成", "已终止")
    if st.button("发送所选预警通知", type="primary", disabled=not(valid and confirmed) or running):
        job = BatchJob(plan["items"], batch_size, sender=send_batch_item)
        st.session_state["notification_job"] = job
        plan["used"] = True
        job.start()
        st.rerun()
