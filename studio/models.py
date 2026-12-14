from django.db import models

# 显示名必须等于接口 model 字段，选什么就调什么。
IMAGE_MODEL_CHOICES = [
    ('nano-banana-2', 'nano-banana-2'),
    ('nano-banana-fast', 'nano-banana-fast'),
    ('nano-banana-2.1', 'nano-banana-2.1'),
    ('nano-banana-2-lite', 'nano-banana-2-lite'),
    ('nano-banana-pro', 'nano-banana-pro'),
    ('nano-banana-pro-vip', 'nano-banana-pro-vip'),
    ('nano-banana-pro-4k-vip', 'nano-banana-pro-4k-vip'),
    ('gpt-image-2.5', 'gpt-image-2.5'),
    ('gpt-image-2.5-sunburst', 'gpt-image-2.5-sunburst'),
    ('gpt-image-2.5-flare', 'gpt-image-2.5-flare'),
]
DEFAULT_IMAGE_MODEL = 'nano-banana-2'

# 旧页面兜底；正式列表来自 CloseAI 同步后的 CatalogModel。
VISION_MODEL_CHOICES = [
    ('gpt-6.2-sol', 'gpt-6.2-sol'),
    ('gpt-5.4-nano-2026-03-17', 'gpt-5.4-nano-2026-03-17'),
    ('gpt-5-nano', 'gpt-5-nano'),
    ('gpt-4.1-nano', 'gpt-4.1-nano'),
]
DEFAULT_VISION_MODEL = 'gpt-6.2-sol'


class Batch(models.Model):
    class Status(models.TextChoices):
        PENDING = 'pending', '等待'
        RUNNING = 'running', '进行中'
        COMPLETED = 'completed', '已完成'
        INCOMPLETE = 'incomplete', '有失败'
        STOPPED = 'stopped', '已停止'

    filename = models.CharField('文件名', max_length=255)
    vision_model = models.CharField(
        '识图模型', max_length=128, default=DEFAULT_VISION_MODEL,
    )
    image_model = models.CharField(
        '生图模型', max_length=128, default=DEFAULT_IMAGE_MODEL,
    )
    status = models.CharField(
        '状态', max_length=16, choices=Status.choices, default=Status.PENDING,
    )

    def get_vision_model_display(self):
        return self.vision_model or DEFAULT_VISION_MODEL

    def get_image_model_display(self):
        return self.image_model or DEFAULT_IMAGE_MODEL
    created_at = models.DateTimeField('创建时间', auto_now_add=True)
    updated_at = models.DateTimeField('更新时间', auto_now=True)

    class Meta:
        ordering = ['-id']
        verbose_name = '批次'
        verbose_name_plural = '批次'

    def __str__(self):
        return f'{self.filename} #{self.pk}'


class Product(models.Model):
    class VisionStatus(models.TextChoices):
        PENDING = 'pending', '排队识图'
        RUNNING = 'running', '识图中'
        SUCCEEDED = 'succeeded', '识图完成'
        FAILED = 'failed', '识图失败'

    batch = models.ForeignKey(Batch, related_name='products', on_delete=models.CASCADE)
    row_order = models.PositiveIntegerField('行序', default=0)
    parent_asin = models.CharField('父ASIN', max_length=32)
    title = models.TextField('标题', blank=True)
    description = models.TextField('描述', blank=True)
    bullets = models.TextField('五点描述', blank=True)
    source_image_url = models.CharField('原图', max_length=2000, blank=True)
    image_count = models.PositiveSmallIntegerField('生成张数', default=1)
    vision_status = models.CharField(
        '识图状态', max_length=16, choices=VisionStatus.choices, default=VisionStatus.PENDING,
    )
    product_brief = models.JSONField('外观摘要', null=True, blank=True)
    vision_error = models.TextField('识图错误', blank=True)
    attempts = models.PositiveSmallIntegerField('识图次数', default=0)
    next_retry_at = models.DateTimeField('下次识图', null=True, blank=True)
    locked_by = models.CharField(max_length=80, blank=True)
    locked_until = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['row_order', 'id']
        indexes = [
            models.Index(fields=['vision_status', 'locked_until']),
            models.Index(fields=['batch', 'row_order']),
        ]
        verbose_name = '产品'
        verbose_name_plural = '产品'

    def __str__(self):
        return self.parent_asin


class ImageTask(models.Model):
    class Status(models.TextChoices):
        WAITING = 'waiting', '等待识图'
        PENDING = 'pending', '排队中'
        SUBMITTED = 'submitted', '生成中'
        SUCCEEDED = 'succeeded', '完成'
        FAILED = 'failed', '失败'
        VIOLATION = 'violation', '违规'

    TERMINAL = {
        Status.SUCCEEDED,
        Status.FAILED,
        Status.VIOLATION,
    }

    product = models.ForeignKey(Product, related_name='tasks', on_delete=models.CASCADE)
    slot = models.PositiveSmallIntegerField('图位')
    prompt = models.TextField('提示词', blank=True)
    status = models.CharField(
        '状态', max_length=16, choices=Status.choices, default=Status.WAITING,
    )
    remote_id = models.CharField('中转站任务', max_length=128, blank=True)
    result_url = models.CharField('结果链接', max_length=2000, blank=True)
    local_path = models.CharField('本地路径', max_length=500, blank=True)
    error = models.TextField('错误', blank=True)
    attempts = models.PositiveSmallIntegerField('尝试次数', default=0)
    next_retry_at = models.DateTimeField('下次重试', null=True, blank=True)
    locked_by = models.CharField(max_length=80, blank=True)
    locked_until = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['slot']
        constraints = [
            models.UniqueConstraint(fields=['product', 'slot'], name='uniq_product_slot'),
        ]
        indexes = [
            models.Index(fields=['status', 'locked_until']),
            models.Index(fields=['next_retry_at']),
        ]
        verbose_name = '生图任务'
        verbose_name_plural = '生图任务'

    def __str__(self):
        return f'{self.product.parent_asin} 图{self.slot}'


class CatalogModel(models.Model):
    class Kind(models.TextChoices):
        VISION = 'vision', '识图'
        IMAGE = 'image', '生图'

    model_id = models.CharField('模型', max_length=128)
    vendor = models.CharField('厂家', max_length=64, default='other')
    kind = models.CharField('用途', max_length=16, choices=Kind.choices)
    category = models.CharField('分类', max_length=32, blank=True)
    prompt_price = models.CharField('输入价', max_length=32, blank=True)
    completion_price = models.CharField('输出价', max_length=32, blank=True)
    image_input = models.BooleanField(default=False)
    image_output = models.BooleanField(default=False)
    is_available = models.BooleanField(default=True)
    synced_at = models.DateTimeField()

    class Meta:
        indexes = [
            models.Index(fields=['kind', 'is_available', 'vendor']),
            models.Index(fields=['model_id']),
        ]
        constraints = [
            models.UniqueConstraint(fields=['kind', 'model_id'], name='uniq_catalog_kind_model'),
        ]
        verbose_name = '模型目录'
        verbose_name_plural = '模型目录'

    def __str__(self):
        return f'{self.kind}:{self.model_id}'
