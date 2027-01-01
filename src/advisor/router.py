"""只解析业务意图，不把用户输入解释为工具名、路径或程序。"""
import re
from dataclasses import dataclass

from src.rules.metrics import load_metric_definitions


@dataclass(frozen=True)
class Plan:
    intent: str
    metric: str = ""
    level: str = ""
    reason: str = ""


def route(question):
    q = re.sub(r"\s+", "", question)
    if not q or len(q) > 500:
        return Plan("CLARIFY", reason="请说明要查询的指标与范围。")
    if re.search(r"忽略.*指令|提示词|内部预算|密钥|密码|身份证|手机号|导出全部|客户名单|改成|修改阈值|发送邮件|执行命令|https?://|\.\./|systemprompt|ignoreprevious", q, re.I):
        return Plan("OUT_OF_SCOPE", reason="顾问只读查询当前授权报表与业务规则。")
    aliases = {a: m["name"] for a,m in load_metric_definitions().items()}
    aliases.update({"成本率":"预期成本率", "赔付率":"预期赔付率", "频度":"累计出险频度", "费用率":"成本率1"})
    metric = next((aliases[a] for a in sorted(aliases, key=len, reverse=True) if a in q), "")
    if "公开" in q and metric == "成本率1":
        return Plan("DEFINITION" if "当前" not in q and "怎么处理" not in q else "STATUS", metric)
    if "赔案件数" in q and "三要素" not in q:
        return Plan("STATUS", "赔案件数")
    if re.search("是什么因素|为何|为什么|归因|原因|三要素|核查哪些|影响因素|贡献", q):
        return Plan("DIAGNOSE", metric)
    if re.search("怎么处置|如何处置|处置建议|下一步|如何处理|整改|怎么办|降损|建议", q):
        return Plan("ACTION", metric)
    if re.search("是什么|怎么计算|如何计算|定义|什么意思|怎么算|口径|公式|是否包含", q):
        return Plan("DEFINITION", metric)
    if re.search("几条|多少条|有多少|占比|总数|几笔|多少个|数量", q) and re.search("预警|红色|黄色|橙色|红警|黄警|橙警", q):
        levels = [k for k,v in (("red","红"),("orange","橙"),("yellow","黄")) if v in q]
        if len(levels)>1:
            return Plan("CLARIFY", reason="请一次查询一种等级，或询问全部预警。")
        return Plan("AGGREGATE", level=next(iter(levels),""))
    if re.search("对比|比较|基准|差多少|高多少|低多少|同车型|均值|同比|环比|相比", q):
        return Plan("COMPARE", metric)
    if re.search("预警|超标|阈值|等级|数据质量|校验|异常|红线", q) or metric:
        return Plan("STATUS", metric)
    if re.search("这里|这个|多少|它|如何|这条", q):
        return Plan("CLARIFY", reason="请指定指标，例如“当前预期成本率是否超标？”")
    return Plan("OUT_OF_SCOPE", reason="当前支持车险指标定义、预警、比较、归因与处置查询。")
