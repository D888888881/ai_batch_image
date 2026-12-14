from datetime import datetime, time
from urllib.parse import quote

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Count, Max, Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from studio.models import (
    DEFAULT_IMAGE_MODEL,
    DEFAULT_VISION_MODEL,
    IMAGE_MODEL_CHOICES,
    Batch,
    ImageTask,
    Product,
)
from studio.services import closeai_catalog
from studio.services.excel_io import ImportError, export_batch, import_workbook, task_display_url
from studio.services.worker import _saved_file, _temporary_url, refresh_batch

FAILED_IMAGE = {ImageTask.Status.FAILED, ImageTask.Status.VIOLATION}
OPEN_VISION = {Product.VisionStatus.PENDING, Product.VisionStatus.RUNNING}
FALLBACK_IMAGE_MODELS = {value for value, _label in IMAGE_MODEL_CHOICES}
BATCH_PAGE_SIZE = 40
PRODUCT_PAGE_SIZE = 20
ASIN_PAGE_SIZE = 20


def _clean_model(value):
    text = str(value or '').strip()
    if not text:
        return DEFAULT_IMAGE_MODEL
    try:
        allowed = closeai_catalog.allowed_model_ids('image')
    except Exception:
        allowed = FALLBACK_IMAGE_MODELS
    if text in allowed or text in FALLBACK_IMAGE_MODELS:
        return text
    return DEFAULT_IMAGE_MODEL


def _clean_vision_model(value):
    text = str(value or '').strip()
    return text[:128] if text else DEFAULT_VISION_MODEL


def _apply_batch_models(batch, request):
    """导入或重试时，按表单更新这一批的识图模型和生图模型。"""
    image_value = request.POST.get('image_model', request.POST.get('model'))
    vision_value = request.POST.get('vision_model')
    fields = []
    if image_value is not None:
        batch.image_model = _clean_model(image_value)
        fields.append('image_model')
    if vision_value is not None:
        batch.vision_model = _clean_vision_model(vision_value)
        fields.append('vision_model')
    if fields:
        fields.append('updated_at')
        batch.save(update_fields=fields)
    return batch


def _stats(batches):
    stats = {
        batch.id: {'total': 0, 'succeeded': 0, 'failed': 0, 'asins': 0}
        for batch in batches
    }
    if not stats:
        return stats
    ids = list(stats)
    for row in Product.objects.filter(batch_id__in=ids).values('batch_id').annotate(count=Count('id')):
        stats[row['batch_id']]['asins'] = row['count']
    for row in (
        ImageTask.objects.filter(product__batch_id__in=ids)
        .values('product__batch_id', 'status')
        .annotate(count=Count('id'))
    ):
        bucket = stats[row['product__batch_id']]
        bucket['total'] += row['count']
        if row['status'] == ImageTask.Status.SUCCEEDED:
            bucket['succeeded'] += row['count']
        elif row['status'] in FAILED_IMAGE:
            bucket['failed'] += row['count']
    return stats


def _page_number(request, key='page'):
    try:
        number = int(request.GET.get(key, '1'))
    except (TypeError, ValueError):
        number = 1
    return max(1, number)


def _query_base(request, drop):
    params = request.GET.copy()
    for key in drop:
        params.pop(key, None)
    return params.urlencode()


def _batch_summary(batch):
    """整批进度用汇总查询，不把每一张图读进内存。"""
    counts = ImageTask.objects.filter(product__batch=batch).aggregate(
        total=Count('id'),
        succeeded=Count('id', filter=Q(status=ImageTask.Status.SUCCEEDED)),
        failed=Count('id', filter=Q(status__in=FAILED_IMAGE)),
        running=Count('id', filter=~Q(status__in=ImageTask.TERMINAL)),
    )
    asin_total = Product.objects.filter(batch=batch).count()
    open_products = Product.objects.filter(batch=batch).annotate(
        open_tasks=Count('tasks', filter=~Q(tasks__status__in=tuple(ImageTask.TERMINAL))),
    ).filter(Q(vision_status__in=OPEN_VISION) | Q(open_tasks__gt=0))
    asin_open = open_products.count()
    current = open_products.order_by('row_order', 'id').first()
    if current is None:
        current_asin = ''
        current_index = asin_total
    else:
        current_asin = current.parent_asin
        current_index = Product.objects.filter(batch=batch).filter(
            Q(row_order__lt=current.row_order) | Q(row_order=current.row_order, id__lt=current.id)
        ).count() + 1
    vision_open = Product.objects.filter(batch=batch, vision_status__in=OPEN_VISION).exists()
    return {
        'status': batch.status,
        'status_label': batch.get_status_display(),
        'total': counts['total'] or 0,
        'succeeded': counts['succeeded'] or 0,
        'failed': counts['failed'] or 0,
        'active': batch.status != Batch.Status.STOPPED and (vision_open or (counts['running'] or 0) > 0),
        'stopped': batch.status == Batch.Status.STOPPED,
        'asin_total': asin_total,
        'asin_done': asin_total - asin_open,
        'current_asin': current_asin,
        'current_index': current_index,
    }


def _product_queryset(batch):
    return batch.products.order_by('row_order', 'id').prefetch_related('tasks')


def _serialize_products(products):
    rows = []
    for product in products:
        tasks = []
        for task in product.tasks.all():
            tasks.append({
                'id': task.id,
                'slot': task.slot,
                'status': task.status,
                'label': task.get_status_display(),
                'error': task.error,
                'image': task_display_url(task),
                'can_retry': bool(task.prompt) and task.status in FAILED_IMAGE,
            })
        rows.append({
            'id': product.id,
            'asin': product.parent_asin,
            'vision_status': product.vision_status,
            'vision_label': product.get_vision_status_display(),
            'vision_error': product.vision_error,
            'tasks': tasks,
        })
    return rows


def _day_bound(value, end):
    text = str(value or '').strip()
    if not text:
        return None
    try:
        day = datetime.strptime(text, '%Y-%m-%d').date()
    except ValueError:
        return None
    clock = time(23, 59, 59) if end else time.min
    moment = datetime.combine(day, clock)
    if timezone.is_naive(moment):
        moment = timezone.make_aware(moment, timezone.get_current_timezone())
    return moment


def _asin_groups(products):
    """同一 ASIN 的多次生成放在一起，最晚的一批排在最前。"""
    groups = []
    index = {}
    for product in products:
        for task in product.tasks.all():
            task.image_url = task_display_url(task)
        key = product.parent_asin
        if key not in index:
            index[key] = {'asin': key, 'products': []}
            groups.append(index[key])
        index[key]['products'].append(product)
    return groups


def batch_list(request):
    if request.method == 'POST':
        upload = request.FILES.get('file')
        if upload is None:
            messages.error(request, '请选择 Excel 文件')
            return redirect('batch_list')
        try:
            batch, warnings = import_workbook(
                upload,
                upload.name,
                image_model=_clean_model(request.POST.get('image_model', request.POST.get('model'))),
                vision_model=_clean_vision_model(request.POST.get('vision_model')),
            )
        except ImportError as exc:
            messages.error(request, str(exc))
            return redirect('batch_list')
        for warning in warnings[:30]:
            messages.warning(request, warning)
        count = batch.products.count()
        messages.success(request, f'已导入 {count} 个 ASIN。另开终端运行 python manage.py run_worker 后开始出图。')
        return redirect('batch_detail', batch_id=batch.id)

    query = request.GET.get('q', '').strip()
    raw_from = request.GET.get('from', '').strip()
    raw_to = request.GET.get('to', '').strip()
    start = _day_bound(raw_from, end=False)
    end = _day_bound(raw_to, end=True)
    batches = Batch.objects.all()
    if start:
        batches = batches.filter(created_at__gte=start)
    if end:
        batches = batches.filter(created_at__lte=end)
    dated = batches
    asin_groups = []
    if query:
        asin_rows = (
            Product.objects.filter(parent_asin__icontains=query, batch__in=dated)
            .values('parent_asin')
            .annotate(latest=Max('batch__created_at'))
            .order_by('-latest', 'parent_asin')
        )
        asin_page = Paginator(asin_rows, ASIN_PAGE_SIZE).get_page(_page_number(request, 'asin_page'))
        asin_order = [row['parent_asin'] for row in asin_page.object_list]
        grouped = []
        if asin_order:
            matched = (
                Product.objects.filter(parent_asin__in=asin_order, batch__in=dated)
                .select_related('batch')
                .prefetch_related('tasks')
                .order_by('-batch__created_at', '-id')
            )
            grouped = _asin_groups(matched)
            position = {asin: index for index, asin in enumerate(asin_order)}
            grouped.sort(key=lambda item: position[item['asin']])
        asin_groups = grouped
        batches = dated.filter(filename__icontains=query)
    else:
        asin_page = None
    batch_page = Paginator(batches, BATCH_PAGE_SIZE).get_page(_page_number(request))
    batch_list_rows = list(batch_page.object_list)
    stats = _stats(batch_list_rows)
    for batch in batch_list_rows:
        batch.stats = stats[batch.id]
    return render(request, 'studio/batch_list.html', {
        'batches': batch_list_rows,
        'batch_page': batch_page,
        'asin_groups': asin_groups,
        'asin_page': asin_page,
        'batch_query_base': _query_base(request, ('page',)),
        'asin_query_base': _query_base(request, ('asin_page',)),
        'query': query,
        'date_from': raw_from,
        'date_to': raw_to,
        'searching': bool(query or raw_from or raw_to),
    })


def _prepare_page(products):
    for product in products:
        product.task_map = {}
        for task in product.tasks.all():
            task.image_url = task_display_url(task)
            product.task_map[task.slot] = task
    return products


def batch_detail(request, batch_id):
    batch = get_object_or_404(Batch, pk=batch_id)
    page = Paginator(_product_queryset(batch), PRODUCT_PAGE_SIZE).get_page(_page_number(request))
    products = _prepare_page(page.object_list)
    max_slots = batch.products.aggregate(max_count=Max('image_count'))['max_count'] or 0
    return render(request, 'studio/batch_detail.html', {
        'batch': batch,
        'products': products,
        'page': page,
        'query_base': _query_base(request, ('page',)),
        'slots': range(1, max_slots + 1),
        'progress': _batch_summary(batch),
    })


def batch_progress(request, batch_id):
    batch = get_object_or_404(Batch, pk=batch_id)
    if batch.status != Batch.Status.STOPPED:
        refresh_batch(batch.id)
        batch.refresh_from_db(fields=['status'])
    page = Paginator(_product_queryset(batch), PRODUCT_PAGE_SIZE).get_page(_page_number(request))
    payload = _batch_summary(batch)
    payload['products'] = _serialize_products(page.object_list)
    payload['stopped'] = batch.status == Batch.Status.STOPPED
    return JsonResponse(payload, json_dumps_params={'ensure_ascii': False})


@require_POST
def batch_model(request, batch_id):
    batch = get_object_or_404(Batch, pk=batch_id)
    _apply_batch_models(batch, request)
    messages.success(
        request,
        f'之后重试和新图使用识图 {batch.get_vision_model_display()}，生图 {batch.get_image_model_display()}',
    )
    return redirect('batch_detail', batch_id=batch.id)


@require_POST
def refresh_models(request):
    try:
        stats = closeai_catalog.sync_models()
    except closeai_catalog.CatalogError as exc:
        if request.headers.get('Accept', '').find('application/json') >= 0 or request.GET.get('format') == 'json':
            return JsonResponse({'ok': False, 'error': str(exc)}, status=400)
        messages.error(request, str(exc))
        return redirect(request.META.get('HTTP_REFERER') or 'batch_list')
    payload = {
        'ok': True,
        'vision_count': stats['vision'],
        'image_count': stats['image'],
        'synced_at': stats['synced_at'],
        'vision_groups': closeai_catalog.grouped_options('vision'),
        'image_groups': closeai_catalog.grouped_options('image'),
    }
    if request.headers.get('Accept', '').find('application/json') >= 0 or request.GET.get('format') == 'json':
        return JsonResponse(payload, json_dumps_params={'ensure_ascii': False})
    messages.success(
        request,
        f'已刷新模型：识图 {stats["vision"]} 个，生图 {stats["image"]} 个。',
    )
    return redirect(request.META.get('HTTP_REFERER') or 'batch_list')


@require_POST
def stop_batch(request, batch_id):
    batch = get_object_or_404(Batch, pk=batch_id)
    Batch.objects.filter(pk=batch.id).update(status=Batch.Status.STOPPED)
    messages.success(
        request,
        '已停止这一批：排队任务不会再领取；进行中的会在当前步骤停下，稍后可点继续生图。',
    )
    return redirect('batch_detail', batch_id=batch.id)


@require_POST
def resume_batch(request, batch_id):
    batch = get_object_or_404(Batch, pk=batch_id)
    Batch.objects.filter(pk=batch.id).update(status=Batch.Status.PENDING)
    refresh_batch(batch.id)
    messages.success(request, '已继续这一批，工人会重新领取排队任务。')
    return redirect('batch_detail', batch_id=batch.id)


def batch_export(request, batch_id):
    batch = get_object_or_404(Batch, pk=batch_id)
    base_url = request.build_absolute_uri('/').rstrip('/')
    content = export_batch(batch, base_url)
    filename = f'批次{batch.id}-主图.xlsx'
    response = HttpResponse(
        content,
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = f"attachment; filename*=UTF-8''{quote(filename)}"
    return response


def _requeue_task(task):
    """有结果链接或本地文件时只补下载和上传，不再向生图接口提交一次。"""
    task.error = ''
    task.attempts = 0
    task.next_retry_at = None
    task.locked_by = ''
    task.locked_until = None
    reusable = task.status != ImageTask.Status.VIOLATION and (
        _temporary_url(task.result_url) or _saved_file(task) or task.remote_id
    )
    if reusable:
        task.status = ImageTask.Status.SUBMITTED
    else:
        task.status = ImageTask.Status.PENDING
        task.remote_id = ''
        task.result_url = ''
        task.local_path = ''
    task.save()


@require_POST
def retry_task(request, task_id):
    task = get_object_or_404(ImageTask.objects.select_related('product__batch'), pk=task_id)
    batch = task.product.batch
    if task.product.vision_status != Product.VisionStatus.SUCCEEDED or not task.prompt:
        messages.error(request, '这一行还没有完成识图，不能单独重生图片')
        return redirect('batch_detail', batch_id=batch.id)
    _apply_batch_models(batch, request)
    _requeue_task(task)
    Batch.objects.filter(pk=batch.id).update(status=Batch.Status.PENDING)
    return redirect('batch_detail', batch_id=batch.id)


@require_POST
def retry_failed(request, batch_id):
    batch = get_object_or_404(Batch, pk=batch_id)
    _apply_batch_models(batch, request)
    vision_ids = list(
        Product.objects.filter(batch=batch, vision_status=Product.VisionStatus.FAILED).values_list('id', flat=True)
    )
    if vision_ids:
        Product.objects.filter(pk__in=vision_ids).update(
            vision_status=Product.VisionStatus.PENDING,
            attempts=0,
            vision_error='',
            product_brief=None,
            next_retry_at=None,
            locked_by='',
            locked_until=None,
        )
        ImageTask.objects.filter(product_id__in=vision_ids).exclude(
            status=ImageTask.Status.SUCCEEDED,
        ).update(
            status=ImageTask.Status.WAITING,
            prompt='',
            remote_id='',
            result_url='',
            local_path='',
            error='',
            attempts=0,
            next_retry_at=None,
            locked_by='',
            locked_until=None,
        )
    failed_tasks = ImageTask.objects.filter(
        product__batch=batch,
        product__vision_status=Product.VisionStatus.SUCCEEDED,
        status__in=FAILED_IMAGE,
    ).exclude(prompt='')
    for task in failed_tasks:
        _requeue_task(task)
    Batch.objects.filter(pk=batch.id).update(status=Batch.Status.PENDING)
    messages.success(request, '失败项已重新排队，已经成功的图不会重做。')
    return redirect('batch_detail', batch_id=batch.id)


@require_POST
def retry_vision(request, product_id):
    product = get_object_or_404(Product.objects.select_related('batch'), pk=product_id)
    _apply_batch_models(product.batch, request)
    product.vision_status = Product.VisionStatus.PENDING
    product.attempts = 0
    product.vision_error = ''
    product.product_brief = None
    product.next_retry_at = None
    product.locked_by = ''
    product.locked_until = None
    product.save()
    ImageTask.objects.filter(product=product).exclude(status=ImageTask.Status.SUCCEEDED).update(
        status=ImageTask.Status.WAITING,
        prompt='',
        remote_id='',
        result_url='',
        local_path='',
        error='',
        attempts=0,
        next_retry_at=None,
        locked_by='',
        locked_until=None,
    )
    Batch.objects.filter(pk=product.batch_id).update(status=Batch.Status.PENDING)
    return redirect('batch_detail', batch_id=product.batch_id)
