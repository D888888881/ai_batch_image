from django.contrib import admin

from .models import Batch, ImageTask, Product


class ProductInline(admin.TabularInline):
    model = Product
    extra = 0
    fields = ('row_order', 'parent_asin', 'image_count', 'vision_status', 'attempts')
    readonly_fields = fields
    show_change_link = True


@admin.register(Batch)
class BatchAdmin(admin.ModelAdmin):
    list_display = ('id', 'filename', 'status', 'created_at')
    list_filter = ('status',)
    inlines = [ProductInline]


class ImageTaskInline(admin.TabularInline):
    model = ImageTask
    extra = 0
    fields = ('slot', 'status', 'attempts', 'remote_id', 'error')
    readonly_fields = fields


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ('id', 'parent_asin', 'batch', 'image_count', 'vision_status', 'attempts')
    list_filter = ('vision_status',)
    search_fields = ('parent_asin',)
    inlines = [ImageTaskInline]


@admin.register(ImageTask)
class ImageTaskAdmin(admin.ModelAdmin):
    list_display = ('id', 'product', 'slot', 'status', 'attempts', 'remote_id')
    list_filter = ('status',)
    search_fields = ('product__parent_asin', 'remote_id')
