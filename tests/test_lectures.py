"""Batch transcription: link lists, lecture names, duplicates, folder export, phantom lines, card wait."""
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from app import engine, lectures, memory, transcript_export
from tests.test_api import IsolatedApp

BBB = 'https://ders.example.edu.tr/playback/presentation/2.3/{}'
OLD_BBB = 'https://ders.example.edu.tr/playback/presentation/2.0/playback.html?meetingId={}'
METADATA = '''<?xml version="1.0"?><recording><start_time>1797628349928</start_time><end_time>1797630413394</end_time>
<meeting name="ISLAM_INANC_ESASLARI_(KITAPLARA_IMAN)"/><meta><instructoremail>hoca@example.edu.tr</instructoremail>
<meetingName>ISLAM_INANC_ESASLARI_(KITAPLARA_IMAN)</meetingName><name>İslam İnanç Esasları</name></meta>
<playback><duration>1560000</duration></playback></recording>'''


def segments(*texts, step=5.0):
    return [{'id': i, 'start': i * step, 'end': (i + 1) * step, 'text': text, 'words': [], 'uncertain': False}
            for i, text in enumerate(texts)]


class LinksTest(unittest.TestCase):
    def test_reads_plain_labelled_and_markdown_links_in_order(self):
        text = f'''# Dersler
1. Hafta: {OLD_BBB.format('a-1')}.
- [Bilgi ve Varlık]({OLD_BBB.format('b-2')})
{OLD_BBB.format('c-3')} {OLD_BBB.format('d-4')}
bağlantı yok, ftp://x.example/y
(bkz. https://tr.wikipedia.org/wiki/Akaid_(kelam))'''
        links = lectures.links_from_text(text)
        self.assertEqual([link['key'] for link in links[:4]], ['bbb:a-1', 'bbb:b-2', 'bbb:c-3', 'bbb:d-4'])
        self.assertEqual([link['label'] for link in links[:4]], ['1. Hafta', 'Bilgi ve Varlık', '', ''])
        self.assertTrue(links[4]['url'].endswith('/Akaid_(kelam)'))
        self.assertEqual(len(links), 5)

    def test_same_recording_has_one_key(self):
        portal = 'https://ubys.example.edu.tr/open?url=' + OLD_BBB.format('a-1').replace(':', '%3A').replace('/', '%2F')\
            .replace('?', '%3F').replace('=', '%3D')
        self.assertEqual(lectures.source_key(portal), lectures.source_key(OLD_BBB.format('a-1')))
        self.assertEqual(lectures.source_key('https://youtu.be/abc?si=1'),
                         lectures.source_key('https://www.youtube.com/watch?v=abc&t=5'))
        self.assertNotEqual(lectures.source_key(OLD_BBB.format('a-1')), lectures.source_key(OLD_BBB.format('a-2')))
        self.assertEqual(lectures.source_key('dosya:///etc/passwd'), '')

    def test_limit(self):
        text = '\n'.join(f'https://x.example/{i}.mp4' for i in range(lectures.MAX_LINKS + 5))
        self.assertEqual(len(lectures.links_from_text(text)), lectures.MAX_LINKS)

    def test_metadata_becomes_a_readable_name(self):
        info = lectures.describe_metadata(METADATA)
        self.assertRegex(info['title'], r'^İslam İnanç Esasları - Kitaplara İman - 1[89]\.12\.2026$')
        self.assertEqual(info['duration'], 1560)
        self.assertNotIn('hoca@', str(info))

    def test_names_typed_by_hand(self):
        def name(meeting, official=''):
            raw = METADATA.replace('ISLAM_INANC_ESASLARI_(KITAPLARA_IMAN)', meeting)
            return lectures.describe_metadata(raw if official else raw.replace('<name>İslam İnanç Esasları</name>', ''))
        old = [name('islam inanc esaslari (din kavrami)'), name('ISLAM_INANC_ESASLARI_(SIFATLAR_KONUSU..)'),
               name('ISLAM_INANC_ESASLARI_(IMAN-AMEL_ILISKISI'), name('ISLAM_INANC_ESASLARI_('),
               name('ISLAM_INANC_ESASLARI_(MELEK, SEYTAN )'), name('ISLAM_INANC_ESASLARI_(BILGI_VE_VARLIK)'),
               name('ISLAM_INANC_ESASLARI_(PEYGAMBERLERE_IMAN) )'), name('ISLAM_INANC_ESASLARI_(AKAID (KELAM))')]
        self.assertEqual([item['topic'] for item in old],
                         ['Din Kavrami', 'Sifatlar Konusu', 'İman-Amel İliskisi', '', 'Melek, Seytan', 'Bilgi ve Varlik',
                          'Peygamberlere İman', 'Akaid (Kelam)'])
        self.assertTrue(old[0]['title'].startswith('İslam İnanc Esaslari - Din Kavrami - '))
        lectures.unify_courses([*old, name('ISLAM_INANC_ESASLARI_(KITAPLARA_IMAN)', 'yes'), {}])
        self.assertTrue(all(item['title'].startswith('İslam İnanç Esasları - ') for item in old))

    def test_metadata_without_topic_or_broken(self):
        plain = METADATA.replace('ISLAM_INANC_ESASLARI_(KITAPLARA_IMAN)', 'ISLAM_INANC_ESASLARI')
        self.assertRegex(lectures.describe_metadata(plain)['title'], r'^İslam İnanç Esasları - \d\d\.12\.2026$')
        self.assertEqual(lectures.describe_metadata('<recording>'), {})
        self.assertEqual(lectures.describe_metadata('<!DOCTYPE x [<!ENTITY a "b">]><recording/>'), {})
        self.assertEqual(lectures.describe_metadata('<recording/>')['title'], '')


class ExportTest(unittest.TestCase):
    def test_markdown_paragraphs(self):
        job = {'title': 'Ders', 'segments': segments(*['Cümle.'] * 30)}
        text = transcript_export.render(job, 'md')
        self.assertTrue(text.startswith('# Ders\n\n**00:00** Cümle.'))
        self.assertIn('\n\n**01:00** ', text)
        self.assertEqual(text.count('Cümle.'), 30)

    def test_save_never_overwrites_and_never_repeats(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / 'yeni klasör'
            job = {'title': 'A/B: ders', 'segments': segments('bir')}
            first = transcript_export.save(job, folder, 'txt')
            self.assertEqual(first.parent, folder)
            self.assertEqual(transcript_export.save(job, folder, 'txt'), first)
            second = transcript_export.save({**job, 'segments': segments('iki')}, folder, 'txt')
            self.assertNotEqual(first, second)
            self.assertEqual(first.read_text(), 'bir\n')
            self.assertEqual(len(list(folder.iterdir())), 2)


class PhantomTest(unittest.TestCase):
    def test_signatures_are_dropped_speech_is_kept(self):
        def phantom(text, uncertain=False):
            return engine.is_phantom({'text': text, 'uncertain': uncertain})
        self.assertTrue(phantom('Altyazı M.K.'))
        self.assertTrue(phantom(' altyazı m.k '))
        self.assertTrue(phantom('İzlediğiniz için teşekkür ederim.', True))
        self.assertFalse(phantom('İzlediğiniz için teşekkür ederim.'))
        self.assertFalse(phantom('Bu derste altyazı m.k. nedir onu gördük.', True))
        self.assertFalse(phantom('Altyazı eklemek için ayarlara girin.', True))
        self.assertFalse(phantom('Evet.', True))
        self.assertFalse(phantom('Çeviri: anlamı başka dile aktarmak.'))
        self.assertTrue(phantom('Çeviri: Ad Soyad', True))


    def test_stuck_word_is_written_once_and_marked(self):
        def segment(text):
            return engine._segment(SimpleNamespace(id=1, start=0, end=5, text=text, words=[], avg_logprob=-0.2, no_speech_prob=0.0))
        stuck = segment(' dayanıklı kesim ' + 'yaratma ' * 10)
        self.assertEqual((stuck['text'], stuck['uncertain']), ('dayanıklı kesim yaratma […]', True))
        self.assertEqual(segment('yani bu ' * 6)['text'], 'yani bu […]')
        spoken = segment('Allah, Allah, Allah diye zikretti, çok çok güzel.')
        self.assertEqual((spoken['text'], spoken['uncertain']), ('Allah, Allah, Allah diye zikretti, çok çok güzel.', False))


class CardTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        with open(Path(self.temp.name) / 'model.bin', 'wb') as model:
            model.truncate(3 * 1024 ** 3)

    def wait(self, readings):
        messages, sleeps = [], []
        with patch.object(memory, 'card_bytes', side_effect=readings):
            result = memory.wait_for_card(self.temp.name, lambda **kw: messages.append(kw['message']),
                                          wait=20, sleep=sleeps.append)
        return result, messages, sleeps

    def test_waits_until_the_card_is_free(self):
        gb = 1024 ** 3
        result, messages, sleeps = self.wait([(gb, 6 * gb), (gb, 6 * gb), (5 * gb, 6 * gb)])
        self.assertTrue(result)
        self.assertEqual(len(sleeps), 2)
        self.assertIn('başka bir program', messages[0])

    def test_gives_up_and_does_not_wait_without_reason(self):
        gb = 1024 ** 3
        self.assertFalse(self.wait([(gb, 6 * gb)] * 10)[0])
        self.assertEqual(self.wait([None])[2], [])
        self.assertEqual(self.wait([(gb, 2 * gb)])[2], [])       # never fits: no point in waiting


class BatchApiTest(IsolatedApp):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.meta = patch.object(lectures, 'fetch_metadata', side_effect=lambda url: (
            lectures.describe_metadata(METADATA) if 'a-1' in url else {}))
        self.meta.start()
        self.addCleanup(self.meta.stop)

    def finish(self, id, *texts):
        self.store.update(id, status='completed', segments=segments(*texts), text='\n'.join(texts))

    async def test_preview_marks_repeats_and_known(self):
        done = (await self.client.post('/api/jobs/url', json={'url': OLD_BBB.format('b-2')})).json()
        self.finish(done['id'], 'merhaba')
        text = '\n'.join([OLD_BBB.format('a-1'), 'Eski: ' + OLD_BBB.format('b-2'), OLD_BBB.format('a-1')])
        items = (await self.client.post('/api/jobs/batch/preview', json={'text': text})).json()['items']
        self.assertIn('Kitaplara İman', items[0]['title'])
        self.assertIsNone(items[0]['same_as'])
        self.assertEqual((items[1]['title'], items[1]['existing']['id']), ('Eski', done['id']))
        self.assertEqual(items[2]['same_as'], 1)

    async def test_batch_queues_in_order_skips_and_saves(self):
        folder = Path(self.temp.name) / 'Ders' / 'Transkript'
        body = {'items': [{'url': OLD_BBB.format('a-1'), 'title': 'Hafta 1'}, {'url': OLD_BBB.format('a-1')},
                          {'url': OLD_BBB.format('b-2')}], 'folder': str(folder), 'format': 'md'}
        response = await self.client.post('/api/jobs/batch', json=body)
        self.assertEqual(response.status_code, 201, response.text)
        created = response.json()['created']
        self.assertEqual(len(created), 2)
        self.assertEqual(len(response.json()['skipped']), 1)
        self.assertEqual([self.store.queue.get_nowait() for _ in created], [job['id'] for job in created])
        self.assertNotIn('url', created[0])
        self.assertNotIn('source_key', created[0])
        # The site's own title replaces only a name the user did not give.
        for job in created:
            self.store.report(job['id'], {'title': 'Ders kaydı · webcams', 'progress': 5})
        self.assertEqual([self.store.get(job['id'])['title'] for job in created], ['Hafta 1', 'Ders kaydı · webcams'])
        self.finish(created[0]['id'], 'merhaba')
        self.store._export(created[0]['id'])
        self.assertEqual([p.name for p in folder.iterdir()], ['Hafta 1.md'])
        self.assertEqual(self.store.get(created[0]['id'])['export']['filename'], 'Hafta 1.md')
        again = (await self.client.post('/api/jobs/batch', json=body)).json()
        self.assertEqual(again['created'], [])
        repeat = (await self.client.post('/api/jobs/batch', json={**body, 'repeat': True})).json()
        self.assertEqual(len(repeat['created']), 2)

    async def test_batch_rejects_bad_input_without_queueing(self):
        good = {'url': OLD_BBB.format('a-1')}
        for body in ({'items': [good, {'url': 'file:///etc/passwd'}]}, {'items': []},
                     {'items': [good], 'folder': 'goreli/klasor'}, {'items': [good], 'folder': '/tmp', 'format': 'exe'},
                     {'items': [good], 'options': {'action': 'download'}}):
            self.assertEqual((await self.client.post('/api/jobs/batch', json=body)).status_code, 422, body)
        self.assertEqual((await self.client.get('/api/jobs')).json(), [])

    async def test_unwritable_folder_keeps_the_transcript(self):
        blocker = Path(self.temp.name) / 'dosya'
        blocker.write_text('x')
        job = self.store.create('Ders', 'url', {'language': 'tr'}, export={'folder': str(blocker / 'alt'), 'format': 'txt'})
        self.finish(job['id'], 'merhaba')
        self.store._export(job['id'])
        stored = self.store.get(job['id'])
        self.assertEqual(stored['status'], 'completed')
        self.assertTrue(stored['export']['error'])

    async def test_rename_during_work_survives(self):
        job = (await self.client.post('/api/jobs/url', json={'url': OLD_BBB.format('c-3')})).json()
        await self.client.patch(f"/api/jobs/{job['id']}", json={'title': 'Benim adım'})
        self.store.report(job['id'], {'title': 'webcams'})
        self.assertEqual(self.store.get(job['id'])['title'], 'Benim adım')

    async def test_export_many(self):
        ids = []
        for name in ('Bir', 'İki', 'Bekleyen'):
            job = self.store.create(name, 'file', {'language': 'tr'})
            ids.append(job['id'])
            if name != 'Bekleyen':
                self.finish(job['id'], name)
        folder = Path(self.temp.name) / 'aktar'
        result = (await self.client.post('/api/jobs/export', json={'ids': ids + ['yok'], 'folder': str(folder)})).json()
        self.assertEqual((sorted(result['saved']), result['skipped']), (['Bir.txt', 'İki.txt'], 2))
        self.assertEqual((folder / 'İki.txt').read_text(), 'İki\n')
        md = await self.client.get(f'/api/jobs/{ids[0]}/export?format=md')
        self.assertTrue(md.text.startswith('# Bir'))


if __name__ == '__main__':
    unittest.main()
