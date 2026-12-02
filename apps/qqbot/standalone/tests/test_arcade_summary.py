import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from qianxia_arcade import ongeki_difficulty_summary


class OngekiDifficultyTests(unittest.TestCase):
    def test_maxima_are_computed_by_chart_type_from_catalog(self):
        with TemporaryDirectory() as directory, patch('qianxia_arcade.DATA', Path(directory)):
            path = Path(directory) / 'ongeki.json'
            path.write_text(json.dumps({'songs': [
                {'title': 'Standard', 'lev_mas': '15+'},
                {'title': 'Special', 'lev_mas': '15', 'lev_lnt': '15'},
                {'title': 'Older', 'lev_mas': '9+'},
            ]}), encoding='utf-8')
            answer = ongeki_difficulty_summary('音击最难难度是什么')
            self.assertIn('MASTER 最高 15+，比如《Standard》', answer)
            self.assertIn('LUNATIC 最高 15，比如《Special》', answer)
        self.assertNotIn('ongeki.sega.jp', answer)

    def test_only_applies_to_game_wide_ongeki_questions(self):
        self.assertIsNone(ongeki_difficulty_summary('音击 Cyberozar 最难谱面是什么'))
        self.assertIsNone(ongeki_difficulty_summary('舞萌最高难度是多少'))
        self.assertIn('国服最高是什么等级还查不到', ongeki_difficulty_summary('国服音击最高等级是多少'))
