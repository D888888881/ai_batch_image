from django.urls import path

from studio import views

urlpatterns = [
    path('', views.batch_list, name='batch_list'),
    path('models/refresh/', views.refresh_models, name='refresh_models'),
    path('batches/<int:batch_id>/', views.batch_detail, name='batch_detail'),
    path('batches/<int:batch_id>/progress/', views.batch_progress, name='batch_progress'),
    path('batches/<int:batch_id>/export/', views.batch_export, name='batch_export'),
    path('batches/<int:batch_id>/model/', views.batch_model, name='batch_model'),
    path('batches/<int:batch_id>/stop/', views.stop_batch, name='stop_batch'),
    path('batches/<int:batch_id>/resume/', views.resume_batch, name='resume_batch'),
    path('batches/<int:batch_id>/retry-failed/', views.retry_failed, name='retry_failed'),
    path('tasks/<int:task_id>/retry/', views.retry_task, name='retry_task'),
    path('products/<int:product_id>/retry-vision/', views.retry_vision, name='retry_vision'),
]
