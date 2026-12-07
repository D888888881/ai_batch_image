from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('studio', '0003_batch_incomplete_status'),
    ]

    operations = [
        migrations.AddField(
            model_name='batch',
            name='vision_model',
            field=models.CharField(
                choices=[
                    ('gpt-6.2-sol', 'gpt-6.2-sol'),
                    ('gpt-5.4-nano-2026-03-17', 'gpt-5.4-nano-2026-03-17'),
                    ('gpt-5-nano', 'gpt-5-nano'),
                    ('gpt-4.1-nano', 'gpt-4.1-nano'),
                ],
                default='gpt-6.2-sol',
                max_length=64,
                verbose_name='识图模型',
            ),
        ),
        migrations.AlterField(
            model_name='batch',
            name='image_model',
            field=models.CharField(
                choices=[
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
                ],
                default='nano-banana-2',
                max_length=64,
                verbose_name='生图模型',
            ),
        ),
    ]
