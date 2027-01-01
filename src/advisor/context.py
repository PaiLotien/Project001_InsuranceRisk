"""只格式化系统数值；假设分析由 Python 显式计算。"""

import math
import re
from numbers import Number


def build_alert_context(row, thresholds, attribution=None, source_label=""):
    def format_value(key, value):
        if value is None:
            return "数据不足"
        if isinstance(value, Number):
            if not math.isfinite(float(value)):
                return "数据不足"
            if "贡献" in key or "百分点" in key:
                return f"{value:+.1f} 个百分点"
            if any(s in key for s in ["率", "占比", "频度", "阈值"]):
                return f"{value:.1f}%"
            if any(s in key for s in ["保费", "赔款", "金额"]):
                unit = "雷亚尔" if "SUSEP" in source_label else "元"
                if "万元" in key:
                    return f"{value:,.2f} 万{unit}"
                return f"{value:,.2f}".rstrip("0").rstrip(".") + " " + unit
            return str(value)
        return str(value)

    result = {k: format_value(k, v) for k, v in row.items()}
    result["数据来源"] = source_label
    for k, v in thresholds.items():
        result[{"yellow": "黄色", "orange": "橙色", "red": "红色"}.get(k, k) + "阈值"] = format_value("阈值", v)
    for k, v in (attribution or {}).items():
        result[k] = format_value(k, v)
    return result


def what_if_loss_ratio(cost_ratio, decrease_points, loss_ratio=None):
    cost, delta = float(cost_ratio), float(decrease_points)
    if not all(math.isfinite(v) for v in (cost, delta)) or delta < 0:
        raise ValueError("假设参数必须为有限非负下降百分点")
    out = {"假设条件": f"赔付率下降 {delta:g} 个百分点，费用率保持不变", "假设后成本率": f"{cost - delta:.1f}%"}
    # 同时给出假设后的赔付率，模型无需（也不允许）自己做减法
    if loss_ratio is not None:
        try:
            lr = float(str(loss_ratio).replace("%", "").strip())
        except ValueError:
            lr = math.nan
        if math.isfinite(lr):
            out["假设后预期赔付率"] = f"{lr - delta:.1f}%"
    return out


def hypothesis_context(question, context):
    match = re.search(r"赔付率下降\s*(\d+(?:\.\d+)?)\s*个百分点", question)
    if not match:
        return context
    result = dict(context or {})
    value = result.get("预期成本率", result.get("成本率"))
    if value is None or value == "数据不足":
        result["假设分析"] = "数据不足，需提供当前成本率"
        return result
    result.update(what_if_loss_ratio(str(value).replace("%", ""), match.group(1), result.get("预期赔付率")))
    return result


def concept_question(question):
    """概念问答不携带当前行；追问当前数据时保持上下文。"""
    return bool(re.search(r"什么意思|是什么|定义|概念|如何计算|计算公式|怎么算", question)) and not re.search(
        r"当前|这条|这个|这里|本地区|该地区|本条|我的|如果|假设|下降", question
    )


def monitoring_context(frame, row):
    """用确定性计算提供当前地区与同车型正常分支对照，不重复计全辖或合计。"""
    import pandas as pd
    from src.utils.helpers import detail_frame
    data = detail_frame(frame)
    data = data[data["机构"].ne("全辖")].copy()
    for period in ("统计日期", "期间"):
        if period in data and pd.notna(row.get(period)):
            data = data[data[period].eq(row[period])]
    branch, vehicle = row.get("机构"), row.get("车型")
    current = data if branch == "全辖" else data[data["机构"].eq(branch)]
    out = {"地区监测单元数": len(current)}
    for level, label in (("red", "红色"), ("orange", "橙色"), ("yellow", "黄色")):
        count = int(current["预警等级"].eq(level).sum())
        total = int(data["预警等级"].eq(level).sum())
        out[f"{label}预警条数"] = count
        out[f"{label}预警占本地区监测单元"] = f"{100*count/len(current):.2f}%" if len(current) else "数据不足"
        out[f"{label}预警占全部地区同等级"] = f"{100*count/total:.2f}%" if total else "数据不足"
    peers = data[data["车型"].eq(vehicle) & data["机构"].ne(branch) & data["预警等级"].eq("normal")]
    out["同车型正常对比分支数"] = int(peers["机构"].nunique())
    w = pd.to_numeric(peers.get("签单保费_万元", pd.Series(index=peers.index, dtype=float)), errors="coerce")
    for col in ("预期成本率", "预期赔付率", "成本率1", "累计出险频度", "案均赔款_元", "单均保费_元"):
        if col not in peers or col not in row:
            continue
        v = pd.to_numeric(peers[col], errors="coerce")
        actual = pd.to_numeric(row[col], errors="coerce")
        ok = v.notna() & w.gt(0)
        if not ok.any() or not pd.notna(actual):
            continue
        mean = float((v[ok]*w[ok]).sum()/w[ok].sum())
        diff = float(actual)-mean
        unit = "元（与原数据一致）" if col.endswith("_元") else "个百分点"
        if col.endswith("_元") and "SUSEP" in str(row.get("数据来源", "")):
            unit = "雷亚尔"
        out[f"对照差额_{col}"] = f"{diff:+.2f} {unit}"
        out[f"同车型正常分支{col}（签单保费加权）"] = (
            f"{mean:.2f}{'（金额单位随数据源）' if col.endswith('_元') else '%'}；"
            f"当前{'高于' if diff>0 else '低于' if diff<0 else '等于'}基准，差额 {abs(diff):.2f} {unit}；"
            f"有效分支 {peers.loc[ok,'机构'].nunique()}"
        )
    # 地区与其他地区同车型比较，样本小也如实标注；不用全辖汇总重复计算。
    others = data[data["机构"].ne(branch) & data["车型"].eq(vehicle)]
    for col in ("预期成本率","预期赔付率","成本率1","累计出险频度","案均赔款_元","单均保费_元"):
        if col not in others or col not in row:
            continue
        weights = pd.to_numeric(others.get("签单保费_万元",pd.Series(index=others.index,dtype=float)),errors="coerce")
        vals = pd.to_numeric(others[col],errors="coerce")
        ok = vals.notna() & weights.gt(0)
        actual = pd.to_numeric(row[col],errors="coerce")
        if not ok.any() or not pd.notna(actual):
            continue
        avg = float((vals[ok]*weights[ok]).sum()/weights[ok].sum())
        delta = float(actual)-avg
        unit = "源数据金额" if col.endswith("_元") else "个百分点"
        out[f"其他地区同车型{col}差额"] = f"{delta:+.2f} {unit}；样本 {others.loc[ok,'机构'].nunique()} 家"
    return out


def verified_context(row, thresholds, attribution=None, source_label=""):
    """显式给出每次比较、数据分母及零赔案边界，避免模型心算。"""
    allowed = {"机构","车型","预警等级","触发规则","规则类型","预期成本率","预期赔付率","成本率1","保费占比",
               "签单保费_万元","单均保费_元","累计出险频度","案均赔款_元","案均赔款","承保车年","赔案件数",
               "满期赔付率","满期保费","满期进度","统计日期","期间","数据口径","自主定价系数"}
    result = build_alert_context({k:v for k,v in row.items() if k in allowed}, thresholds, attribution, source_label)
    cost = row.get("预期成本率")
    try:
        cost = float(cost)
        if math.isfinite(cost):
            for level, label in (("yellow","黄色"),("orange","橙色"),("red","红色")):
                if level in thresholds:
                    limit = float(thresholds[level])
                    result[f"{label}比较"] = f"{cost:.1f}% {'大于' if cost > limit else '等于' if cost == limit else '小于'} {limit:g}%"
    except (ValueError, TypeError):
        pass
    result["数据分母口径"] = ("默认公开数据：出险频度、单均保费按承保车年；金额为巴西雷亚尔；"
                              "费用率为假设值，预期赔付率为估计值，不是国内行业标准。"
                              if "SUSEP" in source_label else
                              "以当前报表字段口径为准；未提供分母时不得判断件/车年或行业均值。")
    count, freq = row.get("赔案件数"), row.get("累计出险频度")
    try:
        no_claim = float(count) == 0 or float(freq) == 0
    except (TypeError, ValueError):
        no_claim = False
        try: no_claim = float(freq) == 0
        except (TypeError, ValueError): pass
    result["公开数据费用假设"] = "SUSEP/AUTOSEG 未提供真实费用率，演示按车型暂用 24–30%，待业务校准。"
    if no_claim:
        result["赔案边界"] = "当前赔案数或出险频度为零；没有证据认定出险频度及案均赔款双重冲击。预期赔付率不同于实际赔款。"
    return result


def deterministic_answer(question, context, json_mode=False):
    """高风险数值判断交给程序，不让模型重判预警。"""
    if not context:
        return None
    ctx = context
    if not {"机构", "车型", "预警等级"}.issubset(ctx):
        return None
    level = {"red":"红色", "orange":"橙色", "yellow":"黄色", "normal":"正常"}.get(ctx["预警等级"], ctx["预警等级"])
    comparisons = [str(ctx[k]) for k in ("黄色比较", "橙色比较", "红色比较") if k in ctx]
    boundary = ctx.get("赔案边界")
    if json_mode:
        claims = [{"claim": f"系统预警等级为{level}；触发规则：{ctx.get('触发规则') or '以系统记录为准'}。", "source": "系统"}]
        claims.extend({"claim": c, "source": "系统"} for c in comparisons[:1])
        if boundary:
            claims.append({"claim": boundary, "source": "系统"})
        return {"answer": f"{ctx['机构']} / {ctx['车型']}：系统判定为{level}。", "evidence": claims,
                "suggestions": ["核对预期赔付率估计和费用率来源，按触发规则检查对应指标。"] if boundary else
                               ["核对触发规则、指标口径与同车型正常分支，排查数据与经营因素。"],
                "uncertainty": [ctx.get("数据分母口径", "查看原始报表确认指标口径。")], "refused": False}
    from src.advisor.case_answers import case_answer
    answer = case_answer(question, ctx, level, comparisons)
    if answer:
        return answer
    if re.search(r"费用率|成本率1", question) and re.search(r"高|低|合理|正常", question):
        value = ctx.get("成本率1", "数据不足")
        peer = ctx.get("同车型正常分支成本率1（签单保费加权）", "没有同口径正常分支基准，不能判断高低。")
        return f"当前费用率为{value}。{peer}。{ctx.get('数据分母口径','')} [系统]"
    if re.search(r"预警|阈值", question) and re.search(r"为什么|是否|触发|超过|低于|大于|小于", question) and not re.search(r"多少条|几条|占比|假设|下降", question):
        return "；".join([f"系统判定{level}，触发规则：{ctx.get('触发规则') or '以系统记录为准'}", *comparisons]) + "。[系统]"
    if boundary and re.search(r"赔款|出险|事故|赔案|归因|原因", question):
        return str(boundary) + " [系统]"
    if re.search(r"预警", question) and re.search(r"多少|几条|占比", question) and not re.search(r"全国行业|行业", question):
        lines = [f"{k}：{v}" for k,v in ctx.items() if "预警条数" in k or "预警占" in k]
        if lines:
            return "；".join(lines) + "。[系统]"
    if re.search(r"平均|比.*高|比.*低|对比|基准", question):
        lines = [f"{k}：{v}" for k,v in ctx.items() if k.startswith("同车型正常分支") and
                 any(m in question and m in k for m in ("频度","案均","单均","保费","成本率","赔付率","费用率"))]
        if lines:
            return "；".join(lines) + "。[系统]"
    return None
