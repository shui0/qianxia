import json
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from nonebot.matcher import current_event

from test_chat import message
from plugins.qianxia_chat import Chat, Config


class RecentHistoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_plugin_reply_reaches_model_once(self):
        chat = Chat(Config())
        event = message(user=42)
        rows = [
            {'time': 10, 'message_id': 81, 'sender': {'user_id': 42}, 'message': '/菜单'},
            {'time': 11, 'message_id': 82, 'sender': {'user_id': 1}, 'message': '第一项是曲库'},
            {'time': 12, 'message_id': event.message_id, 'sender': {'user_id': 42}, 'message': '第一项呢'},
        ]
        api = AsyncMock()
        api.call_api.return_value = {'messages': rows}
        sent = []
        def model(req):
            sent.extend(json.loads(req.content)['messages'])
            return httpx.Response(200, json={'choices':[{'message':{'content':'查曲用的。'}}]})
        client = httpx.AsyncClient
        token = current_event.set(event)
        try:
            with patch('qianxia_recent.get_bot', return_value=api), patch('plugins.qianxia_chat.httpx.AsyncClient', side_effect=lambda **kw: client(transport=httpx.MockTransport(model), **kw)):
                await chat.reply((1,None,42), '第一项呢', AsyncMock(), allow_web=False, allow_catalog=False)
        finally:
            current_event.reset(token)
        self.assertEqual([(t['role'], t['content']) for t in sent[1:]],
                         [('user','/菜单'), ('assistant','第一项是曲库'), ('user','第一项呢')])
