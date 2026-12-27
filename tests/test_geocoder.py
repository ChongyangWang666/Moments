import unittest

from moments import geocoder


class TestGeocoder(unittest.TestCase):
    def test_parse_and_format_coords(self):
        self.assertEqual(geocoder.parse_coords("31.23040, 121.47370"), (31.2304, 121.4737))
        self.assertEqual(geocoder.parse_coords("+31.2304+121.4737+015.000/"), (31.2304, 121.4737))
        self.assertEqual(geocoder.parse_coords("-33.8688+151.2093/"), (-33.8688, 151.2093))
        self.assertEqual(geocoder.format_coords("+31.2304+121.4737+015.000/"), "31.23040, 121.47370")
        self.assertIsNone(geocoder.parse_coords(""))
        self.assertIsNone(geocoder.parse_coords("not a coordinate"))
        self.assertIsNone(geocoder.parse_coords("99.0, 120.0"))

    def test_china_regions_and_deduplication(self):
        self.assertEqual(geocoder.lookup("31.23040, 121.47370"), "上海市 · 黄浦区")
        self.assertEqual(geocoder.lookup("+39.9163+116.3972+043.0/"), "北京市 · 东城区")
        self.assertEqual(geocoder.lookup("30.24305, 120.14893"), "浙江省 · 杭州市 · 西湖区")
        self.assertEqual(geocoder.lookup("31.38559, 120.98074"), "江苏省 · 苏州市 · 昆山市")
        self.assertEqual(geocoder.lookup("24.77857, 110.49660"), "广西壮族自治区 · 桂林市 · 阳朔县")
        self.assertEqual(geocoder.lookup("22.29881, 114.17215"), "香港特别行政区 · 油尖旺区")
        self.assertEqual(geocoder.lookup("22.19736, 113.54090"), "澳门特别行政区 · 花王堂区")
        self.assertEqual(geocoder.lookup("25.03397, 121.56447"), "台湾省 · 台北市 · 信义区")

    def test_global_fallback_and_ocean(self):
        self.assertEqual(geocoder.lookup("35.68950, 139.69170"), "日本 · 东京")
        self.assertEqual(geocoder.lookup("40.75800, -73.98550"), "美国 · 纽约 · Times Square")
        self.assertIn("巴黎", geocoder.lookup("48.85837, 2.29448"))
        self.assertEqual(geocoder.lookup("-33.86880, 151.20930"), "澳大利亚 · 悉尼")
        self.assertEqual(geocoder.lookup("13.75630, 100.50180"), "泰国 · 曼谷")
        self.assertEqual(geocoder.lookup("1.35210, 103.81980"), "新加坡 · Thomson")
        self.assertEqual(geocoder.lookup("0.00000, -140.00000"), "")
