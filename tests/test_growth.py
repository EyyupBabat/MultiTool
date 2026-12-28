"""Adaptive connections: more only while they help, taken back when they do not."""
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from app.downloads import segmented
from app.downloads.manager import DownloadManager
from app.downloads.segmented import GROW_EVERY, SegmentedDownloader, _Growth
from app.settings import SettingsStore
from tests.http_fixture import FileServer

MB = 1024 * 1024


def simulate(speed_of, count=8, most=24, seconds=60):
    """Final number of connections when ``speed_of(connections)`` bytes/s arrive."""
    growth, done, now = _Growth(count, most), 0.0, 0.0
    running = count
    while now < seconds:
        running += growth.decide(now, int(done), 10 ** 12)
        done += speed_of(running) * 0.5
        now += 0.5
    return running, growth.best


class GrowthTests(unittest.TestCase):
    def test_a_server_that_limits_each_connection_gets_more(self):
        self.assertEqual(simulate(lambda n: n * MB), (24, 24))

    def test_a_full_line_goes_back_to_the_start(self):
        self.assertEqual(simulate(lambda n: 3 * MB), (8, 8))
        noise = iter([1.0, 1.1, 0.95, 1.12, 1.05, 0.9] * 100)
        self.assertEqual(simulate(lambda n: 3 * MB * next(noise)), (8, 8), 'a wavering line is no gain')

    def test_stops_where_the_gain_ends(self):
        self.assertEqual(simulate(lambda n: min(n, 13) * MB), (12, 12))

    def test_speed_limit_short_rest_and_silence_never_grow(self):
        growth = _Growth(8, 24)
        for second in range(30):
            self.assertEqual(growth.decide(second * 1.0, second * MB, 10 ** 12, blocked=True), 0)
        growth = _Growth(8, 24)
        self.assertEqual([growth.decide(t * GROW_EVERY, t * 9 * MB, 5 * MB) for t in range(6)], [0] * 6)
        self.assertEqual([_Growth(8, 24).decide(t * GROW_EVERY, 0, 10 ** 9) for t in range(6)], [0] * 6)


class ManagerGrowthTests(unittest.TestCase):
    def test_a_real_download_grows_and_the_host_is_remembered(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        settings = SettingsStore(Path(temp.name) / 'settings.json')
        with FileServer(bytes(24 * MB), delay=0.01) as server, patch.object(segmented, 'GROW_EVERY', 0.3), \
                patch.object(segmented, 'GROW_WARMUP', 0.05), patch.object(segmented, 'GROW_LEFT', 0.3):
            manager = DownloadManager(Path(temp.name) / 'd', settings, lambda: Path(temp.name) / 'out',
                                      notifier=lambda *a: None, scanner=lambda p: {}, scanner_available=lambda: False)
            manager.start()
            self.addCleanup(manager.shutdown)
            most = {}
            for name, wanted in (('otomatik', None), ('sabit', 4)):
                id = manager.create(url=f'{server.url}?{name}', mode='file', connections=wanted)['id']
                deadline = time.monotonic() + 60
                while manager.get(id)['status'] != 'completed' and time.monotonic() < deadline:
                    most[name] = max(most.get(name, 0), manager.get(id)['active_connections'])
                    time.sleep(0.02)
                self.assertEqual(manager.get(id)['status'], 'completed')
            learned = manager.fastest['127.0.0.1']
            self.assertGreater(learned, 8)
            server.payload = bytes(3 * MB)       # over before anything can be measured
            for name in ('kisa1', 'kisa2'):
                id = manager.create(url=f'{server.url}?{name}', mode='file')['id']
                deadline = time.monotonic() + 60
                while manager.get(id)['status'] != 'completed' and time.monotonic() < deadline:
                    time.sleep(0.02)
            self.assertEqual(manager.fastest['127.0.0.1'], learned, 'a short file proves nothing')
        self.assertGreater(most['otomatik'], 8)
        self.assertEqual(most['sabit'], 4, 'a number chosen by the user stays')


class EngineGrowthTests(unittest.TestCase):
    def run_engine(self, server, folder, **options):
        engine = SegmentedDownloader(server.url, Path(folder) / 'f.mtpart', Path(folder) / 'f.mtstate',
                                     route_for=lambda url: (None, None), report_failure=lambda route: None, **options)
        started = time.monotonic()
        engine.run()
        return engine, time.monotonic() - started, (Path(folder) / 'f.mtpart').read_bytes()

    def test_faster_on_a_capped_server_and_byte_exact(self):
        payload = bytes(range(256)) * (24 * 4096)               # 24 MB, about 1.6 MB/s per connection
        with FileServer(payload, chunk=16 * 1024, delay=0.01) as server, tempfile.TemporaryDirectory() as a, \
                tempfile.TemporaryDirectory() as b, patch.object(segmented, 'GROW_EVERY', 0.3), \
                patch.object(segmented, 'GROW_WARMUP', 0.05), \
                patch.object(segmented, 'GROW_LEFT', 0.3):
            fixed = self.run_engine(server, a, connections=4)
            grown = self.run_engine(server, b, connections=4, max_connections=16)
        self.assertEqual(fixed[2], payload)
        self.assertEqual(grown[2], payload)
        self.assertEqual(fixed[0].best_connections, 4)
        self.assertGreater(grown[0].best_connections, 4)
        self.assertLess(grown[1], fixed[1] * 0.8)

    def test_a_server_that_refuses_more_connections_never_breaks_the_download(self):
        payload = bytes(range(256)) * (20 * 4096)   # still worth splitting when a slow machine measures late
        for status in (403, 503, 429, 200, 0):
            with self.subTest(status=status), FileServer(payload, delay=0.01) as server, \
                    tempfile.TemporaryDirectory() as folder, patch.object(segmented, 'GROW_EVERY', 0.3), \
                    patch.object(segmented, 'GROW_WARMUP', 0.05), patch.object(segmented, 'GROW_LEFT', 0.3):
                server.most_open, server.over_status = 6, status
                engine, seconds, data = self.run_engine(server, folder, connections=4, max_connections=16)
                self.assertTrue(data == payload)
                self.assertGreater(server.refused, 0)
                self.assertLess(server.refused, 30, 'refused connections do not keep knocking')
                self.assertLess(seconds, 20)

    def test_a_remembered_number_may_be_refused_too(self):
        # Another download from the same site already uses some of the allowed connections.
        payload = bytes(range(256)) * (8 * 4096)
        with FileServer(payload, delay=0.01) as server, tempfile.TemporaryDirectory() as folder:
            server.most_open = 5
            _, _, data = self.run_engine(server, folder, connections=12, max_connections=24, sure_connections=4)
        self.assertTrue(data == payload)


if __name__ == '__main__':
    unittest.main()
