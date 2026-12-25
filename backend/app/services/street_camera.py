"""地址核验的街景几何计算。区分地图标记与实拍机位，不用地图中心推断建筑。"""
import math
import re
from urllib.parse import urlencode, urlsplit
from typing import NamedTuple


class Camera(NamedTuple):
    lat: float
    lon: float
    heading: float
    pano: str


# Google Maps may round the returned camera position and heading after a
# reload.  A small drift is still the same usable street-view frame; rejecting
# it made re-collection fail even when the building was plainly visible.
MAX_ALIGNED_DISTANCE_METRES = 8
MAX_ALIGNED_HEADING_DEGREES = 12


def pin(url):
    """仅采用地点详情中的唯一地址标记，排除路线和搜索结果。"""
    path = urlsplit(url).path
    points = set(re.findall(r"!3d(-?[\d.]+)!4d(-?[\d.]+)", path))
    if "/maps/place/" in path and len(points) == 1:
        return _point(*points.pop())


def _point(lat, lon):
    try:
        a, b = float(lat), float(lon)
    except ValueError:
        return None
    if abs(a) < 90 and abs(b) <= 180 and (a or b):
        return a, b


def camera(url):
    """回读街景车的位置和方向。缺少室外全景标识时不能自动确认。"""
    path = urlsplit(url).path
    m = re.search(r"/@(-?[\d.]+),(-?[\d.]+),[\d.]+a,[\d.]+y,(?:(-?\d+(?:\.\d+)?)h,)?[\d.]+t", path)
    pano = re.search(r"!1s([\w-]+)!2e0(?:!|/|$)", path)
    if m and pano and (xy := _point(m[1], m[2])):
        return Camera(*xy, float(m[3] or 0) % 360, pano[1])


def metres(a, b):
    """仅用于同一街区内的短距离比较。"""
    return 111320 * math.hypot(a[0]-b[0], (a[1]-b[1])*math.cos(math.radians(a[0])))


def aim(view, target):
    """坐标过近时方向不稳定，距离太远时难以排除邻栋。"""
    if not target or not view or not 3 <= metres(view, target) <= 175:
        return None
    a, b = math.radians(view.lat), math.radians(target[0])
    delta = math.radians(target[1] - view.lon)
    bearing = math.atan2(math.sin(delta)*math.cos(b),
                         math.cos(a)*math.sin(b)-math.sin(a)*math.cos(b)*math.cos(delta))
    return view._replace(heading=round(math.degrees(bearing)) % 360)


def offset(front, target, side):
    """沿楼面横移，近楼少移，避免跨路口吸附到其他全景。"""
    step = min(24, max(9, metres(front, target)*.65))
    angle = math.radians(front.heading + side*90)
    return (front.lat + step*math.cos(angle)/111320,
            front.lon + step*math.sin(angle)/(111320*math.cos(math.radians(front.lat))))


def delta(actual, requested):
    return (actual - requested + 180) % 360 - 180


def side_camera(front, target, side, actual):
    point = offset(front, target, side)
    aimed = aim(actual, target)
    if (aimed and aimed.pano != front.pano and metres(actual, point) <= .8*metres(front, point)
            and 5 <= -side*delta(aimed.heading, front.heading) <= 65):
        return aimed


def aligned(actual, wanted):
    return bool(actual and wanted and actual.pano == wanted.pano
                and metres(actual, wanted) <= MAX_ALIGNED_DISTANCE_METRES
                and abs(delta(actual.heading, wanted.heading)) <= MAX_ALIGNED_HEADING_DEGREES)


def url(point, target=None, pitch=6):
    """只指定坐标时查询真实机位，确认后再锁定全景和视野。"""
    params = dict(api=1, hl="en", map_action="pano", viewpoint=f"{point[0]},{point[1]}")
    if target:
        fov = round(math.degrees(2*math.atan2(35, metres(point, target))))
        # 标记贴近机位时通常落在路面，广角会让远处的立面过小。
        if metres(point, target) < 10:
            fov = 48
        params.update(pano=point.pano, heading=point.heading, pitch=pitch, fov=max(48, min(90, fov)))
    return "https://www.google.com/maps/@?" + urlencode(params)
