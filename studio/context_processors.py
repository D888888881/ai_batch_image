from studio.models import DEFAULT_IMAGE_MODEL, IMAGE_MODEL_CHOICES


def image_models(request):
    return {
        'image_models': IMAGE_MODEL_CHOICES,
        'default_image_model': DEFAULT_IMAGE_MODEL,
    }
