"""把生成图上传到腾讯云 COS，导出时只使用云端链接。"""

from urllib.parse import quote

from django.conf import settings


class CosError(Exception):
    pass


def enabled():
    return bool(settings.COS_SECRET_ID and settings.COS_SECRET_KEY and settings.COS_BUCKET)


def is_cos_url(url):
    text = str(url or '').strip()
    bucket = settings.COS_BUCKET
    return bool(bucket) and text.startswith('https://') and f'{bucket}.cos.' in text


def object_key(batch_id, asin, slot, suffix):
    safe = ''.join(ch if ch.isalnum() else '_' for ch in str(asin or '')) or 'asin'
    ext = suffix if str(suffix or '').startswith('.') else '.jpg'
    prefix = settings.COS_MEDIA_PREFIX.strip('/')
    return f'{prefix}/batches/{batch_id}/{safe}/{slot}{ext}'


def public_url(key):
    encoded = quote(key, safe='/')
    return f'https://{settings.COS_BUCKET}.cos.{settings.COS_REGION}.myqcloud.com/{encoded}'


def _client():
    if not enabled():
        raise CosError('未配置腾讯云 COS')
    from qcloud_cos import CosConfig, CosS3Client

    config = CosConfig(
        Region=settings.COS_REGION,
        SecretId=settings.COS_SECRET_ID,
        SecretKey=settings.COS_SECRET_KEY,
        Scheme='https',
    )
    return CosS3Client(config)


def _content_type(suffix):
    return {
        '.png': 'image/png',
        '.webp': 'image/webp',
        '.gif': 'image/gif',
        '.jpg': 'image/jpeg',
        '.jpeg': 'image/jpeg',
    }.get(str(suffix or '').lower(), 'image/jpeg')


def upload_file(path, key):
    """上传本地文件并返回可写入 Excel 的 HTTPS 链接。"""
    client = _client()
    body = path.read_bytes()
    payload = {
        'Bucket': settings.COS_BUCKET,
        'Body': body,
        'Key': key,
        'ContentType': _content_type(path.suffix),
    }
    try:
        client.put_object(**payload, ACL='public-read')
    except Exception as exc:
        message = str(exc)
        if 'ACL' not in message and 'AccessControl' not in message:
            raise CosError(f'上传云存储失败: {message}') from exc
        try:
            client.put_object(**payload)
        except Exception as retry_exc:
            raise CosError(f'上传云存储失败: {retry_exc}') from retry_exc
    return public_url(key)
