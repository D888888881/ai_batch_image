"""从 CloseAI 平台拉取可用模型，按厂家分组供页面选择。"""

from __future__ import annotations

import logging
from collections import defaultdict

import httpx
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from studio.models import CatalogModel, DEFAULT_VISION_MODEL, IMAGE_MODEL_CHOICES

logger = logging.getLogger(__name__)

VENDOR_LABELS = {
    'openai': 'OpenAI',
    'anthropic': 'Anthropic',
    'google': 'Google',
    'aliyun': '阿里云',
    'moonshot': 'Moonshot',
    'deepseek': 'DeepSeek',
    'volcengine': '火山引擎',
    'zhipu': '智谱',
    'minimax': 'MiniMax',
    'stepfun': 'StepFun',
    'xai': 'xAI',
    'grsai': 'Grsai 生图',
    'other': '其他',
}

VENDOR_ORDER = [
    'openai', 'anthropic', 'google', 'aliyun', 'moonshot', 'deepseek',
    'volcengine', 'zhipu', 'minimax', 'stepfun', 'xai', 'grsai', 'other',
]


class CatalogError(Exception):
    pass


def vendor_label(vendor):
    key = str(vendor or 'other').strip().lower() or 'other'
    return VENDOR_LABELS.get(key, key)


def _platform_token():
    return str(getattr(settings, 'CLOSEAI_PLATFORM_TOKEN', '') or '').strip()


def _platform_url():
    return str(getattr(settings, 'CLOSEAI_PLATFORM_URL', '') or 'https://platform.closeai-asia.com').rstrip('/')


def fetch_platform_models():
    token = _platform_token()
    if not token:
        raise CatalogError('未配置 CLOSEAI_PLATFORM_TOKEN，无法刷新 CloseAI 模型列表')
    try:
        response = httpx.get(
            f'{_platform_url()}/api/v1/models',
            headers={'accept': 'application/json'},
            cookies={'token': token},
            timeout=40,
        )
    except httpx.HTTPError as exc:
        raise CatalogError(f'拉取 CloseAI 模型失败: {exc}') from exc
    if response.status_code >= 400:
        raise CatalogError(f'拉取 CloseAI 模型失败: HTTP {response.status_code}')
    try:
        payload = response.json()
    except ValueError as exc:
        raise CatalogError('CloseAI 模型返回不是 JSON') from exc
    if not isinstance(payload, list):
        raise CatalogError('CloseAI 模型返回格式不对')
    return payload


def _seed_image_models(synced_at):
    rows = []
    for value, _label in IMAGE_MODEL_CHOICES:
        rows.append(CatalogModel(
            model_id=value,
            vendor='grsai',
            kind=CatalogModel.Kind.IMAGE,
            category='image',
            prompt_price='',
            completion_price='',
            image_input=False,
            image_output=True,
            is_available=True,
            synced_at=synced_at,
        ))
    return rows


def sync_models():
    """拉取并落库。返回统计信息。"""
    payload = fetch_platform_models()
    now = timezone.now()
    seen_vision = set()
    seen_image = set()
    vision_rows = []
    image_rows = []

    for item in payload:
        if not isinstance(item, dict):
            continue
        model_id = str(item.get('model') or '').strip()
        if not model_id:
            continue
        capability = item.get('capability') if isinstance(item.get('capability'), dict) else {}
        depreciated = bool(item.get('is_depreciated'))
        vendor = str(item.get('vendor') or 'other').strip().lower() or 'other'
        category = str(item.get('category') or '').strip().lower()
        prompt_price = str(item.get('prompt_price') or '').strip()
        completion_price = str(item.get('completion_price') or '').strip()
        image_input = bool(capability.get('image_input'))
        image_output = bool(capability.get('image_output')) or category == 'image'

        if image_input and not depreciated and model_id not in seen_vision:
            seen_vision.add(model_id)
            vision_rows.append(CatalogModel(
                model_id=model_id,
                vendor=vendor,
                kind=CatalogModel.Kind.VISION,
                category=category or 'chat',
                prompt_price=prompt_price[:32],
                completion_price=completion_price[:32],
                image_input=True,
                image_output=image_output,
                is_available=True,
                synced_at=now,
            ))

        if image_output and not depreciated and model_id not in seen_image:
            # CloseAI 的纯生图接口和当前 Grsai 流水线不同，只收录作备选展示；
            # 真正可提交的生图仍以 Grsai 列表为准，下面会再 seed。
            seen_image.add(model_id)

    image_rows.extend(_seed_image_models(now))

    with transaction.atomic():
        CatalogModel.objects.filter(kind=CatalogModel.Kind.VISION).delete()
        CatalogModel.objects.filter(kind=CatalogModel.Kind.IMAGE).delete()
        CatalogModel.objects.bulk_create(vision_rows + image_rows, batch_size=200)

    return {
        'vision': len(vision_rows),
        'image': len(image_rows),
        'synced_at': now.isoformat(),
    }


def ensure_catalog():
    if CatalogModel.objects.filter(kind=CatalogModel.Kind.VISION, is_available=True).exists():
        return
    try:
        sync_models()
    except CatalogError as exc:
        logger.warning('首次同步 CloseAI 模型失败，使用本地兜底: %s', exc)
        now = timezone.now()
        fallback = [
            CatalogModel(
                model_id=model_id,
                vendor='openai',
                kind=CatalogModel.Kind.VISION,
                category='chat',
                prompt_price='',
                completion_price='',
                image_input=True,
                image_output=False,
                is_available=True,
                synced_at=now,
            )
            for model_id in (
                DEFAULT_VISION_MODEL,
                'gpt-5.4-nano-2026-03-17',
                'gpt-5-nano',
                'gpt-4.1-nano',
            )
        ]
        CatalogModel.objects.bulk_create(fallback + _seed_image_models(now), ignore_conflicts=True)


def _option_label(row):
    bits = [row.model_id]
    if row.prompt_price or row.completion_price:
        bits.append(f'入{row.prompt_price or "-"}/出{row.completion_price or "-"}')
    return ' · '.join(bits)


def grouped_options(kind):
    ensure_catalog()
    rows = list(
        CatalogModel.objects.filter(kind=kind, is_available=True).order_by('vendor', 'model_id')
    )
    buckets = defaultdict(list)
    for row in rows:
        buckets[row.vendor].append({
            'id': row.model_id,
            'label': _option_label(row),
            'vendor': row.vendor,
        })
    groups = []
    for vendor in VENDOR_ORDER:
        if vendor in buckets:
            groups.append({
                'vendor': vendor,
                'label': vendor_label(vendor),
                'models': buckets.pop(vendor),
            })
    for vendor in sorted(buckets):
        groups.append({
            'vendor': vendor,
            'label': vendor_label(vendor),
            'models': buckets[vendor],
        })
    return groups


def allowed_model_ids(kind):
    ensure_catalog()
    return set(
        CatalogModel.objects.filter(kind=kind, is_available=True).values_list('model_id', flat=True)
    )


def catalog_meta():
    ensure_catalog()
    latest = CatalogModel.objects.order_by('-synced_at').values_list('synced_at', flat=True).first()
    return {
        'synced_at': latest.isoformat() if latest else '',
        'vision_count': CatalogModel.objects.filter(kind=CatalogModel.Kind.VISION, is_available=True).count(),
        'image_count': CatalogModel.objects.filter(kind=CatalogModel.Kind.IMAGE, is_available=True).count(),
    }
