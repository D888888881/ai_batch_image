from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('studio', '0004_batch_vision_model'),
    ]

    operations = [
        migrations.CreateModel(
            name='CatalogModel',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('model_id', models.CharField(max_length=128, verbose_name='模型')),
                ('vendor', models.CharField(default='other', max_length=64, verbose_name='厂家')),
                ('kind', models.CharField(choices=[('vision', '识图'), ('image', '生图')], max_length=16, verbose_name='用途')),
                ('category', models.CharField(blank=True, max_length=32, verbose_name='分类')),
                ('prompt_price', models.CharField(blank=True, max_length=32, verbose_name='输入价')),
                ('completion_price', models.CharField(blank=True, max_length=32, verbose_name='输出价')),
                ('image_input', models.BooleanField(default=False)),
                ('image_output', models.BooleanField(default=False)),
                ('is_available', models.BooleanField(default=True)),
                ('synced_at', models.DateTimeField()),
            ],
            options={
                'verbose_name': '模型目录',
                'verbose_name_plural': '模型目录',
            },
        ),
        migrations.AddIndex(
            model_name='catalogmodel',
            index=models.Index(fields=['kind', 'is_available', 'vendor'], name='studio_cata_kind_3c3d2f_idx'),
        ),
        migrations.AddIndex(
            model_name='catalogmodel',
            index=models.Index(fields=['model_id'], name='studio_cata_model_i_7e2c1a_idx'),
        ),
        migrations.AddConstraint(
            model_name='catalogmodel',
            constraint=models.UniqueConstraint(fields=('kind', 'model_id'), name='uniq_catalog_kind_model'),
        ),
        migrations.AlterField(
            model_name='batch',
            name='status',
            field=models.CharField(
                choices=[
                    ('pending', '等待'),
                    ('running', '进行中'),
                    ('completed', '已完成'),
                    ('incomplete', '有失败'),
                    ('stopped', '已停止'),
                ],
                default='pending',
                max_length=16,
                verbose_name='状态',
            ),
        ),
        migrations.AlterField(
            model_name='batch',
            name='vision_model',
            field=models.CharField(default='gpt-6.2-sol', max_length=128, verbose_name='识图模型'),
        ),
        migrations.AlterField(
            model_name='batch',
            name='image_model',
            field=models.CharField(default='nano-banana-2', max_length=128, verbose_name='生图模型'),
        ),
    ]
