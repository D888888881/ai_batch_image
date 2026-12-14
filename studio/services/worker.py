"""MySQL 任务队列上的识图和生图工人。"""

import contextlib
import logging
import re
import tempfile
import threading
import uuid
from pathlib import Path
from datetime import timedelta

from django.conf import settings
from django.db import close_old_connections, transaction
from django.db.models import Q
from django.utils import timezone

from studio.models import Batch, ImageTask, Product
from studio.services import cos_store, creative, grsai, vision

logger = logging.getLogger(__name__)


def _safe_asin(asin):
    if re.fullmatch(r'[A-Za-z0-9_-]{1,32}', asin or ''):
        return asin
    cleaned = re.sub(r'[^A-Za-z0-9_-]', '_', asin or '')[:32]
    return cleaned or 'asin'


RETRY_DELAYS = (30, 60, 120, 180, 300, 600)
TRANSIENT_ATTEMPTS = 8
OPEN_VISION = (Product.VisionStatus.PENDING, Product.VisionStatus.RUNNING)
TERMINAL_IMAGE = (
    ImageTask.Status.SUCCEEDED,
    ImageTask.Status.FAILED,
    ImageTask.Status.VIOLATION,
)


class Heartbeat:
    def __init__(self, extend):
        self.extend = extend
        self.alive = True
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        while not self._stop.wait(15):
            if not self.extend():
                self.alive = False
                return

    def ok(self):
        if not self.alive:
            return False
        if not self.extend():
            self.alive = False
            return False
        return True

    def close(self):
        self._stop.set()


@contextlib.contextmanager
def heartbeat(extend):
    beat = Heartbeat(extend)
    try:
        yield beat
    finally:
        beat.close()


def reclaim_expired():
    now = timezone.now()
    Product.objects.filter(
        vision_status=Product.VisionStatus.RUNNING,
        locked_until__lt=now,
    ).update(
        vision_status=Product.VisionStatus.PENDING,
        locked_by='',
        locked_until=None,
    )
    ImageTask.objects.filter(locked_until__lt=now).exclude(status__in=TERMINAL_IMAGE).update(
        locked_by='',
        locked_until=None,
    )


def claim_vision():
    now = timezone.now()
    token = uuid.uuid4().hex
    with transaction.atomic():
        product = (
            Product.objects.select_for_update(skip_locked=True)
            .filter(vision_status=Product.VisionStatus.PENDING)
            .exclude(batch__status=Batch.Status.STOPPED)
            .filter(Q(locked_until__isnull=True) | Q(locked_until__lt=now))
            .filter(Q(next_retry_at__isnull=True) | Q(next_retry_at__lte=now))
            .order_by('id')
            .first()
        )
        if product is None:
            return None
        product.vision_status = Product.VisionStatus.RUNNING
        product.locked_by = token
        product.locked_until = now + timedelta(seconds=settings.VISION_LEASE_SECONDS)
        product.save(update_fields=['vision_status', 'locked_by', 'locked_until'])
        return product.id, token


def _image_lease():
    """租约要盖住整段轮询。心跳中断时，同一张图也不会被第二路再提交一次。"""
    seconds = max(int(settings.IMAGE_LEASE_SECONDS), int(settings.IMAGE_POLL_TIMEOUT) + 180)
    return timedelta(seconds=seconds)


def claim_image(exclude_ids=None):
    now = timezone.now()
    candidates = (
        ImageTask.objects.filter(
            product__vision_status=Product.VisionStatus.SUCCEEDED,
            status__in=[ImageTask.Status.PENDING, ImageTask.Status.SUBMITTED],
        )
        .exclude(product__batch__status=Batch.Status.STOPPED)
        .filter(Q(locked_until__isnull=True) | Q(locked_until__lt=now))
        .filter(Q(next_retry_at__isnull=True) | Q(next_retry_at__lte=now))
        .exclude(prompt='')
    )
    if exclude_ids:
        candidates = candidates.exclude(pk__in=list(exclude_ids))
    candidate_ids = list(candidates.order_by('id').values_list('id', flat=True)[:40])
    if not candidate_ids:
        return None
    token = uuid.uuid4().hex
    with transaction.atomic():
        task = (
            ImageTask.objects.select_for_update(skip_locked=True)
            .filter(id__in=candidate_ids)
            .filter(status__in=[ImageTask.Status.PENDING, ImageTask.Status.SUBMITTED])
            .exclude(product__batch__status=Batch.Status.STOPPED)
            .filter(Q(locked_until__isnull=True) | Q(locked_until__lt=now))
            .order_by('id')
            .first()
        )
        if task is None:
            return None
        task.locked_by = token
        task.locked_until = now + _image_lease()
        task.save(update_fields=['locked_by', 'locked_until'])
        return task.id, token


def _batch_stopped(batch_id):
    return Batch.objects.filter(pk=batch_id, status=Batch.Status.STOPPED).exists()


def refresh_batch(batch_id):
    vision_open = Product.objects.filter(batch_id=batch_id, vision_status__in=OPEN_VISION).exists()
    image_open = ImageTask.objects.filter(product__batch_id=batch_id).exclude(status__in=TERMINAL_IMAGE).exists()
    if not vision_open and not image_open:
        has_failure = (
            Product.objects.filter(batch_id=batch_id, vision_status=Product.VisionStatus.FAILED).exists()
            or ImageTask.objects.filter(
                product__batch_id=batch_id,
                status__in=[ImageTask.Status.FAILED, ImageTask.Status.VIOLATION],
            ).exists()
        )
        new_status = Batch.Status.INCOMPLETE if has_failure else Batch.Status.COMPLETED
    elif Batch.objects.filter(pk=batch_id, status=Batch.Status.STOPPED).exists():
        # 还有未完成任务时保持已停止，避免被轮询改回进行中。
        return
    else:
        started = (
            Product.objects.filter(batch_id=batch_id).exclude(vision_status=Product.VisionStatus.PENDING).exists()
            or ImageTask.objects.filter(product__batch_id=batch_id).exclude(status=ImageTask.Status.WAITING).exists()
        )
        new_status = Batch.Status.RUNNING if started else Batch.Status.PENDING
    Batch.objects.filter(pk=batch_id).exclude(status=new_status).update(status=new_status)


def _extend_product(product_id, token):
    product = Product.objects.filter(pk=product_id, locked_by=token).select_related('batch').first()
    if product is None:
        return False
    if product.batch.status == Batch.Status.STOPPED:
        return False
    return Product.objects.filter(pk=product_id, locked_by=token).update(
        locked_until=timezone.now() + timedelta(seconds=settings.VISION_LEASE_SECONDS)
    ) == 1


def _extend_image(task_id, token):
    task = ImageTask.objects.filter(pk=task_id, locked_by=token).select_related('product__batch').first()
    if task is None:
        return False
    if task.product.batch.status == Batch.Status.STOPPED:
        return False
    return ImageTask.objects.filter(pk=task_id, locked_by=token).update(
        locked_until=timezone.now() + _image_lease()
    ) == 1


def _release_vision_lock(product_id, token, pending=False):
    fields = {
        'locked_by': '',
        'locked_until': None,
    }
    if pending:
        fields['vision_status'] = Product.VisionStatus.PENDING
    Product.objects.filter(pk=product_id, locked_by=token).update(**fields)


def _release_image_lock(task_id, token):
    ImageTask.objects.filter(pk=task_id, locked_by=token).update(
        locked_by='',
        locked_until=None,
    )


def _is_transient(message):
    text = str(message or '').lower()
    needles = (
        'timeout', 'timed out', '超时', '429', '502', '503', '504',
        '限流', 'rate limit', 'too many', '请求失败', '提交生图失败',
        'connection', 'connect', '服务繁忙',
    )
    return any(needle in text for needle in needles)


def _result_expired(message):
    text = str(message or '').lower()
    return any(needle in text for needle in ('404', '410', '403', 'expired', 'nosuchkey'))


def _fail_vision(product_id, token, message):
    product = Product.objects.filter(pk=product_id, locked_by=token).first()
    if product is None:
        return
    attempts = product.attempts + 1
    text = str(message)[:2000]
    limit = TRANSIENT_ATTEMPTS if _is_transient(text) else settings.MAX_ATTEMPTS
    if attempts >= limit:
        with transaction.atomic():
            updated = Product.objects.filter(pk=product_id, locked_by=token).update(
                vision_status=Product.VisionStatus.FAILED,
                attempts=attempts,
                vision_error=text,
                locked_by='',
                locked_until=None,
                next_retry_at=None,
            )
            if not updated:
                return
            ImageTask.objects.filter(product_id=product_id).exclude(
                status=ImageTask.Status.SUCCEEDED
            ).update(
                status=ImageTask.Status.FAILED,
                error='识图失败',
                locked_by='',
                locked_until=None,
            )
    else:
        delay = RETRY_DELAYS[min(attempts - 1, len(RETRY_DELAYS) - 1)]
        Product.objects.filter(pk=product_id, locked_by=token).update(
            vision_status=Product.VisionStatus.PENDING,
            attempts=attempts,
            vision_error=text,
            next_retry_at=timezone.now() + timedelta(seconds=delay),
            locked_by='',
            locked_until=None,
        )
    refresh_batch(product.batch_id)


def process_vision(product_id, token):
    close_old_connections()
    try:
        product = Product.objects.select_related('batch').get(pk=product_id)
        if product.locked_by != token:
            return
        if product.batch.status == Batch.Status.STOPPED:
            _release_vision_lock(product_id, token, pending=True)
            return
        vision_model = product.batch.vision_model or settings.VISION_MODEL
        logger.info('识图 %s 模型 %s', product.parent_asin, vision_model)
        with heartbeat(lambda: _extend_product(product_id, token)) as beat:
            brief = vision.analyze(
                product.source_image_url,
                product.title,
                product.description,
                product.bullets,
                model=vision_model,
            )
            if _batch_stopped(product.batch_id):
                # 识图请求已经花出去了，仍写入结果；生图会因已停止不再领取。
                pass
            elif not beat.ok():
                _release_vision_lock(product_id, token, pending=True)
                return
            prompts = creative.build_prompts(brief, product.image_count)
            with transaction.atomic():
                owned = Product.objects.select_for_update().filter(pk=product_id, locked_by=token).first()
                if owned is None:
                    return
                tasks = list(
                    ImageTask.objects.select_for_update().filter(product_id=product_id).order_by('slot')
                )
                for task, prompt in zip(tasks, prompts):
                    if task.status == ImageTask.Status.SUCCEEDED:
                        continue
                    task.prompt = prompt
                    task.status = ImageTask.Status.PENDING
                    task.error = ''
                    task.remote_id = ''
                    task.result_url = ''
                    task.attempts = 0
                    task.next_retry_at = None
                    task.locked_by = ''
                    task.locked_until = None
                    task.save()
                owned.vision_status = Product.VisionStatus.SUCCEEDED
                owned.product_brief = brief
                owned.vision_error = ''
                owned.locked_by = ''
                owned.locked_until = None
                owned.next_retry_at = None
                owned.save()
        logger.info('识图完成 %s，拆出 %s 张', product.parent_asin, len(prompts))
        refresh_batch(product.batch_id)
    except Exception as exc:
        logger.exception('识图失败 product=%s', product_id)
        _fail_vision(product_id, token, exc)
    finally:
        close_old_connections()


def _schedule_image_retry(task, token, message, keep_remote):
    attempts = task.attempts + 1
    text = str(message)[:2000]
    fields = {
        'attempts': attempts,
        'error': text,
        'locked_by': '',
        'locked_until': None,
    }
    retry_without_charge = keep_remote or (_is_transient(text) and not task.remote_id)
    limit = TRANSIENT_ATTEMPTS if retry_without_charge else settings.MAX_ATTEMPTS
    if attempts >= limit:
        fields['status'] = ImageTask.Status.FAILED
        fields['next_retry_at'] = None
    else:
        delay = RETRY_DELAYS[min(attempts - 1, len(RETRY_DELAYS) - 1)]
        fields['status'] = ImageTask.Status.SUBMITTED if keep_remote else ImageTask.Status.PENDING
        fields['next_retry_at'] = timezone.now() + timedelta(seconds=delay)
        if not keep_remote:
            fields['remote_id'] = ''
    updated = ImageTask.objects.filter(pk=task.pk, locked_by=token).update(**fields)
    if updated:
        refresh_batch(task.product.batch_id)


def _temporary_url(url):
    text = str(url or '').strip()
    if not text.startswith(('http://', 'https://')):
        return ''
    if cos_store.is_cos_url(text):
        return ''
    return text


def _saved_file(task):
    if not task.local_path:
        return None
    root = settings.MEDIA_ROOT.resolve()
    path = (settings.MEDIA_ROOT / task.local_path).resolve()
    if path != root and root not in path.parents:
        return None
    return path if path.is_file() else None


def discard_local_copy(task):
    """云端已经有图之后，删掉本地副本。"""
    path = _saved_file(task)
    if path is not None:
        try:
            path.unlink()
        except OSError:
            logger.warning('删除本地图片失败 %s', path)
        folder = path.parent
        root = settings.MEDIA_ROOT.resolve()
        while folder != root and root in folder.parents:
            try:
                folder.rmdir()
            except OSError:
                break
            folder = folder.parent
    if task.local_path:
        ImageTask.objects.filter(pk=task.pk).update(local_path='')
        task.local_path = ''


def _fail_image(task, token, message, violation=False):
    text = str(message)
    if violation:
        updated = ImageTask.objects.filter(pk=task.pk, locked_by=token).update(
            status=ImageTask.Status.VIOLATION,
            error=text[:2000],
            locked_by='',
            locked_until=None,
            next_retry_at=None,
        )
        if updated:
            refresh_batch(task.product.batch_id)
        return
    if '下载图片失败' in text and _result_expired(text):
        ImageTask.objects.filter(pk=task.pk, locked_by=token).update(result_url='')
        _schedule_image_retry(task, token, message, keep_remote=False)
        return
    if '未配置腾讯云' in text:
        updated = ImageTask.objects.filter(pk=task.pk, locked_by=token).update(
            status=ImageTask.Status.FAILED,
            error=text[:2000],
            locked_by='',
            locked_until=None,
            next_retry_at=None,
        )
        if updated:
            refresh_batch(task.product.batch_id)
        return
    provider_failed = '生成失败' in text
    keep = bool(task.remote_id) and not provider_failed
    _schedule_image_retry(task, token, message, keep_remote=keep)


def _release_for_later(task, token, message, result_url=''):
    fields = {
        'status': ImageTask.Status.SUBMITTED,
        'error': str(message)[:2000],
        'next_retry_at': timezone.now() + timedelta(seconds=15),
        'locked_by': '',
        'locked_until': None,
    }
    if result_url:
        fields['result_url'] = result_url[:2000]
    updated = ImageTask.objects.filter(pk=task.pk, locked_by=token).update(**fields)
    if updated:
        refresh_batch(task.product.batch_id)


def _own(task_id, token, **fields):
    return ImageTask.objects.filter(pk=task_id, locked_by=token).update(**fields) == 1


def process_image(task_id, token):
    close_old_connections()
    task = None
    temp_dir = None
    try:
        task = ImageTask.objects.select_related('product__batch').get(pk=task_id)
        if task.locked_by != token:
            return
        if not task.prompt:
            _fail_image(task, token, '没有提示词')
            return
        if task.product.batch.status == Batch.Status.STOPPED:
            _release_image_lock(task_id, token)
            return
        if not cos_store.enabled():
            _fail_image(task, token, '未配置腾讯云 COS')
            return
        if cos_store.is_cos_url(task.result_url):
            discard_local_copy(task)
            if _own(
                task_id, token,
                status=ImageTask.Status.SUCCEEDED,
                local_path='',
                error='',
                locked_by='',
                locked_until=None,
                next_retry_at=None,
            ):
                refresh_batch(task.product.batch_id)
            return
        logger.info(
            '生图 %s 图%s 模型 %s',
            task.product.parent_asin,
            task.slot,
            task.product.batch.image_model or settings.GRSAI_MODEL,
        )
        remote_id = task.remote_id
        ready_url = _temporary_url(task.result_url)
        local = _saved_file(task)
        temp_dir = None
        batch_id = task.product.batch_id
        with heartbeat(lambda: _extend_image(task_id, token)) as beat:
            if _batch_stopped(batch_id):
                _release_image_lock(task_id, token)
                return
            if local is None and not ready_url and not remote_id:
                remote_id, ready_url = grsai.submit(
                    task.prompt,
                    model=task.product.batch.image_model,
                    reference_url=task.product.source_image_url,
                )
                fields = {
                    'remote_id': remote_id,
                    'status': ImageTask.Status.SUBMITTED,
                    'locked_until': timezone.now() + _image_lease(),
                }
                if ready_url:
                    fields['result_url'] = ready_url[:2000]
                if not _own(task_id, token, **fields):
                    return
                task.remote_id = remote_id
                task.result_url = ready_url or task.result_url
                if _batch_stopped(batch_id):
                    _release_image_lock(task_id, token)
                    return
            if local is None and not ready_url:
                try:
                    ready_url = grsai.poll(remote_id, beat.ok, settings.IMAGE_POLL_TIMEOUT)
                except grsai.PollTimeout:
                    logger.info('生图仍在进行 %s 图%s，稍后继续查', task.product.parent_asin, task.slot)
                    _release_for_later(task, token, '仍在生成，继续查询')
                    return
                if not ready_url:
                    _release_image_lock(task_id, token)
                    return
                if not _own(task_id, token, result_url=ready_url[:2000]):
                    return
                task.result_url = ready_url
                if _batch_stopped(batch_id):
                    _release_image_lock(task_id, token)
                    return
            if local is None:
                if _batch_stopped(batch_id) or not beat.ok():
                    _release_image_lock(task_id, token)
                    return
                temp_dir = tempfile.TemporaryDirectory(prefix='gen-')
                local = grsai.download(ready_url, Path(temp_dir.name) / f'{task.slot}.jpg')
            if _batch_stopped(batch_id) or not beat.ok():
                _release_image_lock(task_id, token)
                return
            key = cos_store.object_key(
                task.product.batch_id,
                task.product.parent_asin,
                task.slot,
                local.suffix,
            )
            stored_url = cos_store.upload_file(local, key)
            if not _own(task_id, token, result_url=stored_url[:2000]):
                return
            if _own(
                task_id, token,
                status=ImageTask.Status.SUCCEEDED,
                result_url=stored_url[:2000],
                local_path='',
                error='',
                locked_by='',
                locked_until=None,
                next_retry_at=None,
            ):
                discard_local_copy(task)
                logger.info('完成 %s 图%s', task.product.parent_asin, task.slot)
                refresh_batch(task.product.batch_id)
    except (cos_store.CosError, grsai.GrsaiError) as exc:
        logger.warning('生图失败 task=%s %s', task_id, exc)
        if task is None:
            return
        task.refresh_from_db()
        _fail_image(task, token, exc, violation=bool(getattr(exc, 'violation', False)))
    except Exception as exc:
        logger.exception('生图异常 task=%s', task_id)
        if task is not None:
            task.refresh_from_db()
            _fail_image(task, token, exc)
    finally:
        if temp_dir is not None:
            temp_dir.cleanup()
        close_old_connections()


def _reap(futures):
    done = [key for key, future in futures.items() if future.done()]
    for key in done:
        future = futures.pop(key)
        try:
            future.result()
        except Exception:
            logger.exception('任务线程异常 %s', key)


def run_loop(stop_event):
    from concurrent.futures import ThreadPoolExecutor

    vision_pool = ThreadPoolExecutor(
        max_workers=settings.VISION_CONCURRENCY,
        thread_name_prefix='vision',
    )
    image_pool = ThreadPoolExecutor(
        max_workers=settings.GEN_CONCURRENCY,
        thread_name_prefix='image',
    )
    vision_futures = {}
    image_futures = {}
    logger.info(
        '工人启动，识图并发 %s，生图并发 %s；每批按批次所选模型出图，默认 %s',
        settings.VISION_CONCURRENCY,
        settings.GEN_CONCURRENCY,
        settings.GRSAI_MODEL,
    )
    try:
        while not stop_event.is_set():
            close_old_connections()
            try:
                reclaim_expired()
                _reap(vision_futures)
                _reap(image_futures)
                while len(vision_futures) < settings.VISION_CONCURRENCY and not stop_event.is_set():
                    claimed = claim_vision()
                    if not claimed:
                        break
                    product_id, token = claimed
                    vision_futures[product_id] = vision_pool.submit(process_vision, product_id, token)
                while len(image_futures) < settings.GEN_CONCURRENCY and not stop_event.is_set():
                    claimed = claim_image(image_futures)
                    if not claimed:
                        break
                    task_id, token = claimed
                    image_futures[task_id] = image_pool.submit(process_image, task_id, token)
            except Exception:
                logger.exception('工人循环异常')
            stop_event.wait(1)
    finally:
        vision_pool.shutdown(wait=False, cancel_futures=True)
        image_pool.shutdown(wait=False, cancel_futures=True)
        close_old_connections()
        logger.info('工人已停止')
