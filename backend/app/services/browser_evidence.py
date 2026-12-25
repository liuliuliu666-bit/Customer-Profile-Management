"""Smarty、OpenCorporates 与 Google 街景的本机浏览器采集。

网页只负责取得结构字段和截图。Smarty 最终判定必须回调
``smarty.decide``，截图提取与结构字段不一致时保留 needs_review 标记。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, quote_plus, urlencode, urlsplit
import asyncio
import json
import math
import os
import re
import time

from PIL import Image, ImageDraw, ImageFont, ImageOps

from backend.app.services import smarty, street_camera, street_quality
from backend.app.services import subject_verification
from backend.app.services.extractors._normalize import STREET_ABBR
from backend.app.services.provider_guard import CircuitOpen, ThrottleCircuit
from backend.app.services.browser_session import (
    NeedsHuman, NeedsNetwork, SiteBusy, challenge_state, human_pause, oc_result_ready, prepare_page, type_like_user,
)

SMARTY_URL = "https://www.smarty.com/products/single-address"
OC_COMPANY_URL = "https://opencorporates.com/companies"
OC_OFFICER_URL = "https://opencorporates.com/officers"
MAPS_SEARCH_URL = "https://www.google.com/maps/search/"
FONT_REGULAR = Path(r"C:\Windows\Fonts\msyh.ttc")
FONT_BOLD = Path(r"C:\Windows\Fonts\msyhbd.ttc")
_OC_GUARD = ThrottleCircuit(
    min_interval=float(os.environ.get("BOND_OC_MIN_INTERVAL", "1.5")),
    failure_threshold=int(os.environ.get("BOND_OC_FAILURE_THRESHOLD", "3")),
    cooldown=float(os.environ.get("BOND_OC_COOLDOWN_SECONDS", "120")),
)


@dataclass
class Capture:
    status: str
    image: bytes | None
    metadata: dict
    url: str
    query: str
    reason: str = ""
    street_images: list[bytes] | None = None


def _now():
    return datetime.now(timezone.utc).isoformat()


async def _check_challenge(page):
    state, reason = await challenge_state(page)
    if state == "site_busy":
        raise SiteBusy(reason)
    if state == "needs_login":
        raise NeedsHuman(reason)


async def _first(page, selectors):
    for selector in selectors:
        locator = page.locator(selector).first
        try:
            if await locator.is_visible(timeout=700):
                return locator
        except Exception:
            continue
    raise RuntimeError("页面控件缺失：" + ", ".join(selectors))


async def _page_failure(page, reason):
    try:
        body = (await page.locator("body").inner_text(timeout=3000))[:4000]
    except Exception:
        body = ""
    try:
        controls = await page.evaluate("""() => [...document.querySelectorAll('input,select,button')]
          .slice(0,120).map(e => ({tag:e.tagName,type:e.type,name:e.name,id:e.id,
            placeholder:e.placeholder,text:(e.innerText||e.value||'').slice(0,80)}))""")
    except Exception:
        controls = []
    # Companies 仅保留核对字段，失败诊断也不能把公司页面存成人员证据。
    current = urlsplit(page.url)
    company_page = current.hostname == "opencorporates.com" and current.path.startswith("/companies")
    image = None if company_page or current.path.startswith("/officers") else await _screenshot(page)
    return Capture("failed", image,
                   {"page_text": body, "page_url": page.url, "controls": controls},
                   page.url, "", reason)


async def _assert_loaded(page):
    body = (await page.locator("body").inner_text(timeout=3000))[:12000]
    if "chrome-error://" in (page.url or "") or "ERR_" in body or "无法访问此网站" in body:
        first = next((line.strip() for line in body.splitlines() if "ERR_" in line or "无法访问" in line),
                     "浏览器未能加载站点")
        raise RuntimeError("站点加载失败：" + first[:200])


async def _wait_text(page, needles, timeout=45000):
    await page.wait_for_function(
        """items => items.some(item => (document.body?.innerText || '').includes(item))""",
        arg=needles, timeout=timeout)


async def _screenshot(page, locator=None):
    if locator is not None:
        return await locator.screenshot(type="png", timeout=15000)
    return await page.screenshot(type="png", full_page=False, timeout=15000)


def _json_candidates(text):
    text = (text or "").strip()
    for opening, closing in (("[", "]"), ("{", "}")):
        start, end = text.find(opening), text.rfind(closing)
        if start >= 0 and end > start:
            try:
                parsed = json.loads(text[start:end + 1])
            except ValueError:
                continue
            yield parsed


def extract_smarty_payload(raw):
    for parsed in _json_candidates(raw):
        items = parsed if isinstance(parsed, list) else [parsed]
        for item in items:
            if isinstance(item, dict) and isinstance(item.get("analysis"), dict):
                return item
    return None


def score_visible_text(raw, candidate):
    """截图正文和结构字段冲突时要求复核，结构字段仍作为唯一判定来源。"""
    if not candidate:
        return True
    analysis = candidate.get("analysis") or {}
    metadata = candidate.get("metadata") or {}
    mismatches = []
    for label, value in (("DPV", analysis.get("dpv_match_code")), ("RDI", metadata.get("rdi"))):
        if value and str(value).casefold() not in (raw or "").casefold():
            mismatches.append(label)
    return bool(mismatches)


def font(size, bold=False):
    directory = os.environ.get("BOND_EVIDENCE_FONT_DIR")
    if directory:
        # Noto CJK 合集第三项为简体中文。缺失时明确报告，避免生成无法阅读的方块字。
        face = "Bold" if bold else "Regular"
        return ImageFont.truetype(str(Path(directory) / f"NotoSansCJK-{face}.ttc"), size, index=2)
    path = FONT_BOLD if bold and FONT_BOLD.is_file() else FONT_REGULAR
    try:
        return ImageFont.truetype(str(path), size)
    except OSError:
        return ImageFont.load_default()


def wrap(draw, text, text_font, width):
    lines = []
    for paragraph in str(text or "").splitlines() or [""]:
        current = ""
        for char in paragraph:
            trial = current + char
            if draw.textbbox((0, 0), trial, font=text_font)[2] <= width:
                current = trial
            else:
                lines.append(current)
                current = char
        lines.append(current)
    return lines


def smarty_summary_rows(metadata):
    """从原回执取值，不重算业务结论。空置是独立提示，不能覆盖 DPV 的实际结果。"""
    raw = metadata.get("raw_json")
    candidate = extract_smarty_payload(raw) if isinstance(raw, str) else None
    candidate = candidate or {}
    analysis = candidate.get("analysis") or {}
    checks = {item["key"]: item for item in metadata.get("checks", []) if isinstance(item, dict) and "key" in item}
    def value(key, field):
        return str(analysis.get(field) or checks.get(key, {}).get("value") or "").strip()
    dpv = value("dpv", "dpv_match_code")
    notes = value("footnotes", "dpv_footnotes")
    vacant = value("vacant", "dpv_vacant")
    lines = (metadata.get("standard_address") or "").splitlines()
    street = candidate.get("delivery_line_1") or (lines[0] if len(lines) > 1 else "")
    last = candidate.get("last_line") or (lines[-1] if lines else "")
    if not (candidate or metadata.get("standard_address")):
        return []
    rows = [
        ("DPV 送验匹配", f"dpv_match = {dpv or '未返回'}（footnotes: {notes or '未返回'}）", dpv == "Y"),
        ("ZIP / 城市-州", last or "未返回", bool(last and checks.get("city_state_zip", {}).get("pass"))),
        ("USPS 标准化地址", " ".join(filter(None, (street, last))) or "未返回", bool(street and last)),
    ]
    warnings = ["Vacant 空置标记"] if vacant.upper() == "Y" else []
    if not vacant:
        warnings.append("Vacant 未返回")
    for key, item in checks.items():
        if key not in {"dpv", "city_state_zip", "standardized", "vacant"} and item.get("pass") is False:
            warnings.append(str(item.get("reason") or item.get("label") or key))
    if metadata.get("structure_screenshot_mismatch"):
        warnings.append("页面与回执不一致")
    if metadata.get("decision") == "valid_noncommercial":
        warnings.append("RDI 非商业")
    if warnings:
        rows.append(("投递提示", "；".join(warnings), None))
    return rows


def compose_smarty_summary(query, rows):
    """生成可单独下载的白底投递简图，保留原完整证据图。图标用线条绘制以兼容中文字体。"""
    regular, bold = font(29), font(29, True)
    draw = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    header = wrap(draw, query, bold, 1120)
    content = [(label, wrap(draw, text, regular, 860), ok) for label, text, ok in rows]
    top = 26 + len(header) * 40 + 10
    height = top + sum(52 + 40 * len(lines) for _, lines, _ in content) + 8
    canvas = Image.new("RGB", (1360, height), "white")
    draw = ImageDraw.Draw(canvas)
    draw.text((40, 26), "查询地址：", font=regular, fill="#242424")
    for i, line in enumerate(header):
        draw.text((190, 26 + 40*i), line, font=bold, fill="#242424")
    for label, lines, ok in content:
        y = top + 46
        if ok is None:
            draw.polygon([(64, y-19), (43, y+17), (85, y+17)], fill="#ef982e")
            draw.line((64, y-7, 64, y+4), fill="white", width=4)
            draw.ellipse((62, y+8, 66, y+12), fill="white")
        else:
            draw.rounded_rectangle((44, y-19, 82, y+19), radius=4, fill="#50c98c" if ok else "#d8524c")
            if ok:
                draw.line([(51,y), (60,y+9), (75,y-10)], fill="white", width=5)
            else:
                for sign in (-1, 1):
                    draw.line((53,y-sign*10,73,y+sign*10), fill="white", width=5)
        draw.text((160, y-22), label, font=bold, fill="#121212")
        for i, line in enumerate(lines):
            draw.text((480, y-22 + 40*i), line, font=regular, fill="#4a4a4a")
        top += 52 + 40 * len(lines)
    out = BytesIO()
    canvas.save(out, "PNG")
    return out.getvalue()


def compose_smarty(address, decision, screenshot=None, rdi_screenshot=None, *, api_mode=False):
    """白底紧凑证据图。校验项完整换行，高度按内容增长。"""
    title, body, bold, small = font(28, True), font(20), font(18, True), font(15)
    probe = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    address_lines = wrap(probe, address, body, 1320)
    candidate = decision.get("candidate") or {}
    standardized = "\n".join(value for value in (
        candidate.get("delivery_line_1"), candidate.get("last_line")) if value) or "结构标准地址缺失"
    right_lines = wrap(probe, standardized, body, 420)
    rendered = []
    for check in decision.get("checks", []):
        reasons = wrap(probe, check.get("reason", ""), small, 690)
        rendered.append((check, reasons))
    left_height = sum(max(46, 28 + len(lines) * 21) for _, lines in rendered)
    rdi_height = 0
    if rdi_screenshot:
        with Image.open(BytesIO(rdi_screenshot)) as image:
            rdi_height = ImageOps.contain(image.convert("RGB"), (420, 360)).height
    right_height = 36 + len(right_lines) * 25 + 28 + max(120, rdi_height)
    fails = [check for check in decision.get("checks", []) if not check.get("pass")]
    valid = decision.get("status") == "valid_commercial"
    bar_color = "#218739" if valid else "#c53b35" if decision.get("status") in ("invalid", "failed") else "#c77a16"
    if valid:
        conclusion = "通过 · DPV=Y · RDI=Commercial"
    else:
        details = "；".join(check.get("reason", "") for check in fails)
        conclusion = "未通过" + (" · " + details if details else " · 结构校验项缺失")
    conclusion_lines = wrap(probe, conclusion, bold, 1320)
    bar_height = max(44, 18 + len(conclusion_lines) * 25)
    height = max(470, 190 + len(address_lines) * 26 + max(left_height, right_height) + bar_height + 36)
    canvas = Image.new("RGB", (1440, height), "white")
    draw = ImageDraw.Draw(canvas)
    y = 24
    for line in address_lines[:2]:
        draw.text((32, y), line, font=body, fill="#263442")
        y += 26
    draw.text((32, y + 3), _now(), font=small, fill="#637080")
    bar_top = y + 30
    draw.rectangle((24, bar_top, 1416, bar_top + bar_height), fill=bar_color)
    for index, line in enumerate(conclusion_lines):
        draw.text((38, bar_top + 9 + index * 25), line, font=bold, fill="white")
    content_top = bar_top + bar_height + 22
    left, right = 32, 960
    draw.text((left, content_top), "全部校验项", font=bold, fill="#17212b")
    row_y = content_top + 32
    for check, reasons in rendered:
        passed = bool(check.get("pass"))
        color = "#218739" if passed else "#c53b35"
        draw.text((left, row_y), "✓" if passed else "✕", font=bold, fill=color)
        draw.text((left + 30, row_y), str(check.get("label") or "字段"),
                  font=bold, fill=color)
        for index, line in enumerate(reasons):
            draw.text((left + 30, row_y + 25 + index * 21), line, font=small, fill="#3d4852")
        row_y += max(46, 28 + len(reasons) * 21)
    draw.text((right, content_top), "标准地址", font=bold, fill="#17212b")
    address_y = content_top + 32
    for line in right_lines:
        draw.text((right, address_y), line, font=body, fill="#263442")
        address_y += 25
    draw.text((right, address_y + 8), "RDI 证据", font=bold, fill="#17212b")
    if rdi_screenshot:
        with Image.open(BytesIO(rdi_screenshot)) as image:
            image = ImageOps.contain(image.convert("RGB"), (420, 360))
            canvas.paste(image, (right, address_y + 42))
    else:
        rdi = str((candidate.get("metadata") or {}).get("rdi") or "").strip()
        if api_mode and rdi:
            draw.text((right, address_y + 42), "RDI = " + rdi + " (API structural receipt)", font=small, fill="#218739")
        else:
            draw.text((right, address_y + 42), "RDI 结构证据缺失", font=small, fill="#c53b35")
    out = BytesIO()
    canvas.save(out, "PNG", optimize=True)
    return out.getvalue()



async def capture_smarty_api(address):
    """Run the BOND Smarty client and turn its redacted decision into evidence."""
    value = str((address or {}).get("value") or "").strip()
    result = await asyncio.to_thread(smarty.check, value)
    raw_status = result.get("status") or "http_error"
    status = {
        "valid_commercial": "succeeded",
        "valid_noncommercial": "needs_review",
        "review": "needs_review",
        "invalid": "failed",
    }.get(raw_status, "failed")
    candidate = result.get("candidate") or {}
    analysis = candidate.get("analysis") or {}
    metadata_fields = candidate.get("metadata") or {}
    missing = [
        name for name, item in (
            ("DPV", analysis.get("dpv_match_code")),
            ("Active", analysis.get("active")),
            ("Vacant", analysis.get("dpv_vacant")),
            ("record_type", metadata_fields.get("record_type")),
            ("RDI", metadata_fields.get("rdi")),
            ("precision", metadata_fields.get("precision")),
        ) if not item
    ]
    metadata = {
        "transport": "smarty_api",
        "decision": raw_status,
        "reason": result.get("reason") or "",
        "checks": result.get("checks") or [],
        "rdi": metadata_fields.get("rdi"),
        "standard_address": "\n".join(item for item in (
            candidate.get("delivery_line_1"), candidate.get("last_line")) if item),
        "components": candidate.get("components") or {},
        "missing_fields": missing,
        "rule_version": result.get("version", smarty.VERSION),
        "http_status": result.get("http_status"),
        "elapsed_ms": result.get("elapsed_ms"),
        "mode": result.get("mode", "api"),
    }
    image = compose_smarty(value, result, api_mode=True)
    return Capture(status, image, metadata, smarty.DEFAULT_ENDPOINT, value,
                   result.get("reason") or raw_status)
def compose_opencorporates(companies, officers, company_shot, officer_shot):
    canvas = Image.new("RGB", (1440, 1900), "#f5f7fa")
    draw = ImageDraw.Draw(canvas)
    head, label, small = font(30, True), font(24, True), font(16)
    draw.text((36, 24), "OpenCorporates 双查", font=head, fill="#17212b")
    draw.text((36, 70), _now(), font=small, fill="#637080")
    blocks = [
        ("Company", "公司地址", companies, company_shot, 112),
        ("Officer", "持证人完整姓名", officers, officer_shot, 990),
    ]
    for tag, basis, metadata, screenshot, top in blocks:
        draw.rectangle((30, top, 1410, top + 62), fill="#173a5e")
        draw.text((46, top + 14), f"{tag} · {basis} · {metadata.get('result_count', '未读取')} 条",
                  font=label, fill="white")
        draw.text((46, top + 72), metadata.get("query", ""), font=small, fill="#263442")
        if screenshot:
            with Image.open(BytesIO(screenshot)) as image:
                image = ImageOps.contain(image.convert("RGB"), (1350, 730))
                canvas.paste(image, (45, top + 104))
    out = BytesIO()
    canvas.save(out, "PNG", optimize=True)
    return out.getvalue()


def compose_subject_detail(title, shots, note=""):
    """把详情主体和状态/任职区纵向拼成单张证据图。"""
    head, small = font(24, True), font(15)
    images = []
    for shot in shots:
        if not shot:
            continue
        with Image.open(BytesIO(shot)) as image:
            images.append(image.convert("RGB"))
    if not images:
        return None
    widths = [1200, *(image.width for image in images)]
    height = 90 + sum(min(900, max(160, round(image.height * min(1, 1160 / image.width))))
                      + 16 for image in images)
    canvas = Image.new("RGB", (max(widths), height), "#f5f7fa")
    draw = ImageDraw.Draw(canvas)
    draw.text((28, 22), title, font=head, fill="#17212b")
    draw.text((28, 56), note or _now(), font=small, fill="#637080")
    top = 92
    for image in images:
        image = ImageOps.contain(image, (1160, 900))
        canvas.paste(image, (24, top))
        top += image.height + 16
    out = BytesIO()
    canvas.save(out, "PNG", optimize=True)
    return out.getvalue()


def crop_maps_controls(image_bytes, margin=52):
    with Image.open(BytesIO(image_bytes)) as image:
        image = image.convert("RGB")
        width, height = image.size
        image = image.crop((margin, margin, width - margin, height - margin))
        out = BytesIO()
        image.save(out, "PNG")
        return out.getvalue()


async def _maps_screenshot(page):
    """隐藏 Google 固定控件，再从四边预留安全边距。"""
    try:
        await page.evaluate("""() => {
          const selectors = ['.gm-style-mtc', '.gmnoprint', '.app-viewcard-strip',
            '[aria-label*="Zoom"]', '[aria-label*="Street View"]']
          for (const node of document.querySelectorAll(selectors.join(','))) {
            if (node.querySelector('canvas')) continue
            node.style.visibility = 'hidden'
            node.setAttribute('data-bond-hidden-control', '1')
          }
        }""")
    except Exception:
        pass
    return crop_maps_controls(await _screenshot(page))


async def _restore_maps_controls(page):
    try:
        await page.evaluate("""() => {
          for (const node of document.querySelectorAll('[data-bond-hidden-control]')) {
            node.style.visibility = ''
            node.removeAttribute('data-bond-hidden-control')
          }
        }""")
    except Exception:
        pass


async def _map_place(page, address):
    """等待地点坐标与正文一致，返回地点名和坐标。"""
    try:
        await page.wait_for_function(
            """() => /@-?\\d{1,2}\\.\\d+,-?\\d{1,3}\\.\\d+/.test(location.href)""",
            timeout=12000)
    except Exception:
        return None, await page.locator("body").inner_text(timeout=3000)
    await page.wait_for_timeout(900)
    body = await page.locator("body").inner_text(timeout=5000)
    if not map_body_matches(body, address):
        return None, body
    links = await page.evaluate(
        """() => [...document.querySelectorAll('a')].map(a => a.href).slice(0,200)""")
    coordinates = extract_coordinates(page.url, links)
    return coordinates, body


# 地点页的全景参数可从 3a 变为 59a、293a 等值。入口等待与逐帧检查共用规则。
# 非标准高度还须包含航向、倾角和全景数据，避免采用普通地图或倾斜的三维地图。
_PANO_VIEW = r",(?:3a,\d+(?:\.\d+)?y(?:,|/|$)|\d+(?:\.\d+)?a,\d+(?:\.\d+)?y,(?:-?\d+(?:\.\d+)?h,)?\d+(?:\.\d+)?t(?:,|/|$)[^?#]*!1e1!3m)"


def _panorama_url(url):
    """检查地图是否已进入街景，不能只依赖画布或街景入口按钮。"""
    return bool(re.search(_PANO_VIEW, url or ""))


async def _wait_panorama(page):
    """只有全景航向段就绪才允许截图，路线页和地图的图层按钮均不算进入。"""
    try:
        await page.wait_for_function(
            f"() => new RegExp({json.dumps(_PANO_VIEW)}).test(location.href)", timeout=6500)
    except Exception:
        pass
    await _check_challenge(page)
    return _panorama_url(page.url)


async def _open_street_entry(page):
    """优先地点缩略图。普通地图控件即使可点击，也不能阻断后续入口。"""
    for selector in (
        'img[src*="streetviewpixels"], [style*="streetviewpixels"]',
        'button[aria-label*="Street View" i], [role="button"][aria-label*="街景"], '
        'button[aria-label*="街景"], button[aria-label*="ストリートビュー"]',
        '[aria-label*="画像を表示"], [aria-label*="View image"], [aria-label*="查看图片"]',
    ):
        entries = page.locator(selector)
        for index in range(min(await entries.count(), 2)):
            entry = entries.nth(index)
            try:
                if not await entry.is_visible(timeout=500):
                    continue
                await entry.click(timeout=2500)
            except Exception:
                continue
            if await _wait_panorama(page):
                return True
            if "/maps/dir/" in page.url:
                return False
    return False


def _building_query(address):
    """仅简化地图查询，保留原始证据地址；避免把 Stevens 等街名当作 STE。"""
    parts = smarty.address_components(address["value"])
    parts.update({k: address[k] for k in parts if address.get(k)})
    if not smarty.complete(parts):
        return None
    street = re.split(r"(?:\s+|,\s*)(?:(?:APT|STE|SUITE|UNIT|FL|FLOOR|RM|ROOM)(?:\b|(?=\d))\.?\s*#?|#)\s*[\w-]+\b",
                      parts["street"], maxsplit=1, flags=re.I)[0].strip()
    return f"{street}, {parts['city']}, {parts['state']} {parts['zipcode'].split('-')[0]}"


async def _enter_place_panorama(page, place_url):
    """仅用已核对地点的标记坐标补查，拒绝用地图中心或路线终点猜测地点。"""
    if "/maps/dir/" in place_url:
        return False
    # 点击地点卡有时打开游客全景。优先锁定地址预览提供的室外机位，仍须核对实拍位置。
    target = street_camera.pin(place_url)
    if target:
        preview = page.locator('img[src*="streetviewpixels"][src*="panoid="]').first
        try:
            src = await preview.get_attribute("src", timeout=3500)
        except Exception:
            src = ""
        pano = parse_qs(urlsplit(src or "").query).get("panoid", [""])[0]
        if re.fullmatch(r"[\w-]{22}", pano):
            view = await _navigate_camera(page, street_camera.url(target) + "&pano=" + pano)
            if view and view.pano == pano and street_camera.aim(view, target):
                return True
            await page.goto(place_url, wait_until="domcontentloaded", timeout=18000)
            await prepare_page(page)
            await _check_challenge(page)
    if await _open_street_entry(page):
        return True
    pin = re.search(r"!3d(-?\d+\.\d+)!4d(-?\d+\.\d+)", place_url)
    if not pin or "/maps/place/" not in place_url:
        return False
    lat, lng = map(float, pin.groups())
    await page.goto("https://www.google.com/maps/@?" + urlencode({
        "api": 1, "map_action": "pano", "viewpoint": f"{lat},{lng}"}),
        wait_until="domcontentloaded", timeout=45000)
    await prepare_page(page)
    if not await _wait_panorama(page):
        return False
    pos = extract_coordinates(page.url)
    # 最近的街景可能在另一条街。超过 100 米不自动采用。
    return bool(pos and math.hypot(pos[0] - lat, (pos[1] - lng) * math.cos(math.radians(lat))) * 111320 <= 100)


async def _street_diagnostics(page):
    try:
        return await page.evaluate("""() => ({
          url: location.href,
          canvases: [...document.querySelectorAll('canvas')].map(canvas => {
            const rect = canvas.getBoundingClientRect()
            return {width:rect.width,height:rect.height,class:canvas.className}
          }),
          controls: [...document.querySelectorAll('[aria-label],[title]')].slice(0,80)
            .map(e => (e.getAttribute('aria-label') || '') + ' ' + (e.getAttribute('title') || ''))
            .filter(Boolean),
          text: (document.body?.innerText || '').slice(0,3000)
        })""")
    except Exception:
        return {}


def _text_key(value):
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", " ", (value or "").casefold()).strip()


def _base_street_key(value):
    """Google 地点标题通常不显示套间号，比对时只保留门牌和街道。"""
    key = _text_key(re.split(r"(?:^|\s)#\s*[\w-]+", value or "", maxsplit=1)[0])
    return re.sub(
        r"\b(?:apt|ste|suite|unit|fl|floor|rm|room)\b\s+[a-z0-9-]+\b.*$",
        "", key).strip()


def _california_highway_matches(body, address):
    """地图将加州 HIGHWAY/HWY 写作 CA-编号时，仅接受同一行完整地点，避免跨候选拼接。"""
    street = _base_street_key(address.get("street"))
    route = re.fullmatch(r"(\d+) (?:highway|hwy) (\d+)", street)
    city = _text_key(address.get("city"))
    zipcode = _text_key(address.get("zipcode"))
    if (not route or _text_key(address.get("state")) != "ca" or not city
            or not re.fullmatch(r"\d{5}", zipcode)):
        return False
    number, highway = route.groups()
    expected = f"{number} ca {highway} {city} ca {zipcode}"
    # 地图可能在邮编后直接附加本地化国家名称。
    return any(re.match(re.escape(expected) + r"(?![a-z0-9])", _text_key(line))
               for line in (body or "").splitlines())


def _map_street_key(street):
    """仅标准化地图街道，Dr 在街名前可代表 Doctor，在街尾才按 Drive 处理。"""
    words = _base_street_key(street).upper().split()
    if len(words) < 3:
        return words
    directions = {"N", "S", "E", "W", "NE", "NW", "SE", "SW"}
    for pos in (1, -1):
        short = STREET_ABBR.get(words[pos])
        if short in directions:
            words[pos] = short
    suffix = len(words) - 2 if words[-1] in directions else len(words) - 1
    if suffix > 1:
        words[suffix] = STREET_ABBR.get(words[suffix], words[suffix])
    start = 2 if words[1] in directions else 1
    if start + 1 < suffix and words[start] == "DOCTOR":
        words[start] = "DR"
    return words


def map_body_matches(body, address):
    """地点须含完整门牌、街道和同一城市州邮编，仅允许地点卡的相邻两行。"""
    parts = smarty.address_components(address.get("value") or "")
    parts.update({key: address[key] for key in parts if address.get(key)})
    parts["zipcode"] = parts["zipcode"].split("-")[0]
    if not smarty.complete(parts) or not re.fullmatch(r"\d{5}", parts["zipcode"]):
        return False
    if _california_highway_matches(body, parts):
        return True
    expected = _map_street_key(parts["street"])
    locality = _text_key(f"{parts['city']} {parts['state']} {parts['zipcode']}")
    tail = re.compile(r"(?:^| )" + re.escape(locality) + r"(?![a-z0-9])")
    previous = ""
    for line in (body or "").splitlines():
        key = _text_key(line)
        match = tail.search(key)
        if match and _map_street_key(key[:match.start()] or previous) == expected:
            return True
        previous = key
    return False


async def _street_canvas(page):
    """返回满足视口占比、控制标志的可见全景 canvas 边界。"""
    if not _panorama_url(page.url):
        return None
    return await page.evaluate("""() => {
      document.querySelectorAll('[data-bond-panorama]').forEach(bool => bool.removeAttribute('data-bond-panorama'))
      const width = innerWidth, height = innerHeight
      const candidates = [...document.querySelectorAll('canvas')].map(canvas => {
        const rect = canvas.getBoundingClientRect()
        return {canvas, rect}
      }).filter(item => {
        const style = getComputedStyle(item.canvas)
        const rect = item.rect
        return style.display !== 'none' && style.visibility !== 'hidden'
          && Number(style.opacity || 1) > .1 && rect.width >= width * .8
          && rect.height >= height * .6 && rect.right > 0 && rect.bottom > 0
          && rect.left < width && rect.top < height
      })
        .sort((a, b) => b.rect.width * b.rect.height - a.rect.width * a.rect.height)
      if (!candidates.length) return null
      const text = (document.body?.innerText || '') + ' ' +
        [...document.querySelectorAll('[aria-label],[title]')].map(e =>
          (e.getAttribute('aria-label') || '') + ' ' + (e.getAttribute('title') || '')).join(' ')
      const controls = /(rotate|rotation|zoom|compass|street view|panorama|旋转|旋轉|缩放|縮放|指南针|指南針|街景|回転|ズーム|ストリートビュー)/i.test(text)
      if (!controls) return null
      const rect = candidates[0].rect
      // 全景可能分多层合成。只保留与主画布重合的图层，不包括角落里的小地图。
      for (const item of candidates) {
        if (['left','top','right','bottom'].every(k => Math.abs(item.rect[k] - rect[k]) <= 1))
          item.canvas.setAttribute('data-bond-panorama', '1')
      }
      return {x:rect.x,y:rect.y,width:rect.width,height:rect.height}
    }""")


# Playwright 只在截图期间应用样式。保留主画布与布局祖先，整棵隐藏其他分支，
# 避免侧栏、嵌套小地图、底栏或延迟弹窗进入截图。画布内的原始影像不作处理。
_PANORAMA_STYLE = """
body *:not(canvas[data-bond-panorama]):not(:has(canvas[data-bond-panorama])) {
  transition: none !important;
  animation: none !important;
  opacity: 0 !important;
  visibility: hidden !important;
}
body::before, body::after,
body *:has(canvas[data-bond-panorama])::before,
body *:has(canvas[data-bond-panorama])::after,
::backdrop { visibility: hidden !important; }
"""


async def _panorama_clip_screenshot(page, rect):
    """画面就绪探测、视角评分和最终图片都使用同一无控件视图。"""
    return await page.screenshot(type="png", clip={
        "x": max(0, rect["x"]), "y": max(0, rect["y"]),
        "width": max(1, rect["width"]), "height": max(1, rect["height"]),
    }, style=_PANORAMA_STYLE, timeout=10000)


async def _canvas_changed(page, rect):
    first = await _panorama_clip_screenshot(page, rect)
    await page.wait_for_timeout(280)
    second = await _panorama_clip_screenshot(page, rect)
    import cv2
    import numpy as np
    a = cv2.imdecode(np.frombuffer(first, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
    b = cv2.imdecode(np.frombuffer(second, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
    if a is None or b is None or a.shape != b.shape:
        return False
    height, width = a.shape
    center = (slice(int(height * .3), int(height * .7)), slice(int(width * .3), int(width * .7)))
    if float(cv2.absdiff(a[center], b[center]).mean()) >= .35:
        return True
    center_x = rect["x"] + rect["width"] / 2
    center_y = rect["y"] + rect["height"] / 2
    await page.mouse.move(center_x, center_y)
    await page.mouse.down()
    await page.mouse.move(center_x + 40, center_y, steps=4)
    await page.mouse.up()
    await page.wait_for_timeout(350)
    third = cv2.imdecode(np.frombuffer(
        await _panorama_clip_screenshot(page, rect), dtype=np.uint8),
        cv2.IMREAD_GRAYSCALE)
    return third is not None and third.shape == a.shape and (
        float(cv2.absdiff(a[center], third[center]).mean()) >= .35)


def _image_mean(image_bytes):
    import cv2
    import numpy as np
    image = cv2.imdecode(np.frombuffer(image_bytes, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
    return float(image.mean()) if image is not None else 0.0


async def _activate_street_imagery(page, rect):
    """新版 Google 先展示可点选的图片路径，空白画布需要点选后才会加载。"""
    if _image_mean(await _panorama_clip_screenshot(page, rect)) > 18:
        return
    for label in ("Show imagery", "Show images", "显示图像", "显示图片"):
        button = page.get_by_role("button", name=label, exact=True)
        if await button.count() and await button.first.is_visible():
            await button.first.click()
            await page.wait_for_timeout(1800)
    points = ((0.5, 0.82), (0.5, 0.68), (0.5, 0.5))
    for x_ratio, y_ratio in points:
        await page.mouse.click(
            rect["x"] + rect["width"] * x_ratio,
            rect["y"] + rect["height"] * y_ratio)
        await page.wait_for_timeout(2200)
        if _image_mean(await _panorama_clip_screenshot(page, rect)) > 18:
            return


async def _panorama_screenshot(page, rect):
    stable = None
    for _ in range(8):
        current = await _panorama_clip_screenshot(page, rect)
        if current == stable:
            break
        stable = current
        await page.wait_for_timeout(250)
    return current


def building_occupancy(image_bytes):
    """用中央区域边缘密度排除纯色画布，不能据此判定存在建筑。"""
    import cv2
    import numpy as np
    image = cv2.imdecode(np.frombuffer(image_bytes, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
    if image is None:
        return 0.0
    height, width = image.shape
    center = image[int(height * .18):int(height * .82), int(width * .18):int(width * .82)]
    edges = cv2.Canny(center, 70, 150)
    return round(float((edges > 0).mean()), 4)


async def _navigate_camera(page, url):
    """每次导航都重新检查站点限制，不能在验证码后继续换点。"""
    await page.goto(url, wait_until="domcontentloaded", timeout=18000)
    await prepare_page(page)
    if await _wait_panorama(page):
        await page.wait_for_timeout(1100)
        await _check_challenge(page)
        if "limited view of google maps" in (await page.locator("body").inner_text(timeout=3000)).casefold():
            raise NeedsHuman("Google 地图访问受限")
        return street_camera.camera(page.url)


class UnusablePanorama(Exception):
    """只携带可安全写入候选元数据的画面失败原因。"""


async def _target_shot(page, view, target, pitch):
    await _navigate_camera(page, street_camera.url(view, target, pitch))
    failure = "全景未加载"
    for delay in (1600, 2800, 3500):
        await page.wait_for_timeout(delay)
        await _check_challenge(page)
        actual = street_camera.camera(page.url)
        rect = await _street_canvas(page)
        if not rect or not street_camera.aligned(actual, view):
            failure = "全景画布缺失" if not rect else "全景机位或方向不符"
            if actual and view:
                failure += (f"（距离 {street_camera.metres(actual, view):.1f} 米，"
                            f"方向差 {abs(street_camera.delta(actual.heading, view.heading)):.1f}°）")
            continue
        shot = await _panorama_screenshot(page, rect)
        failure = "截图时方向变化或画面空白"
        if (street_camera.aligned(street_camera.camera(page.url), view)
                and _image_mean(shot) > 18 and building_occupancy(shot) > 0):
            return shot, actual, page.url
    raise UnusablePanorama(failure)


async def _facade_capture(page, address, place_url, canvas, vision, metadata):
    """先拍正面，质量不足再从街道两侧回望；未通过定位和视觉双重核对的图仅供复核。"""
    target = street_camera.pin(place_url)
    front = street_camera.aim(street_camera.camera(page.url), target)
    metadata.update(street_rule=street_quality.RULE, coordinates=target, candidates=[])
    if not front:
        return Capture("needs_review", await _panorama_screenshot(page, canvas), metadata,
                       page.url, address["value"], "无法确认目标建筑或室外机位，需人工复核")
    shots = []
    candidates = metadata["candidates"]
    deadline = time.monotonic() + 105

    async def take(side, turn=None):
        view = front
        pitch = 6
        label = "正面"
        if turn is not None:
            view = front._replace(heading=(front.heading + turn) % 360)
            label = f"环拍 {turn:+}°"
        elif side:
            point = street_camera.offset(front, target, side)
            nearby = await _navigate_camera(page, street_camera.url(point))
            view = street_camera.side_camera(front, target, side, nearby)
            label = "左侧" if side < 0 else "右侧"
            if not view or any(c["pano"] == view.pano for c in candidates):
                view = front._replace(heading=(front.heading + side * 18) % 360)
                label += "微调"
                pitch = 12
        try:
            result = await _target_shot(page, view, target, pitch)
        except UnusablePanorama as exc:
            if side or turn is not None or time.monotonic() >= deadline:
                raise
            metadata.setdefault("camera_errors", []).append(str(exc))
            result = await _target_shot(page, view, target, pitch)
        if not result:
            metadata.setdefault("camera_errors", []).append("未取得全景")
            return
        raw, actual, url = result
        if raw in shots:
            metadata.setdefault("camera_errors", []).append("重复画面")
            return
        shots.append(raw)
        candidates.append(dict(label=label, heading=actual.heading, pitch=pitch, pano=actual.pano,
                               camera=list(actual[:2]), distance=round(street_camera.metres(actual, target), 1),
                               url=url, eligible=False, reason="视觉复核不可用"))

    # 落点在路面时沿街拍摄容易错过建筑。先看道路两边，再补齐八个方位。
    rounds = ((0,), (-1, 1), (-90, 90), (-45, 45, 180), (-135, 135))
    for index, sides in enumerate(rounds):
        if index >= 2 and (not vision or any(c["eligible"] and not c.get("road") for c in candidates)
                           or (shots and not any("score" in c for c in candidates))):
            break
        start = len(shots)
        for side in sides:
            if time.monotonic() >= deadline:
                break
            try:
                if index < 2:
                    await take(side)
                else:
                    await take(0, side)
            except (NeedsHuman, NeedsNetwork):
                raise
            except Exception as exc:
                error = str(exc) if isinstance(exc, UnusablePanorama) else type(exc).__name__
                metadata.setdefault("camera_errors", []).append(error)
        if len(shots) > start:
            reviews = await street_quality.review(shots[start:], vision, address.get("street") or address["value"])
            for i, review in reviews.items():
                item = candidates[start+i]
                if review:
                    item.update(review)
                    # 小角度补拍仍朝向地址。侧向和背向容易拍到邻栋，保留图片供确认。
                    if item["eligible"] and item.get("number_check") != "match":
                        if index >= 2 and abs(street_camera.delta(item["heading"], front.heading)) >= 90:
                            item.update(eligible=False, reason="已拍到建筑，方向偏离地址，请确认楼栋")
                        elif item["distance"] > 80:
                            item.update(eligible=False, reason="已拍到远景，请确认楼栋")
        if (candidates and candidates[0]["eligible"] and not candidates[0].get("road")
                and candidates[0]["score"] >= 85):
            break
    if not candidates:
        return Capture("needs_review", None, metadata, place_url, address["value"], "未取得对准目标的清晰全景")
    best = street_quality.default_index(candidates)
    if best is None:
        return Capture("needs_review", None, metadata, place_url, address["value"],
                       candidates[0]["reason"], shots)
    chosen = candidates[best]
    metadata.update(selected_index=best, heading=chosen["heading"])
    return Capture("succeeded" if chosen["eligible"] else "needs_review",
                   shots[best], metadata, chosen["url"],
                   address["value"], chosen["reason"], shots)


def parse_result_count(text):
    """解析查询条件区的结果数；0 是有效证据，无法读取返回 None。"""
    body = re.sub(r"\s+", " ", text or "")
    for pattern in (r"\b([0-9][0-9,]*)\s+(?:companies|company)\b",
                    r"\b([0-9][0-9,]*)\s+(?:officers|officer)\b",
                    r"\b([0-9][0-9,]*)\s+results?\b"):
        match = re.search(pattern, body, re.I)
        if match:
            return int(match.group(1).replace(",", ""))
    if re.search(r"\b(no|0)\s+(?:companies|officers|results?)\b", body, re.I):
        return 0
    return None


def extract_coordinates(url, links=()):
    values = [url or "", *(links or [])]
    for value in values:
        for pattern in (r"@(-?\d{1,2}\.\d+),(-?\d{1,3}\.\d+)", r"!3d(-?\d{1,2}\.\d+)!4d(-?\d{1,3}\.\d+)"):
            match = re.search(pattern, value)
            if match:
                return float(match.group(1)), float(match.group(2))
    return None


async def _result_rect(page):
    """兼容新版结果标题和 Raw JSON 标签，跳过隐藏面板和空容器。"""
    return await page.evaluate(r"""() => {
      const candidates = [...document.querySelectorAll('div,section,article,main,pre,code')].filter(element => {
        const rect = element.getBoundingClientRect()
        if (rect.width < 120 || rect.height < 30 || getComputedStyle(element).visibility === 'hidden') return false
        const text = (element.innerText || '').trim()
        const title = text.startsWith('Results:') || /\b(?:address |validation )?results?\b/i.test(text)
        return (title && /smarty products used|\bdpv\b|\banalysis\b|delivery line/i.test(text))
          || (/"analysis"\s*:/.test(text) && /"delivery_line_1"\s*:/.test(text))
      })
      candidates.sort((a,b) => a.innerText.length - b.innerText.length)
      if (!candidates.length) return null
      const rect = candidates[0].getBoundingClientRect()
      return {x: Math.max(0, rect.x + scrollX - 8), y: Math.max(0, rect.y + scrollY - 8),
              width: Math.min(1400, rect.width + 16), height: Math.min(2200, rect.height + 16)}
    }""")


async def _rdi_rect(page, value=""):
    return await page.evaluate("""rdi => {
      const candidates = [...document.querySelectorAll('pre,code,div')].filter(element => {
        const text = element.innerText || ''
        if (!element.getClientRects().length || getComputedStyle(element).visibility === 'hidden') return false
        if (text.length >= 20000) return false
        return (text.includes('"rdi"') && text.includes('"analysis"')) ||
          (rdi && text.toUpperCase().includes('RDI') && text.includes(rdi) && text.length < 3000)
      })
      candidates.sort((a, b) => (a.innerText || '').length - (b.innerText || '').length)
      const element = candidates[0]
      if (!element) return null
      const elementRect = element.getBoundingClientRect()
      const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT)
      let node
      while ((node = walker.nextNode()) && !(node.textContent || '').includes('"rdi"')) {}
      let lineRect = elementRect
      if (node) {
        const index = node.textContent.indexOf('"rdi"')
        const range = document.createRange()
        range.setStart(node, index)
        range.setEnd(node, Math.min(node.length, index + 5))
        lineRect = range.getClientRects()[0] || elementRect
      }
      const top = Math.max(elementRect.top, lineRect.top - 250)
      const bottom = Math.min(elementRect.bottom, lineRect.bottom + 320)
      return {x: Math.max(0, elementRect.x + scrollX - 8),
              y: Math.max(0, top + scrollY - 8),
              width: Math.min(900, elementRect.width + 16),
              height: Math.max(240, Math.min(620, bottom - top + 16))}
    }""", value)


async def _opencorporates_results_rect(page, query):
    return await page.evaluate("""query => {
      const visible = element => {
        const rect = element.getBoundingClientRect()
        return rect.width > 0 && rect.height > 0
      }
      const input = [...document.querySelectorAll('input')].find(element =>
        visible(element) && element.value.trim().toUpperCase() === query.trim().toUpperCase())
      if (!input) return null
      // 截到最后一条可见任职记录，不能只截标题和姓名输入框。
      if (location.pathname.replace(/\\/$/, '') === '/officers') {
        const heading = [...document.querySelectorAll('h1,h2,h3,p,strong,span,div')]
          .filter(el => visible(el) && el.innerText.length < 150 &&
            /(?:no|[0-9,]+)\\s+(?:officers?|results?)\\b/i.test(el.innerText))
          .sort((a,b) => a.innerText.length - b.innerText.length)[0]
        if (!heading) return null
        const rows = [...document.querySelectorAll('a[href*="/officers/"]')]
          .map(a => a.closest('li,tr,article,.search-result,.officer-row') || a)
          .filter(el => visible(el) && (heading.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING)
            && el.getBoundingClientRect().left < input.getBoundingClientRect().right)
        if (!rows.length && !/\\b(no|0)\\s+(officers?|results?)\\b/i.test(heading.innerText)) return null
        const empty = [...document.querySelectorAll('p,section,div,li')].filter(el =>
          visible(el) && el.innerText.length < 600 && /did not match|no results|no matches/i.test(el.innerText))
        const form = input.closest('form')
        const boxes = [heading, input, ...(form ? [form] : []), ...rows,
          ...(rows.length ? [] : empty)].map(el => el.getBoundingClientRect())
        const x = Math.max(0,Math.min(...boxes.map(b => b.left)) + scrollX - 12)
        const y = Math.max(0,Math.min(...boxes.map(b => b.top)) + scrollY - 12)
        const right = Math.min(document.documentElement.scrollWidth,Math.max(...boxes.map(b => b.right))+scrollX+12)
        const bottom = Math.min(document.documentElement.scrollHeight,Math.max(...boxes.map(b => b.bottom))+scrollY+20)
        const end = rows.length ? bottom : Math.min(document.documentElement.scrollHeight, Math.max(bottom, y+360))
        return {x,y,width:right-x,height:end-y}
      }
      const matches = [...document.querySelectorAll('h1,h2,h3,p,span,a,div,section')].filter(element => {
        if (!visible(element) || element.children.length > 6) return false
        const text = (element.innerText || '').trim()
        return /(?:^|\\s)(?:no|0|\\d[\\d,]*)\\s+(?:companies|officers|results?)\\b/i.test(text)
        || /^Search Google for/i.test(text)
      })
      const count = matches.sort((a,b) => a.innerText.length - b.innerText.length).find(element =>
        /(?:^|\\s)(?:no|0|\\d[\\d,]*)\\s+(?:companies|officers|results?)\\b/i.test(element.innerText || ''))
      const google = matches.find(element => /^Search Google for/i.test((element.innerText || '').trim()))
      if (!count) return null
      const inputRect = input.getBoundingClientRect()
      const countRect = count.getBoundingClientRect()
      const googleRect = google?.getBoundingClientRect()
      const contains = (outer, inner) => outer.left <= inner.left && outer.top <= inner.top
        && outer.right >= inner.right && outer.bottom >= inner.bottom
      let box = count.parentElement
      while (box && box !== document.body) {
        const rect = box.getBoundingClientRect()
        if (contains(rect, inputRect) && (!googleRect || contains(rect, googleRect)) && rect.height < 900) break
        box = box.parentElement
      }
      const boxRect = (box || document.body).getBoundingClientRect()
      const left = Math.max(0, Math.min(boxRect.left, inputRect.left, countRect.left) - 16)
      const top = Math.max(0, Math.min(inputRect.top, countRect.top) + scrollY - 14)
      const desiredRight = Math.max(boxRect.right, inputRect.right, countRect.right) + 16
      const right = Math.min(innerWidth, left + 740, desiredRight)
      const bottom = Math.min(document.documentElement.scrollHeight,
        Math.max((googleRect ? googleRect.bottom : inputRect.bottom) + scrollY + 14, top + 300))
      if (right - left < 620 || bottom - top < 260) return null
      return {x:left,y:top,width:right-left,height:bottom-top}
    }""", query)


async def _clip_screenshot(page, rect):
    if not rect:
        return await _screenshot(page)
    return await page.screenshot(type="png", clip=rect, full_page=True, timeout=15000)


async def _raw_json(page):
    return await page.evaluate("""() => [...document.querySelectorAll('pre,code,div')]
      .map(e => (e.innerText || '').trim())
      .filter(t => (t.startsWith('{') || t.startsWith('[')) && t.includes('"analysis"'))
      .sort((a,b) => a.length-b.length)[0] || ''""")


async def capture_smarty(page, address):
    try:
        await page.goto(SMARTY_URL, wait_until="domcontentloaded", timeout=45000)
        await prepare_page(page)
        await _assert_loaded(page)
        await _check_challenge(page)
        single = await _first(page, (
            'input[aria-describedby^="us-street-address-entry"]',
            'input#us-street-address-entry',
            'input[placeholder*="address"]'))
        await type_like_user(page, single, address["value"])
        submit = await _first(page, (
            'button:has-text("View Results")', 'button:has-text("Search")', 'button[type="submit"]'))
        await submit.click()
        await _wait_text(page, ("Results:", "SMARTY PRODUCTS USED", "Analysis:", "Address Results", "Validation Results", '"analysis"', "DPV"))
        await _check_challenge(page)
    except (NeedsHuman, NeedsNetwork):
        raise
    except Exception as error:
        return await _page_failure(page, str(error))
    raw = await _raw_json(page)
    if '"rdi"' not in raw:
        for label in ("Raw JSON", "RAW JSON", "Raw Output", "JSON"):
            try:
                await page.get_by_text(label, exact=False).last.click(timeout=1800)
                await page.wait_for_timeout(350)
                raw = await _raw_json(page)
                if '"rdi"' in raw:
                    break
            except Exception:
                continue
    # 结果容器与 JSON 异步挂载，必须等两者都就绪，不能仅凭标题生成空白证据。
    for attempt in range(16):
        result_rect = await _result_rect(page)
        candidate = extract_smarty_payload(raw)
        if result_rect and candidate:
            break
        if attempt < 15:
            await page.wait_for_timeout(300)
            await _check_challenge(page)
            raw = await _raw_json(page) or raw
    body_text = await page.locator("body").inner_text(timeout=5000)
    if not result_rect:
        return Capture("failed", None,
                       {"raw_json": raw, "page_text": body_text[:12000], "version": smarty.VERSION,
                        "missing_fields": ["结果区边界"]},
                       page.url, address["value"], "Smarty 结果区边界缺失")
    if not candidate:
        meta = {"raw_json": raw, "page_text": body_text[:12000], "version": smarty.VERSION,
                "missing_fields": ["结构字段"]}
        decision = {"status": "failed", "candidate": None, "checks": [{
            "key": "structure", "label": "结构字段", "value": None, "pass": False,
            "reason": "结果区缺少结构字段"}]}
        result_shot = await page.screenshot(
            type="png", clip=result_rect, full_page=True, timeout=15000)
        image = compose_smarty(address["value"], decision, result_shot)
        return Capture("failed", image, meta, page.url, address["value"], "结果区缺少结构字段")
    decision = smarty.decide(candidate, address)
    analysis = candidate.get("analysis") or {}
    metadata_fields = candidate.get("metadata") or {}
    missing = [
        name for name, value in (
            ("DPV", analysis.get("dpv_match_code")), ("Active", analysis.get("active")),
            ("Vacant", analysis.get("dpv_vacant")), ("record_type", metadata_fields.get("record_type")),
            ("RDI", metadata_fields.get("rdi")), ("precision", metadata_fields.get("precision")),
        ) if not value
    ]
    metadata = {
        "raw_json": json.dumps(candidate, ensure_ascii=False),
        "checks": decision["checks"], "decision": decision["status"],
        "rdi": (candidate.get("metadata") or {}).get("rdi"),
        "missing_fields": missing,
        "structure_screenshot_mismatch": score_visible_text(body_text, candidate),
        "rule_version": smarty.VERSION,
    }
    rdi_rect = await _rdi_rect(page, str((candidate.get("metadata") or {}).get("rdi") or ""))
    rdi_screenshot = await page.screenshot(
        type="png", clip=rdi_rect, full_page=True, timeout=15000) if rdi_rect else None
    result_screenshot = await page.screenshot(
        type="png", clip=result_rect, full_page=True, timeout=15000)
    image = compose_smarty(address["value"], decision, result_screenshot, rdi_screenshot)
    if not rdi_rect:
        metadata["missing_fields"] = [*missing, "RDI 证据裁剪"]
        return Capture("failed", image, metadata, page.url, address["value"],
                       "RDI 证据裁剪缺失")
    if decision["status"] == "valid_commercial" and not metadata["structure_screenshot_mismatch"]:
        return Capture("succeeded", image, metadata, page.url, address["value"])
    if missing:
        return Capture("failed", image, metadata, page.url, address["value"],
                       "结构字段缺失：" + "、".join(missing))
    if decision["status"] in ("review", "valid_noncommercial") or metadata["structure_screenshot_mismatch"]:
        return Capture("needs_review", image, metadata, page.url, address["value"],
                       "结构字段与截图不一致" if metadata["structure_screenshot_mismatch"]
                       else decision["reason"])
    return Capture("failed", image, metadata, page.url, address["value"], decision["reason"])


def _officer_count(body):
    """仅数人员，避免把任职公司数量当作人数。"""
    match = re.search(r"\b(no|[0-9][0-9,]*)\s+(?:officers?|results?)\b", body, re.I)
    return parse_result_count(match.group()) if match else None


async def _open_corporates_search(page, url, query):
    reuse = getattr(page, "bond_verified_search", None) == page.url and await oc_result_ready(page, url)
    page.bond_verified_search = None
    if not reuse:
        await page.goto(url, wait_until="domcontentloaded", timeout=45000)
    await prepare_page(page)
    await _assert_loaded(page)
    await _check_challenge(page)
    # Officers 已通过 URL 提交姓名。页首通用搜索框默认 Companies，不能再次回车。
    officer_search = urlsplit(url).path == "/officers"
    if officer_search and not reuse:
        # 站点未回填查询值时，只在 Officers 表单中补填，禁止提交页首 Companies 表单。
        field = page.locator('form[action*="/officers"] input[name="q"]:visible').first
        if await field.is_visible(timeout=1000) and (await field.input_value()).strip().casefold() != query.casefold():
            await field.fill(query)
            await field.press("Enter")
            await prepare_page(page)
    elif not officer_search and not reuse and not await oc_result_ready(page, url):
        field = await _first(page, ('input[name="q"]', 'input[type="search"]', 'input[placeholder*="Search"]'))
        await type_like_user(page, field, query)
        await field.press("Enter")
    await _wait_opencorporates_result(page)
    await _check_challenge(page)
    body = await page.locator("body").inner_text(timeout=5000)
    if officer_search:
        if urlsplit(page.url).path.rstrip("/") != "/officers":
            raise RuntimeError("未到达 Officers 搜索结果页")
        count = _officer_count(body)
    else:
        count = parse_result_count(body)
    rect = await _opencorporates_results_rect(page, query)
    if officer_search:
        # 导航栏可能已显示 Officers，但姓名输入和实际任职列表仍未渲染。
        for _ in range(20):
            if count is not None and rect:
                break
            await page.wait_for_timeout(300)
            await _check_challenge(page)
            body = await page.locator("body").inner_text(timeout=5000)
            count = _officer_count(body)
            rect = await _opencorporates_results_rect(page, query)
        if not rect or count is None or urlsplit(page.url).path.rstrip("/") != "/officers":
            raise RuntimeError("Officers 姓名或任职列表未就绪，未保存截图")
    candidates = await page.evaluate("""() => [...document.querySelectorAll('li,article,.search-result,.company-row,.officer-row')]
      .map(e => (e.innerText || '').replace(/\\s+/g,' ').trim())
      .filter(text => text.length >= 3 && text.length <= 500)
      .slice(0,5)""")
    candidate_links = await page.evaluate("""() => [...document.querySelectorAll('li,article,.search-result,.company-row,.officer-row')]
      .map(e => {
        const expected = /^\/officers(?:\/|$)/.test(location.pathname) ? '/officers/' : '/companies/';
        const anchor = [...e.querySelectorAll('a[href]')].find(link => {
          const path = new URL(link.href).pathname;
          return expected === '/officers/'
            ? new RegExp('^/officers/[^/]+$').test(path)
            : new RegExp('^/companies/[^/]+/[^/]+$').test(path);
        }) || e.closest('a[href]');
        return anchor ? {text:(e.innerText || '').replace(/\\s+/g,' ').trim(), url:anchor.href} : null;
      }).filter(item => item && !/^(?:log in|sign up|about|blog|team|governance)/i.test(item.text))
        .filter((item, index, all) => all.findIndex(other => other.url === item.url) === index)
        .slice(0,5)""")
    metadata = {"result_count": count, "query": query, "page_text": body[:12000],
                "zero_result": count == 0, "url": page.url, "result_boundary": bool(rect),
                "candidates": candidates, "candidate_links": candidate_links}
    shot = None
    if not officer_search and count == 0 and rect:
        if not await oc_result_ready(page, url):
            raise RuntimeError("公司零结果与当前查询不一致，请核对")
        await _check_challenge(page)
        shot = await _clip_screenshot(page, rect)
        metadata.update(screenshots={"company_search": "captured"}, candidates=[], candidate_links=[])
    if officer_search:
        names = await page.evaluate("""() => [...document.querySelectorAll('a[href*="/officers/"]')]
          .filter(a => a.getClientRects().length && a.pathname.split('/').filter(Boolean).length === 2)
          .map(a => a.innerText.trim()).filter(Boolean)""")
        if count and not any(subject_verification.same_name(query, name) for name in names):
            metadata["name_mismatch"] = True
            return metadata, None
        shot = await _clip_screenshot(page, rect)
        metadata["name_checked"] = True
        metadata["screenshots"] = {"officer_search": "captured"}
    return metadata, shot


def _is_detail_link(url, search_url):
    path = urlsplit(url).path.rstrip("/")
    parts = [part for part in path.split("/") if part]
    if urlsplit(search_url).path.startswith("/officers"):
        return len(parts) == 2 and parts[0] == "officers"
    return len(parts) == 3 and parts[0] == "companies"


def company_name_matches(result_text, legal_name):
    result = re.sub(r"[^a-z0-9]+", " ", str(result_text or "").split("(")[0].casefold())
    tokens = re.findall(r"[a-z0-9]+", str(legal_name or "").casefold())
    return bool(tokens) and all(re.search(rf"\b{re.escape(token)}\b", result) for token in tokens)


async def _open_unique_result(page, metadata):
    links = metadata.get("candidate_links") or []
    link = next((item for item in links if _is_detail_link(item.get("url", ""), page.url)), None)
    if not link:
        raise RuntimeError("唯一结果缺少详情链接")
    await page.goto(link["url"], wait_until="domcontentloaded", timeout=45000)
    await prepare_page(page)
    await _assert_loaded(page)
    await _check_challenge(page)
    return page.url


async def _company_detail(page):
    data = await page.evaluate("""() => {
      const body = (document.body?.innerText || '').slice(0, 30000)
      const lines = body.split('\\n').map(line => line.trim()).filter(Boolean)
      const heading = [...document.querySelectorAll('h1,[itemprop="name"],.company-name')]
        .map(node => (node.innerText || '').trim()).find(Boolean) || lines[0] || ''
      const labelFor = labels => {
        const nodes = [...document.querySelectorAll('dt,th,label')]
        const values = labels.map(label => label.toLowerCase())
        for (const value of values) {
          const node = nodes.find(
            item => (item.innerText || '').trim().replace(/:$/, '').toLowerCase() === value)
          if (node) return node
        }
        return null
      }
      const value = labels => {
        const label = labelFor(labels)
        if (!label) return ''
        const inline = (label.innerText || '').trim().match(/(?::|：)\\s*(.+)$/)?.[1]?.trim() || ''
        const following = (label.nextElementSibling?.innerText || '').trim()
        const labelTexts = new Set([...document.querySelectorAll('dt,th,label')]
          .map(item => (item.innerText || '').trim().replace(/:$/, '').toLowerCase()))
        return inline || (labelTexts.has(following.toLowerCase()) ? '' : following)
      }
      const rectWithValue = labels => {
        const label = labelFor(labels)
        const boxes = [label, label?.nextElementSibling].filter(Boolean).map(
          node => node.getBoundingClientRect())
        if (!boxes.length) return null
        const left = Math.min(...boxes.map(box => box.left))
        const top = Math.min(...boxes.map(box => box.top))
        const right = Math.max(...boxes.map(box => box.right))
        const bottom = Math.max(...boxes.map(box => box.bottom))
        return {x:Math.max(0,left+scrollX-16), y:Math.max(0,top+scrollY-16),
          width:Math.min(innerWidth,right-left+32), height:Math.min(420,bottom-top+32)}
      }
      const bodyNode = document.querySelector('main,article,#company,.company-details,.vcard,#attributes')
      const rect = bodyNode?.getBoundingClientRect()
      const required = {
        legal_name: Boolean(heading),
        company_number: Boolean(labelFor(['Company Number','Registration Number','Registration No.'])),
        incorporation_date: Boolean(labelFor(['Incorporation Date','Registered On','Formation Date'])),
        jurisdiction: Boolean(labelFor(['Jurisdiction','Registered In'])),
        company_type: Boolean(labelFor(['Company Type','Entity Type','Type'])),
        status: Boolean(labelFor(['Status','Company Status'])),
        last_change: Boolean(labelFor(['Last Change Recorded','Last Update From Source',
          'Next Update from Source','Latest Update','Last Change','Last Updated'])),
        officers_entry: Boolean(labelFor(['Directors / Officers'])),
      }
      const missing_labels = Object.entries(required)
        .filter(([, present]) => !present).map(([key]) => key)
      return {
        legal_name: heading,
        company_number: value(['Company Number','Registration Number','Registration No.']),
        incorporation_date: value(['Incorporation Date','Registered On','Formation Date']),
        jurisdiction: value(['Jurisdiction','Registered In']),
        company_type: value(['Company Type','Entity Type','Type']),
        status_raw: value(['Status','Company Status']),
        agent_name: value(['Agent Name','Registered Agent']),
        missing_labels,
        required_labels: required,
        last_change: value(['Last Change Recorded','Last Update From Source','Next Update From Source',
          'Latest Update','Last Change','Last Updated']),
        detail_rect: rect ? {x:Math.max(0,rect.x+scrollX-16),y:Math.max(0,rect.y+scrollY-16),
          width:Math.min(innerWidth,rect.width+32),height:Math.min(1800,rect.height+32)} : null,
        status_rect: rectWithValue(['Status','Company Status']),
        page_text: body.slice(0,16000),
      }
    }""")
    data["status"] = subject_verification.map_company_status(data.get("status_raw"))
    return data


def _parse_role_rows(text):
    rows = []
    for raw in text or []:
        line = re.sub(r"\s+", " ", str(raw)).strip()
        if not line:
            continue
        dates = re.findall(r"\b\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}\b|\b[A-Za-z]{3,9}\s+\d{1,2},\s+\d{4}\b", line)
        role = next((token for token in (
            "Managing Partner", "Managing Member", "Chief Executive Officer", "Legal Representative",
            "Authorized Person", "Director", "Officer", "President", "CEO", "Manager",
            "Member", "Partner", "Shareholder") if re.search(rf"\b{re.escape(token)}\b", line, re.I)), "")
        clean = re.sub(r"\b(?:from|to|active|current|ended)\b", " ", line, flags=re.I)
        clean = re.sub(r"\b\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}\b|\b[A-Za-z]{3,9}\s+\d{1,2},\s+\d{4}\b", " ", clean)
        clean = re.sub(rf"\b{re.escape(role)}\b", " ", clean, flags=re.I).strip(" -|·")
        rows.append({"name": clean[:240], "role": role,
                     "role_class": subject_verification.classify_role(role),
                     "start_date": dates[0] if dates else "", "end_date": dates[1] if len(dates) > 1 else ""})
    return rows


async def _officers_page(page, company):
    url = company.get("officers_url") or (company.get("url", "").rstrip("/") + "/officers")
    if not url:
        raise RuntimeError("公司详情缺少 Officers URL")
    await page.goto(url, wait_until="domcontentloaded", timeout=45000)
    await prepare_page(page)
    await _assert_loaded(page)
    await _check_challenge(page)
    company_number = str(company.get("company_number") or "").strip()
    if company_number and company_number not in page.url:
        raise RuntimeError("Officers 页面未落在当前公司")
    body = (await page.locator("body").inner_text(timeout=5000))[:20000]
    if not re.search(r"\bofficers?\b", body, re.I):
        raise RuntimeError("公司 Officers 页面缺失或改版")
    rows = _parse_role_rows(await page.evaluate("""() => [...document.querySelectorAll('table tr,li,.officer-row')]
      .map(e => (e.innerText || '').replace(/\\s+/g,' ').trim())
      .filter(text => text.length >= 3 && text.length <= 500).slice(0,100)"""))
    return {"rows": rows, "url": page.url, "page_text": body, "result_boundary": bool(rows)}


async def _person_detail(page):
    data = await page.evaluate("""() => {
      const body = (document.body?.innerText || '').slice(0,24000)
      const heading = [...document.querySelectorAll('h1,[itemprop="name"],.officer-name')]
        .map(node => (node.innerText || '').trim()).find(Boolean) || ''
      const rows = [...document.querySelectorAll('table tr,li,.company-row,.officer-company')]
        .map(node => {
          const anchor = node.querySelector('a[href*="/companies/"]') || node.closest('a[href*="/companies/"]')
          return {text:(node.innerText || '').replace(/\\s+/g,' ').trim(), url:anchor?.href || ''}
        }).filter(item => item.text.length >= 3 && item.text.length <= 500).slice(0,100)
      const main = document.querySelector('main,article,#officer,.officer-details')
      const rect = main?.getBoundingClientRect()
      return {name: heading, rows, page_text: body,
        rect: rect ? {x:Math.max(0,rect.x+scrollX-16),y:Math.max(0,rect.y+scrollY-16),
          width:Math.min(innerWidth,rect.width+32),height:Math.min(1800,rect.height+32)} : null}
    }""")
    body = data.get("page_text") or ""
    if not data.get("name"):
        raise RuntimeError("人员详情姓名缺失或页面改版")
    companies = []
    for row in data.get("rows") or []:
        text = row.get("text", "")
        if not re.search(r"\b(?:director|officer|president|ceo|manager|member|partner|shareholder)\b",
                         text, re.I):
            continue
        parsed = _parse_role_rows([text])
        if not parsed:
            continue
        company_name = re.split(
            r"\b(?:director|officer|president|chief executive(?: officer)?|ceo|manager|member|partner|shareholder)\b",
            text, 1, flags=re.I)[0].strip(" -|·")[:240]
        parsed[0].update(company_name=company_name, company_number=(
            re.search(r"/companies/[^/]+/([^/?#]+)", row.get("url", "")) or [None, ""])[1],
            url=row.get("url", ""))
        companies.append(parsed[0])
    if not companies:
        raise RuntimeError("人员详情未解析到任职公司")
    return {"name": data["name"], "companies": companies,
            "url": page.url, "page_text": body[:16000], "rect": data.get("rect")}


async def _wait_opencorporates_result(page, timeout=35000):
    """等待结果正文。站点要求验证时交由操作人处理，不能当作零命中。"""
    deadline = time.monotonic() + timeout / 1000
    while time.monotonic() < deadline:
        await _check_challenge(page)
        body = (await page.locator("body").inner_text(timeout=3000)).casefold()
        if any(token in body for token in (
                "company", "companies", "officer", "officers", "no results", "did not match any")):
            return body
        await page.wait_for_timeout(700)
    return (await page.locator("body").inner_text(timeout=3000)).casefold()


def verified_oc_result():
    """公司及人员共享已验证的浏览器会话，只解除登录挑战引起的熔断。"""
    if _OC_GUARD.snapshot()["last_reason"] == "challenge":
        _OC_GUARD.success()


async def capture_opencorporates_company(page, address, company_name=None):
    query = str(company_name or "").strip() or address["value"]
    url = OC_COMPANY_URL + "?q=" + quote_plus(query)
    try:
        _OC_GUARD.before()
    except CircuitOpen as error:
        return await _page_failure(page, str(error))
    await human_pause(page)
    try:
        company_meta, company_shot = await _open_corporates_search(page, url, query)
    except SiteBusy:
        raise
    except (NeedsHuman, NeedsNetwork):
        _OC_GUARD.failure("challenge")
        raise
    except Exception as error:
        _OC_GUARD.failure(str(error))
        return await _page_failure(page, str(error))
    _OC_GUARD.success()
    company_meta["circuit"] = _OC_GUARD.snapshot()
    company_meta["address_query"] = address["value"]
    if not company_meta["result_boundary"]:
        return await _page_failure(page, "OpenCorporates 公司结果区边界缺失")
    if company_meta.get("result_count") != 1:
        return _opencorporates_capture(company_meta, company_shot, query, "公司")
    try:
        detail_url = await _open_unique_result(page, company_meta)
        detail = await _company_detail(page)
        candidate_text = ((company_meta.get("candidate_links") or [{}])[0].get("text") or "")
        if not company_name_matches(candidate_text, detail.get("legal_name")):
            return await _page_failure(
                page, f"OpenCorporates 公司详情主体名不匹配：{detail.get('legal_name') or '缺失'}")
        if detail.get("missing_labels"):
            label_names = {
                "legal_name": "法定名", "company_number": "注册号",
                "incorporation_date": "成立日期", "jurisdiction": "注册州",
                "company_type": "公司类型", "status": "状态",
                "last_change": "最近变更", "officers_entry": "Officers入口",
            }
            missing = "、".join(label_names.get(key, key) for key in detail["missing_labels"])
            return await _page_failure(page, f"OpenCorporates 公司详情标签缺失：{missing}")
        rects = (detail.get("detail_rect"), detail.get("status_rect"))
        if not all(rects):
            return await _page_failure(page, "OpenCorporates 公司详情或状态区缺失，页面可能改版")
        metadata = {
            **company_meta, "detail": {key: detail[key] for key in (
                "legal_name", "company_number", "incorporation_date", "jurisdiction",
                "company_type", "status_raw", "status", "agent_name", "last_change", "page_text")},
            "detail_url": detail_url, "rule_version": subject_verification.RULE_VERSION,
            "required_labels": detail["required_labels"],
            "screenshots": {},
        }
        status = "succeeded" if detail["status"] == "active" else "needs_review"
        reason = "" if status == "succeeded" else f"公司状态需复核：{detail.get('status_raw') or '未知'}"
        return Capture(status, None, metadata, detail_url, address["value"], reason)
    except (NeedsHuman, NeedsNetwork):
        raise
    except Exception as error:
        _OC_GUARD.failure(str(error))
        return await _page_failure(page, f"OpenCorporates 公司详情失败：{error}")


async def capture_opencorporates_officer(page, holder, company_meta=None):
    holder = str(holder or "").strip()
    if not holder:
        return Capture("needs_review", None,
                       {"result_count": None, "query": "", "zero_result": False,
                        "result_boundary": False, "candidates": []},
                       page.url, "", "持证人完整姓名缺失")
    try:
        _OC_GUARD.before()
    except CircuitOpen as error:
        return await _page_failure(page, str(error))
    await human_pause(page)
    try:
        officer_meta, officer_shot = await _open_corporates_search(
            page, OC_OFFICER_URL + "?q=" + quote_plus(holder), holder)
    except SiteBusy:
        raise
    except (NeedsHuman, NeedsNetwork):
        _OC_GUARD.failure("challenge")
        raise
    except Exception as error:
        _OC_GUARD.failure(str(error))
        return await _page_failure(page, str(error))
    _OC_GUARD.success()
    officer_meta["circuit"] = _OC_GUARD.snapshot()
    company = (company_meta or {}).get("detail") or {}
    fallback_name = str(company.get("agent_name") or "").strip()
    # 首尾补查也须核对结果行、唯一公司详情和任职关系，查询词本身不证明归属。
    alternatives = []
    if fallback_name and fallback_name.casefold() != holder.casefold() and subject_verification.same_name(holder, fallback_name):
        alternatives.append(fallback_name)
    tokens = holder.split()
    if len(tokens) > 2:
        alternatives.append(f"{tokens[0]} {tokens[-1]}")
    for query in dict.fromkeys(alternatives):
        if officer_meta.get("result_count") != 0:
            break
        try:
            alternative, image = await _open_corporates_search(
                page, OC_OFFICER_URL + "?q=" + quote_plus(query), query)
        except SiteBusy:
            raise
        except (NeedsHuman, NeedsNetwork):
            _OC_GUARD.failure("challenge")
            raise
        except Exception as error:
            _OC_GUARD.failure(str(error))
            return await _page_failure(page, str(error))
        if alternative.get("result_count") and not alternative.get("name_mismatch"):
            officer_meta, officer_shot = alternative, image
            officer_meta.update(holder_query=holder, query_fallback=query, circuit=_OC_GUARD.snapshot())
            break
    if officer_meta.get("result_count") == 0:
        return Capture("needs_review", officer_shot, officer_meta, officer_meta["url"], holder,
                       "Officers 未查到匹配的任职记录，请核对法人姓名")
    if officer_meta.get("name_mismatch"):
        return Capture("needs_review", None, officer_meta, officer_meta["url"], holder,
                       "Officers 返回姓名与法人不符，未保存截图，请核对姓名")
    if not officer_meta["result_boundary"]:
        return await _page_failure(page, "OpenCorporates 人员结果区边界缺失")
    if officer_meta.get("result_count") != 1:
        return _opencorporates_capture(officer_meta, officer_shot, holder, "人员")
    if not company.get("legal_name") or not company.get("company_number"):
        return Capture("needs_review", officer_shot,
                       {**officer_meta, "failure": "缺少唯一公司详情，无法核对 Officers"},
                       officer_meta["url"], holder, "缺少唯一公司详情，无法核对 Officers")
    try:
        detail_url = await _open_unique_result(page, officer_meta)
        person = await _person_detail(page)
        company["url"] = (company_meta or {}).get("detail_url") or company.get("url") or ""
        company["officers_url"] = company["url"].rstrip("/") + "/officers"
        officers = await _officers_page(page, company)
        metadata = {**officer_meta, "person": person, "officers": officers,
                    "detail_url": detail_url, "officers_url": officers["url"],
                    "rule_version": subject_verification.RULE_VERSION}
        if not officers.get("result_boundary"):
            return Capture("failed", officer_shot, metadata, officer_meta["url"], holder,
                           "OpenCorporates Officers 结果区缺失")
        return Capture("succeeded", officer_shot, metadata, officer_meta["url"], holder)
    except (NeedsHuman, NeedsNetwork):
        raise
    except Exception as error:
        _OC_GUARD.failure(str(error))
        return Capture("failed", officer_shot, officer_meta, officer_meta["url"], holder,
                       f"OpenCorporates 人员详情失败：{error}")


def _opencorporates_capture(metadata, image, query, subject):
    status = "succeeded" if metadata["result_count"] in (0, 1) else "needs_review"
    reason = "" if status == "succeeded" else (
        f"{subject}命中多条，需确认主体" if metadata["result_count"] and metadata["result_count"] > 1
        else f"{subject}结果数未读取")
    return Capture(status, image, metadata, metadata["url"], query, reason)


async def capture_opencorporates(page, address, holder, company_meta=None):
    """兼容旧调用，完整双查仍按公司和人员分开返回。"""
    company = await capture_opencorporates_company(page, address)
    officer = await capture_opencorporates_officer(page, holder, company.metadata)
    return {"opencorporates_company": company, "opencorporates_officer": officer}


async def capture_street_view(page, address, vision=None):
    original = address
    building = _building_query(address)
    if building:
        address = {**address, "value": building, "street": building.split(",")[0]}
    try:
        await page.goto(MAPS_SEARCH_URL + "?" + urlencode({"api": "1", "hl": "en", "query": address["value"]}),
                        wait_until="domcontentloaded", timeout=45000)
        await prepare_page(page)
        await _assert_loaded(page)
        await _check_challenge(page)
        await page.wait_for_timeout(2500)
    except (NeedsHuman, NeedsNetwork):
        raise
    except Exception as error:
        return Capture("failed", None, {"panorama": False}, page.url, address["value"], str(error))
    coordinates, body = await _map_place(page, address)
    address = original
    place_name = ""
    try:
        place_name = (await page.locator("h1").first.inner_text(timeout=1500)).strip()
    except Exception:
        pass
    place_url = page.url
    entered = bool(coordinates and await _enter_place_panorama(page, place_url))
    if not entered:
        building = _building_query(address)
        if building and (building.casefold() != address["value"].casefold() or "/maps/dir/" in page.url):
            await page.goto(MAPS_SEARCH_URL + "?" + urlencode({"api": "1", "query": building}),
                            wait_until="domcontentloaded", timeout=45000)
            await prepare_page(page)
            await _assert_loaded(page)
            await _check_challenge(page)
            coordinates, body = await _map_place(page, {**address, "value": building})
            place_url = page.url
            if coordinates:
                entered = await _enter_place_panorama(page, place_url)
    if not entered:
        matched = bool(coordinates and "/maps/dir/" not in place_url)
        return Capture("failed", None,
                       {"coordinates": list(coordinates) if coordinates else None, "fallback": False,
                        "place_matched": matched, "street_entry": False, "panorama": False,
                        "page_text": body[:12000]},
                       place_url, address["value"], "未能打开街景入口" if matched else "地点未命中或页面落到默认地图")
    await page.wait_for_timeout(1200)
    street_body = await page.locator("body").inner_text(timeout=5000)
    canvas = None
    for _ in range(40):
        canvas = await _street_canvas(page)
        if canvas:
            break
        await page.wait_for_timeout(500)
    if not canvas:
        diagnostics = await _street_diagnostics(page)
        return Capture("failed", None,
                       {"coordinates": list(coordinates), "fallback": False, "place_name": place_name,
                        "place_matched": True, "street_entry": True, "panorama": False,
                        "street_diagnostics": diagnostics},
                       page.url, address["value"], "街景入口存在，但全景画布未加载")
    # 已取得实拍机位时直接打开指定方位，不在初始未渲染的画布上点击或拖动改变机位。
    target = street_camera.pin(place_url)
    aimed = street_camera.aim(street_camera.camera(page.url), target)
    if target and not aimed and "!2e10" in page.url:
        # 地点卡有时优先打开游客全景。从建筑四周找室外机位，始终回望同一标记。
        for angle in (0, 90, 180, 270):
            radians = math.radians(angle)
            point = (target[0] + 32 * math.cos(radians) / 111320,
                     target[1] + 32 * math.sin(radians) / (111320 * math.cos(math.radians(target[0]))))
            actual = await _navigate_camera(page, street_camera.url(point))
            if actual and street_camera.metres(actual, point) <= 25:
                aimed = street_camera.aim(actual, target)
                if aimed:
                    break
        if not aimed:
            return Capture("needs_review", None, {"panorama": False, "street_rule": street_quality.RULE},
                           place_url, address["value"], "未找到可核实的室外街景机位")
    if not aimed:
        await _activate_street_imagery(page, canvas)
    street_body = await page.locator("body").inner_text(timeout=5000)
    canvas = await _street_canvas(page)
    if any(token in street_body.casefold() for token in (
            "这里没有街景", "没有街景图像", "ここにはストリートビュー画像がありません",
            "no street view imagery", "no imagery here")):
        return Capture("failed", None,
                       {"coordinates": list(coordinates), "fallback": False,
                        "place_name": place_name, "place_matched": True,
                        "street_entry": True, "panorama": False,
                        "page_text": street_body[:12000]},
                       page.url, address["value"], "该点无街景")
    if not aimed and (not canvas or _image_mean(await _panorama_clip_screenshot(page, canvas)) <= 18):
        return Capture("failed", None,
                       {"coordinates": list(coordinates), "fallback": False,
                        "place_name": place_name, "place_matched": True,
                        "street_entry": True, "panorama": False},
                       page.url, address["value"], "街景画面过暗或空画布")
    if not aimed and not await _canvas_changed(page, canvas):
        return Capture("failed", None,
                       {"coordinates": list(coordinates), "fallback": False, "place_name": place_name,
                        "place_matched": True, "street_entry": True, "panorama": False,
                        "canvas_static": True},
                       page.url, address["value"], "全景画布中心像素无变化")
    return await _facade_capture(page, address, place_url, canvas, vision, {
        "place_name": place_name, "place_matched": True, "street_entry": True,
        "panorama": True, "fallback": False})
