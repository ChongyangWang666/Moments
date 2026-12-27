import sqlite3
import struct
import unittest
import zlib
from unittest.mock import patch

from moments import geocoder


# Public landmarks / city centres. Coordinates are independent of the OSM index.
CENTRES = {
    "北京": "39.9163,116.3972", "上海": "31.2304,121.4737",
    "天津": "39.0842,117.2009", "重庆": "29.5630,106.5516",
    "河北": "38.0428,114.5149", "山西": "37.8706,112.5489",
    "内蒙古": "40.8426,111.7492", "辽宁": "41.8057,123.4315",
    "吉林": "43.8171,125.3235", "黑龙江": "45.8038,126.5349",
    "江苏": "32.0603,118.7969", "浙江": "30.24305,120.14893",
    "安徽": "31.8206,117.2272", "福建": "26.0745,119.2965",
    "江西": "28.6820,115.8579", "山东": "36.6512,117.1201",
    "河南": "34.7466,113.6254", "湖北": "30.5928,114.3055",
    "湖南": "28.2282,112.9388", "广东": "23.1291,113.2644",
    "广西": "24.77857,110.49660", "海南": "20.0440,110.1999",
    "四川": "30.5728,104.0668", "贵州": "26.6470,106.6302",
    "云南": "25.0389,102.7183", "西藏": "29.6525,91.1721",
    "陕西": "34.2658,108.9541", "甘肃": "36.0611,103.8343",
    "青海": "36.6171,101.7782", "宁夏": "38.4872,106.2309",
    "新疆": "43.8256,87.6168", "香港": "22.29881,114.17215",
    "澳门": "22.19736,113.54090", "台湾": "25.03397,121.56447",
}


class TestOfflineRegions(unittest.TestCase):
    def test_all_provincial_regions(self):
        self.assertEqual(len(CENTRES), 34)
        for prefix, raw in CENTRES.items():
            with self.subTest(location=prefix):
                place = geocoder.lookup(raw)
                self.assertTrue(place.startswith(prefix), place)
                self.assertGreaterEqual(len(place.split(" · ")), 2, place)

    def test_multiple_parents_and_direct_admin(self):
        for raw, name in [
            ("31.2397,121.4996", "上海市 · 浦东新区"),
            ("23.0207,113.7518", "广东省 · 东莞市"),
            ("30.31119,120.52316", "浙江省 · 杭州市 · 钱塘区"),
            ("30.47110,120.32965", "浙江省 · 杭州市 · 临平区"),
            ("46.6374,126.9800", "黑龙江省 · 绥化市 · 北林区"),
            ("30.8410,120.9256", "浙江省 · 嘉兴市 · 嘉善县"),
            ("32.0603,118.7969", "江苏省 · 南京市 · 玄武区"),
            ("32.072,118.76", "江苏省 · 南京市 · 鼓楼区"),
            ("26.086,119.29", "福建省 · 福州市 · 鼓楼区"),
            ("30.3684,113.4545", "湖北省 · 仙桃市"),
        ]:
            with self.subTest(location=name):
                self.assertEqual(geocoder.lookup(raw), name)

    def test_exact_keys_do_not_depend_on_query_order(self):
        # Both points would be identical when rounded to four decimal places.
        a = ("31.24344,121.47800", "上海市 · 静安区")
        b = ("31.24336,121.47800", "上海市 · 黄浦区")
        with patch.object(geocoder, "_CACHE", geocoder.OrderedDict()):
            for first, second in [(a, b), (b, a)]:
                geocoder._CACHE.clear()
                for gps, expected in [first, second, first]:
                    self.assertEqual(geocoder.lookup(gps), expected)

    def test_polygon_including_hole_and_shared_edges(self):
        def ring(x, y, size):
            return struct.pack("<I8i", 4, x, y, size, 0, 0, size, -size, 0)
        polygon = zlib.compress(ring(0, 0, 10) + ring(3, 3, 4))
        for x, y, expected in [(1, 1, True), (5, 5, False), (0, 0, True),
                               (0, 5, True), (5, 10, True), (3, 4, True),
                               (10.1, 1, False), (1, -0.1, False)]:
            with self.subTest(point=(x, y)):
                self.assertEqual(geocoder._inside_part(polygon, x, y), expected)

    def test_no_boundary_db_falls_back_to_city(self):
        with patch.object(geocoder, "_CACHE", geocoder.OrderedDict()), \
             patch.object(geocoder, "_ADMIN_CONN", None), \
             patch.object(geocoder, "_ADMIN_DB", geocoder._ADMIN_DB.with_name("missing.db")):
            self.assertEqual(geocoder.lookup("30.24305,120.14893"), "中国 · 杭州市")

    def test_database_coverage_and_license(self):
        db = sqlite3.connect(geocoder._ADMIN_DB.resolve().as_uri() + "?mode=ro", uri=True)
        self.addCleanup(db.close)
        self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
        self.assertEqual(db.execute("SELECT license FROM metadata").fetchone(), ("ODbL-1.0",))
        self.assertGreaterEqual(db.execute("SELECT COUNT(*) FROM regions").fetchone()[0], 3600)
        self.assertFalse(db.execute(
            "SELECT id FROM regions EXCEPT SELECT region FROM parts").fetchall())
        self.assertEqual(db.execute("SELECT COUNT(*) FROM bounds").fetchone(),
                         db.execute("SELECT COUNT(*) FROM parts").fetchone())
