"""读写导入表和导出表。"""

from io import BytesIO
from pathlib import Path

import openpyxl
from django.conf import settings
from django.db import transaction

from studio.models import (
    DEFAULT_IMAGE_MODEL,
    DEFAULT_VISION_MODEL,
    IMAGE_MODEL_CHOICES,
    VISION_MODEL_CHOICES,
    Batch,
    ImageTask,
    Product,
)
from studio.services import cos_store
from studio.services.creative import MAX_SLOTS

REQUIRED_COLUMNS = ('生成张数', '父ASIN', '标题', '描述', '五点描述', '主图')
EXPORT_HEADERS = ['ASIN', '原图链接'] + [f'图{index}链接' for index in range(1, MAX_SLOTS + 1)]


class ImportError(Exception):
    pass


def _cell(value):
    if value is None:
        return ''
    return str(value).strip()


def _count(value):
    text = _cell(value)
    if not text:
        return None
    try:
        number = int(float(text))
    except ValueError:
        return None
    if number < 1:
        return None
    return min(number, MAX_SLOTS)


def import_workbook(uploaded, filename, image_model=None, vision_model=None):
    """解析导入表，写入一个批次。返回 (batch, warnings)。"""
    try:
        workbook = openpyxl.load_workbook(uploaded, data_only=True, read_only=True)
    except Exception as exc:
        raise ImportError(f'无法读取 Excel: {exc}') from exc
    try:
        sheet = workbook[workbook.sheetnames[0]]
        rows = sheet.iter_rows(values_only=True)
        try:
            header_row = next(rows)
        except StopIteration as exc:
            raise ImportError('Excel 是空的') from exc
        header = [_cell(item) for item in header_row]
        missing = [name for name in REQUIRED_COLUMNS if name not in header]
        if missing:
            raise ImportError('导入表缺少列: ' + '、'.join(missing))
        index = {name: header.index(name) for name in REQUIRED_COLUMNS}
        parsed = []
        warnings = []
        for row_number, row in enumerate(rows, start=2):
            values = list(row)
            def take(name):
                position = index[name]
                if position >= len(values):
                    return ''
                return _cell(values[position])

            asin = take('父ASIN')
            if not asin:
                continue
            count = _count(values[index['生成张数']] if index['生成张数'] < len(values) else None)
            if count is None:
                warnings.append(f'第 {row_number} 行 {asin} 的生成张数无效，已跳过')
                continue
            raw_count = _cell(values[index['生成张数']] if index['生成张数'] < len(values) else '')
            try:
                if int(float(raw_count)) > MAX_SLOTS:
                    warnings.append(f'第 {row_number} 行 {asin} 超过 {MAX_SLOTS} 张，已按 {MAX_SLOTS} 张处理')
            except ValueError:
                pass
            parsed.append({
                'row_order': len(parsed),
                'parent_asin': asin[:32],
                'title': take('标题'),
                'description': take('描述'),
                'bullets': take('五点描述'),
                'source_image_url': take('主图')[:2000],
                'image_count': count,
            })
    finally:
        workbook.close()

    if not parsed:
        raise ImportError('没有可导入的 ASIN')

    with transaction.atomic():
        allowed_image = {value for value, _label in IMAGE_MODEL_CHOICES}
        allowed_vision = {value for value, _label in VISION_MODEL_CHOICES}
        model = image_model if image_model in allowed_image else DEFAULT_IMAGE_MODEL
        vision = vision_model if vision_model in allowed_vision else DEFAULT_VISION_MODEL
        batch = Batch.objects.create(
            filename=filename or '导入.xlsx',
            status=Batch.Status.PENDING,
            image_model=model,
            vision_model=vision,
        )
        products = [
            Product(
                batch=batch,
                row_order=item['row_order'],
                parent_asin=item['parent_asin'],
                title=item['title'],
                description=item['description'],
                bullets=item['bullets'],
                source_image_url=item['source_image_url'],
                image_count=item['image_count'],
            )
            for item in parsed
        ]
        Product.objects.bulk_create(products)
        saved = list(batch.products.order_by('row_order', 'id'))
        tasks = []
        for product in saved:
            for slot in range(1, product.image_count + 1):
                tasks.append(ImageTask(product=product, slot=slot, status=ImageTask.Status.WAITING))
        ImageTask.objects.bulk_create(tasks)
    return batch, warnings


def task_display_url(task):
    """页面只展示腾讯云链接。"""
    if not task or task.status != ImageTask.Status.SUCCEEDED:
        return ''
    url = str(task.result_url or '').strip()
    if cos_store.is_cos_url(url):
        return url
    return ''


def task_public_url(task, base_url, product=None):
    """导出只写链接。已在云端的直接用，本地旧图先上传再写云端链接。"""
    del base_url
    if not task or task.status != ImageTask.Status.SUCCEEDED:
        return ''
    url = str(task.result_url or '').strip()
    if cos_store.is_cos_url(url):
        return url
    if not task.local_path or not cos_store.enabled():
        return ''
    owner = product if product is not None else task.product
    path = Path(settings.MEDIA_ROOT) / task.local_path
    if not path.is_file():
        return ''
    key = cos_store.object_key(owner.batch_id, owner.parent_asin, task.slot, path.suffix)
    uploaded = cos_store.upload_file(path, key)
    ImageTask.objects.filter(pk=task.pk).update(result_url=uploaded[:2000])
    task.result_url = uploaded
    from studio.services.worker import discard_local_copy
    discard_local_copy(task)
    return uploaded


def export_batch(batch, base_url):
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = '导出'
    sheet.append(EXPORT_HEADERS)
    products = batch.products.order_by('row_order', 'id').prefetch_related('tasks')
    for product in products:
        slots = {task.slot: task for task in product.tasks.all()}
        row = [product.parent_asin, product.source_image_url]
        for slot in range(1, MAX_SLOTS + 1):
            row.append(task_public_url(slots.get(slot), base_url, product))
        sheet.append(row)
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()
