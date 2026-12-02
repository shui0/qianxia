import unittest
import json
from unittest.mock import patch

import httpx

from qianxia_chart_lookup import catalog_reply, chart_results, games_in, maximum_constant_summary, preserves_region_maxima, resolve_maximum_question
from qianxia_web import SearchResult


class ChartRoutingTests(unittest.TestCase):
    def test_highest_level_followup_lists_every_tie_in_the_requested_regions(self):
        domestic = [SearchResult(f'国服曲{i}', 'https://example.test/cn', '舞萌国服。DX 谱面 Re:MASTER 15。')
                    for i in range(8)]
        japanese = SearchResult('日服曲', 'https://example.test/jp', '舞萌日服。SD 谱面 Re:MASTER 15。')
        lower = SearchResult('次高曲', 'https://example.test/cn', '舞萌国服。DX 谱面 MASTER 14+。')
        with patch('qianxia_chart_lookup.catalog_indexes', return_value=[
            ('maimai', '国服', {'title': [*domestic, lower], 'alias': [domestic[0]]}),
            ('maimai', '日服', {'title': [japanese]}),
        ]):
            turns = ['舞萌最高难度是什么', '有那几首']
            query = resolve_maximum_question(turns)
            self.assertIsNotNone(query)
            facts = catalog_reply(query, chart_results(turns), list_maxima=True)
            for row in domestic + [japanese]:
                self.assertEqual(facts.count(f'《{row.title}》'), 1)
            self.assertNotIn(lower.title, facts)
            turns[-1] = '日服有哪几首'
            self.assertEqual(chart_results(turns), [japanese])
            self.assertIsNone(resolve_maximum_question(['舞萌最高难度是什么', '今晚吃什么', '有哪几首']))

    def setUp(self):
        self.maimai = SearchResult('PUPA', 'https://example.test/mai', '舞萌国服，DX MASTER 14')
        self.chuni = SearchResult('PUPA', 'https://example.test/chuni', '中二日服，MASTER 14')
        self.ongeki = SearchResult('Recollect Lines', 'https://example.test/ongeki', '音击日服，MASTER 15+')

    def test_difficulty_followup_after_region_switch(self):
        with patch('qianxia_chart_lookup.catalog_indexes', return_value=[
            ('maimai', '国服', {'xx': [self.maimai]}),
            ('maimai', '日服', {'xx': [self.chuni]}),
        ]):
            self.assertEqual(chart_results(['舞萌xx是什么', '那日服呢', '什么难度']), [self.chuni])
            self.assertFalse(chart_results(['明天去哪吃饭', '什么难度']))

    def test_game_wide_maximum_ignores_previous_song(self):
        highest = SearchResult('Highest', 'https://example.test/jp', '中二节奏日服，标示等级：ULTIMA 15+。')
        older = SearchResult('Earlier', 'https://example.test/jp', '中二节奏日服，标示等级：MASTER 13。')
        with patch('qianxia_chart_lookup.catalog_indexes', return_value=[
            ('chuni', '日服', {'highest': [highest], 'earlier': [older]}),
        ]):
            question = '中二日服最高难度谱面是什么'
            hits = chart_results(['中二日服 Earlier 是什么难度', question])
            self.assertEqual(hits, [highest])
            self.assertIn('中二节奏日服', catalog_reply(question, hits))
            self.assertIn('日服最高 15+，是《Highest》的 ULTIMA', catalog_reply(question, hits))

    def test_maximum_summary_includes_both_regions_after_many_ties(self):
        domestic = [SearchResult(f'Title {i}', 'https://example.test/cn', '中二节奏国服，MASTER 15+。')
                    for i in range(8)]
        japanese = SearchResult('Melodiniq', 'https://example.test/jp', '中二节奏日服，ULTIMA 16。')
        facts = catalog_reply('中二最高难度谱面是什么', [*domestic, japanese])
        self.assertIn('国服最高 15+，有多张并列', facts)
        self.assertIn('日服最高 16，是《Melodiniq》的 ULTIMA', facts)
        self.assertTrue(preserves_region_maxima(facts, facts))
        self.assertFalse(preserves_region_maxima(facts, facts.replace('国服','日本').replace('日服','国服')))

    def test_colloquial_maxima_and_region_followup(self):
        cases = [
            (['中二最高多少级'], '国服', '日服'),
            (['中二国服最高难度是多少', '国服和日服最难分别是什么'], '国服', '日服'),
            (['中二国服最高难度是多少', '那日服呢'], '日服', None),
        ]
        for turns, expected, other in cases:
            with self.subTest(turns=turns):
                query = resolve_maximum_question(turns)
                self.assertIsNotNone(query)
                facts = catalog_reply(query, chart_results(turns))
                self.assertIn(expected, facts)
                if other:
                    self.assertIn(other, facts)
                else:
                    self.assertNotIn('国服', facts)
                    self.assertIn('Melodiniq', facts)
        self.assertIsNone(resolve_maximum_question(['中二日服 B.B.K.K.B.K.K. 是什么难度', '最高难度是什么']))

    def test_constant_and_marked_level_remain_separate(self):
        facts = maximum_constant_summary('中二最高定数是多少')
        self.assertIn('国服最高定数 15.7', facts)
        self.assertIn('日服曲库只有标示等级', facts)
        self.assertTrue(preserves_region_maxima(facts, facts))
        self.assertFalse(preserves_region_maxima(facts, facts.replace('暂时查不到最高定数','最高定数 16')))

    def test_switches_game_and_region_without_carrying_old_region(self):
        turns = ['中二国服最高难度是多少', '那舞萌呢', '那日服呢']
        self.assertEqual(resolve_maximum_question(turns), '舞萌日服最高难度')
        turns += ['那音击呢', '那最高定数呢']
        question = resolve_maximum_question(turns)
        self.assertEqual(question, '音击那最高定数呢')
        self.assertIn('音击日服曲库只有标示等级', maximum_constant_summary(question))
        self.assertNotIn('国服', maximum_constant_summary(question))
        self.assertIn('舞萌国服最高定数 15', maximum_constant_summary('舞萌最高定数是多少'))

    def test_same_maximum_can_be_stated_once_for_both_regions(self):
        facts = ('舞萌国服最高 15，有多张并列，比如《系ぎて》的 Re:MASTER。\n'
                 '舞萌日服最高 15，有多张并列，比如《系ぎて》的 Re:MASTER。')
        reply = '舞萌国服和日服最高都是15，像《系ぎて》的Re:MASTER就是。'
        self.assertTrue(preserves_region_maxima(facts, reply))
        self.assertFalse(preserves_region_maxima(facts.replace('日服最高 15', '日服最高 16'), reply))

    def test_bare_alias_and_game_ambiguity(self):
        with patch('qianxia_chart_lookup.catalog_indexes', return_value=[
            ('maimai', '国服', {'蝶蝶': [self.maimai]}),
            ('chuni', '日服', {'蝶蝶': [self.chuni]}),
        ]):
            self.assertEqual(chart_results(['蝶蝶？']), [self.maimai, self.chuni])
            self.assertEqual(chart_results(['日服中二蝶蝶']), [self.chuni])

    def test_two_named_songs_both_return_results(self):
        with patch('qianxia_chart_lookup.catalog_indexes', return_value=[
            ('maimai', '国服', {'pupa': [self.maimai]}),
            ('ongeki', '日服', {'recollect lines': [self.ongeki]}),
        ]):
            self.assertEqual(chart_results(['PUPA 和 Recollect Lines 的谱面']), [self.maimai, self.ongeki])

    def test_english_short_name_resolves_through_title(self):
        row = SearchResult('Test Arcade Song', self.ongeki.url, self.ongeki.snippet)
        with patch('qianxia_chart_lookup.catalog_indexes', return_value=[
            ('ongeki', '日服', {'test arcade song': [row]}),
        ]):
            self.assertEqual(chart_results(['TAS']), [row])

    def test_short_alias_accepts_chart_questions_and_distinguishes_chart_types(self):
        standard = SearchResult('Maxi', self.maimai.url, '舞萌国服。SD 谱面 MASTER（紫） 14。')
        deluxe = SearchResult('Maxi', self.maimai.url, '舞萌国服。DX 谱面 MASTER（紫） 13+。')
        with patch('qianxia_chart_lookup.catalog_indexes', return_value=[
            ('maimai', '国服', {'马戏': [standard, deluxe]}),
        ]):
            for question in ('马戏是什么谱', '马戏是什么谱面？', '马戏什么难度'):
                with self.subTest(question=question):
                    self.assertEqual(chart_results([question]), [standard, deluxe])
            reply = catalog_reply('马戏是什么谱', [standard, deluxe])
            self.assertIn('标准谱 MASTER 14', reply)
            self.assertIn('DX 谱 MASTER 13+', reply)

    def test_ongeki_names_select_ongeki_catalog(self):
        for name in ('音击', '音撃', '音擊', 'オンゲキ', 'ONGEKI'):
            with self.subTest(name=name):
                self.assertEqual(games_in(name), {'ongeki'})
        self.assertEqual(games_in('SOUND VOLTEX'), set())

    def test_maimai_color_prefix_resolves_chart_from_existing_alias(self):
        row = SearchResult('Fragrance', self.maimai.url,
                           '舞萌国服。SD 谱面 MASTER（紫） 14、Re:MASTER（白） 14+。')
        with patch('qianxia_chart_lookup.catalog_indexes', return_value=[
            ('maimai', '国服', {'香水': [row]}),
        ]):
            for question in ('白香水是什么', '舞萌白香水多少级', '音击里的白香水是什么'):
                with self.subTest(question=question):
                    hits = chart_results([question])
                    self.assertEqual(hits, [row])
                    reply = catalog_reply(question, hits)
                    self.assertIn('Fragrance', reply)
                    self.assertIn('Re:MASTER 14+', reply)
                    self.assertNotIn('MASTER 14、', reply)

    def test_chat_uses_persona_to_rephrase_verified_facts(self):
        import asyncio
        import bot_fixture
        from plugins.qianxia_chat import Chat, Config

        chat = Chat(Config(qianxia_search_enabled=False))
        client_type = httpx.AsyncClient
        reply = '哦，你说的蝶蝶是《PUPA》呀！舞萌国服和中二日服都能找到。'

        def model(request):
            messages = json.loads(request.content)['messages']
            self.assertIn('日向千夏', messages[0]['content'])
            self.assertIn('群聊里的朋友', messages[0]['content'])
            self.assertIn('PUPA', json.loads(messages[1]['content'])['已核对事实'])
            return httpx.Response(200, json={'choices': [{'message': {'content': reply}}]})

        with patch('qianxia_chart_lookup.catalog_indexes', return_value=[
            ('maimai', '国服', {'蝶蝶': [self.maimai]}),
            ('chuni', '日服', {'蝶蝶': [self.chuni]}),
        ]), patch('httpx.AsyncClient', side_effect=lambda **kw: client_type(transport=httpx.MockTransport(model), **kw)):
            answer = asyncio.run(chat.complete([
                {'role': 'system', 'content': '像群聊里的朋友那样说话。'},
                {'role': 'user', 'content': '蝶蝶'},
            ], use_web=True))
        self.assertTrue(answer.startswith(reply))
        self.assertNotIn(self.maimai.url, answer)
        self.assertNotIn(self.chuni.url, answer)

    def test_alias_question_does_not_dump_duplicate_level_tables(self):
        rows = [
            SearchResult('Xaleid◆scopiX', self.maimai.url, '舞萌国服。DX 谱面 MASTER（紫） 14+、Re:MASTER（白） 15。'),
            SearchResult('Xaleid◆scopiX', self.chuni.url, '舞萌日服。DX 谱面 MASTER（紫） 14+、Re:MASTER（白） 15。'),
        ]
        identity = catalog_reply('xx是什么', rows)
        self.assertIn('「xx」指的是《Xaleid◆scopiX》', identity)
        self.assertIn('舞萌国服和日服都收录了', identity)
        self.assertNotIn('MASTER', identity)
        chart = catalog_reply('xx白谱多少级', rows)
        self.assertEqual(chart.count('Re:MASTER 15'), 1)
        self.assertNotIn('14+', chart)
