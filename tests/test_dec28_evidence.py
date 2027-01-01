import pandas as pd
import pytest


def test_example_does_not_switch_alert(tmp_path):
    from pathlib import Path
    from unittest.mock import patch
    from streamlit.testing.v1 import AppTest
    from streamlit.runtime.uploaded_file_manager import UploadedFile, UploadedFileRec
    from streamlit.proto.Common_pb2 import FileURLs

    csv = pd.DataFrame([sample()]).to_csv(index=False).encode()
    upload = UploadedFile(UploadedFileRec("dec28", "one.csv", "text/csv", csv), FileURLs())
    with patch("src.config.threshold_store.DB_PATH", tmp_path / "limits.db"), patch(
        "streamlit.delta_generator.DeltaGenerator.file_uploader", return_value=upload
    ):
        app = AppTest.from_file(str(Path("src/dashboard/streamlit_app.py").resolve()), default_timeout=90).run()
        app.sidebar.radio[0].set_value("归因分析")
        app.sidebar.radio[1].set_value("上传机构数据").run()
        for enabled in (True, False):
            app.toggle(key="quant_brazil").set_value(enabled).run()
            assert not app.exception
            assert ("对标地区" in [x.label for x in app.selectbox]) == enabled
            assert "上海" in app.selectbox(key="attr_branch").options
from src.advisor.context import monitoring_context, verified_context
from src.advisor.service import ask_advisor, _nums
from src.validation.schema import validate_frame


def sample():
    return dict(机构="上海", 车型="企业车", 预警等级="orange", 触发规则="R005、R011",
                预期成本率=100., 预期赔付率=77.2, 成本率1=22.8, 签单保费_万元=10.34,
                累计出险频度=25., 单均保费_元=3261., 期间="当日")


def context(loss=57.06, fee=20.51):
    row = sample()
    peer = dict(row, 机构="甲", 预警等级="normal", 预期赔付率=loss, 成本率1=fee,
                预期成本率=loss+fee, 累计出险频度=19.44, 单均保费_元=4073.02)
    frame = pd.DataFrame([row, peer, dict(peer, 期间="当月", 预期成本率=0)])
    return verified_context(row, dict(yellow=90, orange=95, red=100),
                            monitoring_context(frame, row), "上传")


@pytest.mark.parametrize("question,expected", [
    ("这条预警为什么是橙色？主要是什么因素导致的？", ["严格大于", "22.43", "频度偏高", "赔付率向上"]),
    ("费用率在公开数据里有吗？系统是怎么处理的？", ["24–30%", "22.8%", "当前按报表"]),
    ("这条预警先核查哪些数据与口径？", ["10.34 万元", "分母"]),
    ("按当前结论，下一步处置建议是什么？", ["责任人", "复测"]),
])
def test_demo_evidence(question, expected):
    result = ask_advisor(question, context(), use_cache=False)
    assert all(word in result["raw"] for word in expected)
    assert not result["untraced_numbers"] and "[K编号]" not in result["raw"]


def test_reverse_and_no_peer():
    q = "这条预警为何触发？"
    assert "费用率向上" in ask_advisor(q, context(76, 10))["raw"]
    ctx = verified_context(sample(), dict(yellow=90, orange=95, red=100))
    assert "暂无有效" in ask_advisor(q, ctx)["raw"]
    assert _nums("成本率 1 为 22.8%，额外 77%") == {22.8, 77}


def test_quality_shows_real_values():
    df = pd.DataFrame([dict(sample(), 原表预期成本率=92., 保费占比=82.)])
    issues = validate_frame(df)
    messages = " ".join(issues.message)
    assert "92%" in messages and "77.2% + 费用率 22.8% = 100%" in messages
    assert "合计 82%" in messages
