"""本地检索、流式回答、引用及数字检查的统一入口。"""

import hashlib
import json
import re
import shutil
import time
import streamlit as st
from contextvars import ContextVar

CALL_OPTIONS = ContextVar("advisor_call_options", default={})
from pathlib import Path
import numpy as np
from src.advisor import rag as rc
from src.advisor.cache import AnswerCache, kb_version, make_key, skill_version
from src.advisor.context import hypothesis_context
from src.advisor.lookup import CITE as LOOKUP_CITE, lookup_facts, render_facts

LOOKUP_INSTRUCTION = (
    "【系统查表】以下数值由系统从结构化数据精确查出。涉及这些指标时必须逐字引用对应数值并标注 [系统查表]，"
    "不得改写、换算或推算，也不得用知识库片段里其他年份、地区的数值代替；结果为“未查到”时直接说明数据中没有，不要估算。"
)

JSON_INSTRUCTION = (
    "返回 answer/evidence[{claim,source}]/suggestions/uncertainty/refused，严格遵循 JSON Schema。"
    "answer 一句话结论；evidence 最多 3 条，source 只填 K编号（如 K2）或 系统；suggestions 最多 3 条；"
    "uncertainty 最多 2 条；每条一句话。"
)


@st.cache_resource(show_spinner=False)
def get_index():
    return rc.KnowledgeIndex()


get_index.cache_clear = get_index.clear


def sync_knowledge():
    """仅同步明确批准的业务资料，不递归复制 docs/config。"""
    for name in ("项目文档", "配置规则"):
        dest = rc.KNOWLEDGE_DIR / name
        if dest.is_dir() and not dest.is_symlink():
            shutil.rmtree(dest)
    folder = rc.KNOWLEDGE_DIR / "平台规则"
    folder.mkdir(parents=True, exist_ok=True)
    md = _rules_markdown()
    if md is None:
        raise FileNotFoundError("规则配置 config/alert_rules.yaml 或 config/attribution_rules.yaml 缺失 / 损坏，无法生成系统业务规则")
    (folder / "系统业务规则.md").write_text(md, encoding="utf-8")


_RULES_MEMO: dict[tuple[str, str], str | None] = {}


def _rules_markdown() -> str | None:
    """把两份规则配置渲染成知识库用的“系统业务规则”文本；配置缺失 / 损坏返回 None。

    按规则文件哈希记忆化：健康检查每次页面刷新都会调用，这里避免重复读取和解析 YAML。
    内容只包含会进知识库的字段（规则说明、归因结论与建议），注释、note、source 等
    工程字段的改动不改变渲染结果——健康检查据此区分“真实内容过期”与“假预警”。
    """
    try:
        sig = (rc.file_hash(rc.ROOT / "config/alert_rules.yaml"), rc.file_hash(rc.ROOT / "config/attribution_rules.yaml"))
    except OSError:
        return None
    if sig in _RULES_MEMO:
        return _RULES_MEMO[sig]
    import yaml

    md = None
    try:
        rules = (yaml.safe_load((rc.ROOT / "config/alert_rules.yaml").read_text(encoding="utf-8")) or {}).get("rules", [])
        attr = yaml.safe_load((rc.ROOT / "config/attribution_rules.yaml").read_text(encoding="utf-8")) or {}
        lines = ["# 系统预警规则", "阈值以当前系统计算为准，未确认规则只作参考。"]
        for rule in rules:
            if rule.get("enabled", True):
                lines.append(f"## {rule['id']}\n{rule.get('description', '')}")
        lines.append("# 车型归因规则（候选核查方向，不是因果结论）")
        for vehicle, items in (attr.get("attribution_rules") or {}).items():
            for rule in items:
                lines.append(f"## {vehicle} {rule.get('id', '')}\n{rule.get('conclusion', '')}；核查建议：{'；'.join(rule.get('suggestions', []))}")
        md = "\n\n".join(lines)
    except Exception:  # 配置损坏时返回 None，由健康检查回退到文件哈希比较
        md = None
    if len(_RULES_MEMO) > 32:
        _RULES_MEMO.clear()
    _RULES_MEMO[sig] = md
    return md


def _rule_signature() -> str | None:
    """规则知识内容签名：只随“会进知识库的内容”变化，注释等无关改动不会触发过期预警。"""
    md = _rules_markdown()
    return None if md is None else hashlib.sha256(md.encode("utf-8")).hexdigest()[:16]


def _config_rule_hashes() -> dict:
    return {p.name: rc.file_hash(p) for p in (rc.ROOT / "config").glob("*.yaml") if p.name in {"alert_rules.yaml", "attribution_rules.yaml"}}


def rebuild_index():
    sync_knowledge()
    out = rc.INDEX_DIR
    out.mkdir(parents=True, exist_ok=True)
    chunks = list(rc.iter_chunks())
    cache = {}
    if (out / "manifest.json").exists():
        try:
            old_meta, old_chunks, old_vecs = rc.load_chunk_vectors(out)
            cache = {c["id"]: v for c, v in zip(old_chunks, old_vecs) if old_meta.get("policy") == rc.POLICY_VERSION or rc.approved_source(c["source"])}
        except (OSError, ValueError, KeyError, TypeError):
            cache = {}
    for c in chunks:
        c["embed_text"] = f"{c['source']}｜{c['section']}\n{c['text']}"
        c["id"] = hashlib.sha256((rc.EMBED_MODEL + c["embed_text"]).encode()).hexdigest()
    todo = [c for c in chunks if c["id"] not in cache]
    if todo:
        for c, v in zip(todo, rc.embed([c["embed_text"] for c in todo], model=rc.EMBED_MODEL)):
            cache[c["id"]] = v
    mat = np.stack([cache[c["id"]] for c in chunks]) if chunks else np.empty((0, 0))
    for c in chunks:
        c.pop("embed_text")
    manifest = {
        "embed_model": rc.EMBED_MODEL,
        "policy": rc.POLICY_VERSION,
        "rule_hashes": _config_rule_hashes(),
        "rule_signature": _rule_signature(),
        "chunks": len(chunks),
        "dim": mat.shape[1],
        "reembedded": len(todo),
        "built_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "files": {
            str(p.relative_to(rc.KNOWLEDGE_DIR)): rc.file_hash(p)
            for p in rc.KNOWLEDGE_DIR.rglob("*")
            if p.is_file() and rc.approved_source(p.relative_to(rc.KNOWLEDGE_DIR).as_posix())
        },
    }
    (out / "chunks.jsonl").write_text("".join(json.dumps(c, ensure_ascii=False) + "\n" for c in chunks), encoding="utf-8")
    np.save(out / "embeddings.npy", mat)
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    get_index.cache_clear()
    try:
        manifest["cache_purged"] = AnswerCache().purge_except(_cache_version())
    except Exception:  # 缓存清理失败不影响索引
        manifest["cache_purged"] = 0
    return manifest


def _compact(context) -> str:
    return json.dumps(context, ensure_ascii=False, separators=(",", ":")) if context else "无"


def _clip(text: str, limit: int) -> str:
    text = re.sub(r"[ \t]+", " ", re.sub(r"\n{2,}", "\n", text)).strip()
    return text if not limit or len(text) <= limit else text[:limit].rstrip() + "…"


def _system_prompt() -> str:
    """system 消息保持固定（与问题、模式无关），让 Ollama 复用前缀 KV 缓存；
    Skill 版本（已按文件 stat 记忆化）不变时不再重复读取 Skill 文件。"""
    prompt = _SYSTEM_MEMO.get(skill_version(rc.SKILLS_DIR))
    if prompt is None:
        skill, _ = rc.load_skills()
        prompt = skill + "\n引用规则：只引用提供的 [K编号]、[系统] 或 [系统查表]。数值、比较方向和预警等级直接使用系统计算结果，不自行计算。费用率没有同口径基准不得判断高低。零赔案或缺少数据时不得推断已发生赔付风险。名词解释只回答定义、公式和业务意义。禁止暴露内部项目、文件路径、人员或财务资料。"
        if len(_SYSTEM_MEMO) > 16:
            _SYSTEM_MEMO.clear()
        _SYSTEM_MEMO[skill_version(rc.SKILLS_DIR)] = prompt
    return prompt


_SYSTEM_MEMO: dict[str, str] = {}


def _messages(question, hits, context, history, json_mode, facts=None):
    limit = int(rc.CFG.get("hit_chars", 0) or 0)
    knowledge = "\n".join(f"[{h['cite']}] {source_title(h['source'])}｜{h['section']}\n{_clip(h['text'], limit)}" for h in hits)
    tail = ("\n" + JSON_INSTRUCTION) if json_mode else ""
    lookup = f"\n{LOOKUP_INSTRUCTION}\n{render_facts(facts)}" if facts else ""
    return (
        [{"role": "system", "content": _system_prompt()}]
        + (history or [])[-rc.CFG["history_turns"] * 2 :]
        + [
            {
                "role": "user",
                "content": f"【知识库片段】\n{knowledge}\n【系统计算结果】{_compact(context)}{lookup}\n【问题】{question}{tail}",
            }
        ]
    )


def _nums(text: str) -> set[float]:
    text = re.sub(r"成本率\s*1(?![\d.%])", "费用率", str(text))
    text = re.sub(r"\[[^\]]*\]|K\d+|R\d{3}|C\d{3}|DQ\d+", " ", str(text))
    # 版本 / 批次标签不是数值（如“11.1 修复”“11.1反馈”“2020 版”“第3批”）
    text = re.sub(r"\d+(?:\.\d+)?\s*(?:版|反馈|修复|批)|第\s*\d+\s*批", " ", text)
    text = re.sub(r"(?<=\d),(?=\d{3})", "", text)
    return {round(float(n), 4) for n in re.findall(r"(?<![\d.])\d+(?:\.\d+)?", text)}


def lookup_mismatch(raw, facts, question, context) -> list[str]:
    """查表命中时，回答里的数字必须来自查表结果、系统结果或问题本身；返回不符的数字。

    另外检查查表主值是否被引用：只有一条带数值的事实且回答没有出现该数值时，记为“未引用查表值”。
    """
    hits = [f for f in facts or [] if not f["value"].startswith(("未查到", "官方表未列示"))]
    if not hits:
        return []
    allowed = _nums(render_facts(facts)) | _nums(question) | _nums(json.dumps(context or {}, ensure_ascii=False))
    answer = _nums(raw)
    ignore = {float(i) for i in range(0, 13)} | {float(y) for y in range(2000, 2031)}  # 序号、月份、年份不计
    bad = sorted(answer - allowed - ignore)
    out = [f"{n:g}" for n in bad]
    # 主值：只有一条事实、且其值在括号说明之前恰好一个数时才检查（如“9409 亿元”）
    plain = lambda v: re.sub(r"（[^）]*）", "", v)
    numeric = [f for f in hits if len(_nums(plain(f["value"]))) == 1]
    if len(numeric) == 1 and len(hits) <= 2:
        primary = next(iter(_nums(plain(numeric[0]["value"]))))
        if primary not in answer:
            out.append(f"未引用查表值 {primary:g}")
    return out


def _cache_version() -> str:
    return make_key("", None, kb=kb_version(rc.INDEX_DIR), skill=skill_version(rc.SKILLS_DIR),
                    model=rc.CHAT_MODEL, json_mode=False)[1]


def _cache_key(question, context, json_mode, k, facts=None):
    model = CALL_OPTIONS.get().get("model") or rc.CHAT_MODEL
    extra = {"k": k or rc.CFG["top_k"], "hit_chars": rc.CFG.get("hit_chars"), "num_predict": rc.CFG["num_predict"],
             "lookup": facts or [], "source_weights": rc.CFG.get("source_weights") or {},
             "max_per_source": rc.CFG.get("max_per_source"), "policy": rc.POLICY_VERSION, "min_cos": rc.CFG.get("min_cos")}
    return make_key(question, context, kb=kb_version(rc.INDEX_DIR), skill=skill_version(rc.SKILLS_DIR),
                    model=model, json_mode=json_mode, extra=extra)


def _transient(exc) -> bool:
    import urllib.error

    if isinstance(exc, urllib.error.HTTPError):
        return exc.code >= 500
    return isinstance(exc, (ConnectionError, urllib.error.URLError, TimeoutError))


def friendly_error(exc) -> str:
    """把底层异常翻译成运维人员能直接照做的中文提示（保留原始信息便于排查）。"""
    import socket as _socket
    import urllib.error

    detail = str(exc)
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code == 404:
            return f"本地模型调用失败：本机未安装模型 {rc.CHAT_MODEL}（或向量模型 {rc.EMBED_MODEL}），请先用 ollama pull / ollama create 安装。（{detail}）"
        if exc.code >= 500:
            return f"本地模型调用失败：本机模型服务内部错误，已自动重试一次仍失败，请稍后再试或重启 ollama serve。（{detail}）"
    reason = getattr(exc, "reason", exc)
    if isinstance(reason, (TimeoutError, _socket.timeout)) or isinstance(exc, (TimeoutError, _socket.timeout)):
        return f"本地模型调用失败：响应超时，CPU 推理较慢或模型正在加载，请稍后重试。（{detail}）"
    if isinstance(reason, ConnectionRefusedError) or "Connection refused" in detail:
        return f"本地模型调用失败：本机模型服务未启动（{rc.OLLAMA_BASE}），请先运行 ollama serve。（{detail}）"
    if "离线保护" in detail:
        return f"本地模型调用失败：{detail}"
    if isinstance(exc, (json.JSONDecodeError, ValueError)):
        return f"本地模型调用失败：模型输出格式不符合要求，请重试。（{detail}）"
    return f"本地模型调用失败：{detail}"


def _model_names(models) -> set[str]:
    """Ollama 列表里的名称带 :latest 标签，配置里通常不带，两种写法都算已安装。"""
    names = set()
    for m in models:
        for key in ("name", "model"):
            if m.get(key):
                names.add(m[key])
                names.add(m[key].removesuffix(":latest"))
    return names


CACHED_FIELDS = ("raw", "hits", "citations", "invalid_citations", "untraced_numbers", "json", "lookup", "lookup_mismatch", "citation_status")


def _finish(meta, raw, context, question, start, json_mode):
    raw = raw.replace("[K编号]", "")
    meta["raw"] = raw
    facts = meta.get("lookup") or []
    valid = {h["cite"] for h in meta["hits"]} | {"系统"} | ({LOOKUP_CITE} if facts else set())
    cited = set(re.findall(r"\[(K\d+|系统查表|系统)\]", raw))
    if json_mode:
        data = json.loads(raw)
        for key in rc.ANSWER_SCHEMA["required"]:
            if key not in data:
                raise ValueError("结构化回答缺少字段：" + key)
        if not isinstance(data["answer"], str) or not isinstance(data["refused"], bool):
            raise ValueError("结构化回答类型错误")
        for key in ["evidence", "suggestions", "uncertainty"]:
            if not isinstance(data[key], list):
                raise ValueError("结构化回答类型错误：" + key)
        if not all(isinstance(v, str) for key in ["suggestions", "uncertainty"] for v in data[key]):
            raise ValueError("建议和待核查必须为文本数组")
        if not all(
            isinstance(e, dict) and isinstance(e.get("claim"), str) and isinstance(e.get("source"), str)
            for e in data["evidence"]
        ):
            raise ValueError("证据结构错误")
        for e in data["evidence"]:
            e["source"] = e["source"].strip("[] ")
            cited.add(e["source"])
        meta["json"] = data
    meta["citations"] = sorted(cited)
    meta["invalid_citations"] = sorted(cited - valid)
    meta["citation_status"] = (
        "引用无效" if meta["invalid_citations"] else
        "未标注来源" if not cited or (json_mode and not data["evidence"]) else "引用编号有效（仍需业务复核）"
    )
    pool = question + " " + json.dumps(context, ensure_ascii=False) + " " + " ".join(h["text"] for h in meta["hits"])
    def numbers(s):
        s = re.sub(r"成本率\s*1(?![\d.%])|\[K\d+\]|R\d{3}|DQ\d+", " ", s)
        s = re.sub(r"(?<=\d),(?=\d{3})", "", s)
        return {f"{float(v):g}" for v in re.findall(r"(?<![\d.])[-+]?\d+(?:\.\d+)?", s)}
    pool += " " + render_facts(facts)
    meta["untraced_numbers"] = sorted(numbers(raw) - numbers(pool))
    meta["lookup_mismatch"] = lookup_mismatch(raw, facts, question, context)
    meta["timing"]["total_s"] = round(time.perf_counter() - start, 3)


def _stream(question, context=None, *, history=None, k=None, json_mode=False, use_cache=None, frame=None):
    meta = {"raw": "", "hits": [], "citations": [], "invalid_citations": [], "untraced_numbers": [], "timing": {},
            "cached": False, "lookup": [], "lookup_mismatch": []}
    if use_cache is None:
        use_cache = bool(rc.CFG.get("cache_enabled", True)) and not history

    def generate():
        start = time.perf_counter()
        pieces = []
        from src.advisor.context import concept_question
        ctx = None if concept_question(question) else hypothesis_context(question, context)
        cache = key = version = None
        try:
            from src.advisor.context import deterministic_answer
            answer = deterministic_answer(question, ctx, json_mode)
            if answer is not None:
                raw = json.dumps(answer, ensure_ascii=False) if json_mode else answer
                _finish(meta, raw, ctx, question, start, json_mode)
                yield raw
                return
            if rc.CFG.get("lookup_enabled", True):
                found = lookup_facts(question, ctx, frame)
                meta["lookup"], meta["lookup_no_hit"] = found["facts"], found["no_hit"]
            if use_cache:
                try:
                    cache = AnswerCache()
                    key, version = _cache_key(question, ctx, json_mode, k, meta["lookup"])
                    hit = cache.get(key)
                except Exception:
                    cache, hit = None, None
                if hit is not None:
                    meta.update({f: hit[f] for f in CACHED_FIELDS if f in hit})
                    meta["cached"] = True
                    meta["timing"] = {"ttft_s": round(time.perf_counter() - start, 3), "cache": "hit"}
                    meta["timing"]["total_s"] = meta["timing"]["ttft_s"]
                    yield meta["raw"]
                    return
            try:
                meta["hits"] = get_index().search(question, k=k or rc.CFG["top_k"], min_cos=rc.CFG["min_cos"])
            except FileNotFoundError as exc:
                meta["index_warning"] = f"知识库检索暂不可用（{exc or '尚未构建'}），本次仅依据系统结果"
            meta["timing"]["retrieval_s"] = round(time.perf_counter() - start, 3)
            messages = _messages(question, meta["hits"], ctx, None if concept_question(question) else history, json_mode, meta["lookup"])
            call = dict(
                fmt=rc.ANSWER_SCHEMA if json_mode else None,
                temperature=rc.CFG["temperature"],
                num_ctx=rc.CFG["num_ctx"],
                num_predict=rc.CFG["num_predict"],
                model=CALL_OPTIONS.get().get("model") or rc.CHAT_MODEL,
                timeout=CALL_OPTIONS.get().get("timeout", 90),
            )
            for attempt in range(2):
                try:
                    for chunk in rc.chat_stream(messages, **call):
                        piece = chunk.get("message", {}).get("content", "")
                        if piece:
                            if not pieces:
                                meta["timing"]["ttft_s"] = round(time.perf_counter() - start, 3)
                            pieces.append(piece)
                            yield piece
                        if chunk.get("done"):
                            for src, dst in [("prompt_eval_count", "prompt_tokens"), ("eval_count", "output_tokens")]:
                                if src in chunk:
                                    meta["timing"][dst] = chunk[src]
                    break
                except Exception as exc:
                    # 本机 Ollama 偶发 500（推理进程重启）且尚未输出任何内容时，重试一次
                    if attempt or pieces or not _transient(exc):
                        raise
                    meta["timing"]["retried"] = True
            _finish(meta, "".join(pieces), ctx, question, start, json_mode)
            if (cache is not None and key and not meta["invalid_citations"] and not meta["untraced_numbers"]
                    and not meta["lookup_mismatch"] and meta.get("citation_status", "").startswith("引用编号有效")):
                try:
                    cache.put(key, version, question, {f: meta[f] for f in CACHED_FIELDS if f in meta})
                except Exception:
                    pass
        except Exception as exc:
            meta["raw"] = "".join(pieces)
            meta["error"] = friendly_error(exc)
            meta["timing"]["total_s"] = round(time.perf_counter() - start, 3)
            if not json_mode:
                yield meta["error"]

    return generate(), meta


def stream_advisor(question, context=None, *, history=None, frame=None):
    return _stream(question, context, history=history, frame=frame)


def ask_advisor(question, context=None, *, json_mode=False, history=None, k=None, use_cache=None, frame=None):
    iterator, meta = _stream(question, context, history=history, k=k, json_mode=json_mode, use_cache=use_cache,
                             frame=frame)
    for _ in iterator:
        pass
    return meta


def warmup(timeout: int = 180) -> dict:
    """预热：把对话模型和向量模型载入内存，并用固定 system 前缀预填充 KV 缓存。

    只连接本机 Ollama；失败不抛出（看板照常可用）。
    """
    start = time.perf_counter()
    result = {"ok": False}
    try:
        rc.embed(["预热"], model=rc.EMBED_MODEL)
        messages = [{"role": "system", "content": _system_prompt()}, {"role": "user", "content": "你好"}]
        for _ in rc.chat_stream(messages, num_predict=1, num_ctx=rc.CFG["num_ctx"], timeout=timeout,
                                temperature=rc.CFG["temperature"]):
            pass
        result["ok"] = True
    except Exception as exc:
        result["error"] = str(exc)
    result["seconds"] = round(time.perf_counter() - start, 2)
    return result


@st.cache_resource(show_spinner=False)
def start_warmup():
    """看板启动时在后台线程预热一次（每个进程一次）。"""
    import threading

    import os

    if not rc.CFG.get("warmup_on_start", True) or "PYTEST_CURRENT_TEST" in os.environ:
        return None
    holder: dict = {}
    thread = threading.Thread(target=lambda: holder.update(warmup()), daemon=True, name="irds-advisor-warmup")
    thread.start()
    return holder


def cache_stats() -> dict:
    try:
        return AnswerCache().stats()
    except Exception:
        return {"entries": 0, "hits": 0}


def clear_cache() -> int:
    return AnswerCache().clear()


def advisor_health():
    result = {"online": False, "chat_model": False, "embed_model": False, "stale": True, "stale_reasons": [], "manifest": {}}
    try:
        from urllib.parse import urlparse

        if rc.CFG["local_only"] and urlparse(rc.OLLAMA_BASE).hostname not in ("127.0.0.1", "::1", "localhost"):
            raise ConnectionError("Ollama 必须在本机")
        with rc._OPENER.open(rc.OLLAMA_BASE + "/api/tags", timeout=2) as response:
            names = _model_names(json.load(response)["models"])
        result.update(online=True, chat_model=rc.CHAT_MODEL in names, embed_model=rc.EMBED_MODEL in names)
    except Exception as exc:
        result["error"] = str(exc)
    try:
        manifest = json.loads((rc.INDEX_DIR / "manifest.json").read_text(encoding="utf-8"))
        result.update(_index_staleness(manifest))
    except OSError:
        result["stale"] = True
        result["stale_reasons"] = ["知识库索引尚未构建（缺少 manifest.json）"]
    except (KeyError, ValueError):
        result["stale"] = True
        result["stale_reasons"] = ["知识库索引不可读（manifest.json 损坏），请重建索引"]
    return result


def _index_staleness(manifest: dict) -> dict:
    """判断索引是否真实失效，返回 {manifest, stale, stale_reasons}。

    真实失效（保留告警）：索引文件缺失、白名单策略过旧、向量模型变化、知识文件内容与索引不一致、
    会进知识库的规则内容（规则说明 / 归因结论）变化。
    不再误报：规则 YAML 的注释、note、source 等不影响知识库内容的改动，以及知识库目录里的
    非白名单文件、docs/config 无关变动。旧索引没有 rule_signature 时回退到原哈希比较，保证升级后
    首次重建前不漏报真实变化。
    """
    reasons: list[str] = []
    policy_ok = manifest.get("policy") == rc.POLICY_VERSION
    if not policy_ok:
        reasons.append("索引策略版本过旧（可能含未审核内容）")
    if not ((rc.INDEX_DIR / "chunks.jsonl").exists() and (rc.INDEX_DIR / "embeddings.npy").exists()):
        reasons.append("索引数据文件不完整（chunks.jsonl / embeddings.npy 缺失）")
    if manifest.get("embed_model") != rc.EMBED_MODEL:
        reasons.append(f"向量模型已变化（索引 {manifest.get('embed_model')} → 当前 {rc.EMBED_MODEL}）")
    current = {
        p.relative_to(rc.KNOWLEDGE_DIR).as_posix(): rc.file_hash(p)
        for p in rc.KNOWLEDGE_DIR.rglob("*")
        if p.is_file() and rc.approved_source(p.relative_to(rc.KNOWLEDGE_DIR).as_posix())
    }
    if current != manifest.get("files", {}):
        changed = sorted(k for k in set(current) | set(manifest.get("files", {})) if current.get(k) != manifest.get("files", {}).get(k))
        reasons.append("知识文件已修改（" + "、".join(changed[:3]) + ("…" if len(changed) > 3 else "") + "）")
    sig = _rule_signature()
    if sig is not None and manifest.get("rule_signature") is not None:
        if sig != manifest["rule_signature"]:
            reasons.append("预警 / 归因规则的业务内容已变化（规则说明、归因结论或建议）")
    elif manifest.get("rule_hashes", {}) != _config_rule_hashes():
        reasons.append("规则配置已变化（旧索引未记录内容签名，回退文件哈希比较）")
    return {"manifest": manifest if policy_ok else {}, "stale": bool(reasons), "stale_reasons": reasons}


def source_title(source):
    name = str(source).rsplit("/", 1)[-1].rsplit(".", 1)[0]
    if "规则" in name or name.endswith("口径速查"):
        return "系统业务规则与指标口径"
    if "行业" in name:
        return "公开行业统计与口径"
    if "归因" in name:
        return "系统归因方法"
    if "操作" in name:
        return "系统操作指南"
    return "系统业务知识库"


_PATH_RE = re.compile(r"[\w.\-/]*\.(?:yaml|yml|md|markdown|xlsx|xls|docx|pdf|py|csv|db|json|txt|gguf)\b")
_ENGINEERING_LINE = re.compile(r"^(?:operator|value_ref|value_expr|enabled|threshold_field)\s*[：:]|^出处\s*[：:]")


def _mask_path(match):
    token = match.group(0)
    return "内部文件" if ("/" in token or "\\" in token) else token.rsplit(".", 1)[0]


def readable_excerpt(text):
    """仅展示业务文本：带目录的工程路径就地替换为“内部文件”，裸业务文件名只去扩展名，不整行删除。

    旧实现把含路径的行整行丢弃，导致以“规则文件：config/xxx.yaml；判级代码：src/xxx.py”
    开头的片段显示为空白；现在保留句子里的业务内容。纯工程键值行与“出处：”行仍整行去掉。
    """
    lines = []
    for line in str(text).splitlines():
        if _ENGINEERING_LINE.match(line.strip()):
            continue
        lines.append(_PATH_RE.sub(_mask_path, line))
    return "\n".join(lines).strip() or "该片段为系统内部配置说明；业务口径请看当前系统计算结果。"
