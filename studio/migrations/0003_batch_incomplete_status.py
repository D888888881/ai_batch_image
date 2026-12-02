from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('studio', '0002_batch_image_model'),
    ]

    operations = [
        migrations.AlterField(
            model_name='batch',
            name='status',
            field=models.CharField(
                choices=[
                    ('pending', '等待'),
                    ('running', '进行中'),
                    ('completed', '已完成'),
                    ('incomplete', '有失败'),
                ],
                default='pending',
                max_length=16,
                verbose_name='状态',
            ),
        ),
    ]
