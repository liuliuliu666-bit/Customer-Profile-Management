"""街景候选图审核。只发送缩小的街景画面，门牌在本地比对，模型失败一律待复核。"""
import asyncio
from base64 import b64encode
from io import BytesIO
import json
import re
from urllib.error import HTTPError

from PIL import Image

from backend.app.agents import qwen_sorting

RULE = "facade-v3"
WEIGHTS = {"facade": 30, "center": 20, "size": 20, "alignment": 15, "visibility": 10, "clarity": 5}


def evaluate(item, number):
    """按建筑是否清晰可辨筛选。构图和路面占比用于优选，不要求正中或完整立面。"""
    if not isinstance(item, dict):
        return None
    flags = ("building", "road", "blocked", "indoor", "blurred", "ambiguous")
    if any(type(item.get(key)) is not bool for key in flags):
        return None
    if any(type(item.get(key)) is not int or not 0 <= item[key] <= limit for key, limit in WEIGHTS.items()):
        return None
    visible = item.get("number")
    if not isinstance(visible, str) or len(visible) > 20:
        return None
    visible = visible.strip().upper()
    match = "unknown" if not visible else "match" if visible == number else "conflict"
    score = sum(item[key] for key in WEIGHTS)
    reason = next((label for block, label in (
        (match == "conflict", "门牌冲突"), (item["indoor"], "室内全景"),
        (not item["building"], "未见清晰建筑"),
        (item["blocked"], "严重遮挡"), (item["blurred"], "画面模糊"),
        (item["ambiguous"], "目标楼栋不明确"), (score < 50, "建筑画面需确认")) if block), "")
    return dict(score=score, number_check=match, reason=reason, eligible=not reason,
                building=item["building"], blocked=item["blocked"], road=item["road"])


def preference(item):
    """可导出的图优先，其次为可辨建筑。门牌冲突图始终排在末尾。"""
    return (item.get("number_check") != "conflict", bool(item.get("eligible")),
            bool(item.get("building")) and not item.get("blocked"),
            item.get("number_check") == "match", not item.get("road"), item.get("score", 0))


async def review(images, config, street):
    """结果按本次请求的编号映射；不信任越界、重复或布尔编号。"""
    if not config:
        return {}
    prompt = ('Rate each Street View image independently. Ignore UI, map labels and watermarks. '
              'Return only a JSON array in input order. For each image include index (zero-based integer), '
              'building (clearly identifiable exterior, even off-center or partial, not a distant sliver), '
              'road (road or parking dominates, can coexist with building), blocked (severely occluded), '
              'indoor, blurred, ambiguous (multiple buildings without clear subject), all booleans. '
              'number is the clearly legible building street number as a string, empty string if unreadable. '
              'Never guess. Score with integers from 0 to each maximum, higher is better: facade completeness 30, '
              'center 20, size 20, alignment to facade 15, visibility 10, clarity 5. '
              'Use these exact score keys: facade, center, size, alignment, visibility, clarity.')
    content = [{"type": "text", "text": prompt}]
    try:
        for raw in images:
            with Image.open(BytesIO(raw)) as image:
                image.thumbnail((960, 720))
                out = BytesIO()
                image.convert("RGB").save(out, "JPEG", quality=87)
            content.append({"type": "image_url", "image_url": {
                "url": "data:image/jpeg;base64," + b64encode(out.getvalue()).decode()}})
        payload = dict(model=config.model, temperature=0, max_tokens=900,
                       messages=[dict(role="user", content=content)])
        # GLM 的推理会占用返回长度，可能在生成候选评分前即截断。
        if config.model.lower().startswith("glm-"):
            payload.update(thinking={"type": "disabled"}, max_tokens=min(config.max_tokens, 2500))
        response = await asyncio.to_thread(qwen_sorting.request_vendor, config, payload)
        text = response["choices"][0]["message"]["content"].strip()
        items = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I))
        if not isinstance(items, list) or len(items) != len(images):
            return {}
        number = re.match(r"\s*(\d+[\w-]*)", street.upper())
        results = {}
        for item in items:
            index = item["index"]
            if type(index) is not int or not 0 <= index < len(images) or index in results:
                return {}
            results[index] = evaluate(item, number[1] if number else "")
        return results
    except HTTPError as error:
        if error.code in (401, 403):
            return {i: {"eligible": False, "reason": "视觉接口鉴权失败，请联系管理员"}
                    for i in range(len(images))}
        return {}
    except Exception:
        # 不把供应商异常正文、请求图片或密钥写入档案。
        return {}
