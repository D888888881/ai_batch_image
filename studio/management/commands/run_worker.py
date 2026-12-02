import logging
import signal
import threading

from django.core.management.base import BaseCommand

from studio.services.worker import run_loop


class Command(BaseCommand):
    help = '领取识图和生图任务。上传完成后另开这个进程，页面才会继续出图。'

    def handle(self, *args, **options):
        logger = logging.getLogger('studio')
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False

        stop = threading.Event()

        def request_stop(signum, frame):
            self.stdout.write('正在停止工人。未完成的任务会在租约到期后被重新领取。')
            stop.set()

        signal.signal(signal.SIGINT, request_stop)
        if hasattr(signal, 'SIGTERM'):
            try:
                signal.signal(signal.SIGTERM, request_stop)
            except (ValueError, OSError):
                pass
        run_loop(stop)
