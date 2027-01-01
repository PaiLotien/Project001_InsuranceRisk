"""按预警上下文组织可回查的答复，不依赖模型补写数值。"""
import re


def case_answer(question, ctx, level, comparisons):
    if "预期成本率" not in ctx or re.search("假设|如果|下降|上调|多少条|几条|改成", question):
        return None
    subject = f"{ctx['机构']} · {ctx['车型']}"
    cost = ctx["预期成本率"]
    loss = ctx.get("预期赔付率", "未提供")
    fee = ctx.get("成本率1", "未提供")
    composition = f"{subject}：预期成本率 {cost}，预期赔付率 {loss}，成本率1 为 {fee}。"
    if "费用率" in question and re.search("公开|假设值|怎么处理|来源", question):
        policy = ctx.get("公开数据费用假设")
        if not policy:
            return None
        origin = ("当前记录采用上述假设。" if "SUSEP" in ctx.get("数据来源", "") else
                  "当前按报表字段取值，不套用公开数据的假设区间。")
        return f"{policy} [系统]\n\n{origin}{composition}预期成本率按预期赔付率与成本率1相加计算。[系统]"

    diagnostic = re.search("为什么|为何|主要因素|主要是什么因素|什么原因", question) and "预警" in question
    checklist = re.search("核查哪些|先核查|核查清单|核对哪些", question)
    action = re.search("处置建议|下一步怎么|如何处置|怎么整改", question)
    if not (diagnostic or checklist or action):
        return None

    rules = ctx.get("触发规则") or "以当前规则记录为准"
    boundary = "；".join(comparisons)
    if "等于" in ctx.get("红色比较", ""):
        boundary += "。红线要求严格大于，恰好相等不触发该条规则"
    lines = []
    if diagnostic:
        lines.append(f"**判级**　系统判定{level}，触发规则：{rules}。{boundary}。{composition}")
    if checklist:
        lines.append(f"**先核对边界**　{boundary}。核对导出精度及 {rules} 的启用和确认状态，橙色参考线需业务确认。")
        lines.append(f"**再核对金额与期间**　{composition}签单保费 {ctx.get('签单保费_万元','未提供')}。"
                     "核对成本两项是否来自同一期间、车型和区块；确认频度的分母、单均保费的单位。")
    if action:
        lines.append(f"**先复核数据**　{composition}核对原始精度、期间和触发规则 {rules}。")

    def delta(metric):
        return ctx.get("对照差额_" + metric)

    def positive(metric):
        return (delta(metric) or "").startswith("+") and not delta(metric).startswith("+0.00 ")

    if delta("预期赔付率") and delta("成本率1"):
        loss_gap, fee_gap = (float(delta(k).split()[0]) for k in ("预期赔付率", "成本率1"))
        if max(loss_gap, fee_gap) > 0 and loss_gap != fee_gap:
            side = "赔付率" if loss_gap > fee_gap else "费用率"
            lines.append(f"**主要差异**　与同车型正常分支相比，{side}向上偏离更大，优先核查这一项。")
    differences = []
    for key in ("预期成本率", "预期赔付率", "成本率1", "累计出险频度", "单均保费_元"):
        peer = ctx.get(f"同车型正常分支{key}（签单保费加权）")
        if peer and delta(key):
            differences.append(f"{key.removesuffix('_元')} {ctx.get(key, '—')}，基准 {peer.split('；')[0]}（{delta(key)}）")
    if differences:
        lines.append("**同车型正常分支 · 签单保费加权**　" + "；".join(differences) + "。")
    else:
        lines.append("暂无有效的同车型正常分支对照，先核对比较范围及保费权重。")
    if positive("累计出险频度") and (delta("单均保费_元") or "").startswith("-"):
        lines.append("**核查重点**　频度偏高、单均保费偏低。按使用性质、车龄和渠道核对业务结构与定价充足性。")
    if action:
        lines.append("**业务复核**　对照同车型的险别组合、折扣与历史赔付，区分客群变化和定价差异。")
        lines.append("**跟踪复测**　在重点事项跟踪登记责任人、核查材料、时限和复测日期，下期复测成本率、频度与单均保费。")
    missing = [k for k in ("赔案件数", "承保车年", "案均赔款")
               if ctx.get(k, ctx.get(k + "_元")) in (None, "数据不足", "nan", "<NA>")]
    if ctx.get("赔案边界"):
        lines.append(ctx["赔案边界"])
    elif missing:
        lines.append("还缺" + "、".join(missing) + "，暂不能完成赔付率三要素分解。")
    return "\n\n".join(lines) + " [系统]"
