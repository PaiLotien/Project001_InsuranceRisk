"""把定量分解的实际计算结果组装成一句总洞察与三步证据链。

纯 Python、无界面依赖：只转写传入的计算结果，不硬编码结论；
任一步证据缺失时如实标注原因并计入可用步数。措辞区分
“比例/相对变化”与“百分点”，且不把分解结果表述为因果关系。
"""

import math


def _fmt(v, digits=2):
    return f"{v:+.{digits}f}"


def _near_zero(v, eps=1e-12):
    return v is None or not math.isfinite(v) or abs(v) <= eps


def same_direction_share(values, overall):
    """子组效应与总体效应同向的数量与占比（占比按各子组效应绝对值加总）。

    values: 可迭代的子组效应；overall: 总体效应。总体效应接近零时
    同向占比无意义，返回 share=None。
    """
    vals = []
    for v in values:
        try:
            v = float(v)
        except (TypeError, ValueError):
            continue
        if math.isfinite(v):
            vals.append(v)
    n = len(vals)
    overall = float(overall) if overall is not None else None
    if n == 0 or overall is None or not math.isfinite(overall) or _near_zero(overall):
        return {"groups": n, "same": None, "share": None}
    same = [v for v in vals if v * overall > 1e-12]
    abs_sum = math.fsum(abs(v) for v in vals)
    share = math.fsum(abs(v) for v in same) / abs_sum if abs_sum > 0 else None
    return {"groups": n, "same": len(same), "share": share}


def _step(title, ok, text="", reason=""):
    return {"title": title, "ok": bool(ok), "text": text, "reason": reason}


def log_step(log_payload, reason=""):
    """第一步：赔付率三要素有符号对数贡献与核查方向。"""
    title = "证据 1 · 赔付率三要素（对数贡献）"
    if not log_payload:
        return _step(title, False, reason=reason or "三要素基准或本期数据不可用")
    result = log_payload["result"]
    if result.get("fallback"):
        return _step(title, False, reason="；".join(result.get("warning", [])) or "无法分解")
    base, cur = log_payload["base"], log_payload["cur"]
    contributions = result["contributions"]
    total = result["total_change"]
    ranked = sorted(contributions.items(), key=lambda kv: -abs(kv[1]))
    parts = "、".join(f"{name} {_fmt(v * 100, 1)}" for name, v in ranked)
    top_name, top_value = ranked[0]
    if _near_zero(top_value):
        top_text = f"三要素贡献均接近零（合计 {_fmt(total * 100, 1)}），两地赔付率水平基本持平"
    else:
        direction = "推高" if top_value > 0 else "压低"
        verify = {
            "出险频度": "核对赔案件数与承保车年口径是否一致、案件量是否集中",
            "案均赔款": "核对案均赔款水平、大额或重开案件与已决口径差异",
            "单均保费": "核对保费充足性：单均保费低于基准会推高赔付率，检查定价与业务结构",
        }[top_name]
        top_text = f"贡献绝对值最大的是{top_name}（{_fmt(top_value * 100, 1)}，{direction}该地区相对基准的赔付率）；核查方向：{verify}"
    text = (f"{log_payload.get('region', '')}已决经验赔付率 {cur['预期赔付率']:.1f}%，"
            f"其他地区 {base['预期赔付率']:.1f}%。三项有符号贡献（自然对数×100，近似相对差异，不是百分点）："
            f"{parts}；合计 {_fmt(total * 100, 1)} ＝ 总变化（对数恒等式）。{top_text}。")
    return _step(title, True, text=text)


def mix_step(mix_payload, reason=""):
    """第二步：结构效应与自身效应（百分点）及同向占比。"""
    title = "证据 2 · 结构效应与自身效应（百分点）"
    if not mix_payload:
        return _step(title, False, reason=reason or "无同车型可比分组")
    result = mix_payload["result"]
    total_pp = result["total_change"] * 100
    rate_pp = result["rate"] * 100
    mix_pp = result["mix"] * 100
    if _near_zero(result["total_change"], 1e-9):
        lead = "两地赔付率差异接近零"
    else:
        if abs(rate_pp - mix_pp) <= 1e-9:
            lead = "差异以结构效应与自身效应同等量级构成"
        elif abs(result["rate"]) > abs(result["mix"]):
            lead = "差异以自身效应（同车型赔付水平差）为主"
        else:
            lead = "差异以结构效应（业务组合差异）为主"
    stats = same_direction_share(result["details"]["rate"], result["rate"])
    if stats["same"] is None:
        share_text = "总体自身效应接近零，同向占比不适用"
    elif stats["share"] is None:
        share_text = f"{stats['same']}/{stats['groups']} 个车型子组与总体自身效应同向（各子组效应均接近零，无法计算绝对值占比）"
    else:
        share_text = (f"{stats['same']}/{stats['groups']} 个车型子组的自身效应与总体同向，"
                      f"合计占自身效应绝对值的 {stats['share'] * 100:.0f}%（比例口径）")
    text = (f"赔付率差异 {_fmt(total_pp)} 个百分点 ＝ 结构效应 {_fmt(mix_pp)} ＋ 自身效应 {_fmt(rate_pp)}"
            f"（对称分解，按车型分组；差值是相减口径，单位百分点）。{lead}；{share_text}。")
    return _step(title, True, text=text)


def slice_step(slice_payload, reason=""):
    """第三步：异常切片按综合得分原排名定位（不重排、不相加）。"""
    title = "证据 3 · 异常切片定位（Adtributor 原排名）"
    if not slice_payload or not slice_payload.get("slices"):
        return _step(title, False, reason=reason or (slice_payload or {}).get("reason", "") or
                     "无可比较基准或没有可分解的赔款差异")
    slices = slice_payload["slices"]
    top = slices[0]

    def name(s):
        return " × ".join(f"{k}={v}" for k, v in s["dimensions"].items())

    def word(s):
        return "超额" if s["change"] > 0 else "节余" if s["change"] < 0 else "无变化"

    names = "、".join(name(s) for s in slices[:3])
    excluded = slice_payload.get("excluded", 0)
    text = (f"按综合得分（解释力×JS surprise）原排名第一的切片为 {name(top)}："
            f"{word(top)} {abs(top['change']) / 10000:.1f} 万元，解释力 {top['explanatory_power'] * 100:.1f}%"
            f"（绝对叶子差额占比，比例口径）。前三名依次：{names}。")
    if excluded:
        text += f"另有 {excluded} 条记录缺少同车型其他地区基准，未参与切片。"
    text += "切片可重叠，跨层或同层解释力不能相加；排名只定位差异集中处，不是因果结论。"
    return _step(title, True, text=text)


def headline(region, log_payload, mix_payload, slice_payload, steps):
    """一句总洞察：只根据可用证据组装，不预设方向或主因。"""
    usable = sum(1 for s in steps if s["ok"])
    if usable == 0:
        return f"总洞察：{region} 当前缺少可用的定量分解证据（三步证据链均标注原因），无法给出总体判断，不补造结论。"
    clauses = []
    if mix_payload:
        total = mix_payload["result"]["total_change"]
        if _near_zero(total, 1e-9):
            clauses.append(f"{region} 已决经验赔付率与其他地区基本持平")
        else:
            clauses.append(f"{region} 已决经验赔付率较其他地区{'高' if total > 0 else '低'} "
                           f"{abs(total) * 100:.2f} 个百分点")
    elif log_payload and not log_payload["result"].get("fallback"):
        gap = log_payload["cur"]["预期赔付率"] - log_payload["base"]["预期赔付率"]
        if _near_zero(gap, 1e-9):
            clauses.append(f"{region} 已决经验赔付率与其他地区基本持平")
        else:
            clauses.append(f"{region} 已决经验赔付率较其他地区{'高' if gap > 0 else '低'} {abs(gap):.1f} 个百分点")
    if log_payload and not log_payload["result"].get("fallback"):
        contributions = log_payload["result"]["contributions"]
        top_name, top_value = max(contributions.items(), key=lambda kv: abs(kv[1]))
        if _near_zero(top_value):
            clauses.append("三要素贡献均接近零")
        else:
            clauses.append(f"三要素中{top_name}贡献最大（对数×100 {_fmt(top_value * 100, 1)}，"
                           f"{'推高' if top_value > 0 else '压低'}）")
    if mix_payload:
        result = mix_payload["result"]
        if abs(result["rate"] - result["mix"]) <= 1e-9:
            clauses.append("结构效应与自身效应量级相当")
        else:
            clauses.append(f"以{'自身效应' if abs(result['rate']) > abs(result['mix']) else '结构效应'}为主")
    if slice_payload and slice_payload.get("slices"):
        top = slice_payload["slices"][0]
        label = " × ".join(f"{k}={v}" for k, v in top["dimensions"].items())
        clauses.append(f"综合得分首位切片 {label}")
    return "总洞察：" + "；".join(clauses) + f"。（三步证据链可用 {usable}/3，详见下方分步说明；以上为构成与差异描述，不是因果结论。）"


def quant_insight(region, log_payload=None, mix_payload=None, slice_payload=None, reasons=None):
    """返回 {"headline": str, "steps": [三个步骤 dict]}，供界面与导出共用。"""
    reasons = reasons or {}
    log_payload = log_payload if log_payload and log_payload.get("result") else None
    mix_payload = mix_payload if mix_payload and mix_payload.get("result") else None
    steps = [log_step(log_payload, reasons.get("log", "")),
             mix_step(mix_payload, reasons.get("mix", "")),
             slice_step(slice_payload, reasons.get("slice", ""))]
    return {"headline": headline(region, log_payload, mix_payload, slice_payload, steps), "steps": steps}
