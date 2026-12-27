"""AI 顾问演示提问：车险行业与本平台口径特色的可选问题。

只预置“提问”，不预置任何答案——回答一律由现有链路现场生成：
系统计算结果（verified_context）、确定性查表（lookup）、知识库检索（RAG）与本地模型。
页面把返回的问题列表渲染成可点选项，点击后走与普通输入完全相同的入口。
"""

from __future__ import annotations

LEVEL_LABELS = {"orange": "橙色", "red": "红色", "yellow": "黄色", "normal": "正常"}

# 团队明确要求入选的演示提问（橙色示例为默认等级问法）
DEMO_ORANGE = "这条预警为什么是橙色？主要是什么因素导致的？"
DEMO_EXPENSE = "费用率在公开数据里有吗？系统是怎么处理的？"


def _level_label(row) -> str:
    level = str((row or {}).get("预警等级", "") or "").strip().lower()
    return LEVEL_LABELS.get(level, "橙色")


def demo_questions(row=None, source_label: str = "") -> list[str]:
    """返回带行业特色的演示提问列表；按当前预警行与数据源轻度适配。

    row: 选中的预警记录（dict，含 预警等级 / 预期成本率 / 赔案件数 等）；
    source_label: 当前数据源名称（如含 SUSEP 的默认公开数据）。
    """
    level = _level_label(row)
    questions = [f"这条预警为什么是{level}？主要是什么因素导致的？"]
    if level != "橙色":  # 保证需求点名的橙色示例始终在列表中
        questions.append(DEMO_ORANGE)
    questions.append(DEMO_EXPENSE)
    questions.extend([
        "黄色、橙色、红色三级预警的阈值分别是多少？边界值怎么判？",
        "赔付率三要素（出险频度、案均赔款、单均保费）里，哪个更可能是这条预警的主因？系统怎么核查？",
        "如果赔付率下降 5 个百分点，这条预警的预期成本率会变成多少？等级会变吗？",
        "全国车险 2025 年的保费规模是多少？用的是哪个公开口径？",
        "2024 年全国财产险简单赔付率最高和最低的省份是哪些？和车险赔付率能直接比吗？",
        "家用车三者险 100 万档的基准纯风险保费是多少？能和本案单均保费直接比较吗？",
    ])
    count = (row or {}).get("赔案件数")
    try:
        zero_claims = float(count) == 0
    except (TypeError, ValueError):
        zero_claims = False
    if zero_claims:
        questions.insert(2, "这条预警赔案件数为零，能说明没有赔付风险吗？系统是怎么处理的？")
    if "SUSEP" in str(source_label) or "巴西" in str(source_label):
        questions.append("默认数据集是巴西 SUSEP 公开统计，和国内车险行业均值能直接对比吗？")
    return list(dict.fromkeys(questions))
