from studio.models import DEFAULT_IMAGE_MODEL, DEFAULT_VISION_MODEL, IMAGE_MODEL_CHOICES
from studio.services import closeai_catalog


def image_models(request):
    try:
        vision_groups = closeai_catalog.grouped_options('vision')
        image_groups = closeai_catalog.grouped_options('image')
        meta = closeai_catalog.catalog_meta()
    except Exception:
        vision_groups = [{
            'vendor': 'openai',
            'label': 'OpenAI',
            'models': [{'id': value, 'label': label} for value, label in [
                (DEFAULT_VISION_MODEL, DEFAULT_VISION_MODEL),
                ('gpt-5.4-nano-2026-03-17', 'gpt-5.4-nano-2026-03-17'),
                ('gpt-5-nano', 'gpt-5-nano'),
                ('gpt-4.1-nano', 'gpt-4.1-nano'),
            ]],
        }]
        image_groups = [{
            'vendor': 'grsai',
            'label': 'Grsai 生图',
            'models': [{'id': value, 'label': label} for value, label in IMAGE_MODEL_CHOICES],
        }]
        meta = {'synced_at': '', 'vision_count': 0, 'image_count': 0}
    return {
        'image_models': IMAGE_MODEL_CHOICES,
        'default_image_model': DEFAULT_IMAGE_MODEL,
        'default_vision_model': DEFAULT_VISION_MODEL,
        'vision_model_groups': vision_groups,
        'image_model_groups': image_groups,
        'catalog_meta': meta,
    }
