"""只接收服务端已经授权、跑完规则的明细。问题文本不参与文件访问。"""
from dataclasses import dataclass
from hashlib import sha256
from math import isfinite
from pathlib import Path

import pandas as pd

from src.alerts.thresholds import _level
from src.rules.metrics import load_metric_definitions
from src.utils.helpers import detail_frame

LEVEL = {"normal": "正常", "yellow": "黄色", "orange": "橙色", "red": "红色"}
COST, LOSS, FEE = "预期成本率", "预期赔付率", "成本率1"
PREMIUM = "签单保费_万元"
PERIOD = ("统计日期", "期间", "数据区块", "数据口径")
CARD = Path(__file__).resolve().parents[2] / "knowledge/平台规则/核心指标口径速查.md"
DIGEST = "c35faaa25001be8e70b4791b121f2cff0c66ef2b628a865520b2d07062abee61"


class Stop(Exception):
    def __init__(self, message, status="证据不足"):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Fact:
    tool: str
    label: str
    value: str
    source: str
    unit: str = ""


def retrieve_rules(metric):
    # 每次从已审定的文件重建小索引，不加载旧向量库或用户上传的文档。
    if CARD.resolve() != CARD or not CARD.is_file():
        raise Stop("业务口径卡不可用，请检查知识库。")
    raw = CARD.read_bytes()
    if sha256(raw).hexdigest() != DIGEST:
        raise Stop("业务口径卡版本变化，请先重新审核。", "版本冲突")
    cards = raw.decode().split("\n## ")[1:]
    index = {"累计出险频度": cards[0], FEE: cards[1]}
    if metric in index:
        return Fact("retrieve_rules", metric, index[metric].split("\n", 1)[1].strip(),
                    "核心指标口径速查 · " + DIGEST[:12])
    item = load_metric_definitions().get(metric, {})
    text = "；".join(filter(None, (item.get("description"), item.get("formula"))))
    if not text:
        raise Stop("请指定有定义的指标，例如费用率或累计出险频度。", "需澄清")
    return Fact("retrieve_rules", metric, text, "metric_definitions.yaml")


def number(value):
    try:
        x = float(value)
    except (TypeError, ValueError):
        return None
    return x if isfinite(x) else None


def fmt(x):
    return f"{x:.6f}".rstrip("0").rstrip(".")


def same_period(df, row):
    for col in PERIOD:
        if col in df:
            df = df[df[col].isna() if pd.isna(row[col]) else df[col].eq(row[col])]
    return df


def unique_units(df):
    keys = ["机构", "车型"]
    if df[keys].isna().any().any():
        raise Stop("机构或车型缺失，请先核对明细。")
    df = df.drop_duplicates(subset=[c for c in df if c != "来源行"])
    if df.duplicated(keys).any():
        raise Stop("同一期间同一机构车型存在多条不同记录，请核对口径。", "数据冲突")
    return df


class Report:
    def __init__(self, frame, source):
        self.df = detail_frame(frame).reset_index(drop=True)
        if "机构" in self.df and self.df["机构"].ne("全辖").any():
            self.df = self.df[self.df["机构"].ne("全辖")].reset_index(drop=True)
        self.source = source
        self.public = "SUSEP" in source
        self.alerts = self.df.index[self.df["预警等级"].isin(["yellow", "orange", "red"])].tolist() if "预警等级" in self.df else []
        digest = sha256(source.encode())
        digest.update(self.df.to_csv(index=False).encode())
        digest.update(str(frame.attrs.get("smart_validation")).encode())
        self.version = digest.hexdigest()[:16]

    def get_metric(self, row, metric):
        key = next((k for k in (metric, metric+"_万元", metric+"_元") if k in row), metric)
        x = number(row.get(key))
        if x is None:
            raise Stop(f"{metric}缺失或无效，请补充该字段。")
        unit = load_metric_definitions().get(metric, {}).get("unit", "")
        if metric == "赔案件数":
            if x < 0 or not x.is_integer():
                raise Stop("赔案件数应为非负整数。", "数据冲突")
            unit = "件"
        if metric in (COST, LOSS, FEE):
            unit = "%"
        note = ""
        if self.public:
            note = {FEE: "（假设值）", COST: "（含假设费用）", LOSS: "（GLM 估计）"}.get(metric, "")
            unit = {"元": "雷亚尔", "万元": "万雷亚尔"}.get(unit, unit)
        value = str(int(x)) if x.is_integer() else str(x)
        return Fact("get_metric", metric + note, value, f"明细 · {key} · 行 {row.get('来源行', '未标注')}", unit)

    def aggregate_alerts(self, df, level):
        df = unique_units(df)
        s = df["预警等级"]
        if not len(s) or not s.isin(LEVEL).all():
            raise Stop("当前范围缺少有效的预警等级。")
        count = int((s.eq(level) if level else s.ne("normal")).sum())
        return Fact("aggregate_alerts", LEVEL.get(level, "全部")+"预警",
                    f"{count} 条 / {len(s)} 个监测单元，占 {count/len(s):.2%}", "同期机构×车型明细，排除合计")

    def compare_metric(self, df, row, metric, portfolio=False):
        if metric not in (COST, LOSS, FEE):
            raise Stop("请选择预期成本率、预期赔付率或费用率进行保费加权对比。", "需澄清")
        cohort = df[df["车型"].eq(row["车型"])]
        if not portfolio:
            cohort = cohort[cohort["机构"].ne(row["机构"]) & cohort["预警等级"].eq("normal")]
        peers = unique_units(cohort)
        if PREMIUM not in peers or metric not in peers:
            raise Stop("缺少签单保费或对比指标。")
        p = peers[[metric, PREMIUM]].apply(pd.to_numeric, errors="coerce")
        p = p.replace([float("inf"), -float("inf")], None).dropna()
        p = p[p[PREMIUM] > 0]
        if p.empty or (portfolio and (len(p) != len(peers) or len(p) < 2)):
            raise Stop("同期同车型缺少有效分支，请检查样本量、指标和正保费。")
        avg = float((p[metric] * p[PREMIUM]).sum() / p[PREMIUM].sum())
        current = self.get_metric(row, metric)
        name = "全辖含本机构" if portfolio else "其他正常分支"
        return [current, Fact("get_peer_benchmark", f"{name}（{len(p)} 家）加权均值",
                              str(avg), "同车型 · 签单保费加权", "%"),
                Fact("compare_metric", "本条减去基准", f"{float(current.value)-avg:+.2f}", "同口径相减", "个百分点")]

    def evaluate_alert(self, row, limits):
        cost = self.get_metric(row, COST)
        x = float(row[COST])
        actual = row.get("预警等级")
        level = _level(x, limits)
        if actual not in LEVEL or list(LEVEL).index(actual) < list(LEVEL).index(level):
            raise Stop("报表与现行阈值不一致，请重新跑批。", "数据冲突")
        rules = str(row.get("触发规则", "")).strip()
        if actual != level and not rules:
            raise Stop("综合等级与成本率等级不同，缺少其他触发依据。", "数据冲突")
        facts = [cost, Fact("evaluate_alert", "综合等级", LEVEL[actual], "规则引擎 · "+(rules or "无触发")),
                 Fact("evaluate_alert", "仅按成本率判定", LEVEL[level], "最高等级优先，严格大于")]
        for k, rule_id in (("yellow", "R005"), ("orange", "R011"), ("red", "R010")):
            t = limits[k]
            facts.append(Fact("get_rule", LEVEL[k]+"线", str(t), rule_id+" · 机构车型生效阈值 · >", "%"))
        return facts

    def get_attribution(self, row):
        loss, fee = [self.get_metric(row, m) for m in (LOSS, FEE)]
        if abs(float(loss.value)+float(fee.value)-float(row[COST])) > 0.010001:
            raise Stop("赔付率与费用率之和不等于成本率，请核对原始数据。", "数据冲突")
        return [loss, fee, Fact("get_attribution", "成本构成", "预期赔付率 + 成本率1", "BR-018")]

    def lookup_action(self, row, yellow):
        from src.attribution.simple_attribution import analyze
        if self.public:
            return Fact("lookup_action", "建议核查（待人工确认）",
                        "先核实假设费用率，再核对赔案件数与承保车年。", "公开数据字段核查清单")
        result = analyze(row.copy(), yellow_threshold=yellow)
        ids = "、".join(r["rule_id"] for r in result.triggered_rules)
        if not result.suggestions:
            raise Stop("未匹配可用的处置建议。")
        return Fact("lookup_action", "建议核查（待人工确认）", "；".join(result.suggestions[:2]),
                    "attribution_rules.yaml · "+(ids or "通用构成核查"))

    def decompose(self, df, row):
        from src.dashboard.quant_panel import prepare_cells, analyze_cells
        df = unique_units(df)
        cells, reason = prepare_cells(df)
        if cells is None or len(cells) != len(df):
            raise Stop(reason or "存在无效赔案或承保车年，请补齐后分解。")
        result = analyze_cells(cells, row["机构"])
        if not result.get("log"):
            raise Stop(result["reasons"]["log"])
        parts = result["log"]["result"]
        if abs(sum(parts["contributions"].values()) - parts["total_change"]) > 1e-8:
            raise Stop("三项贡献之和与总变化不一致。", "数据冲突")
        return [Fact("get_attribution", name+"（对数贡献×100）", f"{value*100:+.3f}", "地区整体对其他地区 · 对数贡献×100")
                for name, value in result["log"]["result"]["contributions"].items()]

    def check_data_quality(self):
        issues = self.df.attrs.get("smart_validation")
        if not isinstance(issues, list):
            raise Stop("当前报表尚无数据质量校验记录。")
        return [Fact("check_data_quality", "校验记录", str(len(issues)), "全表上传校验", "条")] + [
            Fact("check_data_quality", str(i.get("rule_id", "检查项")), str(i.get("message", "")),
                 f"行 {i.get('row', '未知')}") for i in issues[:5]]
