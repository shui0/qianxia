import asyncio
from datetime import datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, MagicMock, call, patch

import bot_fixture
from nonebot.adapters.onebot.v11 import Message

from plugins import qianxia_feed as feed
from qianxia_web import SearchResult


class FeedTests(unittest.IsolatedAsyncioTestCase):
    def test_consecutive_shares_use_different_lines(self):
        with patch.object(feed, 'last_share_line', {}), patch('random.choice', side_effect=lambda options: options[0]):
            for kind in ('video', 'bangdream', 'photo', 'news'):
                first = feed.share_line(kind, title='舞萌 Cos 正片', author='落尘的')
                second = feed.share_line(kind, title='舞萌 Cos 正片', author='落尘的')
                self.assertNotEqual(first, second)

    def test_share_explanation_prefers_a_quoted_message_and_falls_back_to_recent_share(self):
        with TemporaryDirectory() as tmp:
            maimai = Path(tmp) / 'cos.json'
            bangdream = Path(tmp) / 'bangdream.json'
            maimai.write_text(json.dumps({'_shares': {'333': [
                {'message_id': 11, 'url': 'https://example.test/cos', 'kind': 'bili_cos', 'sent_at': 500},
            ]}}))
            bangdream.write_text(json.dumps({'_shares': {'333': [
                {'message_id': 22, 'url': 'https://example.test/bangdream', 'kind': 'bangdream', 'sent_at': 950},
            ]}}))
            settings = feed.config.model_copy(update={'qianxia_feed_group': 333})
            with patch.object(feed, 'state', maimai), patch.object(feed, 'bangdream_state', bangdream), \
                 patch.object(feed, 'config', settings), patch.object(feed.time, 'time', return_value=1000):
                self.assertIn('投币', feed.video_share_reason(333, '为什么会刷到这个视频', reply_id=11))
                self.assertIn('评论', feed.video_share_reason(333, '你怎么刷到这个视频的'))
                self.assertIsNone(feed.video_share_reason(333, '为什么会刷到这个视频', reply_id=99))
                self.assertIsNone(feed.video_share_reason(334, '你怎么刷到这个视频的'))
                self.assertIsNone(feed.video_share_reason(333, '怎么发这个视频'))

    async def test_each_round_draws_a_new_delay_between_30_and_60_minutes(self):
        noon = datetime(2026, 11, 27, 12, tzinfo=feed.SGT)
        with patch.object(feed, 'datetime') as clock, \
             patch('random.randint', side_effect=[30, 60, 47]) as draw, \
             patch.object(feed.asyncio, 'sleep', new=AsyncMock(side_effect=[None, None, asyncio.CancelledError()])) as sleep, \
             patch.object(feed, 'publish', new_callable=AsyncMock) as publish:
            clock.now.return_value = noon
            with self.assertRaises(asyncio.CancelledError):
                await feed.feed_loop()

        self.assertEqual(draw.call_args_list, [call(30, 60)] * 3)
        self.assertEqual(sleep.await_args_list, [call(1800), call(3600), call(2820)])
        self.assertEqual(publish.await_count, 2)

    async def test_random_delay_that_crosses_closing_waits_until_the_next_morning(self):
        near_close = datetime(2026, 11, 27, 17, 45, tzinfo=feed.SGT)
        evening = near_close + timedelta(minutes=30)
        with patch.object(feed, 'datetime') as clock, \
             patch('random.randint', return_value=30) as draw, \
             patch.object(feed.asyncio, 'sleep', new=AsyncMock(side_effect=[None, asyncio.CancelledError()])) as sleep, \
             patch.object(feed, 'publish', new_callable=AsyncMock) as publish:
            clock.now.side_effect = [near_close, evening, evening]
            with self.assertRaises(asyncio.CancelledError):
                await feed.feed_loop()
        self.assertEqual(sleep.await_args_list, [call(1800), call(14 * 3600 + 45 * 60)])
        draw.assert_called_once_with(30, 60)
        publish.assert_not_awaited()

    async def test_no_send_when_collection_finishes_at_closing_time(self):
        close = datetime(2026, 11, 27, 18, tzinfo=feed.SGT)
        bot = MagicMock(send_group_msg=AsyncMock())
        with TemporaryDirectory() as tmp:
            history = Path(tmp) / 'feed-history.json'
            with patch.object(feed, 'datetime') as clock, patch.object(feed, 'state', history), \
                 patch.object(feed, 'get_bot', return_value=bot), \
                 patch.object(feed, 'collect', new=AsyncMock(return_value=[(Message('新消息'), ['post'])])):
                clock.now.side_effect = [close - timedelta(seconds=1), close]
                await feed.publish()
            self.assertFalse(history.exists())
        bot.send_group_msg.assert_not_awaited()

    def test_only_post_urls_are_accepted_and_aliases_share_ids(self):
        short = feed.public_post('https://t.bilibili.com/123?from=copy', '舞萌公告')
        canonical = feed.public_post('https://www.bilibili.com/opus/123/', '舞萌公告')
        self.assertEqual(short.key, canonical.key)
        self.assertIsNone(feed.public_post('https://www.xiaohongshu.com/user/profile/abc', '音击 Cos'))
        self.assertIsNone(feed.public_post('https://www.bilibili.com.example.test/opus/123', '舞萌公告'))

    async def test_video_shares_a_caption_and_url_without_downloading_an_image(self):
        url = 'https://www.bilibili.com/video/BV1ZcdZBAEmk/'
        video = feed.public_post(url, '舞萌 Cos 正片')
        with patch.object(feed, 'indexed_posts', new=AsyncMock(return_value=[])), \
             patch.object(feed, 'search_bili_cosplay', new=AsyncMock(return_value=[video])), \
             patch.object(feed, 'xhs_cosplay', new=AsyncMock(return_value=[])), \
             patch.object(feed, 'bili_video_engagement', new=AsyncMock(return_value=(90, 700))), \
             patch.object(feed, 'limited_get', new_callable=AsyncMock) as download:
            [(message, keys)] = await feed.collect(set())
        self.assertEqual(keys, [video.key])
        self.assertTrue(all(part.type == 'text' for part in message))
        self.assertTrue(message.extract_plain_text().endswith(url))
        self.assertIn('《舞萌 Cos 正片》', message.extract_plain_text())
        download.assert_not_awaited()

    async def test_bili_cos_videos_prefer_both_engagement_counts(self):
        def video(number):
            return feed.public_post(f'https://www.bilibili.com/video/av{number}', '舞萌 Cos')

        low, balanced, one_sided, unknown, seen = map(video, range(1, 6))
        photo = feed.public_post('https://www.bilibili.com/opus/123', '舞萌 Cos 原图')
        data = {low: (19, 900), balanced: (100, 200), one_sided: (40, 3000), unknown: None}
        async def stats(post):
            return data[post]

        with patch.object(feed, 'bili_video_engagement', side_effect=stats) as fetch:
            result = await feed.rank_bili_videos([low, photo, balanced, one_sided, unknown, seen, balanced], {seen.key})
        self.assertEqual(result, [balanced, photo, one_sided])
        self.assertEqual(fetch.await_count, 4)

    async def test_bangdream_ranks_comments_before_favorites_and_skips_quiet_posts(self):
        posts = [feed.public_post(f'https://www.bilibili.com/video/av{i}', '邦邦整活') for i in range(1, 5)]
        lower_comments, most_comments, tied_comments, quiet = posts
        counts = {lower_comments: (150, 10000), most_comments: (200, 520),
                  tied_comments: (200, 1000), quiet: (99, 20000)}

        async def stats(post, *, metric):
            self.assertEqual(metric, 'reply')
            return counts[post]

        with patch.object(feed, 'bili_video_engagement', side_effect=stats):
            result = await feed.rank_bili_videos(posts, set(), bangdream=True)

        self.assertEqual(result, [tied_comments, most_comments, lower_comments])

    async def test_bili_image_post_extracts_original_photo(self):
        post = feed.public_post('https://www.bilibili.com/opus/123', '音击 Cos 图文')
        original = 'http://i0.hdslb.com/bfs/new_dyn/original.png'
        details = {'item': {'modules': {'module_author': {'name': '作者'}, 'module_dynamic': {
            'major': {'type': 'MAJOR_TYPE_OPUS', 'opus': {'pics': [{'url': original}]}},
        }}}}
        with patch.object(feed.bili_dynamic, 'Dynamic') as dynamic:
            dynamic.return_value.get_info = AsyncMock(return_value=details)
            media = await feed.post_media(MagicMock(), post)
        self.assertEqual(media.image_urls, (original,))
        self.assertFalse(media.video_url)

    async def test_xhs_video_must_be_maimai_cos_and_only_uses_note_url(self):
        note_id = 'ab1234567890ab1234567890'
        url = 'https://www.xiaohongshu.com/explore/' + note_id
        for title, expected in [('音击 Cos 视频', ''), ('舞萌纱露朵 Cos 正片', url),
                                ('舞萌百合咲 Cos 赛博模型', '')]:
            with self.subTest(title=title):
                post = feed.public_post(url, title)
                note = {'type': 'video', 'title': title,
                        'imageList': [{'urlDefault': 'https://img.xhscdn.com/cover.png'}]}
                data = {'note': {'noteDetailMap': {note_id: {'note': note}}}}
                page = '<script>window.__INITIAL_STATE__=' + json.dumps(data) + '</script>'
                with patch.object(feed, 'limited_get', new=AsyncMock(return_value=page.encode())):
                    media = await feed.post_media(MagicMock(), post)
                self.assertEqual(media.video_url, expected)
                self.assertFalse(media.image_urls)

    async def test_xhs_reads_note_images_before_browser_waits_for_full_page(self):
        note_id = 'ab1234567890ab1234567890'
        url = 'https://www.xiaohongshu.com/explore/' + note_id
        post = feed.Post('xhs:' + note_id, url, '舞萌 Cos 正片', '小红书', xsec_token='test-token')
        original = 'https://img.xhscdn.com/photo.png'
        note = {'type': 'normal', 'title': '舞萌 Cos 正片', 'imageList': [{'urlDefault': original}]}
        data = {'noteDetailMap': {note_id: {'note': note}}}
        script = '<script>window.__INITIAL_STATE__={"note":' + json.dumps(data) + ',"cache":new Map([])}</script>'
        with patch.object(feed, 'xhs_page', new=AsyncMock(return_value=script)), \
             patch.object(feed, 'xhs_api', new_callable=AsyncMock) as browser:
            media = await feed.post_media(MagicMock(), post)
        self.assertEqual(media.image_urls, (original,))
        browser.assert_not_awaited()

    async def test_news_uses_only_recent_relevant_posts(self):
        today = datetime.now(feed.SGT)
        fresh = today - timedelta(days=1)
        older = today - timedelta(days=10)
        rows = [
            SearchResult('舞萌更新公告', 'https://www.bilibili.com/opus/111', '', fresh.isoformat()),
            SearchResult('舞萌更新公告', 'https://www.bilibili.com/opus/222', '', older.isoformat()),
            SearchResult('天气更新', 'https://www.bilibili.com/opus/333', '', fresh.isoformat()),
        ]
        with patch.object(feed.search, 'search', new=AsyncMock(return_value=rows)):
            posts = await feed.indexed_posts('bilibili.com', news=True)
        self.assertEqual([post.key for post in posts], ['bili:opus/111'])

    async def test_bili_search_uses_works_without_a_creator_whitelist(self):
        valid = {'title': '【舞萌 Cos】纱露朵正片', 'bvid': 'BV1Jn8NzuERa', 'author': '现场 Cos 作者', 'favorites': 1000}
        virtual = {'title': '舞萌百合咲 Cos 赛博模型', 'bvid': 'BV1PeqpYzEDr', 'favorites': 9000}
        unrelated = {'title': 'Cos 明日方舟凯尔希打舞萌', 'bvid': 'BV1aNyVzpEXK', 'favorites': 1200}
        search = {'result': [valid, virtual, unrelated]}
        with patch.object(feed.bili_search, 'search_by_type', new=AsyncMock(return_value=search)) as lookup:
            posts = await feed.search_bili_cosplay()
        self.assertEqual([post.key for post in posts], ['bili:video/BV1Jn8NzuERa'])
        self.assertTrue(all(call.kwargs['order_type'] == feed.bili_search.OrderVideo.STOW
                            for call in lookup.await_args_list))

    async def test_bangdream_search_requires_a_five_character_bangdream_nickname_and_relevant_post(self):
        good = {'title': '高松灯变成凑企鹅了', 'author': '文静若叶睦', 'bvid': 'BV1Jn8NzuERa'}
        long_name = {'title': '同样是凑企鹅', 'author': '黄瓜睦头人o', 'bvid': 'BV1PeqpYzEDr'}
        unrelated = {'title': '今天的摄影教程', 'author': '卡密丰川祥', 'bvid': 'BV1aNyVzpEXK'}
        wrong_name = {'title': '凑企鹅整活', 'author': '五个字昵称', 'bvid': 'BV1yoaJ6mE4V'}
        with patch.object(feed.bili_search, 'search_by_type',
                          new=AsyncMock(return_value={'result': [good, long_name, unrelated, wrong_name]})):
            self.assertEqual([post.author for post in await feed.search_bangdream_videos()], ['文静若叶睦'])

    async def test_bangdream_publishes_one_video_with_separate_history(self):
        post = feed.public_post('https://www.bilibili.com/video/av123', '高松灯变成凑企鹅了', author='文静若叶睦')
        bot = MagicMock(send_group_msg=AsyncMock())
        with TemporaryDirectory() as tmp:
            cos_history = Path(tmp) / 'cos.json'
            bangdream_history = Path(tmp) / 'bangdream.json'
            cos_history.write_text(json.dumps({'333': [post.key]}))
            settings = feed.config.model_copy(update={'qianxia_feed_group': 333})
            with patch.object(feed, 'datetime') as clock, patch.object(feed, 'state', cos_history), \
                 patch.object(feed, 'bangdream_state', bangdream_history), patch.object(feed, 'config', settings), \
                 patch.object(feed, 'get_bot', return_value=bot), \
                 patch.object(feed, 'search_bangdream_videos', new=AsyncMock(return_value=[post])), \
                 patch.object(feed, 'bili_video_engagement', new=AsyncMock(return_value=(100, 200))):
                clock.now.return_value = datetime(2026, 11, 27, 12, tzinfo=feed.SGT)
                await feed.publish_bangdream()
                await feed.publish_bangdream()
            self.assertEqual(json.loads(bangdream_history.read_text()), {'333': [post.key]})
            self.assertEqual(json.loads(cos_history.read_text()), {'333': [post.key]})
        bot.send_group_msg.assert_awaited_once()
        self.assertIn('高松灯', bot.send_group_msg.call_args.kwargs['message'].extract_plain_text())

    async def test_manual_bangdream_send_works_at_night_while_schedule_waits(self):
        post = feed.public_post('https://www.bilibili.com/video/av123', '高松灯变成凑企鹅了')
        bot = MagicMock(send_group_msg=AsyncMock(return_value={'message_id': 77}))
        with TemporaryDirectory() as tmp:
            history = Path(tmp) / 'bangdream.json'
            settings = feed.config.model_copy(update={'qianxia_feed_group': 333})
            with patch.object(feed, 'datetime') as clock, patch.object(feed, 'bangdream_state', history), \
                 patch.object(feed, 'config', settings), patch.object(feed, 'get_bot', return_value=bot), \
                 patch.object(feed, 'search_bangdream_videos', new=AsyncMock(return_value=[post])) as search, \
                 patch.object(feed, 'bili_video_engagement', new=AsyncMock(return_value=(200, 1000))):
                clock.now.return_value = datetime(2026, 11, 27, 19, tzinfo=feed.SGT)
                await feed.publish_bangdream()
                search.assert_not_awaited()
                receipt = await feed.publish(video_only=True, bangdream=True)
            saved = json.loads(history.read_text())
            self.assertEqual(saved['333'], [post.key])
            self.assertEqual(saved['_shares']['333'][0]['kind'], 'bangdream')
        self.assertEqual(receipt['message_id'], 77)
        bot.send_group_msg.assert_awaited_once()

    async def test_xhs_site_search_uses_note_detail_images_instead_of_search_cover(self):
        note_id = 'ab1234567890ab1234567890'
        cover = 'https://img.xhscdn.com/cover.jpg'
        original = 'https://img.xhscdn.com/original.jpg'
        search_result = {'feeds': [{'id': note_id, 'xsecToken': 'test-token', 'noteCard': {
            'type': 'normal', 'displayTitle': '音击 Cos 正片', 'cover': {'urlDefault': cover},
        }}]}
        detail = {'data': {'note': {'type': 'normal', 'title': '音击 Cos 正片',
                                    'imageList': [{'urlDefault': original}]}}}
        settings = feed.config.model_copy(update={'qianxia_feed_xhs_enabled': True})
        with patch.object(feed, 'config', settings), \
             patch.object(feed, 'xhs_api', new=AsyncMock(side_effect=[search_result, detail])) as api, \
             patch.object(feed, 'xhs_page', new=AsyncMock(return_value='')):
            [post] = await feed.xhs_cosplay()
            media = await feed.post_media(MagicMock(), post)
        self.assertEqual(media.image_urls, (original,))
        self.assertEqual(api.await_args.args, ('/feeds/detail', {'feed_id': note_id, 'xsec_token': 'test-token'}))

    async def test_delivery_stays_in_configured_group_and_persists_deduplication(self):
        async def collect(seen):
            return [] if 'bili:opus/123' in seen else [(Message('舞萌公告'), ['bili:opus/123'])]

        bot = MagicMock(send_group_msg=AsyncMock())
        with TemporaryDirectory() as tmp:
            history = Path(tmp) / 'feed-history.json'
            settings = feed.config.model_copy(update={'qianxia_feed_group': 333})
            with patch.object(feed, 'datetime') as clock, \
                 patch.object(feed, 'state', history), patch.object(feed, 'config', settings), \
                 patch.object(feed, 'get_bot', return_value=bot), patch.object(feed, 'collect', side_effect=collect):
                clock.now.return_value = datetime(2026, 11, 27, 12, tzinfo=feed.SGT)
                await feed.publish()
                await feed.publish()
            self.assertEqual(json.loads(history.read_text()), {'333': ['bili:opus/123']})
        bot.send_group_msg.assert_awaited_once()
        self.assertEqual(bot.send_group_msg.call_args.kwargs['group_id'], 333)

    async def test_manual_video_delivery_sends_one_ranked_video_and_remembers_it(self):
        urls = ['https://www.bilibili.com/video/av123', 'https://www.bilibili.com/video/av456']
        posts = [feed.public_post(url, '舞萌 Cos 正片') for url in urls]
        bot = MagicMock(send_group_msg=AsyncMock(return_value={'message_id': 123}))
        with TemporaryDirectory() as tmp:
            history = Path(tmp) / 'feed-history.json'
            settings = feed.config.model_copy(update={'qianxia_feed_group': 333})
            with patch.object(feed, 'datetime') as clock, patch.object(feed, 'state', history), \
                 patch.object(feed, 'config', settings), patch.object(feed, 'get_bot', return_value=bot), \
                 patch.object(feed, 'search_bili_cosplay', new=AsyncMock(return_value=posts)), \
                 patch.object(feed, 'bili_video_engagement', new=AsyncMock(side_effect=[(25, 100), (60, 200)])), \
                 patch.object(feed, 'collect', new_callable=AsyncMock) as collect:
                clock.now.return_value = datetime(2026, 11, 27, 12, tzinfo=feed.SGT)
                receipt = await feed.publish(video_only=True)
            saved = json.loads(history.read_text())
            self.assertEqual(saved['333'], [posts[1].key])
            self.assertEqual(saved['_shares']['333'][0]['message_id'], 123)
        self.assertEqual(receipt['url'], urls[1])
        self.assertEqual(receipt['message_id'], 123)
        self.assertIn('《舞萌 Cos 正片》', receipt['text'])
        bot.send_group_msg.assert_awaited_once()
        collect.assert_not_awaited()
