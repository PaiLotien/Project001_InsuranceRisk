import json

import streamlit as st

from src.advisor.v2 import ask, limits_for
from src.advisor.v2_tools import LEVEL, Report, PERIOD, Stop


def render_v2(frame, source):
    st.subheader("AI 风控顾问")
    if frame.empty or not {"机构", "车型", "预警等级"} <= set(frame):
        st.info("请先加载含机构和车型的监测报表。")
        return
    report = Report(frame, source)
    df = report.df
    if df.empty:
        st.info("未找到可查询的监测明细。")
        return

    def label(i):
        row = df.loc[i]
        return " · ".join([str(row[c]) for c in ("机构", "车型", *PERIOD) if c in row]
                          + [LEVEL.get(row["预警等级"], "未知"), f"#{i+1}"])

    choices = report.alerts + df.index.difference(report.alerts).tolist()
    index = st.selectbox("当前监测记录", choices, format_func=label, key="case_"+report.version)
    semantic = st.checkbox("启用本机模型逐条复核语义", key="v2_semantic")
    st.caption(f"{source} · 单条分析使用所选记录，汇总统计使用同期全表。")
    history = st.session_state.setdefault("v2_history", {})
    try:
        limits = limits_for(report, df.loc[index])
    except Stop as exc:
        st.error(str(exc))
        return
    key = (report.version, index, str(limits), semantic)
    thread = history.setdefault(key, [])
    shortcuts = ["这条预警为什么触发？", "全辖有多少条预警？", "同车型成本率差多少？",
                 "费用率是什么？", "本地区赔付率三要素分解", "下一步处置建议是什么？"]
    cols = st.columns(3)
    question = st.chat_input("询问预警、指标、归因或处置建议", key="v2_input")
    for i, title in enumerate(shortcuts):
        if cols[i%3].button(title, key=f"v2_short_{i}", use_container_width=True):
            question = title
    if question:
        with st.spinner("正在复算并核对证据"):
            thread.append((question, ask(report, index, question, semantic=semantic)))
            del thread[:-10]
    if not thread:
        return
    if st.button("清除本条问答"):
        thread.clear()
        st.rerun()
    for q, answer in reversed(thread):
        with st.chat_message("user"):
            st.text(q)
        with st.chat_message("assistant"):
            st.caption(f"{answer['status']} · {answer.get('scope', '')} · {answer['ms']} 毫秒")
            if answer.get("message"):
                st.info(answer["message"])
            if isinstance(answer["review"], str) and semantic and answer["claims"]:
                st.warning(answer["review"])
            for claim in answer["claims"]:
                refs = "、".join(ref.split("-")[-1] for ref in claim["refs"])
                st.text(f"{claim['text']}  [{refs}]")
            if answer["evidence"]:
                with st.expander("查看证据与核验记录"):
                    st.caption("查询编号 "+answer["trace"]+" · 数据版本 "+answer["version"])
                    for ref, fact in answer["evidence"].items():
                        st.text(f"{ref.split('-')[-1]} · {fact['label']}：{fact['value']}{fact['unit']}\n来源：{fact['source']}")
                    st.download_button("下载核验记录", json.dumps(answer, ensure_ascii=False, indent=2),
                                       "核验记录.json", "application/json", key=answer["trace"])
