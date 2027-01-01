"""声明式校验：原始行位置独立于 DataFrame 索引，百分数采用 0–100 单位。"""

from pathlib import Path
from collections import Counter
import numpy as np
import pandas as pd
import pandera.pandas as pa
import yaml
from src.utils.helpers import is_total_row

ROOT = Path(__file__).resolve().parents[2]
ISSUE_COLUMNS = ["sheet", "row", "column", "rule_id", "severity", "message"]


def validate_frame(frame, sheet="", first_data_row=2, report="T2", share_tolerance=None):
    config = yaml.safe_load((ROOT / "config/data_quality_rules.yaml").read_text(encoding="utf-8"))
    df = frame.reset_index(drop=True).copy()
    issues = []
    # 仅映射口径明确等价的字段；签单保费原字段以元计。
    aliases = {}
    if "签单保费" not in df and "签单保费_万元" in df:
        df["签单保费"] = pd.to_numeric(df["签单保费_万元"], errors="coerce") * 10000
        aliases["签单保费"] = "签单保费_万元"
    if "原表预期成本率" in df:
        df["预期成本率"] = df["原表预期成本率"]
        aliases["预期成本率"] = "原表预期成本率"
    # 只在已知同口径的金额、案件数字段齐备时计算已决赔款；不使用预期赔付率。
    derived_claims = False
    if "赔款" not in df and {"赔案件数","案均赔款_元"}.issubset(df):
        count = pd.to_numeric(df["赔案件数"],errors="coerce")
        avg = pd.to_numeric(df["案均赔款_元"],errors="coerce")
        df["赔款"] = (count * avg).where(count.ne(0),0)
        derived_claims = True
        aliases["赔款"] = "案均赔款_元"
    if "赔付率" not in df:
        if "经验赔付率" in df:
            df["赔付率"] = df["经验赔付率"]
            aliases["赔付率"] = "经验赔付率"
        elif "满期赔付率" in df and "数据来源" in df and df["数据来源"].astype(str).str.contains("SUSEP").all():
            # 仓内公开数据的“满期赔付率”字段为已决赔款/签单保费，其他来源不可自行等同。
            df["赔付率"] = df["满期赔付率"]
            aliases["赔付率"] = "满期赔付率"

    def add(rule, positions, column, message):
        for pos in positions:
            source_row = (
                df.iloc[pos].get("来源行号", df.iloc[pos].get("来源行", first_data_row + pos))
                if pos is not None
                else None
            )
            issues.append(
                dict(
                    sheet=(df.iloc[pos].get("来源Sheet", sheet) if pos is not None else sheet),
                    row=source_row,
                    column=aliases.get(column, column),
                    rule_id=rule["id"],
                    severity=rule.get("severity", "error"),
                    message=message,
                )
            )

    business = {r["id"]: r for r in config.get("rules", [])}
    for rule in config["schema_rules"]:
        if not rule.get("enabled", True):
            continue
        if rule["id"] in business:
            if not business[rule["id"]].get("enabled", True):
                continue
            if rule["id"] == "DQ001":
                rule = {**rule, "tolerance": business["DQ001"].get("tolerance_percentage_points", 1.0) if share_tolerance is None else float(share_tolerance)}
        col, kind = rule.get("column"), rule["kind"]
        if kind in ("required", "numeric", "range", "text"):
            if col not in df:
                if kind == "required":
                    add(rule, [None], col, "未识别到列或整列为空（列级）")
                continue
            if kind == "required" and (df[col].isna() | df[col].astype(str).str.strip().eq("")).all():
                add(rule, [None], col, "整列为空（列级）")
                continue
            if kind == "required":
                check = pa.Check(lambda s: s.notna() & s.astype(str).str.strip().ne(""), ignore_na=False)
            elif kind == "text":
                check = pa.Check(lambda s: s.map(lambda v: isinstance(v, str)), ignore_na=False)
            elif kind == "numeric":
                check = pa.Check(lambda s: np.isfinite(pd.to_numeric(s, errors="coerce")), ignore_na=False)
            else:
                check = pa.Check(
                    lambda s: pd.to_numeric(s, errors="coerce").between(rule["min"], rule["max"]), ignore_na=False
                )
            schema = pa.DataFrameSchema({col: pa.Column(None, checks=check, nullable=True)}, strict=False)
            try:
                schema.validate(df[[col]], lazy=True)
            except pa.errors.SchemaErrors as exc:
                positions = sorted({int(i) for i in exc.failure_cases["index"] if pd.notna(i)})
                add(rule, positions, col, rule["name"])
        elif kind == "formula" and set(rule["inputs"] + [col]).issubset(df):
            a, b = [pd.to_numeric(df[c], errors="coerce") for c in rule["inputs"]]
            expected = a + b if rule["operation"] == "sum" else a.div(b.where(b.ne(0))) * 100
            actual = pd.to_numeric(df[col], errors="coerce")
            bad = ~np.isfinite(expected) | ~np.isfinite(actual) | (actual - expected).abs().gt(rule["tolerance"])
            for i in np.flatnonzero(bad):
                message = rule["name"]
                if col == "预期成本率" and np.isfinite(expected.iloc[i]) and np.isfinite(actual.iloc[i]):
                    row = df.iloc[i]
                    message = (f"{row.get('机构', '')} {row.get('车型', '')}：原表成本率 {actual.iloc[i]:g}%，"
                               f"赔付率 {a.iloc[i]:g}% + 费用率 {b.iloc[i]:g}% = {expected.iloc[i]:g}%，"
                               f"原表与计算值相差 {actual.iloc[i]-expected.iloc[i]:+.2f} 个百分点。")
                add(rule, [i], col, message)
        elif kind in ("total_required", "total_sum", "share") and {"机构", "车型"}.issubset(df):
            if kind == "share" and report not in ("T1", "T2"):
                continue
            if kind != "total_required" and col not in df:
                continue
            group_columns = [c for c in ["机构", "来源Sheet", "数据区块", "期间", "表类型"] if c in df]
            for _, group in df.groupby(group_columns, dropna=False, sort=False):
                if kind == "share" and "表类型" in group and not group["表类型"].eq("主表").all():
                    continue
                totals = group[group.apply(is_total_row, axis=1)]
                details = group[~group.apply(is_total_row, axis=1)]
                if kind == "total_required":
                    if len(totals) != 1:
                        add(rule, list(group.index[:1]), "车型", "每机构须有且只有一条合计行")
                elif kind == "share":
                    values = pd.to_numeric(details[col], errors="coerce")
                    if not len(values) or values.isna().any() or abs(values.sum() - 100) > rule["tolerance"]:
                        total = "明细不全，无法合计" if values.empty or values.isna().any() else f"合计 {values.sum():g}%"
                        add(rule, list(group.index[:1]), col,
                            f"{group.iloc[0]['机构']} 保费占比{total}，目标 100%（容差 ±{rule['tolerance']:g} 个百分点）。")
                elif len(totals) == 1:
                    values = pd.to_numeric(details[col], errors="coerce")
                    total = pd.to_numeric(totals[col], errors="coerce").iloc[0]
                    tolerance = rule["tolerance"]
                    if col == "签单保费" and aliases.get(col) == "签单保费_万元":
                        # 源表以万元保留两位小数，每行最多半个最小单位的舍入误差。
                        tolerance = max(tolerance * 10000, (len(details) + 1) * 50)
                    if col == "赔款" and derived_claims:
                        # 案均赔款按元舍入，已决赔款重建允许每案半元累计舍入。
                        tolerance = max(tolerance, float(pd.to_numeric(group["赔案件数"],errors="coerce").abs().sum())/2)
                    if values.isna().any() or not np.isfinite(total) or abs(values.sum() - total) > tolerance + 1e-8:
                        add(rule, list(totals.index), col, rule["name"])
    daily = business.get("DQ003", {})
    if daily.get("enabled", False) and {"当日值", "当月天数", "当月总值"}.issubset(df):
        actual = pd.to_numeric(df["当日值"], errors="coerce") * pd.to_numeric(df["当月天数"], errors="coerce")
        expected = pd.to_numeric(df["当月总值"], errors="coerce")
        bad = (
            ~np.isfinite(actual)
            | ~np.isfinite(expected)
            | (actual - expected).abs().gt(expected.abs().mul(daily.get("ratio_tolerance", 0.2)).clip(lower=1))
        )
        add(
            {**daily, "severity": "warning"},
            list(np.flatnonzero(bad)),
            "当月总值",
            "当日×当月天数与当月总值偏离（仅作提示）",
        )
    return pd.DataFrame(issues, columns=ISSUE_COLUMNS)


def top3(issues):
    if issues.empty: return []
    counts = Counter(zip(issues["rule_id"], issues["message"]))
    return [{"rule_id": r, "message": m, "count": n} for (r, m), n in counts.most_common(3)]


def rule_coverage(frame):
    """列举未执行规则及缺少口径，不将其计为数据错误。"""
    config = yaml.safe_load((ROOT / "config/data_quality_rules.yaml").read_text(encoding="utf-8"))
    cols = set(frame.columns)
    if "签单保费_万元" in cols:
        cols.add("签单保费")
    if {"赔案件数","案均赔款_元"}.issubset(cols):
        cols.add("赔款")
    if "经验赔付率" in cols or ("满期赔付率" in cols and "数据来源" in cols and frame["数据来源"].astype(str).str.contains("SUSEP").all()):
        cols.add("赔付率")
    result = []
    for rule in config["schema_rules"]:
        if not rule.get("enabled", True):
            continue
        required = set(rule.get("inputs", [])) | {rule.get("column")}
        if rule["kind"] in ("share", "total_required", "total_sum"):
            required.update({"机构", "车型"})
        missing = required - cols - {None}
        if missing and rule["kind"] != "required":
            result.append({"规则编号": rule["id"], "说明": "未执行：缺少同口径字段 " + "、".join(sorted(missing))})
    return pd.DataFrame(result, columns=["规则编号", "说明"])
