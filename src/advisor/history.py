"""会话级对话历史：支持会话内回溯，并按“数据源 × 预警记录”隔离。

- 线程键 = 数据来源标识 + 预警标识（机构/车型/触发规则），切换数据源或预警互不串台；
- threads() 返回本会话全部对话的索引（含数据源、预警、轮数、时间），供页面回溯查看；
- record_answer 可为每条回答附带轻量溯源摘要（引用状态、缓存命中、知识出处），
  回溯时不用重新调用模型；
- 仅存本机进程内存（本地部署看板），不落盘、不联网；reset() 供测试隔离使用。

与 ExplanationArchive 的分工：Archive 跨会话持久化“预警解读”正式结果；本模块覆盖
会话内的自由问答回溯（含追问上下文），两者互不替代。
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict

MAX_THREADS = 50        # 超过后淘汰最久未更新的线程
MAX_MESSAGES = 200      # 单线程保留的最大消息条数（超出截断最早的）

_LOCK = threading.Lock()
_THREADS: "OrderedDict[str, dict]" = OrderedDict()


def thread_key(source_label: str = "", case_ref: str = "") -> str:
    """构造隔离键：数据源与预警记录任一不同即不同线程。"""
    return f"{source_label or '未选数据源'}｜{case_ref or '通用提问'}"


def open_thread(key: str, *, source_label: str = "", case_ref: str = "") -> list:
    """返回该线程的可变消息列表（[{"role","content"}, ...]），可直接作为 ask_advisor 的 history。

    第一次访问时登记线程元数据；页面 history.append / extend 会自然进入回溯索引。
    """
    with _LOCK:
        record = _THREADS.get(key)
        if record is None:
            if len(_THREADS) >= MAX_THREADS:
                _THREADS.popitem(last=False)
            record = _THREADS[key] = {
                "key": key, "source_label": source_label, "case_ref": case_ref,
                "messages": [], "created": time.time(), "updated": time.time(),
            }
        else:
            record["updated"] = time.time()
            if source_label:
                record["source_label"] = source_label
            if case_ref:
                record["case_ref"] = case_ref
        messages = record["messages"]
        if len(messages) > MAX_MESSAGES:
            del messages[: len(messages) - MAX_MESSAGES]
        return messages


def messages(key: str) -> list:
    """只读获取线程消息；不存在返回空列表（不创建）。"""
    with _LOCK:
        record = _THREADS.get(key)
        return list(record["messages"]) if record else []


def summarize(meta: dict | None) -> dict:
    """把一次回答的 meta 压缩成可回溯的小摘要（只留标量与知识出处，不复制全文）。"""
    if not meta:
        return {}
    timing = meta.get("timing") or {}
    return {
        "citation_status": meta.get("citation_status", ""),
        "cached": bool(meta.get("cached")),
        "total_s": timing.get("total_s"),
        "error": meta.get("error", ""),
        "index_warning": meta.get("index_warning", ""),
        "sources": [f"{h.get('cite', '')}:{h.get('source', '')}" for h in meta.get("hits", [])],
    }


def record_answer(key: str, question: str, answer: str, *, source_label: str = "",
                  case_ref: str = "", meta: dict | None = None) -> dict:
    """记录一轮“提问 → 回答”（含非聊天入口，如预警解读按钮），附溯源摘要。"""
    open_thread(key, source_label=source_label, case_ref=case_ref).extend(
        [{"role": "user", "content": question}, {"role": "assistant", "content": answer}]
    )
    summary = summarize(meta)
    with _LOCK:
        record = _THREADS.get(key)
        if record is not None:
            record["updated"] = time.time()
            if summary:
                record.setdefault("turns", []).append({"question": question, "summary": summary})
                del record["turns"][: max(0, len(record["turns"]) - MAX_MESSAGES // 2)]
    return summary


def threads() -> list[dict]:
    """会话内回溯索引：按最近更新排序，每项含数据源、预警、轮数与时间。"""
    with _LOCK:
        items = []
        for record in _THREADS.values():
            msgs = record["messages"]
            items.append({
                "key": record["key"],
                "source_label": record["source_label"],
                "case_ref": record["case_ref"],
                "turns": sum(1 for m in msgs if m.get("role") == "user"),
                "created": record["created"],
                "updated": record["updated"],
                "summaries": [t["summary"] for t in record.get("turns", [])][-3:],
            })
    return sorted(items, key=lambda x: x["updated"], reverse=True)


def clear(key: str | None = None) -> int:
    """删除指定线程或全部线程，返回删除数量。"""
    with _LOCK:
        if key is None:
            n = len(_THREADS)
            _THREADS.clear()
            return n
        return 1 if _THREADS.pop(key, None) is not None else 0


def reset() -> None:
    """清空全部状态（测试用）。"""
    clear()
