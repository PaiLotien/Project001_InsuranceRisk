"""重构前后需要保持的类型及页面契约。"""

import inspect
import pickle
import unittest
from dataclasses import asdict, fields
from pathlib import Path

from streamlit.testing.v1 import AppTest

from src.attribution.simple_attribution import AttrItem
from src.core.models import AttributionItem


class SharedContractTests(unittest.TestCase):
    def test_attribution_item_public_names_and_serialization(self):
        values = {"dimension": "成本构成", "factor_name": "赔付率", "contribution_pct": 75.0,
                  "description": "演示", "is_primary": True}
        for cls in (AttrItem, AttributionItem):
            with self.subTest(name=cls.__name__):
                item = cls(**values)
                self.assertEqual(asdict(item), values)
                self.assertEqual(asdict(pickle.loads(pickle.dumps(item))), values)
                self.assertEqual(type(pickle.loads(pickle.dumps(item))), cls)
                self.assertTrue(repr(item).startswith(cls.__name__ + "("))
                self.assertEqual(list(inspect.signature(cls).parameters), list(values))
                self.assertEqual([f.name for f in fields(cls)], list(values))
        self.assertEqual(AttrItem.__module__, "src.attribution.simple_attribution")
        self.assertEqual(AttributionItem.__module__, "src.core.models")

    def test_quality_page_keeps_validation_without_report_catalog(self):
        path = Path(__file__).resolve().parents[1] / "src/dashboard/streamlit_app.py"
        app = AppTest.from_file(path, default_timeout=60).run()
        app.sidebar.radio[0].set_value("数据质量").run()
        self.assertFalse(app.exception)
        self.assertIn("校验设置与问题明细", [e.label for e in app.expander])
        self.assertTrue(app.success or app.warning)
        app.sidebar.radio[1].set_value("上传机构数据").run()
        self.assertFalse(app.exception)
        self.assertNotIn("数据接入与报表识别", [t.label for t in app.tabs])
        self.assertFalse(any("编号" in d.value.columns for d in app.dataframe))


def test_default_attr_model_fields_stay_equal():
    left = [(f.name, f.type, f.default) for f in fields(AttrItem)]
    right = [(f.name, f.type, f.default) for f in fields(AttributionItem)]
    assert left == right
