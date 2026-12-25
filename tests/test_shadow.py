import os
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from scripts.utils import reporting, shadow
from scripts.utils.classes import Detection, ParseFileName
from tests.helpers import Settings


def rows(folder, sql):
    con = sqlite3.connect(os.path.join(folder, 'Shadow', 'compare.db'))
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


class ShadowCase(unittest.TestCase):

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.conf = Settings.with_defaults()
        self.conf.update({'EXTRACTED': os.path.join(self.folder.name, 'Extracted'), 'AUDIOFMT': 'mp3',
                          'RECORDING_LENGTH': 15, 'RAW_SPECTROGRAM': 0,
                          'SHADOW_MODEL': 'BirdNET_GLOBAL_12K_V3.0_Model_FP16'})
        self.file = ParseFileName(os.path.join(self.folder.name, '2024-02-24-birdnet-16:19:37.wav'))
        for target, value in (('scripts.utils.shadow.get_settings', self.conf),
                              ('scripts.utils.reporting.get_settings', self.conf),
                              ('scripts.utils.shadow.get_language', {'Pica pica': 'Ekster'}),
                              ('scripts.utils.shadow.load_global_model', 'main model'),
                              ('scripts.utils.shadow.get_model', 'shadow model')):
            patcher = patch(target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for name, value in (('_model', None), ('_failed', False), ('_clip_bytes', None)):
            patcher = patch.object(shadow, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def fake_extract(self, in_file, out_file, start, stop):
        with open(out_file, 'wb') as f:
            f.write(b'audio')


class TestRecord(ShadowCase):

    def test_off_without_a_shadow_model(self):
        self.conf['SHADOW_MODEL'] = ''
        with patch('scripts.utils.shadow.candidates') as candidates:
            shadow.record(self.file, [])
        candidates.assert_not_called()
        self.assertFalse(os.path.exists(os.path.join(self.folder.name, 'Shadow')))

    def test_off_when_it_is_the_station_model(self):
        self.conf['SHADOW_MODEL'] = self.conf['MODEL']
        with patch('scripts.utils.shadow.candidates') as candidates:
            shadow.record(self.file, [])
        candidates.assert_not_called()

    def test_stores_both_models_and_keeps_clips_the_station_does_not(self):
        found = {'main model': [(3.0, 6.0, 'Pica pica', 0.91), (9.0, 12.0, 'Pica pica', 0.3)],
                 'shadow model': [(3.0, 6.0, 'Pica pica', 0.88), (6.0, 9.0, 'Turdus merula', 0.62),
                                  (9.0, 12.0, 'Pica pica', 0.4)]}
        station = Detection(self.file.file_date, 3.0, 6.0, 'Pica pica', 'Ekster', 0.91)
        with patch('scripts.utils.shadow.candidates', side_effect=lambda file, model, conf: found[model]), \
                patch('scripts.utils.shadow.extract_safe', side_effect=self.fake_extract):
            shadow.record(self.file, [station])

        stored = rows(self.folder.name, 'SELECT model, start, sci_name, com_name, confidence, date, time '
                                        'FROM candidates ORDER BY model, start')
        self.assertEqual(stored, [
            ('main', 3.0, 'Pica pica', 'Ekster', 0.91, '2024-02-24', '16:19:40'),
            ('main', 9.0, 'Pica pica', 'Ekster', 0.3, '2024-02-24', '16:19:46'),
            ('shadow', 3.0, 'Pica pica', 'Ekster', 0.88, '2024-02-24', '16:19:40'),
            ('shadow', 6.0, 'Turdus merula', 'Turdus merula', 0.62, '2024-02-24', '16:19:43'),
            ('shadow', 9.0, 'Pica pica', 'Ekster', 0.4, '2024-02-24', '16:19:46')])
        # The station's own clip for its detection, a new one for what only the shadow model found,
        # and none for the window where neither model was confident.
        self.assertEqual(rows(self.folder.name, 'SELECT start, clip FROM clips ORDER BY start'), [
            (3.0, 'By_Date/2024-02-24/Ekster/Ekster-91-2024-02-24-birdnet-16:19:40.mp3'),
            (6.0, 'Shadow/2024-02-24/2024-02-24-birdnet-16:19:37-6.mp3')])
        self.assertTrue(os.path.isfile(os.path.join(
            self.folder.name, 'Shadow', 'clips', '2024-02-24', '2024-02-24-birdnet-16:19:37-6.mp3')))
        self.assertEqual(rows(self.folder.name, 'SELECT recording, main_model, shadow_model FROM recordings'), [
            ('2024-02-24-birdnet-16:19:37.wav', 'BirdNET_GLOBAL_6K_V2.4_Model_FP16',
             'BirdNET_GLOBAL_12K_V3.0_Model_FP16')])

    def test_a_recording_seen_twice_is_stored_once(self):
        with patch('scripts.utils.shadow.candidates', return_value=[(3.0, 6.0, 'Pica pica', 0.4)]):
            shadow.record(self.file, [])
            shadow.record(self.file, [])
        self.assertEqual(rows(self.folder.name, 'SELECT count(*) FROM candidates'), [(2,)])

    def test_no_new_clips_once_the_folder_is_full(self):
        with patch('scripts.utils.shadow.candidates', return_value=[(3.0, 6.0, 'Pica pica', 0.9)]), \
                patch('scripts.utils.shadow.extract_safe', side_effect=self.fake_extract) as extract, \
                patch.object(shadow, '_clip_bytes', shadow.MAX_CLIPS_MB * 1024 * 1024 + 1):
            shadow.record(self.file, [])
        extract.assert_not_called()
        self.assertEqual(rows(self.folder.name, 'SELECT count(*) FROM clips'), [(0,)])

    def test_a_model_that_cannot_load_is_tried_once(self):
        with patch('scripts.utils.shadow.get_model', side_effect=OSError('no model file')) as get_model:
            shadow.record(self.file, [])
            shadow.record(self.file, [])
        self.assertEqual(get_model.call_count, 1)

    def test_a_failure_never_reaches_the_station(self):
        with patch('scripts.utils.shadow.candidates', side_effect=RuntimeError('broken')):
            shadow.record(self.file, [])


class TestStationClip(ShadowCase):

    def test_matches_where_the_station_saves_it(self):
        detection = Detection(self.file.file_date, 3.0, 6.0, 'Pica pica', "Ekster's vogel", 0.912)
        with patch('scripts.utils.reporting.extract_safe'), patch('scripts.utils.reporting.spectrogram'):
            saved = reporting.extract_detection(self.file, detection)
        self.assertEqual(os.path.join(self.conf['EXTRACTED'], shadow.station_clip(self.file, detection, self.conf)),
                         saved)


class TestCandidates(ShadowCase):

    def run_candidates(self, lists=None, expected=()):
        raw = {'0.0;3.0': [('Pica pica', 0.9), ('Turdus merula', 0.5), ('Parus major', 0.2)],
               '3.0;6.0': [('Human_Human', 0.0)]}
        lists = lists or {}
        with patch('scripts.utils.shadow.readAudioData', return_value=[]), \
                patch('scripts.utils.shadow.analyzeAudioData', return_value=(raw, list(expected))), \
                patch('scripts.utils.shadow.loadCustomSpeciesList',
                      side_effect=lambda path: lists.get(os.path.basename(path).split('_')[0], [])):
            return [(start, name) for start, _, name, _ in shadow.candidates(self.file, Mock(), self.conf)]

    def test_low_scores_are_dropped(self):
        self.assertEqual(self.run_candidates(), [(0.0, 'Pica pica'), (0.0, 'Turdus merula')])

    def test_the_stations_species_rules_apply(self):
        self.assertEqual(self.run_candidates({'exclude': ['Pica pica']}), [(0.0, 'Turdus merula')])
        self.assertEqual(self.run_candidates({'include': ['Pica pica']}), [(0.0, 'Pica pica')])
        self.assertEqual(self.run_candidates(expected=['Turdus merula']), [(0.0, 'Turdus merula')])
        self.assertEqual(self.run_candidates({'whitelist': ['Pica pica']}, expected=['Turdus merula']),
                         [(0.0, 'Pica pica'), (0.0, 'Turdus merula')])


if __name__ == '__main__':
    unittest.main()
