import shutil
import tempfile
from datetime import timedelta
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import openpyxl
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from studio.models import Batch, ImageTask, Product
from studio.services.creative import build_prompts
from studio.services.excel_io import ImportError, export_batch, import_workbook
from studio.services import grsai
from studio.services.vision import _parse_json
from studio.services.worker import (
    _fail_vision,
    claim_image,
    claim_vision,
    process_image,
    process_vision,
    reclaim_expired,
    refresh_batch,
)

SAMPLE = Path(r'c:\Users\34847\Downloads\ASIN产品信息表-生图导入导出.xlsx')


def workbook_bytes(rows):
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    for row in rows:
        sheet.append(row)
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


HEADER = ['生成张数', '父ASIN', '标题', '描述', '五点描述', '主图']


class CreativeTests(TestCase):
    def test_prompts_differ_by_camera_only(self):
        brief = {
            'appearance_en': 'a matte black bendable night light with a suction cup',
            'colors': ['black'],
            'materials': ['silicone'],
            'structure': 'one flexible neck and a round base',
            'must_keep': ['suction cup stays attached'],
        }
        prompts = build_prompts(brief, 7)
        self.assertEqual(len(prompts), 7)
        self.assertEqual(len(set(prompts)), 7)
        for prompt in prompts:
            self.assertIn('Pure white background', prompt)
            self.assertIn('matte black bendable night light', prompt)
            self.assertIn('No text', prompt)
            self.assertIn('Color lock:', prompt)
            self.assertIn('Size lock:', prompt)
            self.assertIn('Shape lock:', prompt)
            self.assertIn('Quantity lock:', prompt)
            self.assertIn('exactly one product', prompt)
            self.assertIn('Exact colors, part by part: black', prompt)
            self.assertIn('no color cast', prompt)
            self.assertIn('small usage inset', prompt)
            self.assertIn('no person in that area', prompt)
            self.assertIn('Do not copy', prompt)
            self.assertIn('different from every other frame', prompt)
        self.assertIn('rotated 90 degrees', prompts[0])
        self.assertIn('straight-on front view', prompts[0])
        self.assertIn('overhead view', prompts[1])
        self.assertIn('front left', prompts[2])
        self.assertIn('exact side view', prompts[4])
        self.assertNotIn('overhead view', prompts[0])
        self.assertIn('frame 1 of 7', prompts[0])
        self.assertIn('frame 2 of 7', prompts[1])
        self.assertIn('top-left', prompts[0])
        self.assertIn('top-right', prompts[1])
        self.assertNotIn('top-right', prompts[0])

    def test_selling_points_do_not_reshape_the_product(self):
        brief = {
            'appearance_en': 'a black braided charging cable',
            'selling_points': ['nylon braid', 'right-angle connector', 'aluminum housing'],
        }
        prompts = build_prompts(brief, 3)
        for prompt in prompts:
            self.assertIn('nylon braid', prompt)
            self.assertIn('right-angle connector', prompt)
            self.assertIn('aluminum housing', prompt)
            self.assertIn('do not deform, recolor, or duplicate', prompt)
        self.assertIn('still shows this existing selling point: nylon braid', prompts[0])
        self.assertIn('still shows this existing selling point: right-angle connector', prompts[1])
        self.assertIn('still shows this existing selling point: aluminum housing', prompts[2])
        self.assertNotEqual(prompts[0], prompts[1])
        self.assertIn('overhead view', prompts[1])
        self.assertNotIn('overhead view', prompts[0])

    def test_deforming_poses_are_not_sent_to_the_image_model(self):
        brief = {
            'appearance_en': 'a matte black bendable night light',
            'poses': [
                'neck bent into a tight U shape, suction cup on the table',
                'neck stretched straight up',
                'neck curled into a spiral',
            ],
        }
        prompts = build_prompts(brief, 3)
        for prompt in prompts:
            self.assertNotIn('tight U shape', prompt)
            self.assertNotIn('stretched straight up', prompt)
            self.assertNotIn('curled into a spiral', prompt)
            self.assertIn('Do not warp, bend, melt', prompt)
        self.assertEqual(len(set(prompts)), 3)

    def test_every_frame_keeps_the_full_set(self):
        brief = {
            'appearance_en': 'a baby feeding set',
            'items': ['1 spoon', '1 fork', '1 bowl', '1 lid'],
        }
        prompts = build_prompts(brief, 3)
        for prompt in prompts:
            self.assertIn('1 spoon', prompt)
            self.assertIn('1 fork', prompt)
            self.assertIn('1 bowl', prompt)
            self.assertIn('1 lid', prompt)
            self.assertIn('Do not show only the largest piece', prompt)
            self.assertIn('Do not draw a second copy', prompt)

    def test_size_and_color_are_locked_on_every_frame(self):
        brief = {
            'appearance_en': 'an open umbrella with a silver shaft',
            'dimensions': 'open canopy about twice as wide as the shaft is long, not a mini umbrella',
            'colors': ['canopy: dusty rose, not red, not pale pink', 'shaft: cool silver, not gold'],
        }
        prompts = build_prompts(brief, 3)
        for prompt in prompts:
            self.assertIn('open canopy about twice as wide as the shaft is long', prompt)
            self.assertIn('dusty rose, not red', prompt)
            self.assertIn('Do not enlarge, shrink', prompt)
            self.assertIn('Do not shift hue', prompt)
            self.assertIn('No color difference between frames', prompt)
            self.assertIn('Shape lock:', prompt)
            self.assertEqual(prompt.count('Size lock:'), 1)
            self.assertEqual(prompt.count('Color lock:'), 1)

    def test_a_single_item_is_not_copied_into_two(self):
        brief = {
            'appearance_en': 'one folded throw blanket',
            'items': ['1 blanket'],
            'shape': 'a neat rectangle with straight edges',
        }
        prompts = build_prompts(brief, 3)
        self.assertEqual(len(set(prompts)), 3)
        for prompt in prompts:
            self.assertIn('1 blanket', prompt)
            self.assertIn('Do not draw a second copy', prompt)
            self.assertIn('a neat rectangle with straight edges', prompt)
            self.assertIn('Do not warp, bend, melt', prompt)
        self.assertIn('frame 1 of 3', prompts[0])
        self.assertIn('frame 3 of 3', prompts[2])
        self.assertNotEqual(prompts[0], prompts[2])

    def test_listing_points_stay_and_image_points_are_added(self):
        brief = {
            'appearance_en': 'a dusty rose crescent moon pillow',
            'shape': 'crescent moon with two horns and the same inner curve',
            'colors': ['body: dusty rose, not red, not pale pink'],
            'listing_points': ['soft plush cover'],
            'discovered_points': ['crescent silhouette with two horns'],
        }
        prompts = build_prompts(brief, 2)
        for prompt in prompts:
            self.assertIn('reference image is the exact product', prompt)
            self.assertIn('crescent moon with two horns', prompt)
            self.assertIn('soft plush cover', prompt)
            self.assertIn('crescent silhouette with two horns', prompt)
            self.assertIn('dusty rose, not red', prompt)
            self.assertIn('A crescent stays a crescent', prompt)
        self.assertIn('still shows this existing selling point: soft plush cover', prompts[0])
        self.assertIn('still shows this existing selling point: crescent silhouette with two horns', prompts[1])
        self.assertIn('top-left', prompts[0])
        self.assertIn('showing soft plush cover', prompts[0])
        self.assertIn('top-right', prompts[1])
        self.assertIn('showing crescent silhouette with two horns', prompts[1])

    def test_usage_scene_stays_while_the_pose_changes(self):
        blanket = {
            'appearance_en': 'a soft throw blanket',
            'items': ['1 blanket'],
            'usage': 'a child lying on the blanket',
            'original_layout': 'child centered, head at the top, blanket flat',
            'discovered_points': ['a child lying on the blanket'],
        }
        prompts = build_prompts(blanket, 3)
        self.assertEqual(len(set(prompts)), 3)
        for prompt in prompts:
            self.assertIn('a child lying on the blanket', prompt)
            self.assertIn('Do not remove the person', prompt)
            self.assertIn('Do not copy or nearly copy', prompt)
            self.assertIn('child centered, head at the top', prompt)
            self.assertNotIn('No people', prompt)
            self.assertNotIn('small usage inset', prompt)
            self.assertIn('Do not add a corner inset', prompt)
        self.assertIn('head toward the left', prompts[0])
        self.assertIn('head toward the right', prompts[1])
        self.assertNotEqual(prompts[0], prompts[1])

        pillow = {
            'appearance_en': 'a plush sleeping pillow',
            'usage': 'a person hugging the pillow while sleeping',
        }
        pillow_prompts = build_prompts(pillow, 2)
        for prompt in pillow_prompts:
            self.assertIn('a person hugging the pillow while sleeping', prompt)
            self.assertIn('Do not remove the person', prompt)
            self.assertNotIn('No people', prompt)
            self.assertNotIn('small usage inset', prompt)
        self.assertIn('head toward the left', pillow_prompts[0])
        self.assertIn('opposite side', pillow_prompts[1])

    def test_corner_scenes_alternate_and_stay_off_usage_frames(self):
        brief = {
            'appearance_en': 'a wall night light',
            'corner_scenes': [
                'the light stuck to a bedroom wall at night',
                'the light lighting a hallway',
                'the suction cup pressed on a mirror',
            ],
        }
        prompts = build_prompts(brief, 3)
        self.assertIn('top-left', prompts[0])
        self.assertIn('bedroom wall at night', prompts[0])
        self.assertIn('top-right', prompts[1])
        self.assertIn('lighting a hallway', prompts[1])
        self.assertIn('top-left', prompts[2])
        self.assertIn('pressed on a mirror', prompts[2])
        self.assertEqual(len(set(prompts)), 3)
        for prompt in prompts:
            self.assertIn('near-identical', prompt)
            self.assertIn('one fifth of the frame width', prompt)

    def test_corner_inset_stays_small_and_color_chips_stay(self):
        brief = {
            'appearance_en': 'a dusty rose crescent moon pillow',
            'shape': 'crescent moon with two horns and the same inner curve',
            'items': ['1 moon pillow'],
            'existing_inset': 'top-right: a person hugging the pillow while sleeping',
            'color_chips': 'top-left: dusty rose, navy, cream, grey',
            'usage': '',
        }
        prompts = build_prompts(brief, 3)
        self.assertEqual(len(set(prompts)), 3)
        for prompt in prompts:
            self.assertIn('The large hero is the product itself', prompt)
            self.assertIn('top-right: a person hugging the pillow while sleeping', prompt)
            self.assertIn('Do not enlarge it', prompt)
            self.assertIn('top-left: dusty rose, navy, cream, grey', prompt)
            self.assertIn('1 moon pillow', prompt)
            self.assertNotIn('Add one small usage inset', prompt)
            self.assertNotIn('Usage that must appear in every frame', prompt)
        self.assertIn('rotated 90 degrees', prompts[0])
        self.assertNotIn('head toward the left', prompts[0])

    def test_count_is_clamped(self):
        prompts = build_prompts({'appearance_en': 'a red cup'}, 20)
        self.assertEqual(len(prompts), 8)


class ImportTests(TestCase):
    def test_import_creates_one_task_per_image(self):
        payload = workbook_bytes([
            HEADER,
            [3, 'B0TEST0001', 'Night light', 'A bendable lamp', 'soft light', 'https://example.com/a.jpg'],
            [2, 'B0TEST0002', 'Bowl', 'Steel bowl', 'suction', 'https://example.com/b.jpg'],
            [None, None, None, None, None, None],
            [9, 'B0TEST0003', 'Cable', 'Nylon cable', 'fast', 'https://example.com/c.jpg'],
        ])
        batch, warnings = import_workbook(BytesIO(payload), 'demo.xlsx')
        self.assertEqual(batch.products.count(), 3)
        self.assertEqual(ImageTask.objects.filter(product__batch=batch).count(), 3 + 2 + 8)
        third = batch.products.get(parent_asin='B0TEST0003')
        self.assertEqual(third.image_count, 8)
        self.assertTrue(any('8' in warning for warning in warnings))
        self.assertEqual(
            list(batch.products.order_by('row_order').values_list('parent_asin', flat=True)),
            ['B0TEST0001', 'B0TEST0002', 'B0TEST0003'],
        )

    def test_missing_column_is_rejected(self):
        payload = workbook_bytes([['父ASIN', '标题'], ['B0X', 'Name']])
        with self.assertRaises(ImportError):
            import_workbook(BytesIO(payload), 'bad.xlsx')

    def test_sample_workbook_shape(self):
        if not SAMPLE.exists():
            self.skipTest('样表不在这台机器上')
        batch, warnings = import_workbook(SAMPLE, SAMPLE.name)
        self.assertEqual(batch.products.count(), 299)
        self.assertEqual(ImageTask.objects.filter(product__batch=batch).count(), 870)
        self.assertEqual(warnings, [])
        content = export_batch(batch, 'http://127.0.0.1:8000')
        sheet = openpyxl.load_workbook(BytesIO(content)).active
        self.assertEqual(
            [cell.value for cell in next(sheet.iter_rows(max_row=1))],
            ['ASIN', '原图链接', '图1链接', '图2链接', '图3链接', '图4链接', '图5链接', '图6链接', '图7链接', '图8链接'],
        )
        self.assertEqual(sheet['A2'].value, 'B0HBPX2QNL')
        self.assertTrue(str(sheet['B2'].value).startswith('https://'))

    def test_export_writes_cloud_links_not_image_files(self):
        payload = workbook_bytes([
            HEADER,
            [2, 'B0CLOUD001', 'Moon pillow', 'soft', 'crescent', 'https://example.com/origin.jpg'],
        ])
        batch, _warnings = import_workbook(BytesIO(payload), 'cloud.xlsx')
        product = batch.products.get()
        task = product.tasks.get(slot=1)
        task.status = ImageTask.Status.SUCCEEDED
        task.result_url = (
            'https://batchimage-1326742897.cos.ap-guangzhou.myqcloud.com/'
            'media/batches/1/B0CLOUD001/1.jpg'
        )
        task.local_path = 'batches/1/B0CLOUD001/1.jpg'
        task.save()
        content = export_batch(batch, 'http://127.0.0.1:8000')
        sheet = openpyxl.load_workbook(BytesIO(content)).active
        self.assertEqual(sheet['B2'].value, 'https://example.com/origin.jpg')
        self.assertEqual(sheet['C2'].value, task.result_url)
        self.assertEqual(sheet['D2'].value, None)
        self.assertNotIn(b'\xff\xd8\xff', content)

    def test_cloud_object_key_keeps_the_slot(self):
        from studio.services.cos_store import object_key
        with self.settings(COS_MEDIA_PREFIX='media'):
            self.assertEqual(object_key(3, 'B0ABC', 2, '.png'), 'media/batches/3/B0ABC/2.png')


class QueueTests(TestCase):
    def setUp(self):
        payload = workbook_bytes([
            HEADER,
            [2, 'B0QUEUE001', 'Lamp', 'Desk lamp', 'warm', 'https://example.com/lamp.jpg'],
            [1, 'B0QUEUE002', 'Cup', 'Steel cup', 'lid', 'https://example.com/cup.jpg'],
        ])
        self.batch, _ = import_workbook(BytesIO(payload), 'queue.xlsx')

    def test_claim_reclaim_and_vision_fanout(self):
        refresh_batch(self.batch.id)
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.status, Batch.Status.PENDING)

        first = claim_vision()
        second = claim_vision()
        third = claim_vision()
        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        self.assertIsNone(third)
        self.assertNotEqual(first[0], second[0])

        Product.objects.filter(pk=first[0]).update(locked_until=timezone.now() - timedelta(seconds=5))
        reclaim_expired()
        released = Product.objects.get(pk=first[0])
        self.assertEqual(released.vision_status, Product.VisionStatus.PENDING)
        self.assertEqual(released.locked_by, '')

        claimed = claim_vision()
        self.assertEqual(claimed[0], first[0])
        brief = {
            'appearance_en': 'a round steel cup with a clear lid',
            'colors': ['silver'],
            'materials': ['steel'],
            'structure': 'bowl plus lid',
            'must_keep': ['lid clips on'],
        }
        with (
            patch('studio.services.worker.close_old_connections'),
            patch('studio.services.worker.vision.analyze', return_value=brief) as analyze,
        ):
            process_vision(*claimed)
        analyze.assert_called_once()
        self.assertEqual(analyze.call_args.kwargs.get('model'), self.batch.vision_model)
        product = Product.objects.get(pk=claimed[0])
        self.assertEqual(product.vision_status, Product.VisionStatus.SUCCEEDED)
        prompts = list(product.tasks.order_by('slot').values_list('prompt', flat=True))
        self.assertEqual(len(prompts), product.image_count)
        self.assertEqual(len(set(prompts)), len(prompts))
        self.assertTrue(all(prompts))
        self.assertTrue(all(task.status == ImageTask.Status.PENDING for task in product.tasks.all()))

        claimed_ids = []
        for _ in range(product.image_count):
            item = claim_image()
            self.assertIsNotNone(item)
            claimed_ids.append(item[0])
        self.assertIsNone(claim_image())
        self.assertEqual(set(claimed_ids), set(product.tasks.values_list('id', flat=True)))

    def test_vision_failure_stops_the_row(self):
        product = self.batch.products.get(parent_asin='B0QUEUE001')
        product.vision_status = Product.VisionStatus.RUNNING
        product.locked_by = 'tok'
        product.attempts = 2
        product.locked_until = timezone.now() + timedelta(minutes=5)
        product.save()
        _fail_vision(product.id, 'tok', '识图接口错误')
        product.refresh_from_db()
        self.assertEqual(product.vision_status, Product.VisionStatus.FAILED)
        self.assertEqual(product.attempts, 3)
        self.assertTrue(all(task.status == ImageTask.Status.FAILED for task in product.tasks.all()))
        refresh_batch(self.batch.id)

    def test_finished_batch_with_failures_is_not_complete(self):
        Product.objects.filter(batch=self.batch).update(vision_status=Product.VisionStatus.SUCCEEDED)
        ImageTask.objects.filter(product__batch=self.batch).update(status=ImageTask.Status.SUCCEEDED, prompt='keep')
        failed = ImageTask.objects.filter(product__batch=self.batch).first()
        failed.status = ImageTask.Status.FAILED
        failed.save(update_fields=['status'])
        refresh_batch(self.batch.id)
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.status, Batch.Status.INCOMPLETE)

    def test_stopped_batch_is_not_claimed(self):
        self.batch.status = Batch.Status.STOPPED
        self.batch.save(update_fields=['status'])
        self.assertIsNone(claim_vision())
        product = self.batch.products.first()
        product.vision_status = Product.VisionStatus.SUCCEEDED
        product.save(update_fields=['vision_status'])
        task = product.tasks.first()
        task.status = ImageTask.Status.PENDING
        task.prompt = 'white background'
        task.save()
        self.assertIsNone(claim_image())

    def test_stopped_batch_finishes_when_no_open_work(self):
        Product.objects.filter(batch=self.batch).update(vision_status=Product.VisionStatus.SUCCEEDED)
        ImageTask.objects.filter(product__batch=self.batch).update(
            status=ImageTask.Status.SUCCEEDED,
            prompt='keep',
        )
        self.batch.status = Batch.Status.STOPPED
        self.batch.save(update_fields=['status'])
        refresh_batch(self.batch.id)
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.status, Batch.Status.COMPLETED)

    def test_stopped_batch_stays_stopped_while_open_work_remains(self):
        product = self.batch.products.first()
        product.vision_status = Product.VisionStatus.SUCCEEDED
        product.save(update_fields=['vision_status'])
        ImageTask.objects.filter(product=product).update(status=ImageTask.Status.PENDING, prompt='keep')
        self.batch.status = Batch.Status.STOPPED
        self.batch.save(update_fields=['status'])
        refresh_batch(self.batch.id)
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.status, Batch.Status.STOPPED)

    def test_download_failure_keeps_the_paid_result(self):
        product = self.batch.products.get(parent_asin='B0QUEUE001')
        product.vision_status = Product.VisionStatus.SUCCEEDED
        product.save(update_fields=['vision_status'])
        task = product.tasks.get(slot=1)
        task.status = ImageTask.Status.PENDING
        task.prompt = 'white background front view'
        task.save()
        claimed = claim_image()
        self.assertEqual(claimed[0], task.id)

        def download(url, dest):
            raise grsai.GrsaiError('下载图片失败: timed out')

        with (
            patch('studio.services.worker.close_old_connections'),
            patch('studio.services.worker.grsai.submit', return_value=('remote-1', '')),
            patch('studio.services.worker.grsai.poll', return_value='https://temp.example/result.jpg'),
            patch('studio.services.worker.grsai.download', side_effect=download),
            patch('studio.services.worker.cos_store.enabled', return_value=True),
        ):
            process_image(*claimed)
        task.refresh_from_db()
        self.assertEqual(task.remote_id, 'remote-1')
        self.assertEqual(task.result_url, 'https://temp.example/result.jpg')
        self.assertEqual(task.status, ImageTask.Status.SUBMITTED)
        self.assertEqual(task.attempts, 1)

    def test_saved_result_is_downloaded_without_submitting_again(self):
        product = self.batch.products.get(parent_asin='B0QUEUE001')
        product.vision_status = Product.VisionStatus.SUCCEEDED
        product.save(update_fields=['vision_status'])
        task = product.tasks.get(slot=1)
        task.status = ImageTask.Status.SUBMITTED
        task.prompt = 'white background front view'
        task.remote_id = 'remote-1'
        task.result_url = 'https://temp.example/result.jpg'
        task.save()
        claimed = claim_image()

        def download(url, dest):
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b'jpeg')
            return dest

        submit = patch('studio.services.worker.grsai.submit')
        with tempfile.TemporaryDirectory() as media_root:
            with (
                self.settings(MEDIA_ROOT=Path(media_root)),
                patch('studio.services.worker.close_old_connections'),
                submit as submit_mock,
                patch('studio.services.worker.grsai.download', side_effect=download),
                patch('studio.services.worker.cos_store.enabled', return_value=True),
                patch(
                    'studio.services.worker.cos_store.upload_file',
                    return_value='https://bucket.cos.ap-guangzhou.myqcloud.com/media/x/1.jpg',
                ),
            ):
                process_image(*claimed)
            self.assertEqual(list(Path(media_root).rglob('*.jpg')), [])
        submit_mock.assert_not_called()
        task.refresh_from_db()
        self.assertEqual(task.status, ImageTask.Status.SUCCEEDED)
        self.assertEqual(task.local_path, '')
        self.assertEqual(
            task.result_url,
            'https://bucket.cos.ap-guangzhou.myqcloud.com/media/x/1.jpg',
        )

    def test_retry_failed_keeps_a_paid_url(self):
        product = self.batch.products.get(parent_asin='B0QUEUE001')
        product.vision_status = Product.VisionStatus.SUCCEEDED
        product.save(update_fields=['vision_status'])
        task = product.tasks.get(slot=1)
        task.status = ImageTask.Status.FAILED
        task.prompt = 'white background'
        task.remote_id = 'remote-9'
        task.result_url = 'https://temp.example/kept.jpg'
        task.attempts = 8
        task.save()
        response = self.client.post(reverse('retry_failed', args=[self.batch.id]), {
            'vision_model': 'gpt-5-nano',
            'image_model': 'gpt-image-2.5',
        })
        self.assertRedirects(response, reverse('batch_detail', args=[self.batch.id]))
        task.refresh_from_db()
        self.batch.refresh_from_db()
        self.assertEqual(task.status, ImageTask.Status.SUBMITTED)
        self.assertEqual(task.remote_id, 'remote-9')
        self.assertEqual(task.result_url, 'https://temp.example/kept.jpg')
        self.assertEqual(task.attempts, 0)
        self.assertEqual(self.batch.vision_model, 'gpt-5-nano')
        self.assertEqual(self.batch.image_model, 'gpt-image-2.5')


class PageTests(TestCase):
    def test_upload_detail_progress_export_and_retry(self):
        payload = workbook_bytes([
            HEADER,
            [2, 'B0PAGE0001', 'Lamp', 'A lamp', 'soft', 'https://example.com/lamp.jpg'],
        ])
        response = self.client.post(reverse('batch_list'), {
            'file': _uploaded(payload),
            'vision_model': 'gpt-5.4-nano-2026-03-17',
            'image_model': 'nano-banana-2',
        })
        batch = Batch.objects.get()
        self.assertEqual(batch.vision_model, 'gpt-5.4-nano-2026-03-17')
        self.assertEqual(batch.image_model, 'nano-banana-2')
        self.assertRedirects(response, reverse('batch_detail', args=[batch.id]))

        detail = self.client.get(reverse('batch_detail', args=[batch.id]))
        self.assertContains(detail, '停止生图')
        self.assertContains(detail, 'id="viewer"')
        self.assertContains(detail, 'data-preview="https://example.com/lamp.jpg"')
        self.assertNotContains(detail, 'target="_blank"')
        self.assertContains(detail, 'B0PAGE0001')
        self.assertContains(detail, '图1')
        self.assertContains(detail, '图2')
        self.assertContains(detail, '等待识图')
        self.assertNotContains(detail, '图3')

        progress = self.client.get(reverse('batch_progress', args=[batch.id]))
        body = progress.json()
        self.assertTrue(body['active'])
        self.assertEqual(body['total'], 2)
        self.assertEqual(body['products'][0]['asin'], 'B0PAGE0001')
        self.assertEqual(len(body['products']), 1)

        stopped = self.client.post(reverse('stop_batch', args=[batch.id]))
        self.assertRedirects(stopped, reverse('batch_detail', args=[batch.id]))
        batch.refresh_from_db()
        self.assertEqual(batch.status, Batch.Status.STOPPED)
        stopped_progress = self.client.get(reverse('batch_progress', args=[batch.id])).json()
        self.assertTrue(stopped_progress['stopped'])
        self.assertFalse(stopped_progress['active'])
        with patch('studio.views.closeai_catalog.sync_models', return_value={
            'vision': 2, 'image': 1, 'synced_at': '2026-01-01T00:00:00+00:00',
        }), patch('studio.views.closeai_catalog.grouped_options', side_effect=lambda kind: [{
            'vendor': 'openai', 'label': 'OpenAI',
            'models': [{'id': 'gpt-6.2-sol', 'label': 'gpt-6.2-sol'}],
        }] if kind == 'vision' else [{
            'vendor': 'grsai', 'label': 'Grsai 生图',
            'models': [{'id': 'nano-banana-2', 'label': 'nano-banana-2'}],
        }]):
            refreshed = self.client.post(
                reverse('refresh_models') + '?format=json',
                HTTP_ACCEPT='application/json',
            )
        self.assertEqual(refreshed.status_code, 200)
        self.assertTrue(refreshed.json()['ok'])
        resumed = self.client.post(reverse('resume_batch', args=[batch.id]))
        self.assertRedirects(resumed, reverse('batch_detail', args=[batch.id]))

        exported = self.client.get(reverse('batch_export', args=[batch.id]))
        self.assertEqual(exported.status_code, 200)
        sheet = openpyxl.load_workbook(BytesIO(exported.content)).active
        self.assertEqual(sheet['A2'].value, 'B0PAGE0001')

        task = ImageTask.objects.get(product__parent_asin='B0PAGE0001', slot=1)
        task.prompt = 'white background front view'
        task.status = ImageTask.Status.FAILED
        task.error = 'generate failed'
        task.product.vision_status = Product.VisionStatus.SUCCEEDED
        task.product.save()
        task.save()
        retried = self.client.post(reverse('retry_task', args=[task.id]))
        self.assertRedirects(retried, reverse('batch_detail', args=[batch.id]))
        task.refresh_from_db()
        self.assertEqual(task.status, ImageTask.Status.PENDING)
        self.assertEqual(task.attempts, 0)
        self.assertEqual(task.remote_id, '')

        product = task.product
        product.vision_status = Product.VisionStatus.FAILED
        product.vision_error = 'timeout'
        product.save()
        task.status = ImageTask.Status.FAILED
        task.save()
        vision = self.client.post(reverse('retry_vision', args=[product.id]))
        self.assertRedirects(vision, reverse('batch_detail', args=[batch.id]))
        product.refresh_from_db()
        task.refresh_from_db()
        self.assertEqual(product.vision_status, Product.VisionStatus.PENDING)
        self.assertEqual(task.status, ImageTask.Status.WAITING)
        self.assertEqual(task.prompt, '')

    def test_list_and_detail_are_paginated_on_the_server(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        Batch.objects.bulk_create([
            Batch(filename=f'batch-{index:02d}.xlsx') for index in range(41)
        ])
        first_page = self.client.get(reverse('batch_list'))
        self.assertContains(first_page, 'batch-40.xlsx')
        self.assertNotContains(first_page, 'batch-00.xlsx')
        self.assertContains(first_page, '第 1 / 2 页')
        second_page = self.client.get(reverse('batch_list'), {'page': '2'})
        self.assertContains(second_page, 'batch-00.xlsx')
        self.assertNotContains(second_page, 'batch-40.xlsx')

        rows = [HEADER]
        for index in range(25):
            rows.append([1, f'B0P{index:04d}', 'Name', 'Desc', 'Point', 'https://example.com/a.jpg'])
        self.client.post(reverse('batch_list'), {'file': _uploaded(workbook_bytes(rows), 'many.xlsx')})
        batch = Batch.objects.get(filename='many.xlsx')
        with CaptureQueriesContext(connection) as captured:
            detail = self.client.get(reverse('batch_detail', args=[batch.id]))
        self.assertLess(len(captured), 20)
        self.assertContains(detail, '>B0P0000<')
        self.assertNotContains(detail, '>B0P0020<')
        self.assertContains(detail, 'loading="lazy"')
        later = self.client.get(reverse('batch_detail', args=[batch.id]), {'page': '2'})
        self.assertContains(later, '>B0P0020<')
        self.assertNotContains(later, '>B0P0000<')
        progress = self.client.get(reverse('batch_progress', args=[batch.id]), {'page': '1'})
        body = progress.json()
        self.assertEqual(body['asin_total'], 25)
        self.assertEqual(body['total'], 25)
        self.assertEqual(len(body['products']), 20)
        self.assertEqual(body['products'][0]['asin'], 'B0P0000')

    def test_search_finds_asin_images_filename_and_date(self):
        payload = workbook_bytes([
            HEADER,
            [1, 'B0SEARCH01', 'Moon pillow', 'soft', 'crescent', 'https://example.com/moon.jpg'],
        ])
        self.client.post(reverse('batch_list'), {'file': _uploaded(payload, 'asin产品列表4.xlsx')})
        self.client.post(reverse('batch_list'), {'file': _uploaded(payload, '另一批.xlsx')})
        early = Batch.objects.get(filename='asin产品列表4.xlsx')
        late = Batch.objects.get(filename='另一批.xlsx')
        Batch.objects.filter(pk=early.id).update(created_at=timezone.now() - timedelta(days=3))
        task = ImageTask.objects.get(product__batch=late, slot=1)
        task.status = ImageTask.Status.SUCCEEDED
        task.local_path = 'batches/x/1.jpg'
        task.result_url = (
            'https://batchimage-test.cos.ap-guangzhou.myqcloud.com/media/batches/x/1.jpg'
        )
        task.save()

        with self.settings(COS_BUCKET='batchimage-test'):
            found = self.client.get(reverse('batch_list'), {'q': 'B0SEARCH01'})
            self.assertContains(found, 'data-range-open')
            self.assertContains(found, '先点开始日期，再点结束日期')
            self.assertNotContains(found, '<input type="date"')
            html = found.content.decode()
            hits = html.split('class="hit-list"', 1)[1]
            self.assertIn('B0SEARCH01', hits)
            self.assertIn('https://example.com/moon.jpg', hits)
            self.assertIn('https://batchimage-test.cos.ap-guangzhou.myqcloud.com/media/batches/x/1.jpg', hits)
            self.assertNotIn('src="/media/batches/x/1.jpg"', hits)
            self.assertIn('2 次生成', hits)
            self.assertLess(hits.index('另一批.xlsx'), hits.index('asin产品列表4.xlsx'))

        by_name = self.client.get(reverse('batch_list'), {'q': 'asin产品列表4'})
        grid = by_name.content.decode().split('class="batch-grid"', 1)[1]
        self.assertIn('asin产品列表4.xlsx', grid)
        self.assertNotIn('另一批.xlsx', grid)

        today = timezone.localdate().isoformat()
        recent = self.client.get(reverse('batch_list'), {'q': 'B0SEARCH01', 'from': today})
        recent_hits = recent.content.decode().split('class="hit-list"', 1)[1]
        self.assertIn('另一批.xlsx', recent_hits)
        self.assertIn('1 次生成', recent_hits)
        self.assertNotIn('asin产品列表4.xlsx', recent_hits)


def _uploaded(payload, name='demo.xlsx'):
    from django.core.files.uploadedfile import SimpleUploadedFile
    return SimpleUploadedFile(
        name,
        payload,
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )


class DownloadPathTests(TestCase):
    def test_submit_attaches_the_reference_image(self):
        from studio.services import grsai

        captured = {}

        class Response:
            status_code = 200
            text = ''

            def json(self):
                return {'id': 'job-1', 'status': 'running'}

        def post(url, headers, json, timeout):
            captured['json'] = json
            return Response()

        with patch('studio.services.grsai.httpx.post', side_effect=post):
            with self.settings(GRSAI_API_KEY='test-key', GRSAI_MODEL='nano-banana-2'):
                remote_id, url = grsai.submit(
                    'a moon pillow',
                    model='nano-banana-2',
                    reference_url='https://example.com/moon.jpg',
                )
        self.assertEqual(remote_id, 'job-1')
        self.assertEqual(url, '')
        self.assertEqual(captured['json']['model'], 'nano-banana-2')
        self.assertEqual(captured['json']['images'], ['https://example.com/moon.jpg'])

        with patch('studio.services.grsai.httpx.post', side_effect=post):
            with self.settings(GRSAI_API_KEY='test-key'):
                grsai.submit('a moon pillow', model='gpt-image-2.5', reference_url='')
        self.assertEqual(captured['json']['model'], 'gpt-image-2.5')
        self.assertEqual(captured['json']['aspectRatio'], '1024x1024')
        self.assertNotIn('images', captured['json'])

    def test_extension_from_content_type(self):
        from studio.services.grsai import _extension
        self.assertEqual(_extension('image/png; charset=binary', 'https://cdn.example/a'), '.png')
        self.assertEqual(_extension('application/octet-stream', 'https://cdn.example/a.jpeg'), '.jpg')

    def test_parse_fenced_json(self):
        brief = _parse_json('```json\n{"appearance_en": "a blue mug"}\n```')
        self.assertEqual(brief['appearance_en'], 'a blue mug')

    def test_download_replaces_extension(self):
        from studio.services import grsai

        temp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(temp, ignore_errors=True))
        dest = temp / '1.jpg'

        class Response:
            headers = {'content-type': 'image/png'}

            def raise_for_status(self):
                return None

            def iter_bytes(self):
                yield b'png-bytes'

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        with patch('studio.services.grsai.httpx.stream', return_value=Response()):
            saved = grsai.download('https://cdn.example/file', dest)
        self.assertEqual(saved.suffix, '.png')
        self.assertEqual(saved.read_bytes(), b'png-bytes')
        self.assertFalse(dest.with_suffix('.png.part').exists())
