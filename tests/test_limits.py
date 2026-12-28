"""YouTube limits during a long list: nothing may end as failed, whatever is refused and when."""
import asyncio
import http.server
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from app.downloads import captions, fast_media, manager as manager_module, ytinfo
from app.downloads.cooldown import Cooldown, Rhythm
from app.downloads.manager import DownloadManager
from app.downloads.segmented import DownloadFailed, SourceBusy
from app.settings import SettingsStore
from tests.test_bulk import video

JSON3 = json.dumps({'events': [{'tStartMs': 0, 'dDurationMs': 1500, 'segs': [{'utf8': 'merhaba'}]}]})
TRANSCRIPT = {'kind': 'transcript', 'subtitles': True, 'whisper_fallback': False}
QUICK = (0.15, 0.3, 0.4)


class CooldownTests(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        self.pause = Cooldown('deneme', (60, 180), clock=lambda: self.now)

    def test_grows_once_per_round_and_ends_with_an_answer(self):
        self.assertEqual((self.pause.refused(), self.pause.refused()), (60, 60))
        self.now += 61
        self.assertEqual((self.pause.left(), self.pause.active), (0, True))
        self.assertEqual(self.pause.refused(), 180)
        self.now += 181
        self.assertEqual(self.pause.refused(), 180, 'the last step repeats')
        self.pause.answered()
        self.assertEqual((self.pause.left(), self.pause.active), (0, False))

    def test_survives_a_restart_but_not_a_day_or_a_broken_file(self):
        with tempfile.TemporaryDirectory() as folder:
            self.pause.remember_in(Path(folder))
            self.pause.refused()

            def again():
                other = Cooldown('deneme', (60, 180), clock=lambda: self.now)
                other.remember_in(Path(folder))
                return other.left(), other.streak
            self.assertEqual(again(), (60, 1))
            self.now -= 100_000
            self.assertLessEqual(again()[0], 180, 'a clock set back does not lock it')
            self.now += 200_000
            self.assertEqual(again(), (0, 0))
            next(Path(folder).glob('cooldown-*.json')).write_text('{')
            self.assertEqual(again(), (0, 0))


class RhythmTests(unittest.TestCase):
    @staticmethod
    def play(rhythm, videos=200, burst=18, refill=1 / 6):
        """A server that allows ``burst`` captions and then ``refill`` per second: (refusals, seconds)."""
        now, tokens, stamp, refusals = 0.0, float(burst), 0.0, 0
        pause = Cooldown('x', (60, 180, 600, 1200, 1800), clock=lambda: now)
        done = 0
        while done < videos:
            now += pause.left()
            tokens, stamp = min(burst, tokens + (now - stamp) * refill), now
            if tokens >= 1:
                tokens -= 1
                done += 1
                pause.answered()
                rhythm.answered()
            else:
                refusals += 1
                pause.refused()
                rhythm.refused()
            now += rhythm.gap
        return refusals, now

    def test_a_long_list_settles_below_the_limit(self):
        fixed = Rhythm('sabit', 1.5, 1.5)
        adaptive = Rhythm('uyan', 1.5, 20.0)
        before, after = self.play(fixed), self.play(adaptive)
        self.assertGreater(before[0], 10)
        self.assertLessEqual(after[0], 5, (before, after))
        self.assertLess(after[1], before[1] * 1.15, 'fewer refusals do not cost much time')

    def test_no_limit_no_waiting_and_a_restart_remembers(self):
        with tempfile.TemporaryDirectory() as folder:
            now = [1000.0]
            rhythm = Rhythm('r', 1.5, 20.0, clock=lambda: now[0])
            rhythm.remember_in(Path(folder))
            for _ in range(50):
                rhythm.answered()
            self.assertEqual(rhythm.gap, 1.5)
            for _ in range(9):
                rhythm.refused()
            self.assertEqual(rhythm.gap, 20.0)
            again = Rhythm('r', 1.5, 20.0, clock=lambda: now[0])
            again.remember_in(Path(folder))
            self.assertEqual(again.gap, 20.0)
            now[0] += 25 * 3600
            again.remember_in(Path(folder))
            self.assertEqual(again.gap, 1.5, 'yesterday says nothing')


class TrackTests(unittest.TestCase):
    def test_spoken_language_before_machine_translation(self):
        def entry(url):
            return [{'ext': 'json3', 'url': url}]
        info = {'automatic_captions': {'tr': entry('https://y/t?lang=de&tlang=tr'), 'de': entry('https://y/t?lang=de')}}
        self.assertEqual(captions.choose_track(info).language, 'de')
        del info['automatic_captions']['de']
        self.assertEqual(captions.choose_track(info).language, 'tr', 'better than nothing')

    def test_saved_track_expires(self):
        saved = captions.saved_track(captions.Track('tr', 'https://y/t', 'json3', True), 'Ad')
        self.assertEqual(captions.usable_track(saved).language, 'tr')
        self.assertIsNone(captions.usable_track({**saved, 'at': time.time() - captions.TRACK_LIFE - 1}))
        self.assertIsNone(captions.usable_track(None))


class FakeYouTube:
    """A real HTTP caption server and a page reader that refuse like YouTube does."""

    def __init__(self):
        self.captions = self.pages = self.refused = self.dropped = 0
        self.busy_until = 0.0
        self.count = {}
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                outer.captions += 1
                number = outer.captions
                if number % 11 == 0:                       # the connection breaks
                    outer.dropped += 1
                    self.connection.close()
                    return
                if time.time() < outer.busy_until or number % 9 == 0:
                    if time.time() >= outer.busy_until:
                        outer.busy_until = time.time() + 0.35
                    outer.refused += 1
                    self.send_response(429)
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return
                body = JSON3.encode()
                self.send_response(200)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass
        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.handle_error = lambda *args: None
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def read_page(self, config, url, reuse):
        self.pages += 1
        id = parse_qs(urlsplit(url).query)['v'][0]
        self.count[id] = self.count.get(id, 0) + 1
        if self.pages in (13, 14, 40):
            raise RuntimeError("ERROR: [youtube] Sign in to confirm you're not a bot")
        if self.pages in (25, 50):
            raise RuntimeError('HTTP Error 429: Too Many Requests')
        address = f'http://127.0.0.1:{self.server.server_port}/c?v={id}'
        return {'id': id, 'title': f'Video {id}', 'language': 'tr', 'formats': [{'url': 'x'}],
                'automatic_captions': {'tr': [{'ext': 'json3', 'url': address}]}}

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class LongListTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.youtube = FakeYouTube()
        self.addCleanup(self.youtube.close)
        ytinfo.clear()
        self.addCleanup(ytinfo.clear)
        self.addCleanup(captions.cooldown.remember_in, None)
        self.addCleanup(captions.rhythm.remember_in, None)
        self.addCleanup(ytinfo.bot.remember_in, None)
        self.addCleanup(ytinfo.pages.remember_in, None)
        for target, name, value in (
                (captions.rhythm, 'shortest', 0.005), (captions.rhythm, 'longest', 0.05), (captions.rhythm, 'gap', 0.005), (captions, 'DROP_RETRIES', (0.01, 0.02)), (captions, '_next_at', 0.0), (captions.cooldown, 'steps', QUICK),
                (ytinfo.bot, 'steps', QUICK), (ytinfo.pages, 'steps', QUICK)):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for patcher in (patch.object(ytinfo, '_read_page', side_effect=self.youtube.read_page),
                        patch('app.network.route_for', return_value=(None, None)), patch('app.network.report_failure')):
            patcher.start()
            self.addCleanup(patcher.stop)

    def manager(self, transcriber=None, pending=lambda: 0):
        settings = SettingsStore(self.root / 'settings.json')
        settings.update({'download': {'youtube_auto_pace': False, 'max_concurrent': 3}})
        manager = DownloadManager(self.root / 'downloads', settings, lambda: self.root / 'out',
                                  network_watch_interval=0.1, notifier=lambda *a: None, scanner=lambda p: {},
                                  scanner_available=lambda: False, transcriber=transcriber, transcriber_pending=pending)
        manager._seconds_since = lambda stamp: 1e9           # do not wait a minute after a dropped connection
        manager.start()
        return manager

    def fill(self, manager, count, media=TRANSCRIPT):
        for index in range(count):
            manager.create(url=f'https://www.youtube.com/watch?v={index:011d}', mode='media', media=dict(media),
                           group={'id': 'liste', 'title': 'Liste', 'index': index + 1, 'total': count})

    @staticmethod
    def states(manager):
        return [record['status'] for record in manager.list()]

    def wait(self, check, seconds=40.0):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if check():
                return True
            time.sleep(0.05)
        return False

    def test_sixty_transcripts_finish_through_limits_checks_and_a_restart(self):
        manager = self.manager()
        self.fill(manager, 60)
        self.assertTrue(self.wait(lambda: self.states(manager).count('completed') >= 20))
        manager.shutdown()
        manager = self.manager()                           # same folder: the program was opened again
        self.addCleanup(manager.shutdown)
        done = self.wait(lambda: self.states(manager).count('completed') == 60)
        self.assertTrue(done, (self.states(manager), [r['error'] for r in manager.list() if r['error']]))
        youtube = self.youtube
        self.assertTrue(youtube.refused and youtube.dropped, 'the test really refused something')
        self.assertEqual(len(list((self.root / 'out').rglob('*.txt'))), 60)
        self.assertLess(youtube.pages, 60 + 20, 'a refused caption does not read the page again')
        self.assertLess(youtube.refused, 25, 'nobody hammers a server that said no')

    def test_waiting_is_explained_and_asks_nobody(self):
        manager = self.manager()
        self.addCleanup(manager.shutdown)
        with patch.object(captions.cooldown, 'steps', (300.0,)):
            captions.cooldown.refused()
            self.fill(manager, 5)
            time.sleep(0.8)
            self.assertEqual({r['waiting_for'] for r in manager.list()}, {'limit'})
            status = manager.youtube_status()
            self.assertEqual((status['reason'], status['waiting']), ('limit', 5))
            self.assertGreater(status['wait_seconds'], 200)
            self.assertEqual(self.youtube.pages + self.youtube.captions, 0)
            manager.youtube_retry()
            self.assertTrue(self.wait(lambda: self.states(manager).count('completed') == 5))

    def test_speech_to_text_takes_over_when_captions_stay_refused(self):
        sent = []

        def fast(url, page, media, *args, track=None, on_info=None, **kwargs):
            if media['kind'] == 'transcript':
                raise SourceBusy('sınır', 'captions')
            return fast_media.FastResult(path=self.root / 'ses.m4a', title='Ses', info={})
        manager = self.manager(lambda path, title, folder='': sent.append(title) or 'is-1')
        self.addCleanup(manager.shutdown)
        with patch.object(captions.cooldown, 'steps', (300.0,)), patch.object(fast_media, 'run_fast_media', side_effect=fast):
            for _ in range(manager_module.WHISPER_AFTER):
                captions.cooldown.try_now()
                captions.cooldown.refused()
            self.fill(manager, 4, {**TRANSCRIPT, 'whisper_fallback': True})
            self.assertTrue(self.wait(lambda: self.states(manager).count('completed') == 4, 8))
        self.assertEqual(len(sent), 4)
        self.assertIn('sınırladı', manager.list()[0]['message'])

    def test_pause_and_shutdown_do_not_wait_for_the_caption_rhythm(self):
        manager = self.manager()
        self.addCleanup(manager.shutdown)
        with patch.object(captions, '_next_at', time.monotonic() + 30):
            self.fill(manager, 4)
            self.assertTrue(self.wait(lambda: self.youtube.pages == 4, 5))
            time.sleep(0.2)
            first = manager.list()[-1]['id']
            manager.pause(first)
            self.assertTrue(self.wait(lambda: first not in manager.tasks, 1.5), 'its place is free at once')
            started = time.monotonic()
            manager.shutdown()
            self.assertLess(time.monotonic() - started, 3)
        self.assertEqual(self.youtube.captions, 0, 'nobody asked')

    def test_retrying_by_hand_starts_counting_again(self):
        manager = self.manager()
        self.addCleanup(manager.shutdown)
        self.fill(manager, 1)
        self.assertTrue(self.wait(lambda: self.states(manager) == ['completed']))
        id = manager.list()[0]['id']
        manager._update(id, status='failed', error='sınırladı', bot_waits=manager_module.MAX_BOT_WAITS)
        with patch.object(captions.cooldown, 'steps', (300.0,)):
            captions.cooldown.refused()
            manager.retry_failed()
            self.assertEqual(manager.records[id]['bot_waits'], 0)

    def refused_list(self, setting):
        """A list without the "Whisper" tick while YouTube refuses every caption."""
        self.youtube.busy_until = time.time() + 1000
        jobs, most = [], []

        def transcribe(path, title, folder='', language=''):
            jobs.append((title, folder))
            most.append(len(jobs) - transcribe.done)
            return f'is-{len(jobs)}'
        transcribe.done = 0

        def fast(url, page, media, *args, **kwargs):
            if media['kind'] == 'audio':
                (self.root / 'ses.m4a').write_bytes(b'x')
                return fast_media.FastResult(path=self.root / 'ses.m4a', title='Ses', info={})
            return real(url, page, media, *args, **kwargs)
        real = fast_media.run_fast_media
        patcher = patch.object(fast_media, 'run_fast_media', side_effect=fast)
        patcher.start()
        self.addCleanup(patcher.stop)
        manager = self.manager(transcribe, lambda: len(jobs) - transcribe.done)
        self.addCleanup(manager.shutdown)
        manager.settings.update({'download': {'whisper_fallback': setting}})
        for index in range(12):
            manager.create(url=f'https://www.youtube.com/watch?v={index:011d}', mode='media', media=dict(TRANSCRIPT),
                           name_prefix=f'{index + 1:03d} - ', target_dir=str(self.root / 'liste'),
                           group={'id': 'liste', 'title': 'Liste', 'index': index + 1, 'total': 12})
        return manager, jobs, most, transcribe

    def test_a_list_uses_speech_to_text_a_few_at_a_time_and_captions_again_when_they_are_back(self):
        manager, jobs, most, transcribe = self.refused_list(True)
        self.assertTrue(self.wait(lambda: len(jobs) >= 2, 10))
        time.sleep(0.6)
        waiting = self.states(manager).count('queued')
        self.assertGreaterEqual(waiting, 6, 'the rest waits for captions instead of filling the queue')
        transcribe.done = len(jobs)                        # speech-to-text finished those
        self.assertTrue(self.wait(lambda: len(jobs) >= 4, 10), 'then the next ones')
        self.youtube.busy_until = 0.0
        self.assertTrue(self.wait(lambda: self.states(manager).count('completed') == 12, 20), self.states(manager))
        self.assertLess(len(jobs), 12, 'captions took over again')
        self.assertLessEqual(max(most), 5)
        title, folder = jobs[0]
        self.assertRegex(title, r'^0\d\d - Ses$')
        self.assertEqual(folder, str(self.root / 'liste'))

    def test_a_list_only_waits_when_speech_to_text_is_switched_off(self):
        manager, jobs, _, _ = self.refused_list(False)
        self.assertTrue(self.wait(lambda: captions.cooldown.streak > manager_module.WHISPER_AFTER, 10))
        time.sleep(0.3)
        self.assertEqual(jobs, [])
        self.assertEqual(set(self.states(manager)) - {'probing', 'downloading'}, {'queued'})

    def test_a_reason_for_waiting_may_change_while_it_is_told(self):
        answers = iter([5, 0] * 50)
        manager = self.manager(lambda *a, **k: 'is', lambda: next(answers))
        self.addCleanup(manager.shutdown)
        with patch.object(captions.cooldown, 'steps', (300.0,)), patch.object(manager, '_youtube_ready', return_value=False):
            for _ in range(manager_module.WHISPER_AFTER):
                captions.cooldown.try_now()
                captions.cooldown.refused()
            self.fill(manager, 1)
            for _ in range(10):
                manager.list()

    def test_the_speech_to_text_job_saves_its_text_into_the_folder(self):
        from app.main import make_transcriber
        from app.store import Store
        store = Store(self.root / 'jobs')
        settings = SettingsStore(self.root / 'ayar.json')
        (self.root / 'ses.m4a').write_bytes(b'x')
        id = make_transcriber(store, settings)(self.root / 'ses.m4a', '001 - Ders', str(self.root / 'liste'))
        self.assertEqual(store.pending(), 1)
        self.assertEqual(store.get(id)['options']['language'], 'tr')
        for language, wanted in (('tr-TR', 'tr'), ('en', 'auto'), ('', 'tr')):
            other = make_transcriber(store, settings)(self.root / 'ses.m4a', 'x', language=language)
            self.assertEqual(store.get(other)['options']['language'], wanted)
            store.update(other, status='cancelled')
        store.update(id, status='completed', segments=[{'start': 0, 'end': 1, 'text': 'merhaba'}])
        store._export(id)
        self.assertEqual((self.root / 'liste' / '001 - Ders.txt').read_text(encoding='utf-8'), 'merhaba\n')
        self.assertEqual(store.pending(), 0)

    def test_a_connection_that_breaks_once_is_not_reported(self):
        self.youtube.captions = 10                          # the next one is number 11: dropped
        address = f'http://127.0.0.1:{self.youtube.server.server_port}/c'
        self.assertIn('merhaba', captions.fetch(captions.Track('tr', address, 'json3', True), 5.0))
        self.assertEqual(self.youtube.dropped, 1)

    def test_a_broken_connection_is_a_network_failure(self):
        with self.assertRaises(DownloadFailed) as caught:
            captions.fetch(captions.Track('tr', 'http://127.0.0.1:9/c', 'json3', True), 1.0)
        self.assertTrue(caught.exception.network)

    def test_failed_captions_of_older_versions_come_back(self):
        manager = self.manager()
        self.addCleanup(manager.shutdown)
        self.fill(manager, 1)
        self.assertTrue(self.wait(lambda: self.states(manager) == ['completed']))
        id = manager.list()[0]['id']
        manager._update(id, status='failed', error='Kaynak altyazı isteklerini geçici olarak sınırladı; …')
        self.assertEqual(manager.youtube_status()['failed'], 1)
        manager.youtube_retry()
        self.assertTrue(self.wait(lambda: self.states(manager) == ['completed']))


if __name__ == '__main__':
    unittest.main()
