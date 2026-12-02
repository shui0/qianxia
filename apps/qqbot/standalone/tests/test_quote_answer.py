import unittest
from unittest.mock import AsyncMock, patch

from plugins.qianxia_chat import Chat, Config


class QuoteAnswerTests(unittest.IsolatedAsyncioTestCase):
    async def test_followup_uses_persona_and_asks_for_missing_detail(self):
        chat = Chat(Config())
        chat.complete = AsyncMock(return_value='你们刚聊的是哪首呀？')
        send = AsyncMock()
        question = '仅凭这句话，能确定他在玩哪一首歌吗？'
        quote = '[当前发言人引用的群友消息] 主要dx紫谱也要打红的'
        with patch('plugins.qianxia_chat.recent_history', new=AsyncMock(return_value=[
            {'role': 'user', 'content': quote, 'qq_quoted': True},
            {'role': 'user', 'content': '肯定是零'},
        ])):
            await chat.reply((1, 9, 42), question, send)
        send.assert_awaited_once_with('你们刚聊的是哪首呀？')
        request = chat.complete.await_args
        self.assertIn('日向千夏', request.args[0][0]['content'])
        self.assertEqual(request.args[0][-1]['content'], question)
        self.assertEqual(len(request.args[0]), 2)
        self.assertIn('你们刚聊的是哪首呀？', request.args[0][0]['content'])
        self.assertFalse(request.kwargs['use_web'])

    async def test_verbatim_request_keeps_original_text(self):
        chat = Chat(Config())
        chat.complete = AsyncMock(return_value='你刚刚说肯定是零。')
        send = AsyncMock()
        with patch('plugins.qianxia_chat.recent_history', new=AsyncMock(return_value=[
            {'role': 'user', 'content': '[当前发言人引用的群友消息] 考虑一键红谱及以下了', 'qq_quoted': True},
        ])):
            await chat.reply((1, 9, 42), '他原话是什么？', send)
        send.assert_awaited_once_with('他说的是这句：「考虑一键红谱及以下了」')
