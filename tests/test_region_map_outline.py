"""区域地图对台湾、香港、澳门的缺数处理。

规则：三地没有监测数据时，只用仓库内已有真实边界描灰色轮廓，既不虚构边界也不虚构数值；
有数据时与其它省份一样正常填色。测试只调用地图模块，不涉及 streamlit_app.py，也不渲染图片。
"""

import json
from unittest.mock import patch

import pandas as pd
import plotly.graph_objects as go

from src.alerts.thresholds import _level, configured_thresholds
from src.dashboard.region_map import (
    MAP_PATH,
    SPECIAL_GEO_NAMES,
    _geometry_rings,
    _outline_traces,
    load_china_geojson,
    render_region_map,
)

LEVEL_VALUE = {"normal": 0, "yellow": 1, "orange": 2, "red": 3}


def _row(branch, cost, premium=100.0):
    return dict(机构=branch, 车型="家用车", 预期成本率=cost, 签单保费_万元=premium)


def _render(frame, focus_branch="全辖"):
    """调用地图模块，捕获生成的 Plotly 图形与提示，不真正渲染页面。"""
    # 只替换地图模块内部的 st 引用，避免动到全局 streamlit 模块。
    with patch("src.dashboard.region_map.st") as st_mock:
        render_region_map(frame, focus_branch)
    chart = st_mock.plotly_chart
    figure = chart.call_args.args[0] if chart.called else None
    return figure, st_mock.warning


def _choropleth(figure):
    return next(trace for trace in figure.data if isinstance(trace, go.Choropleth))


def _outline_traces_in(figure):
    return [
        trace
        for trace in figure.data
        if isinstance(trace, go.Scattergeo) and trace.mode == "lines"
    ]


def _file_points(name):
    """直接从仓库边界文件取该区域的坐标点，作为“真实边界”的基准。"""
    raw = json.loads(MAP_PATH.read_text(encoding="utf-8"))
    points = []
    for feature in raw["features"]:
        if (feature.get("properties") or {}).get("name") != name:
            continue
        for ring in _geometry_rings(feature.get("geometry") or {}):
            points.extend((p[0], p[1]) for p in ring if len(p) >= 2)
    return points


def _feature_names():
    return [f.get("properties", {}).get("name", "") for f in load_china_geojson()["features"]]


def test_missing_regions_get_gray_outline_instead_of_risk_fill():
    figure, warning = _render(pd.DataFrame([_row("湖北", 105.0)]))
    locations = set(_choropleth(figure).locations)
    for name in SPECIAL_GEO_NAMES:
        assert name not in locations, "无数据的台/港/澳不应被填成任何风险等级"
    assert {str(trace.name) for trace in _outline_traces_in(figure)} == set(SPECIAL_GEO_NAMES)
    assert not warning.called, "边界文件里有三地真实边界，不应提示缺失"


def test_outline_uses_only_existing_boundary_coordinates():
    figure, _ = _render(pd.DataFrame([_row("湖北", 105.0)]))
    drawn = {str(trace.name): trace for trace in _outline_traces_in(figure)}
    for name in SPECIAL_GEO_NAMES:
        real = _file_points(name)
        assert real, f"仓库边界文件应包含 {name} 的真实边界"
        points = [(lon, lat) for lon, lat in zip(drawn[name].lon, drawn[name].lat) if lon is not None]
        assert set(points) <= set(real), "轮廓不应出现边界文件里没有的坐标"
        assert len(points) == len(real), "既有边界应原样描出，不增点也不漏点"


def test_outline_carries_no_invented_values():
    traces = _outline_traces(load_china_geojson(), list(SPECIAL_GEO_NAMES))
    assert len(traces) == len(SPECIAL_GEO_NAMES)
    for trace in traces:
        assert trace.mode == "lines"
        assert getattr(trace, "z", None) is None and trace.customdata is None
        assert getattr(trace, "locations", None) is None
        assert trace.fill in (None, "none"), "只描边，不填充颜色"
        assert trace.line.color, "灰色轮廓需要有描边颜色"
        assert "暂无监测数据" in trace.text[0], "悬停只说明无数据，不给虚构数值"


def test_regions_with_data_display_normally():
    thresholds = configured_thresholds()
    frame = pd.DataFrame([_row("台湾", 105.0), _row("香港", 97.0)])
    figure, _ = _render(frame)
    choropleth = _choropleth(figure)
    locations = list(choropleth.locations)
    assert "台湾省" in locations and "香港特别行政区" in locations
    assert choropleth.z[locations.index("台湾省")] == LEVEL_VALUE[_level(105.0, thresholds)]
    assert choropleth.z[locations.index("香港特别行政区")] == LEVEL_VALUE[_level(97.0, thresholds)]
    assert {str(trace.name) for trace in _outline_traces_in(figure)} == {"澳门特别行政区"}, (
        "仅有数据的两地退出轮廓层，无数据的澳门仍按既有边界描灰"
    )


def test_other_provinces_keep_existing_baseline():
    frame = pd.DataFrame([_row("湖北", 105.0)])
    figure, _ = _render(frame)
    choropleth = _choropleth(figure)
    locations = list(choropleth.locations)
    expected = [name for name in _feature_names() if name]
    assert len(locations) == len(expected) - len(SPECIAL_GEO_NAMES)
    assert "吉林省" in locations and choropleth.z[locations.index("吉林省")] == 0


def test_empty_frame_still_shows_all_three_outlines():
    figure, warning = _render(pd.DataFrame())
    assert {str(trace.name) for trace in _outline_traces_in(figure)} == set(SPECIAL_GEO_NAMES)
    assert not warning.called


def test_missing_boundary_is_reported_not_fabricated():
    raw = json.loads(MAP_PATH.read_text(encoding="utf-8"))
    trimmed = {
        "type": "FeatureCollection",
        "features": [
            f for f in raw["features"] if (f.get("properties") or {}).get("name") != "台湾省"
        ],
    }
    with patch("src.dashboard.region_map.load_china_geojson", return_value=trimmed):
        figure, warning = _render(pd.DataFrame([_row("湖北", 105.0)]))
    assert {str(trace.name) for trace in _outline_traces_in(figure)} == {
        "香港特别行政区",
        "澳门特别行政区",
    }, "缺少真实边界时不能凭空补一条轮廓"
    assert warning.called and "台湾省" in warning.call_args.args[0]


def test_focus_on_special_branch_keeps_outline_when_no_data():
    figure, _ = _render(pd.DataFrame([_row("湖北", 105.0)]), focus_branch="湖北")
    assert {str(trace.name) for trace in _outline_traces_in(figure)} == set(SPECIAL_GEO_NAMES)
