"""把原图链接交给识图模型，整理成外观摘要。"""

import json
import re

import httpx
from django.conf import settings

TEXT_LIMIT = 4000

VISION_INSTRUCTION = """你是亚马逊主图策划。先看参考图，再读标题、描述和五点。生图模型会同时看到这张参考图，所以你要写出它必须照抄的外观，以及镜头可以表现的卖点。
只输出一个 JSON 对象，不要 Markdown。字段如下：
{
  "category": "英文品类",
  "appearance_en": "一段英文，按参考图像素描述形状、比例、颜色、材质、部件和图案。不规则轮廓要写死，例如月亮枕是弯月，有两只角和内弧，不能画成圆形、椭圆或云朵。",
  "shape": "一段英文，写清不能被画歪的轮廓。月亮枕必须写 crescent with two horns and the same inner curve, not a circle。毯子写矩形直边。伞写伞骨数量和正圆伞面。禁止弯曲、拉伸、融化、扭曲，也禁止把特殊造型修成普通几何体。",
  "dimensions": "一段英文，写清真实尺寸感：长宽比、厚薄、轮廓大小。不能画大，也不能画小。",
  "colors": ["部位加精确颜色，并写明不能偏到的邻近色。例如 body: dusty rose, not red, not pale pink, not a lighter or darker version。颜色以参考图为准，禁止色差。"],
  "materials": ["英文材质"],
  "structure": "英文结构说明",
  "items": ["按参考图清点商品件数，不要把人算进商品。原图只有1件商品就只能写 1。禁止因为标题里有 pair、set 就多写一件。套装才逐件列出。不能少，也不能多。"],
  "usage": "只有人占据整张图的主体时才写一句英文，例如整张图就是 a child lying on the blanket。如果人只在角落小图里，这里必须是空字符串。禁止把右上角或左上角的小场景写成主体。",
  "existing_inset": "参考图角落如果已经有一块小使用场景，用英文写角落和内容，例如 top-right: a person hugging the pillow while sleeping. 这块必须继续保持很小，不能放大成整张图。没有角落小图就写空字符串。",
  "color_chips": "参考图上的色号、色卡、色点。写清位置和每一种颜色，例如 top-left: dusty rose, navy, cream, grey。这些色号必须原样保留。没有就写空字符串。",
  "corner_scenes": ["只有 usage 和 existing_inset 都为空时才写正好7条英文小用法，7条不能相同。已经有角落小图，或整张图就是使用场景时，这个数组必须是空的，不要再加一块角标。"],
  "original_layout": "一句英文，描述参考图现在的摆放和人物姿势，生图时要避开这个构图。",
  "must_keep": ["不能改动的外观要点，英文。必须包含件数、轮廓、尺寸比例、颜色，以及图里已有的使用场景。"],
  "listing_points": ["只从标题、描述、五点里提取的原有卖点，英文，3到7条。必须是产品上已经存在、镜头能看见的结构或功能。保留文案里的原有卖点，不要改写成另一个功能。不要写口号、价格，也不要写必须靠文字才能看懂的句子。"],
  "discovered_points": ["参考图里看得到、但标题和描述没写的新卖点，英文。人正在使用产品也是卖点，必须写上，例如 a child lying on the blanket，a person hugging the pillow while sleeping。不要编造图里没有的人或功能。"],
  "selling_points": ["把 listing_points 放在前面，discovered_points 放在后面，去重后的英文卖点。使用场景要保留。不要把卖点写成需要改颜色、改轮廓或删掉人物才能表现的动作。"]
}
以参考图为准。先判断画面主体是商品还是人。角落小图和色号都要记下来，但不能把小图当成主体。商品件数不要被文案带偏。
"""


class VisionError(Exception):
    pass


def _clip(value):
    text = str(value or '').strip()
    if len(text) > TEXT_LIMIT:
        return text[:TEXT_LIMIT]
    return text


def _parse_json(content):
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict):
                parts.append(part.get('text') or '')
            else:
                parts.append(str(part))
        content = ''.join(parts)
    text = str(content or '').strip()
    if text.startswith('```'):
        text = re.sub(r'^```(?:json)?\s*', '', text)
        text = re.sub(r'\s*```$', '', text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r'\{.*\}', text, re.DOTALL)
        if not match:
            raise VisionError('识图结果不是 JSON')
        try:
            return json.loads(match.group(0))
        except json.JSONDecodeError as exc:
            raise VisionError('识图结果不是 JSON') from exc


def analyze(image_url, title, description, bullets, model=None):
    if not settings.OPENAI_API_KEY:
        raise VisionError('未配置 OPENAI_API_KEY')
    if not str(image_url or '').strip():
        raise VisionError('这一行没有原图')
    listing = (
        f'标题：{_clip(title)}\n'
        f'描述：{_clip(description)}\n'
        f'五点：{_clip(bullets)}'
    )
    chosen = str(model or settings.VISION_MODEL or '').strip() or settings.VISION_MODEL
    payload = {
        'model': chosen,
        'messages': [
            {
                'role': 'user',
                'content': [
                    {'type': 'text', 'text': VISION_INSTRUCTION + '\n' + listing},
                    {'type': 'image_url', 'image_url': {'url': image_url}},
                ],
            }
        ],
    }
    try:
        response = httpx.post(
            f'{settings.OPENAI_BASE_URL}/chat/completions',
            headers={
                'Authorization': f'Bearer {settings.OPENAI_API_KEY}',
                'Content-Type': 'application/json',
            },
            json=payload,
            timeout=180,
        )
    except httpx.HTTPError as exc:
        raise VisionError(f'识图请求失败: {exc}') from exc
    try:
        body = response.json()
    except json.JSONDecodeError as exc:
        raise VisionError(f'识图返回不是 JSON: {response.text[:300]}') from exc
    if response.status_code >= 400:
        message = body.get('error') if isinstance(body, dict) else response.text
        if isinstance(message, dict):
            message = message.get('message') or message
        raise VisionError(f'识图接口错误: {message}')
    try:
        content = body['choices'][0]['message']['content']
    except (KeyError, IndexError, TypeError) as exc:
        raise VisionError('识图返回缺少内容') from exc
    brief = _parse_json(content)
    if not isinstance(brief, dict):
        raise VisionError('识图 JSON 不是对象')
    if not str(brief.get('appearance_en') or '').strip():
        raise VisionError('识图结果缺少外观描述')
    return brief
