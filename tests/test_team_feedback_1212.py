"""Replicate current team feedback without external mail or a live model."""
from pathlib import Path
import json
import numpy as np
import pandas as pd
from unittest.mock import patch
from src.alerts.pipeline import evaluate_frame
from src.advisor.context import verified_context, monitoring_context, deterministic_answer, concept_question
from src.advisor.archive import ExplanationArchive
from src.advisor import rag, service
from src.alerts.lifecycle import AlertLifecycle
from src.monitoring.anomaly import score_anomalies
from src.parser.table_blocks import read_table_blocks
from src.validation.schema import validate_frame, rule_coverage
from src.dashboard.export import report_sheets, display_frame
from src.parser.excel_loader import read_excel
from src.notification.batch import prepare_batch


def test_official_raw_quality_before_filter_and_recompute():
    data = read_excel(Path("data/official/brvehins_2011.xlsx"),sheet_name="完整数据集")
    data.loc[0,"预期成本率"]=999
    out=evaluate_frame(data)
    issues=pd.DataFrame(out.attrs["smart_validation"])
    assert "DQ151" not in set(issues.rule_id)
    assert issues[issues.rule_id.eq("DQ141")]["row"].tolist()==[2]
    assert len(out)==221 and not (out["预期成本率"]==999).any()
    assert len(report_sheets(out,checks=display_frame(issues))["数据质量"])==len(issues)
    assert "DQ114" not in set(rule_coverage(data)["规则编号"])
    assert "DQ142" not in set(rule_coverage(data)["规则编号"])  # known SUSEP settled-claim definition
    generic=data.drop(columns=["数据来源","满期赔付率","赔案件数","案均赔款_元"])
    assert "DQ142" in set(rule_coverage(generic)["规则编号"])  # do not use expected loss rate


def test_percentage_format_change_fields():
    from openpyxl import Workbook
    w=Workbook();s=w.active
    s.append(["序号","车型","单均保费","单均保费","案均赔款","案均赔款"])
    s.append(["","","当日","月环比","当日","月同比"])
    s.append([1,"家用车",2000,-.15,3000,.25])
    s["D3"].number_format="0.0%";s["F3"].number_format="0.0%"
    x=read_table_blocks(s)[0]
    assert x.loc[x["期间"].eq("月环比"),"单均保费_元"].iloc[0]==-15
    assert x.loc[x["期间"].eq("月同比"),"案均赔款"].iloc[0]==25


def test_model_cannot_rejudge_current_row_or_zero_claim():
    frame=pd.DataFrame([
        {"机构":"甲","车型":"家用车","预期成本率":92.3,"预期赔付率":65.3,"成本率1":27.0,"赔案件数":0,"累计出险频度":0,"预警等级":"yellow","签单保费_万元":100},
        {"机构":"乙","车型":"家用车","预期成本率":85,"预期赔付率":60,"成本率1":25,"预警等级":"normal","签单保费_万元":70},
        {"机构":"全辖","车型":"家用车","预期成本率":90,"预警等级":"normal","签单保费_万元":170},
    ])
    row=frame.iloc[0].to_dict()
    ctx=verified_context(row,{"yellow":90,"orange":95,"red":100},monitoring_context(frame,row),"SUSEP")
    assert "92.3% 大于 90%" in deterministic_answer("是否触发预警",ctx)
    assert "高于" in deterministic_answer("费用率会太高吗",ctx)
    assert "没有证据" in deterministic_answer("出险原因",ctx)
    assert ctx["地区监测单元数"]=="1" and ctx["黄色预警条数"]=="1"
    assert concept_question("预期成本率什么意思") and not concept_question("这里预期成本率怎么看")
    with patch.object(rag,"chat_stream",side_effect=AssertionError("must not ask model to calculate")):
        result=service.ask_advisor("请解释这条预警的原因并给出核查建议",ctx,json_mode=True)
    assert result["json"]["evidence"] and result["citation_status"].startswith("引用编号有效")


def test_citations_missing_and_bad_evidence():
    meta={"hits":[],"timing":{}}
    service._finish(meta,"一个无引用的回答",{},"问题",0,False)
    assert meta["citation_status"]=="未标注来源"
    data={"answer":"结论","evidence":[{"claim":"依据","source":""}],"suggestions":[],"uncertainty":[],"refused":False}
    service._finish(meta,json.dumps(data,ensure_ascii=False),{},"问题",0,True)
    assert meta["citation_status"]=="引用无效"


def test_production_index_and_document_whitelist(tmp_path,monkeypatch):
    kb=tmp_path/"knowledge";(kb/"平台规则").mkdir(parents=True)
    (kb/"平台规则"/"核心指标口径速查.md").write_text("预期成本率定义",encoding="utf-8")
    (kb/"项目立项书.md").write_text("内部项目私密信息",encoding="utf-8")
    monkeypatch.setattr(rag,"KNOWLEDGE_DIR",kb)
    assert len(list(rag.iter_chunks()))==1
    idx=tmp_path/"index";idx.mkdir()
    (idx/"manifest.json").write_text(json.dumps({"embed_model":"test"}),encoding="utf-8")
    monkeypatch.setattr(rag,"INDEX_DIR",idx)
    import pytest
    with pytest.raises(FileNotFoundError):
        rag.KnowledgeIndex()


def test_group_fallback_and_case_revisions(tmp_path):
    d=pd.DataFrame({"机构":[str(i) for i in range(7)],"车型":["A"]*6+["B"],"预期成本率":[80,80,81,82,79,100,70]})
    r=score_anomalies(d,["预期成本率"],group_standardize=True)
    assert r.loc[5,"direction"]=="偏高" and "全体" in r.loc[6,"baseline_scope"]
    life=AlertLifecycle(tmp_path/"cases.db")
    i=life.create("甲",10,now=0)
    life.transition(i,"已确认","核对",now=1)
    life.revise(i,"改派",owner="乙",now=2)
    life.append_note(i,"过程记录",now=3)
    life.revise(i,"退回",rollback=True,now=4)
    assert life.get(i)["status"]=="新建" and life.get(i)["owner"]=="乙"
    assert life.escalate_overdue(now=11)==1 and life.escalate_overdue(now=12)==0
    assert life.escalation_notices()[0]["status"]=="待核对上级收件人"
    life.revise(i,"作废",void=True)
    assert life.get(i)["status"]=="已作废"
    archive=ExplanationArchive(tmp_path/"cases.db")
    archive.save("ref","fp",{"data":"解释"})
    assert archive.list("ref")[0][2]=={"data":"解释"}


def test_unified_notification_override_dedup():
    data=pd.DataFrame([{"机构":"湖北","车型":"家用车","预警等级":"yellow","预期成本率":91}])
    items=prepare_batch(data,90,to_override="tester@example.invalid",additional_cc="tester@example.invalid;cc@example.invalid")
    assert items[0]["to"]==["tester@example.invalid"]
    assert "cc@example.invalid" in items[0]["cc"] and "tester@example.invalid" not in items[0]["cc"]


def test_configured_supervisor_auto_notice_is_idempotent(tmp_path):
    from types import SimpleNamespace
    calls=[]
    def fake(subject,body,to,cc):
        calls.append((subject,body,to))
        return SimpleNamespace(status="success",mode="mock")
    life=AlertLifecycle(tmp_path/"cases.db")
    ident=life.create("甲",0,supervisor_email="manager@example.invalid",auto_escalation=True)
    assert life.check_and_notify(sender=fake)==1
    assert life.check_and_notify(sender=fake)==0
    assert len(calls)==1 and calls[0][2]==["manager@example.invalid"]
    assert life.escalation_notices()[0]["status"]=="模拟成功"
