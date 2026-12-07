"""Nano Banana 文生图：异步提交、轮询、立刻下载。"""

import json
from pathlib import Path

import httpx
from django.conf import settings


class GrsaiError(Exception):
    def __init__(self, message, violation=False):
        super().__init__(message)
        self.violation = violation


class PollTimeout(GrsaiError):
    pass


def _headers():
    if not settings.GRSAI_API_KEY:
        raise GrsaiError('未配置 GRSAI_API_KEY')
    return {
        'Authorization': f'Bearer {settings.GRSAI_API_KEY}',
        'Content-Type': 'application/json',
    }


def _unwrap(payload):
    if isinstance(payload, dict) and 'status' not in payload and isinstance(payload.get('data'), dict):
        return payload['data']
    return payload if isinstance(payload, dict) else {}


def _error_message(payload, fallback):
    error = payload.get('error') or payload.get('msg') or fallback
    if isinstance(error, dict):
        return error.get('message') or json.dumps(error, ensure_ascii=False)
    return str(error)[:2000]


def _first_url(payload):
    results = payload.get('results') or []
    for item in results:
        if isinstance(item, dict) and item.get('url'):
            return item['url']
    return ''


GPT_PIXELS = {
    '1K': '1024x1024',
    '2K': '2048x2048',
    '4K': '2880x2880',
}


def _is_gpt_image(model):
    return str(model or '').startswith('gpt-image')


def submit(prompt, model=None, reference_url=None):
    """提交生图。有原图链接时作为参考图，让外形和颜色跟着原图走。"""
    chosen = (model or settings.GRSAI_MODEL or '').strip()
    body = {
        'model': chosen,
        'prompt': prompt,
        'replyType': 'async',
    }
    if _is_gpt_image(chosen):
        # GPT Image 系列用像素尺寸，不接受 1:1 这种比例写法。
        size = str(settings.GRSAI_IMAGE_SIZE or '1K').upper()
        if chosen == 'gpt-image-2.5':
            size = '1K'
        body['aspectRatio'] = GPT_PIXELS.get(size, GPT_PIXELS['1K'])
        body['quality'] = 'auto'
    else:
        body['aspectRatio'] = settings.GRSAI_ASPECT_RATIO
        body['imageSize'] = settings.GRSAI_IMAGE_SIZE
    reference = str(reference_url or '').strip()
    if reference.startswith(('http://', 'https://')):
        body['images'] = [reference]
    try:
        response = httpx.post(
            f'{settings.GRSAI_BASE_URL}/v1/api/generate',
            headers=_headers(),
            json=body,
            timeout=90,
        )
    except httpx.HTTPError as exc:
        raise GrsaiError(f'提交生图失败: {exc}') from exc
    if response.status_code in TRANSIENT_HTTP:
        raise GrsaiError(f'提交生图失败: HTTP {response.status_code}')
    try:
        payload = _unwrap(response.json())
    except json.JSONDecodeError as exc:
        raise GrsaiError(f'生图返回不是 JSON: {response.text[:300]}') from exc
    status = str(payload.get('status') or '')
    if status == 'violation' or response.status_code == 400 and 'violation' in status:
        raise GrsaiError(_error_message(payload, 'violation'), violation=True)
    if response.status_code >= 400 or status == 'failed':
        raise GrsaiError(_error_message(payload, response.text[:300]))
    remote_id = str(payload.get('id') or '').strip()
    if not remote_id:
        raise GrsaiError(_error_message(payload, '生图接口没有返回任务 id'))
    url = _first_url(payload) if status == 'succeeded' else ''
    return remote_id, url


TRANSIENT_HTTP = {408, 409, 425, 429, 500, 502, 503, 504}


def poll(remote_id, should_continue, timeout):
    """轮询到终态。限流和短暂断线会一直查到超时，不会把已提交的任务判失败。"""
    import time

    deadline = time.monotonic() + timeout
    while True:
        if not should_continue():
            return None
        try:
            response = httpx.get(
                f'{settings.GRSAI_BASE_URL}/v1/api/result',
                headers=_headers(),
                params={'id': remote_id},
                timeout=40,
            )
        except httpx.HTTPError:
            if time.monotonic() >= deadline:
                raise PollTimeout('生图查询超时，稍后继续')
            time.sleep(3)
            continue
        if response.status_code in TRANSIENT_HTTP:
            if time.monotonic() >= deadline:
                raise PollTimeout('生图查询繁忙，稍后继续')
            time.sleep(3)
            continue
        try:
            payload = _unwrap(response.json())
        except json.JSONDecodeError as exc:
            raise GrsaiError(f'查询返回不是 JSON: {response.text[:300]}') from exc
        status = str(payload.get('status') or '')
        if response.status_code >= 400 and status not in {'running', 'succeeded', 'failed', 'violation'}:
            raise GrsaiError(_error_message(payload, response.text[:300]))
        if status == 'succeeded':
            url = _first_url(payload)
            if not url:
                raise GrsaiError('生成成功但没有图片地址')
            return url
        if status == 'violation':
            raise GrsaiError(_error_message(payload, 'violation'), violation=True)
        if status == 'failed':
            raise GrsaiError(f'生成失败: {_error_message(payload, "generate failed")}')
        if time.monotonic() >= deadline:
            raise PollTimeout('生图轮询超时，任务仍在进行')
        time.sleep(3)


def download(url, dest):
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        with httpx.stream('GET', url, timeout=120, follow_redirects=True) as response:
            response.raise_for_status()
            content_type = response.headers.get('content-type', '')
            ext = _extension(content_type, url)
            if dest.suffix.lower() != ext:
                dest = dest.with_suffix(ext)
            temp = dest.with_suffix(dest.suffix + '.part')
            with temp.open('wb') as handle:
                for chunk in response.iter_bytes():
                    handle.write(chunk)
            temp.replace(dest)
    except httpx.HTTPError as exc:
        raise GrsaiError(f'下载图片失败: {exc}') from exc
    return dest


def _extension(content_type, url):
    ctype = content_type.split(';')[0].strip().lower()
    mapping = {
        'image/jpeg': '.jpg',
        'image/jpg': '.jpg',
        'image/png': '.png',
        'image/webp': '.webp',
    }
    if ctype in mapping:
        return mapping[ctype]
    path = url.split('?', 1)[0].lower()
    for ext in ('.jpg', '.jpeg', '.png', '.webp'):
        if path.endswith(ext):
            return '.jpg' if ext == '.jpeg' else ext
    return '.jpg'
