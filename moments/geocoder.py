"""Offline reverse geocoding: OSM administrative polygons for China + GeoNames R-Tree globally."""
from collections import OrderedDict
import itertools
import math
from pathlib import Path
import re
import sqlite3
import struct
import threading
import zlib

_PAIR_RE = re.compile(r"^\s*([+-]?\d+(?:\.\d+)?)\s*,\s*([+-]?\d+(?:\.\d+)?)\s*$")
_ISO6709_RE = re.compile(r"^\s*([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)(?:[+-]\d+(?:\.\d+)?)?/?\s*$")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")

_WORLD_DB = Path(__file__).parent / "data" / "world_cities.sqlite3"
_LOCK = threading.Lock()
_CACHE: OrderedDict[tuple[float, float], str] = OrderedDict()
_CACHE_LIMIT = 10_000
_ADMIN_DB = _WORLD_DB.with_name("china_admin.db")
_ADMIN_CONN = None
_WORLD_CONN = None
_WORLD_TRIED = False

COUNTRIES = {
    "AD": "安道尔", "AE": "阿联酋", "AF": "阿富汗", "AG": "安提瓜和巴布达", "AL": "阿尔巴尼亚",
    "AM": "亚美尼亚", "AO": "安哥拉", "AQ": "南极洲", "AR": "阿根廷", "AT": "奥地利",
    "AU": "澳大利亚", "AZ": "阿塞拜疆", "BA": "波黑", "BB": "巴巴多斯", "BD": "孟加拉国",
    "BE": "比利时", "BF": "布基纳法索", "BG": "保加利亚", "BH": "巴林", "BI": "布隆迪",
    "BJ": "贝宁", "BN": "文莱", "BO": "玻利维亚", "BR": "巴西", "BS": "巴哈马",
    "BT": "不丹", "BW": "博茨瓦纳", "BY": "白俄罗斯", "BZ": "伯利兹", "CA": "加拿大",
    "CD": "刚果(金)", "CF": "中非", "CG": "刚果(布)", "CH": "瑞士", "CI": "科特迪瓦",
    "CL": "智利", "CM": "喀麦隆", "CN": "中国", "CO": "哥伦比亚", "CR": "哥斯达黎加",
    "CU": "古巴", "CV": "佛得角", "CY": "塞浦路斯", "CZ": "捷克", "DE": "德国",
    "DJ": "吉布提", "DK": "丹麦", "DM": "多米尼克", "DO": "多米尼加", "DZ": "阿尔及利亚",
    "EC": "厄瓜多尔", "EE": "爱沙尼亚", "EG": "埃及", "ER": "厄立特里亚", "ES": "西班牙",
    "ET": "埃塞俄比亚", "FI": "芬兰", "FJ": "斐济", "FO": "法罗群岛", "FR": "法国",
    "GA": "加蓬", "GB": "英国", "GD": "格林纳达", "GE": "格鲁吉亚", "GF": "法属圭亚那",
    "GH": "加纳", "GI": "直布罗陀", "GL": "格陵兰", "GM": "冈比亚", "GN": "几内亚",
    "GQ": "赤道几内亚", "GR": "希腊", "GT": "危地马拉", "GU": "关岛", "GW": "几内亚比绍",
    "GY": "圭亚那", "HK": "香港特别行政区", "HN": "洪都拉斯", "HR": "克罗地亚", "HT": "海地",
    "HU": "匈牙利", "ID": "印度尼西亚", "IE": "爱尔兰", "IL": "以色列", "IN": "印度",
    "IQ": "伊拉克", "IR": "伊朗", "IS": "冰岛", "IT": "意大利", "JM": "牙买加",
    "JO": "约旦", "JP": "日本", "KE": "肯尼亚", "KG": "吉尔吉斯斯坦", "KH": "柬埔寨",
    "KI": "基里巴斯", "KM": "科摩罗", "KP": "朝鲜", "KR": "韩国", "KW": "科威特",
    "KY": "开曼群岛", "KZ": "哈萨克斯坦", "LA": "老挝", "LB": "黎巴嫩", "LC": "圣卢西亚",
    "LI": "列支敦士登", "LK": "斯里兰卡", "LR": "利比里亚", "LS": "莱索托", "LT": "立陶宛",
    "LU": "卢森堡", "LV": "拉脱维亚", "LY": "利比亚", "MA": "摩洛哥", "MC": "摩纳哥",
    "MD": "摩尔多瓦", "ME": "黑山", "MG": "马达加斯加", "MK": "北马其顿", "ML": "马里",
    "MM": "缅甸", "MN": "蒙古", "MO": "澳门特别行政区", "MP": "北马里亚纳群岛", "MR": "毛里塔尼亚",
    "MT": "马耳他", "MU": "毛里求斯", "MV": "马尔代夫", "MW": "马拉维", "MX": "墨西哥",
    "MY": "马来西亚", "MZ": "莫桑比克", "NA": "纳米比亚", "NC": "新喀里多尼亚", "NE": "尼日尔",
    "NG": "尼日利亚", "NI": "尼加拉瓜", "NL": "荷兰", "NO": "挪威", "NP": "尼泊尔",
    "NZ": "新西兰", "OM": "阿曼", "PA": "巴拿马", "PE": "秘鲁", "PF": "法属波利尼西亚",
    "PG": "巴布亚新几内亚", "PH": "菲律宾", "PK": "巴基斯坦", "PL": "波兰", "PR": "波多黎各",
    "PS": "巴勒斯坦", "PT": "葡萄牙", "PW": "帕劳", "PY": "巴拉圭", "QA": "卡塔尔",
    "RE": "留尼汪", "RO": "罗马尼亚", "RS": "塞尔维亚", "RU": "俄罗斯", "RW": "卢旺达",
    "SA": "沙特阿拉伯", "SB": "所罗门群岛", "SC": "塞舌尔", "SD": "苏丹", "SE": "瑞典",
    "SG": "新加坡", "SI": "斯洛文尼亚", "SK": "斯洛伐克", "SL": "塞拉利昂", "SM": "圣马力诺",
    "SN": "塞内加尔", "SO": "索马里", "SR": "苏里南", "SS": "南苏丹", "ST": "圣多美和普林西比",
    "SV": "萨尔瓦多", "SY": "叙利亚", "SZ": "斯威士兰", "TC": "特克斯和凯科斯群岛", "TD": "乍得",
    "TG": "多哥", "TH": "泰国", "TJ": "塔吉克斯坦", "TL": "东帝汶", "TM": "土库曼斯坦",
    "TN": "突尼斯", "TO": "汤加", "TR": "土耳其", "TT": "特立尼达和多巴哥", "TW": "台湾省",
    "TZ": "坦桑尼亚", "UA": "乌克兰", "UG": "乌干达", "US": "美国", "UY": "乌拉圭",
    "UZ": "乌兹别克斯坦", "VA": "梵蒂冈", "VC": "圣文森特和格林纳丁斯", "VE": "委内瑞拉",
    "VI": "美属维尔京群岛", "VN": "越南", "VU": "瓦努阿图", "WS": "萨摩亚", "YE": "也门",
    "ZA": "南非", "ZM": "赞比亚", "ZW": "津巴布韦",
}


def parse_coords(raw):
    """Parse EXIF 'lat, lon' or QuickTime ISO 6709 strings into (lat, lon)."""
    if not raw:
        return None
    text = str(raw).strip()
    m = _PAIR_RE.match(text) or _ISO6709_RE.match(text)
    if not m:
        return None
    try:
        lat, lon = float(m[1]), float(m[2])
    except ValueError:
        return None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None
    return lat, lon


def format_coords(raw):
    coords = parse_coords(raw)
    if coords is None:
        return str(raw or "").strip()
    return f"{coords[0]:.5f}, {coords[1]:.5f}"


def _haversine_km(lat1, lon1, lat2, lon2):
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))


def _inside_part(raw, x, y):
    """Even/odd rule over the exterior and its holes. Edges are inclusive.

    Ring vertices are delta-encoded signed E7 pairs; the final edge is implicit.
    A point exactly on a shared edge uses the stable SQL priority below.
    """
    packed = memoryview(zlib.decompress(raw))
    pos = 0
    inside = False
    while pos < len(packed):
        size, = struct.unpack_from("<I", packed, pos)
        pos += 4
        end = pos + 8 * size
        if size < 3 or end > len(packed):
            raise ValueError("Invalid OSM polygon")
        points = struct.iter_unpack("<ii", packed[pos:end])
        first = next(points)
        ax, ay = first
        for delta in itertools.chain(points, (None,)):
            if delta is None:
                bx, by = first
            else:
                bx, by = ax + delta[0], ay + delta[1]
            if (ay <= y <= by) or (by <= y <= ay):
                cross = (bx - ax) * (y - ay) - (by - ay) * (x - ax)
                if cross == 0 and min(ax, bx) <= x <= max(ax, bx):
                    return True
                if (ay > y) != (by > y) and (cross > 0) == (by > ay):
                    inside = not inside
            ax, ay = bx, by
        pos = end
    return inside


def _cn_lookup(lat, lon):
    global _ADMIN_CONN
    if not (3 <= lat <= 55 and 72 <= lon <= 136):
        return ""
    try:
        if _ADMIN_CONN is None:
            db = sqlite3.connect(_ADMIN_DB.resolve().as_uri() + "?mode=ro&immutable=1",
                                 uri=True, check_same_thread=False)
            if db.execute("PRAGMA user_version").fetchone() != (1,):
                db.close()
                return ""
            _ADMIN_CONN = db
        # Fetch large compressed BLOBs only for candidates we actually inspect.
        candidates = _ADMIN_CONN.execute("""
            SELECT p.id, r.name
              FROM bounds b JOIN parts p ON b.id=p.id JOIN regions r ON p.region=r.id
             WHERE b.west<=? AND b.east>=? AND b.south<=? AND b.north>=?
             ORDER BY r.priority DESC, p.area, r.id, p.id
        """, (lon, lon, lat, lat))
        for part_id, name in candidates:
            raw, = _ADMIN_CONN.execute("SELECT rings FROM parts WHERE id=?", (part_id,)).fetchone()
            if _inside_part(raw, lon * 10_000_000, lat * 10_000_000):
                return name
    except (sqlite3.Error, OSError, ValueError, struct.error, zlib.error):
        # A missing or damaged data file must not break viewing/searching.
        pass
    return ""


def _world_conn():
    global _WORLD_CONN, _WORLD_TRIED
    if not _WORLD_TRIED:
        _WORLD_TRIED = True
        if _WORLD_DB.is_file():
            try:
                _WORLD_CONN = sqlite3.connect(
                    _WORLD_DB.resolve().as_uri() + "?mode=ro",
                    uri=True,
                    check_same_thread=False,
                )
            except (OSError, sqlite3.Error):
                _WORLD_CONN = None
    return _WORLD_CONN


def _world_lookup(lat, lon):
    db = _world_conn()
    if db is None:
        return ""
    lat_span = 2.6
    lon_span = min(180.0, lat_span / max(0.15, math.cos(math.radians(lat))))
    ranges = [(lon - lon_span, lon + lon_span)]
    if lon - lon_span < -180.0:
        ranges.append((lon - lon_span + 360.0, 180.0))
    elif lon + lon_span > 180.0:
        ranges.append((-180.0, lon + lon_span - 360.0))
    cands = []
    try:
        for lo, hi in ranges:
            cands.extend(db.execute(
                """SELECT c.lat, c.lon, c.cc, c.name, c.pop
                   FROM cities_idx i JOIN cities c ON c.id=i.id
                   WHERE i.minLat>=? AND i.maxLat<=? AND i.minLon>=? AND i.maxLon<=?""",
                (max(-90.0, lat - lat_span), min(90.0, lat + lat_span), max(-180.0, lo), min(180.0, hi)),
            ).fetchall())
    except sqlite3.Error:
        return ""
    if not cands:
        return ""
    ranked = [(_haversine_km(lat, lon, r[0], r[1]), r) for r in cands]
    dist, best = min(ranked, key=lambda x: x[0])
    if dist > 250.0:
        return ""
    _, _, cc, city, _pop = best
    country = COUNTRIES.get(cc, cc)
    parts = [country]
    if dist <= 60.0:
        # When the nearest place is a local Latin-script district (e.g. Times Square),
        # include the nearby major Chinese-named city for immediate readability.
        if not _CJK_RE.search(city):
            majors = [
                (r[4], d, r[3]) for d, r in ranked
                if r[2] == cc and r[4] >= 300_000 and d <= 20.0 and _CJK_RE.search(r[3])
            ]
            if majors:
                major = max(majors, key=lambda x: (x[0], -x[1]))[2]
                if major != country and major != city:
                    parts.append(major)
        if city and city != country:
            parts.append(city)
    else:
        if city and city != country:
            parts.append(city + "附近")
    return " · ".join(parts)


def lookup(raw):
    """Return a concise offline Chinese address for a GPS string, or '' if unavailable."""
    coords = parse_coords(raw)
    if coords is None:
        return ""
    lat, lon = coords
    key = coords  # Never merge different sides of a district boundary.
    with _LOCK:
        cached = _CACHE.get(key)
        if cached is not None:
            _CACHE.move_to_end(key)
            return cached
        result = _cn_lookup(lat, lon) or _world_lookup(lat, lon)
        _CACHE[key] = result
        if len(_CACHE) > _CACHE_LIMIT:
            _CACHE.popitem(last=False)
        return result
