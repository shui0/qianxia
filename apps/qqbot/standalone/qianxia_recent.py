"""Read recent QQ messages for the current conversation before composing a reply."""
import asyncio
import re

from nonebot import get_bot
from nonebot.adapters.onebot.v11 import MessageEvent
from nonebot.adapters.onebot.v11.exception import ActionFailed, ApiNotAvailable, NetworkError
from nonebot.matcher import current_event


QUOTE_PREFIX = '[当前发言人引用的群友消息] '
MISSING_QUOTE = {'role': 'user', 'content': '', 'qq_quoted': True}


def preview(row):
    pieces = []
    segments = row.get('message', [])
    if isinstance(segments, str):
        segments = [{'type': 'text', 'data': {'text': re.sub(r'\[CQ:[^\]]*\]', '[附件]', segments)}}]
    for segment in segments:
        kind = segment.get('type')
        if kind == 'text':
            pieces.append(str(segment.get('data', {}).get('text', '')))
        elif kind in {'image', 'record', 'video', 'file', 'face'}:
            pieces.append({'image':'[图片]', 'record':'[语音]', 'video':'[视频]', 'file':'[文件]', 'face':'[表情]'}[kind])
    text = ''.join(pieces).strip()
    if re.search(r'令牌|(?:api[_ -]?key|access[_ -]?token|cookie)\s*[:=]', text, re.I):
        return '[凭据相关消息已省略]'
    return text[:1200]


def reply_target(row):
    segments = row.get('message', [])
    if isinstance(segments, str):
        match = re.search(r'\[CQ:reply,id=(-?\d+)\]', segments)
        return match[1] if match else None
    return next((str(segment['data']['id']) for segment in segments
                 if segment.get('type') == 'reply' and 'id' in segment.get('data', {})), None)


def prior_messages(rows, key, message_id, quoted_id=None):
    bot, group, peer = key
    ordered = sorted(rows, key=lambda row: (int(row.get('time') or 0), int(row.get('message_seq') or 0)))
    current = next((row for row in ordered if str(row.get('message_id')) == str(message_id)), None)
    if current is None:
        return None  # Current event hasn't appeared in the snapshot yet.
    quoted_id = (str(quoted_id) if quoted_id is not None else reply_target(current)) if group is not None else None
    history = []
    quoted_turn = None
    peer_messages = set()
    for row in ordered:
        mid = str(row.get('message_id'))
        if mid == str(message_id):
            break
        sender = str((row.get('sender') or {}).get('user_id', row.get('user_id')))
        if sender == str(peer):
            peer_messages.add(mid)
            role = 'user'
        elif sender == str(bot):
            if group is not None and reply_target(row) not in peer_messages and mid != quoted_id:
                continue
            role = 'assistant'
        elif mid == quoted_id:
            role = 'user'
        else:
            continue
        if text := preview(row):
            turn = {'role': role, 'content': text}
            if mid == quoted_id and sender not in {str(peer), str(bot)}:
                turn.update(content=QUOTE_PREFIX + text, qq_quoted=True)
            if mid == quoted_id:
                quoted_turn = turn
            history.append(turn)
    window = history[-12:]
    if not any(t['role'] == 'assistant' for t in window):
        last = next((t for t in reversed(history[:-12]) if t['role'] == 'assistant'), None)
        if last:
            window = [last, *window[-11:]]
    if quoted_turn is not None and all(turn is not quoted_turn for turn in window):
        window = [quoted_turn, *window[-11:]]
    if quoted_id is not None and quoted_turn is None:
        return [*window[-11:], MISSING_QUOTE]
    return window


async def recent_history(key, fallback):
    event = current_event.get(None)
    if not isinstance(event, MessageEvent) or (event.self_id, getattr(event, 'group_id', None), event.user_id) != key:
        return fallback
    reply = event.reply if key[1] is not None else None
    quoted_id = (reply.message_id if reply else reply_target(
        {'message': str(event.original_message)})) if key[1] is not None else None
    try:
        bot = get_bot(str(key[0]))
        if key[1] is None:
            request = bot.call_api('get_friend_msg_history', user_id=key[2], count=30)
        else:
            request = bot.call_api('get_group_msg_history', group_id=key[1], count=30)
        response = await asyncio.wait_for(request, 2)
        history = prior_messages(response['messages'], key, event.message_id, quoted_id)
    except (KeyError, TypeError, ValueError, AttributeError, ApiNotAvailable, ActionFailed, NetworkError, TimeoutError):
        history = None
    if not history:
        history = fallback
        if quoted_id is not None:
            history = [*history[-11:], MISSING_QUOTE]
    if not any(t['role'] == 'assistant' for t in history):
        last = next((t for t in reversed(fallback) if t['role'] == 'assistant'), None)
        if last:
            history = [last, *history[-11:]]
    if MISSING_QUOTE in history and reply and reply.sender.user_id not in {key[0], key[2]}:
        text = preview({'message': [dict(type=segment.type, data=segment.data) for segment in reply.message]})
        if text:
            history = [turn if turn != MISSING_QUOTE else
                       {'role': 'user', 'content': QUOTE_PREFIX + text, 'qq_quoted': True}
                       for turn in history]
    return history
