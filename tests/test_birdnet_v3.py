import os
import unittest
from unittest.mock import patch

from scripts.utils.helpers import MODEL_PATH, get_model_labels
from tests.helpers import TESTDATA, Settings

V2_4 = 'BirdNET_GLOBAL_6K_V2.4_Model_FP16'
V3 = 'BirdNET_GLOBAL_12K_V3.0_Model_FP16'


def classes():
    with open(os.path.join(MODEL_PATH, f'{V3}_Classes.txt')) as f:
        return [line.strip() for line in f]


class TestClassMap(unittest.TestCase):

    def test_labels_are_those_of_v2_4(self):
        # The species range model and labels.txt are read by position.
        self.assertEqual(get_model_labels(V3), get_model_labels(V2_4))

    def test_one_line_per_model_output(self):
        self.assertEqual(len(classes()), 11725)

    def test_every_pair_is_a_known_label_used_once(self):
        paired = [name for name in classes() if name]
        self.assertEqual(len(paired), len(set(paired)))
        self.assertLessEqual(set(paired), set(get_model_labels(V2_4)))

    def test_renamed_species_keep_their_v2_4_name(self):
        paired = set(classes())
        for name in ('Corvus monedula', 'Troglodytes troglodytes', 'Accipiter gentilis', 'Pica pica'):
            self.assertIn(name, paired)

    def test_people_stay_visible_to_the_privacy_filter(self):
        # filter_humans looks for "Human" in the label.
        self.assertIn('Human vocal', classes())


@unittest.skipUnless(os.path.exists(os.path.join(MODEL_PATH, f'{V3}.tflite')),
                     'BirdNET+ V3.0 is not downloaded (scripts/install_birdnet_v3.sh)')
class TestRunAnalysis(unittest.TestCase):

    def setUp(self):
        source = os.path.join(TESTDATA, 'Pica pica_30s.wav')
        self.test_file = os.path.join(TESTDATA, '2024-02-24-birdnet-16:19:37.wav')
        if os.path.lexists(self.test_file):
            os.unlink(self.test_file)
        os.symlink(source, self.test_file)

    def tearDown(self):
        if os.path.lexists(self.test_file):
            os.unlink(self.test_file)

    @patch('scripts.utils.helpers._load_settings')
    @patch('scripts.utils.analysis.loadCustomSpeciesList')
    def test_run_analysis(self, mock_loadCustomSpeciesList, mock_load_settings):
        from scripts.utils import analysis
        from scripts.utils.classes import ParseFileName

        settings = Settings.with_defaults()
        settings['MODEL'] = V3
        mock_load_settings.return_value = settings
        mock_loadCustomSpeciesList.return_value = []

        with patch.object(analysis, 'MODEL', None):
            detections = analysis.run_analysis(ParseFileName(self.test_file))

        self.assertEqual([det.scientific_name for det in detections], ['Pica pica'] * 3)
        for det, expected in zip(detections, (0.8678, 0.891, 0.867)):
            # The file is 48 kHz; the score depends a little on which resampler is installed.
            self.assertAlmostEqual(det.confidence, expected, delta=0.03)


if __name__ == '__main__':
    unittest.main()
