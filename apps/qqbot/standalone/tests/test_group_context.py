import unittest

from qianxia_recent import prior_messages


class GroupContextTests(unittest.TestCase):
    def test_only_current_speaker_and_explicitly_related_messages(self):
        def row(mid, sender, text, reply_to=None):
            segments = [{'type': 'text', 'data': {'text': text}}]
            if reply_to is not None:
                segments.insert(0, {'type': 'reply', 'data': {'id': reply_to}})
            return {'time': mid, 'message_id': mid, 'sender': {'user_id': sender},
                    'message': segments}

        rows = [
            row(1, 3, '无关群友的话'),
            row(2, 4, '明确被引用的话'),
            row(3, 2, '当前发言人之前的话'),
            row(4, 1, '千夏给别人的回复', 1),
            row(5, 1, '千夏给当前发言人的回复', 3),
            row(6, 2, '当前问题', 2),
            row(7, 2, '后续问题'),
        ]
        self.assertEqual(prior_messages(rows, (1, 9, 2), 6), [
            {'role': 'user', 'content': '[当前发言人引用的群友消息] 明确被引用的话', 'qq_quoted': True},
            {'role': 'user', 'content': '当前发言人之前的话'},
            {'role': 'assistant', 'content': '千夏给当前发言人的回复'},
        ])
        rows[5] = row(6, 2, '没有引用的问题')
        self.assertEqual(prior_messages(rows, (1, 9, 2), 6), [
            {'role': 'user', 'content': '当前发言人之前的话'},
            {'role': 'assistant', 'content': '千夏给当前发言人的回复'},
        ])
