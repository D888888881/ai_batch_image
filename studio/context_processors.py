from studio.models import (
    DEFAULT_IMAGE_MODEL,
    DEFAULT_VISION_MODEL,
    IMAGE_MODEL_CHOICES,
    VISION_MODEL_CHOICES,
)


def image_models(request):
    return {
        'image_models': IMAGE_MODEL_CHOICES,
        'default_image_model': DEFAULT_IMAGE_MODEL,
        'vision_models': VISION_MODEL_CHOICES,
        'default_vision_model': DEFAULT_VISION_MODEL,
    }
