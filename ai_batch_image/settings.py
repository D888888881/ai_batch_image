"""
Django settings for ai_batch_image project.
"""

import os
from pathlib import Path

import pymysql
from dotenv import load_dotenv

pymysql.install_as_MySQLdb()

BASE_DIR = Path(__file__).resolve().parent.parent

load_dotenv(BASE_DIR / '.env')

SECRET_KEY = os.environ.get(
    'SECRET_KEY',
    'django-insecure-8i!r!kinw(5#9j6j-jxzq@$xtsg%7&^7f)%nsl2u@!uu9+lsjp',
)

DEBUG = os.environ.get('DEBUG', '1').lower() not in {'0', 'false', 'no'}

ALLOWED_HOSTS = [
    host.strip()
    for host in os.environ.get('ALLOWED_HOSTS', '127.0.0.1,localhost').split(',')
    if host.strip()
]
CSRF_TRUSTED_ORIGINS = [
    origin.strip()
    for origin in os.environ.get('CSRF_TRUSTED_ORIGINS', '').split(',')
    if origin.strip()
]
if os.environ.get('BEHIND_PROXY', '').lower() in {'1', 'true', 'yes'}:
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'studio',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'ai_batch_image.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'studio.context_processors.image_models',
            ],
        },
    },
]

WSGI_APPLICATION = 'ai_batch_image.wsgi.application'

DATABASES = {
    'default': {
        'ENGINE': 'ai_batch_image.mysql_compat',
        'NAME': os.environ.get('MYSQL_DATABASE', 'ai_batch_image'),
        'USER': os.environ.get('MYSQL_USER', 'root'),
        'PASSWORD': os.environ.get('MYSQL_PASSWORD', ''),
        'HOST': os.environ.get('MYSQL_HOST', '127.0.0.1'),
        'PORT': os.environ.get('MYSQL_PORT', '3306'),
        'OPTIONS': {
            'charset': 'utf8mb4',
            'init_command': "SET sql_mode='STRICT_TRANS_TABLES'",
        },
        'TEST': {
            'CHARSET': 'utf8mb4',
            'COLLATION': 'utf8mb4_unicode_ci',
        },
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

LANGUAGE_CODE = 'zh-hans'

TIME_ZONE = 'Asia/Shanghai'

USE_I18N = True

USE_TZ = True

STATIC_URL = 'static/'

MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

GRSAI_BASE_URL = os.environ.get('GRSAI_BASE_URL', 'https://grsai.dakka.com.cn').rstrip('/')
GRSAI_API_KEY = os.environ.get('GRSAI_API_KEY', '')
GRSAI_MODEL = os.environ.get('GRSAI_MODEL', 'nano-banana-2')
GRSAI_ASPECT_RATIO = os.environ.get('GRSAI_ASPECT_RATIO', '1:1')
GRSAI_IMAGE_SIZE = os.environ.get('GRSAI_IMAGE_SIZE', '2K')

OPENAI_BASE_URL = os.environ.get('OPENAI_BASE_URL', 'https://api.openai-proxy.org/v1').rstrip('/')
OPENAI_API_KEY = os.environ.get('OPENAI_API_KEY', '')
VISION_MODEL = os.environ.get('VISION_MODEL', 'gpt-6.2-sol')

CLOSEAI_PLATFORM_URL = os.environ.get('CLOSEAI_PLATFORM_URL', 'https://platform.closeai-asia.com').rstrip('/')
CLOSEAI_PLATFORM_TOKEN = os.environ.get('CLOSEAI_PLATFORM_TOKEN', '')

GEN_CONCURRENCY = int(os.environ.get('GEN_CONCURRENCY', '20'))
VISION_CONCURRENCY = int(os.environ.get('VISION_CONCURRENCY', '20'))
MAX_ATTEMPTS = int(os.environ.get('MAX_ATTEMPTS', '3'))
IMAGE_POLL_TIMEOUT = int(os.environ.get('IMAGE_POLL_TIMEOUT', '600'))
IMAGE_LEASE_SECONDS = int(os.environ.get('IMAGE_LEASE_SECONDS', '900'))
VISION_LEASE_SECONDS = int(os.environ.get('VISION_LEASE_SECONDS', '300'))
SITE_BASE_URL = os.environ.get('SITE_BASE_URL', 'http://127.0.0.1:8000').rstrip('/')

COS_SECRET_ID = os.environ.get('COS_SECRET_ID', '')
COS_SECRET_KEY = os.environ.get('COS_SECRET_KEY', '')
COS_REGION = os.environ.get('COS_REGION', 'ap-guangzhou')
COS_BUCKET = os.environ.get('COS_BUCKET', '')
COS_MEDIA_PREFIX = os.environ.get('COS_MEDIA_PREFIX', 'media').strip('/')
