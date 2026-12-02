import re
import unittest
from unittest.mock import AsyncMock, Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import bot_fixture
from qianxia_admin import install_admin


class VoiceAdminTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        install_admin(app)
        self.client = TestClient(app, base_url="http://127.0.0.1:8080", client=("127.0.0.1", 45678))
        page = self.client.get('/admin/voice')
        token = re.search(r"const token='([^']+)'", page.text)[1]
        self.headers = {"X-Admin-Token": token, "Origin": "http://127.0.0.1:8080"}
        self.bot = Mock(self_id='1')
        self.bot.get_group_list = AsyncMock(return_value=[{'group_id': 7, 'group_name': '测试群'}])
        self.bot.send_group_msg = AsyncMock(return_value={'message_id': 123})
        self.bot.get_friend_list = AsyncMock(return_value=[{'user_id': 12345, 'nickname': '好友', 'remark': '测试好友'}])
        self.bot.send_private_msg = AsyncMock(return_value={'message_id': 124})

    def test_friend_list_and_private_delivery_do_not_send_to_group(self):
        with patch('nonebot.get_bots', return_value={'1': self.bot}), patch(
                'plugins.qianxia_voice.synthesize', new=AsyncMock(return_value=b'RIFFtestWAVE')):
            friends = self.client.get('/admin/voice/friends', headers=self.headers).json()
            self.assertEqual(friends['friends'], [{'id': 12345, 'name': '测试好友'}])
            audio_id = self.client.post('/admin/voice/generate', headers=self.headers, json={'text': '你好'}).json()['audio_id']
            payload = {'user_id': 12345, 'audio_id': audio_id}
            result = self.client.post('/admin/voice/send', headers=self.headers, json=payload)
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json()['kind'], 'private')
            self.bot.send_private_msg.assert_awaited_once_with(user_id=12345, message=[{
                'type': 'record', 'data': {'file': 'base64://UklGRnRlc3RXQVZF'}}])
            self.bot.send_group_msg.assert_not_awaited()
            self.assertEqual(self.client.post('/admin/voice/send', headers=self.headers, json=payload).status_code, 409)

    def test_recipient_must_be_unambiguous(self):
        for recipient in ({}, {'group_id': 7, 'user_id': 12345}, {'user_id': -1}):
            response = self.client.post('/admin/voice/send', headers=self.headers, json={**recipient, 'audio_id': 'test'})
            self.assertEqual(response.status_code, 422)
        self.bot.send_group_msg.assert_not_awaited()
        self.bot.send_private_msg.assert_not_awaited()

    def test_uncertain_private_send_is_not_retried(self):
        self.bot.send_private_msg.side_effect = TimeoutError()
        with patch('nonebot.get_bots', return_value={'1': self.bot}), patch(
                'plugins.qianxia_voice.synthesize', new=AsyncMock(return_value=b'RIFFtestWAVE')):
            audio_id = self.client.post('/admin/voice/generate', headers=self.headers, json={'text': '你好'}).json()['audio_id']
            payload = {'user_id': 54321, 'audio_id': audio_id}
            self.assertEqual(self.client.post('/admin/voice/send', headers=self.headers, json=payload).status_code, 502)
            self.assertEqual(self.client.post('/admin/voice/send', headers=self.headers, json=payload).status_code, 409)
            self.bot.send_private_msg.assert_awaited_once()

    def test_only_local_authenticated_requests_can_operate(self):
        self.assertEqual(self.client.get('/admin/voice/groups').status_code, 403)
        self.assertEqual(self.client.post('/admin/feed/video').status_code, 403)
        self.assertEqual(self.client.get('/admin/voice', headers={'Host': 'evil.example'}).status_code, 403)
        bad = dict(self.headers, Origin='https://evil.example')
        self.assertEqual(self.client.post('/admin/voice/generate', json={'text': '你好'}, headers=bad).status_code, 403)

    def test_generation_preview_and_confirmed_delivery_use_same_audio(self):
        with patch('nonebot.get_bots', return_value={'1': self.bot}), patch(
                'plugins.qianxia_voice.synthesize', new=AsyncMock(return_value=b'RIFFtestWAVE')):
            groups = self.client.get('/admin/voice/groups', headers=self.headers).json()
            self.assertEqual(groups['groups'], [{'id': 7, 'name': '测试群'}])
            response = self.client.post('/admin/voice/generate', headers=self.headers, json={'text': '你好'})
            self.assertEqual(response.status_code, 200)
            audio_id = response.json()['audio_id']
            self.assertEqual(self.client.get('/admin/voice/audio/'+audio_id, headers=self.headers).content, b'RIFFtestWAVE')
            self.bot.send_group_msg.assert_not_awaited()
            payload = {'group_id': 7, 'audio_id': audio_id}
            result = self.client.post('/admin/voice/send', headers=self.headers, json=payload)
            self.assertEqual(result.status_code, 200)
            self.bot.send_group_msg.assert_awaited_once_with(group_id=7, message=[{
                'type': 'record', 'data': {'file': 'base64://UklGRnRlc3RXQVZF'}}])
            self.assertEqual(self.client.post('/admin/voice/send', headers=self.headers, json=payload).status_code, 409)

    def test_unlisted_group_and_other_account_cannot_send(self):
        with patch('nonebot.get_bots', return_value={'2': self.bot}):
            self.assertEqual(self.client.get('/admin/voice/groups', headers=self.headers).status_code, 503)
        with patch('nonebot.get_bots', return_value={'1': self.bot}), patch(
                'plugins.qianxia_voice.synthesize', new=AsyncMock(return_value=b'RIFFtestWAVE')):
            audio_id = self.client.post('/admin/voice/generate', headers=self.headers, json={'text': '你好'}).json()['audio_id']
            result = self.client.post('/admin/voice/send', headers=self.headers, json={'group_id': 8, 'audio_id': audio_id})
            self.assertEqual(result.status_code, 400)
            self.bot.send_group_msg.assert_not_awaited()

    def test_expired_audio_is_not_delivered(self):
        with patch('plugins.qianxia_voice.synthesize', new=AsyncMock(return_value=b'RIFFtestWAVE')):
            audio_id = self.client.post('/admin/voice/generate', headers=self.headers, json={'text': '你好'}).json()['audio_id']
        with patch('qianxia_admin.time.monotonic', return_value=10**15):
            self.assertEqual(self.client.get('/admin/voice/audio/'+audio_id, headers=self.headers).status_code, 404)
