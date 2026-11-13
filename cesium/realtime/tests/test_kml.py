import ast
import os
from pathlib import Path
import tempfile
import unittest
import xml.etree.ElementTree as ET
from output.img2kml import write_kml
from realtime.tests.test_math import original_source


class KmlTests(unittest.TestCase):
    def setUp(self):
        self.corners = {"ll": (120.1, 30.1), "lr": (120.2, 30.1), "ur": (120.2, 30.2), "ul": (120.1, 30.2)}

    def test_legacy_template_bytes(self):
        node = next(n for n in ast.walk(ast.parse(original_source())) if isinstance(n, ast.Assign)
                    and any(isinstance(t, ast.Name) and t.id == "doc_str" for t in n.targets))
        template = ast.literal_eval(node.value.func.value)
        values = dict(name="test", img_name="test.JPG", rotation_deg=17.3, image_size="100x80")
        for key, (lon, lat) in self.corners.items():
            values["lon_" + key], values["lat_" + key] = lon, lat
        expected = template.format(**values).replace("\n", os.linesep).encode("utf-8")
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "test.kml"
            write_kml(p, "test", "test.JPG", self.corners, {"rotation_deg": 17.3, "image_size": "100x80"})
            self.assertEqual(p.read_bytes(), expected)
            tree = ET.parse(p)
            self.assertEqual(tree.find(".//{*}Data[@name='rotation_deg']/{*}value").text, "17.3")
            text = tree.find(".//{*}coordinates").text.split()
            self.assertEqual(text[0], "120.1,30.1,0")

    def test_box_and_escaped_values(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "test.kml"
            write_kml(p, "A&B", "img.png?a=1&b=2", self.corners,
                      {"rotation_deg": 0, "image_size": "100x80", "status": "x<y"}, mode="box")
            tree = ET.parse(p)
            self.assertIsNone(tree.find(".//{*}LatLonQuad"))
            self.assertEqual(tree.find(".//{*}north").text, "30.2")
            self.assertEqual(tree.find(".//{*}name").text, "A&B")
            self.assertEqual(tree.find(".//{*}Data[@name='status']/{*}value").text, "x<y")
