import asyncio
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from ipaddress import ip_address
import json
from pathlib import Path
import random
import sqlite3
import re
import time
from typing import Any

import httpx
from nonebot import get_plugin_config, logger, on_message
from nonebot.adapters.onebot.v11 import Bot, GroupMessageEvent, MessageSegment, PrivateMessageEvent
from nonebot.adapters.onebot.v11.exception import ActionFailed, NetworkError
from nonebot.plugin import PluginMetadata
from nonebot.message import event_preprocessor
from pydantic import Field
from qianxia_recent import QUOTE_PREFIX, recent_history
from qianxia_runtime import memory_store
from qianxia_state import Memory, affinity_label, mood_label
from qianxia_persona import CONNECT_FAILURE, VOICE, fact_lines, valid_rephrase, short_fallback
from qianxia_chart_lookup import (
    ASK_SUFFIX, CATALOG_TOOL, GAME_LABELS, catalog_reply, catalog_tool_result, chart_results, detail_followup, games_in,
    maximum_constant_summary, maximum_list_followup, preserves_region_maxima, resolve_maximum_question,
)
from qianxia_arcade import ONGEKI_NAME, ongeki_difficulty_summary
from qianxia_search_trace import trace
from qianxia_pixiv import IMAGE_TOOL, ImageRequest
from qianxia_vision import (
    FOLLOWUP, VISION_NOTE, Vision, VisionConfig, VisualInput, has_images, text_content, visual_content,
)
from qianxia_web import (
    Search, SearchConfig, SearchError, EmptySearch, TOOL, FAILURE, UNKNOWN,
    display_search_answer, evidence, instructions, reading_instructions, quote_instructions,
    recover_quotes, recovery_search_query, needs_lookup, unverified,
)

DOCS = Path(__file__).resolve().parents[4] / "docs"
ConversationKey = tuple[int, int | None, int]
Turn = dict[str, Any]
QUOTE_VERBATIM = re.compile(r'原话|逐字|复述|照着念')
QUOTE_INFERENCE = re.compile(
    r'(?:仅凭|单凭|光凭|凭|只看|单看).{0,14}(?:这句|这条|这段|引用).{0,24}(?:确定|判断|知道|看出|推断|确认)'
)


class Config(SearchConfig, VisionConfig):
    qianxia_model_base_url: str = "https://api.deepseek.com/v1"
    qianxia_model: str = "deepseek-chat"
    qianxia_model_api_key: str = ""
    qianxia_groups: set[int] = Field(default_factory=set)
    qianxia_proactive_enabled: bool = True
    qianxia_proactive_groups: set[int] = Field(default_factory=set)
    qianxia_proactive_keywords: list[str] = Field(default_factory=lambda: [
        "舞萌", "maimai", "中二", "chunithm", "チュウニズム", "音击", "音撃", "音擊", "オンゲキ", "ongeki",
        "时代剧", "爬树", "野外探险",
    ])
    qianxia_proactive_probability: float = Field(.05, ge=0, le=1)
    qianxia_proactive_cooldown: int = Field(180, ge=30)
    qianxia_proactive_delay: int = Field(25, ge=1, le=120)
    qianxia_direct_prompt: Path = DOCS / "prompt19-direct.txt"
    qianxia_group_prompt: Path = DOCS / "prompt19-group.txt"


__plugin_meta__ = PluginMetadata(
    name="千夏对话",
    description="在私聊、群聊 @ 或句首千夏唤醒时以千夏人设回复",
    usage="私聊直接发送；群聊 @ 千夏或以“千夏，……”开头",
    config=Config,
    supported_adapters={"~onebot.v11"},
)


WAKEUP = re.compile(r'^千夏[\s，,：:、！!？?。～~]*')


def wakeup_text(text: str) -> str | None:
    text = text.strip()
    match = WAKEUP.match(text)
    return text[match.end():].strip() if match else None


def message_text(event) -> str:
    text = event.get_plaintext().strip()
    addressed = wakeup_text(text) if isinstance(event, GroupMessageEvent) else None
    # A bare name is still a real conversational call, rather than an empty @.
    return addressed if addressed else text


def conversation_key(event, groups: set[int]) -> ConversationKey | None:
    if not isinstance(event, (PrivateMessageEvent, GroupMessageEvent)):
        return None
    if event.user_id == event.self_id:
        return None
    if isinstance(event, GroupMessageEvent):
        if groups and event.group_id not in groups:
            return None
        # 适配器会移除部分 @ 段，原始消息仍保留实际发送的段。
        mentioned = any(segment.type == "at" and str(segment.data.get("qq")) == str(event.self_id)
                        for segment in event.original_message)
        if not mentioned and wakeup_text(event.get_plaintext()) is None:
            return None
        return event.self_id, event.group_id, event.user_id
    return event.self_id, None, event.user_id


class Chat:
    def __init__(self, config: Config, memory: Memory | None = None):
        self.config = config
        self.memory = memory
        self.web = Search(config)
        self.vision = Vision(config)
        self.last_pictures: OrderedDict[ConversationKey, tuple[float, list[str]]] = OrderedDict()
        self.image_handler: Callable[[ConversationKey, ImageRequest], Awaitable[int]] | None = None
        self.image_ai_enabled = True
        self.prompts = {
            False: config.qianxia_direct_prompt.read_text(encoding="utf-8-sig"),
            True: config.qianxia_group_prompt.read_text(encoding="utf-8-sig"),
        }
        self.history: OrderedDict[ConversationKey, list[Turn]] = OrderedDict()
        self.locks = [asyncio.Lock() for _ in range(32)]

    async def reply(
        self, key: ConversationKey, text: str, send: Callable[[str], Awaitable[None]],
        *, allow_web: bool = True, allow_catalog: bool = True, forced_query: str | None = None,
        image_request: ImageRequest | None = None,
        pictures: list[str] | None = None, picture_note: str = '',
        load_pictures: Callable[[], Awaitable[VisualInput]] | None = None,
    ) -> None:
        async with self.locks[hash(key) % len(self.locks)]:
            if load_pictures is not None:
                # Serialize download and reply together: an immediate followup
                # must wait for this image instead of reading the previous one.
                self.last_pictures.pop(key, None)
                visual = await load_pictures()
                pictures, picture_note = visual.images, visual.note
            clock = time.monotonic()
            for old_key, (stamp, _) in list(self.last_pictures.items()):
                if clock - stamp >= 600:
                    self.last_pictures.pop(old_key, None)
            if pictures is not None:
                self.last_pictures.pop(key, None)
            if pictures is not None and not pictures:
                await send(picture_note or '这张图片没读到，重新发一下给我看看吧。')
                return
            current_pictures = pictures or []
            if (pictures is None and self.config.qianxia_vision_enabled and allow_web
                    and forced_query is None and image_request is None and FOLLOWUP.search(text)):
                current_pictures = self.last_pictures.get(key, (0, []))[1]
            saved_text = text or '看看这张图片。'
            if current_pictures:
                saved_text += f'\n[附图{len(current_pictures)}张]'
            persona = self.prompts[key[1] is not None]
            user_turn = {"role": "user", "content": saved_text}
            history = self.history.get(key)
            now = time.time()
            if self.memory:
                try:
                    history = self.memory.history(key) or history
                    score, energy, mood = self.memory.profile(key, now)
                    persona += f"\n和对方的关系：{affinity_label(score)}。千夏现在：{mood_label(energy, mood)}。"
                except sqlite3.Error as exc:
                    logger.warning(f"读取千夏记忆失败（{type(exc).__name__}）")
            history = await recent_history(key, history or [])
            quote = next((turn['content'].removeprefix(QUOTE_PREFIX)
                          for turn in history if turn.get('qq_quoted')), None)
            history = [turn for turn in history if not turn.get('qq_quoted')]
            quote_only = quote is not None and bool(QUOTE_INFERENCE.search(text))
            verbatim = bool(quote and QUOTE_VERBATIM.search(text))
            if quote:
                persona += ('\n标为“当前发言人引用的群友消息”的文本就是这次引用。'
                            '顺着对方问的事接一句，留意是谁说的。平常不用把原文说一遍。'
                            '看不出曲名就顺口问问他们在聊哪首。听不懂群友的简称可以问他指什么。')
            followup_hint = ''
            if quote_only:
                if re.search(r'哪一?首|曲名|歌名', text):
                    followup_hint = '你们刚聊的是哪首呀？'
                elif term := re.search(r'[“「]([^”」]{1,20})[”」]', text):
                    followup_hint = f'他前面是怎么说“{term[1]}”的呀？'
                else:
                    followup_hint = '他前面还说了什么呀？'
            elif quote == '':
                followup_hint = '能把他那句再贴一下吗？'
            if followup_hint:
                persona += ('\n这轮只用千夏的口吻发一个简短的追问，请对方补上缺少的内容。'
                            '直接问，不复述也不解释。问法可以换，问题的意思按这句来：' + followup_hint)
            if verbatim:
                persona += '\n对方要逐字原话，按引用原样复述，其他群友的话不属于这条引用。'
            persona += "\n接着本会话最近的对话回答，尤其注意你上一次对对方说了什么。上次的话用于理解指代，事实冲突时以本轮已核实资料为准。"
            if current_pictures:
                persona += VISION_NOTE
                # Keep room for visual tokens in the local 4096-token context.
                history = [{**turn, 'content': text_content(turn.get('content'))[:300]}
                           for turn in history[-4:]]
            model_turn = ({'role': 'user', 'content': visual_content(saved_text, current_pictures)}
                          if current_pictures else user_turn)
            prompt = {"role": "system", "content": persona}
            if image_request is not None:
                answer = image_request
            else:
                context = [prompt] if followup_hint else [prompt, *history]
                if quote and not followup_hint:
                    context.append({"role": "user", "content": QUOTE_PREFIX + quote})
                needs_quote_only = (quote_only or verbatim or quote == '') and not (current_pictures or forced_query)
                answer = await self.complete(
                    [*context, model_turn], use_web=allow_web and not needs_quote_only,
                    forced_query=forced_query, allow_images=allow_web and forced_query is None and not needs_quote_only,
                    use_catalog=allow_catalog and not needs_quote_only,
                )
                if followup_hint and isinstance(answer, str):
                    missing_detail = (r'哪一?首|曲名|歌名' if re.search(r'哪一?首|曲名|歌名', followup_hint)
                                      else r'贴|发' if quote == '' else r'前面|上下文')
                    if (len(answer) > 45 or not re.fullmatch(r'[^。！？?！\n*#]{2,44}[？?]', answer.strip())
                            or not re.search(missing_detail, answer)
                            or re.search(r'就是|指的是|比如|可能是|大概是|应该是', answer)):
                        answer = followup_hint
                if verbatim and isinstance(answer, str) and quote not in answer:
                    answer = f'他说的是这句：「{quote}」'
            if isinstance(answer, ImageRequest):
                if self.image_handler is None:
                    answer = '搜图这边还没连上，等会儿再叫我试试吧。'
                    await send(answer)
                else:
                    sent = await self.image_handler(key, answer)
                    answer = f'搜图“{answer.keyword}”，本轮实际发送了 {sent} 张图片。'
            else:
                if picture_note:
                    answer = picture_note + '\n' + answer
                await send(answer)
            if pictures:
                self.last_pictures[key] = (clock, pictures)
                self.last_pictures.move_to_end(key)
                while len(self.last_pictures) > 32:
                    self.last_pictures.popitem(last=False)
            if self.memory:
                try:
                    self.memory.save_turn(key, saved_text, answer, now)
                except sqlite3.Error as exc:
                    logger.warning(f"写入千夏记忆失败（{type(exc).__name__}）")
            self.history[key] = [*history, user_turn, {"role": "assistant", "content": answer}][-12:]
            self.history.move_to_end(key)
            if len(self.history) > 256:
                self.history.popitem(last=False)

    async def complete(self, messages: list[Turn], *, use_web: bool = False,
                       forced_query: str | None = None, allow_images: bool = False,
                       use_catalog: bool = False) -> str | ImageRequest:
        url = httpx.URL(self.config.qianxia_model_base_url.rstrip("/") + "/chat/completions")
        step_flash = self.config.qianxia_model == "step-3.7-flash" and url.host == "api.stepfun.com"
        try:
            loopback = ip_address(url.host).is_loopback
        except ValueError:
            loopback = url.host.rstrip(".").lower() == "localhost"
        headers = {}
        if self.config.qianxia_model_api_key:
            headers["Authorization"] = f"Bearer {self.config.qianxia_model_api_key}"
        working = [dict(turn) for turn in messages]
        latest_user = next((turn for turn in reversed(messages) if turn.get('role') == 'user'), {})
        user_content = latest_user.get('content', '')
        has_pictures = isinstance(user_content, list) and any(
            isinstance(part, dict) and part.get('type') == 'image_url' for part in user_content)
        enabled = use_web and self.config.qianxia_search_enabled
        images_enabled = allow_images and self.image_ai_enabled and self.image_handler is not None and forced_query is None
        catalog_enabled = use_catalog and forced_query is None
        available_tools = ([CATALOG_TOOL] if catalog_enabled else []) + ([TOOL] if enabled else []) + ([IMAGE_TOOL] if images_enabled else [])
        if enabled:
            if working and working[0]['role'] == 'system':
                working[0]['content'] += instructions()
            else:
                working.insert(0, {'role': 'system', 'content': instructions()})
        question = text_content(user_content)
        catalog_draft = None
        catalog_fallback = None
        deferred_search = None
        maximum_question = None
        games = games_in(question)
        game_note = ''
        if 'ongeki' in games:
            game_note = ('音击、音擊、音撃和オンゲキ都指世嘉的 ONGEKI。SOUND VOLTEX（SDVX）是另一款游戏。'
                         '曲名、作者、难度和收录情况按本轮查到的对应游戏曲库或可靠资料回答，不能凭简称猜。')
            if working and working[0]['role'] == 'system':
                working[0]['content'] += '\n' + game_note
            else:
                working.insert(0, {'role': 'system', 'content': game_note})
        if use_web or use_catalog:
            charts = []
            user_turns = [text_content(t.get('content')) for t in messages if t.get('role') == 'user']
            try:
                maximum_question = resolve_maximum_question(user_turns)
                list_maxima = bool(maximum_question and maximum_list_followup(question))
                summary = maximum_constant_summary(maximum_question) if maximum_question else None
                if not has_pictures and games == {'ongeki'}:
                    game_question = ONGEKI_NAME.sub('', question, count=1).strip()
                    if re.fullmatch(r'(?:是什么(?:游戏)?|是啥(?:游戏)?|英文(?:名|叫什么)|英文名(?:是什么|叫什么))\s*[?？。]*', game_question):
                        summary = '音击就是世嘉的 ONGEKI，日文写作オンゲキ。'
                    elif re.fullmatch(r'(?:是|是不是)\s*(?:SOUND\s*VOLTEX|SDVX)\s*(?:吗|么)?\s*[?？。]*', game_question, re.I):
                        summary = '音击是世嘉的 ONGEKI，SOUND VOLTEX 是另一款游戏。'
                if summary is None and not list_maxima:
                    summary = ongeki_difficulty_summary(maximum_question or question)
                if summary is None:
                    charts = chart_results(user_turns, jp_maimai_path=self.config.qianxia_maimai_jp_cache)
                if not charts and not summary and detail_followup(question):
                    last_answer = next((text_content(t.get('content')) for t in reversed(messages)
                                        if t.get('role') == 'assistant'), '')
                    titles = list(dict.fromkeys(re.findall(r'《([^《》]{1,100})》', last_answer)))
                    if len(titles) == 1:
                        charts = chart_results([titles[0], question], jp_maimai_path=self.config.qianxia_maimai_jp_cache)
                catalog_draft = summary
            except (OSError, ValueError, KeyError, TypeError) as exc:
                logger.warning(f'千夏读取本地曲库失败（{type(exc).__name__}）')
            else:
                if not has_pictures and not maximum_question and detail_followup(question) and re.search(r'难度|等级|定数|几级|[绿黄红紫白]谱', question):
                    if not charts:
                        catalog_fallback = '你问的是哪首歌、哪个游戏的谱面呀？'
                        if not catalog_enabled:
                            return catalog_fallback
                    elif '定数' in question:
                        return '我查到的是标示等级，手头的资料没有核实这张谱的定数。'
                    else:
                        return catalog_reply(question, charts)
                if charts and not has_pictures:
                    trace('catalog', question, count=len(charts), urls=list(dict.fromkeys(item.url for item in charts)))
                    catalog_draft = catalog_reply(maximum_question or question, charts, list_maxima=list_maxima)
                    if list_maxima:
                        return catalog_draft
                if charts:
                    catalog_note = '\n本轮匹配的曲库资料：' + evidence(question, charts[:6])
                    if working and working[0]['role'] == 'system':
                        working[0]['content'] += catalog_note
                    else:
                        working.insert(0, {'role': 'system', 'content': catalog_note})
            if games and not charts and catalog_draft is None:
                if not enabled:
                    names = '、'.join(GAME_LABELS[game] for game in GAME_LABELS if game in games)
                    catalog_fallback = catalog_fallback or f'我在手头的{names}曲库里没找到能对上的条目。'
                    if not catalog_enabled:
                        catalog_draft = catalog_fallback
                elif not has_pictures:
                    if catalog_enabled:
                        deferred_search = question
                    else:
                        forced_query = forced_query or question
        if forced_query is not None and not enabled and catalog_draft is None:
            return '我这边还没开联网搜索，暂时查不了这个。'
        if images_enabled and re.search(r'(?:不要|别|不需要|不用)(?:真的|实际|现在|立刻)?(?:发|搜|找)(?:图|图片)|先别发',question):
            images_enabled = False
            available_tools.remove(IMAGE_TOOL)
        if images_enabled:
            tool_note = ('\n你可以调用 search_images 搜索并实际发送图片。用户说“来5张某角色”等省略图片二字的请求也能理解。'
                         '从本轮话和近期上下文确认角色及张数，未说数量时为1，每轮最多5张。'
                         '明确要求看图就实际调用工具，不要只口头答应或编造图片链接。'
                         '用户仅问有没有功能、引用别人的话、讨论假设、明确说不要发图时，不调用。')
            if working and working[0]['role'] == 'system':
                working[0]['content'] += tool_note
            else:
                working.insert(0,{'role':'system','content':tool_note})
        if enabled and not has_pictures and forced_query is None and not (images_enabled and re.search(r'张|幅|图|壁纸|picture|image',question,re.I)):
            required_query = self.web.required_query(question)
            if catalog_enabled and (games or any(games_in(turn) for turn in user_turns[-3:])):
                deferred_search = required_query or deferred_search
            else:
                forced_query = required_query
        sources = []
        async with httpx.AsyncClient(timeout=90 if loopback or has_pictures else 30, trust_env=not loopback) as client:
            async def request(turns, tools=False, grounded=False, include_history=True):
                if grounded and include_history and turns and turns[0].get('role') == 'system':
                    recent = [dict(t, content=text_content(t.get('content'))[:700]) for t in messages[:-1]
                              if t.get('role') in {'user', 'assistant'}][-12:]
                    turns = [dict(turns[0], content=turns[0]['content'] + '\n前面的对话用于理解追问。旧回复可能出错，请以本轮资料为准。'), *recent, *turns[1:]]
                body = {'model': self.config.qianxia_model, 'messages': turns}
                if has_pictures:
                    body['max_tokens'] = 400
                if tools:
                    body.update(tools=available_tools, tool_choice='auto', max_tokens=512)
                elif grounded:
                    body['max_tokens'] = 512
                    body['temperature'] = 0
                if step_flash:
                    # The response limit includes the model's reasoning.
                    body.update(reasoning_effort='low', max_tokens=2048)
                response = await client.post(url, headers=headers, json=body)
                response.raise_for_status()
                return response.json()['choices'][0]['message']

            async def style_catalog(body, maximum_question, regional_maxima):
                persona = next((t['content'] for t in messages if t.get('role') == 'system'), '')
                try:
                    message = await request([
                        {'role': 'system', 'content': persona + '\n' + VOICE +
                         '\n像正在 QQ 上跟朋友说话，直接接对方这一句。资料只是你确定的事实，不是台词。'
                         '把事实说成一两句口语。没有问清单时直接说答案，不要说「有这几种呀」「我给你列一下」。'
                         '简称、曲名、游戏、区服和等级照写。问简称时先说这个简称对应哪首；难度属于谱面，不说整首歌是某个难度。'
                         '区服有差异时，逐个说清各自的等级或定数和例子。标示等级和定数分开。说完事实就停，不写链接或来源。'},
                        {'role': 'user', 'content': json.dumps({'对方问': question, '已核对事实': body}, ensure_ascii=False)},
                    ], grounded=True, include_history=not maximum_question)
                    styled = message.get('content')
                    if (isinstance(styled, str) and len(styled) <= max(110, len(body) + 35)
                            and not re.search(r'https?://|来源|^\s*(?:千夏[:：]|#+|根据|以下)', styled)
                            and not re.search(r'有这几种|我给你列一下|我(?:玩过|每次|打过|以前玩)', styled)
                            and set(re.findall(r'\d+\+', body)) == set(re.findall(r'\d+\+', styled))
                            and valid_rephrase(body, styled)
                            and (not maximum_question or games_in(styled) <= games_in(maximum_question))
                            and (not regional_maxima or preserves_region_maxima(body, styled))):
                        return styled.strip()
                except (httpx.HTTPError, ValueError, KeyError, TypeError, IndexError):
                    pass
                return body

            if catalog_draft is not None:
                regional_maxima = bool(maximum_question and (charts or '定数' in maximum_question)
                                       and (games_in(maximum_question) != {'ongeki'} or '定数' in maximum_question))
                return await style_catalog(catalog_draft, maximum_question, regional_maxima)

            if forced_query is not None:
                calls = [{'id': 'forced-web-search', 'type': 'function', 'function': {
                    'name': 'web_search', 'arguments': json.dumps({'query': forced_query})}}]
                message = {'role': 'assistant', 'content': None, 'tool_calls': calls}
            else:
                selection = working
                if images_enabled and len(working) > 6:
                    selection = [working[0], *[{**turn,'content':text_content(turn.get('content',''))[:450]}
                                 for turn in working[1:-1][-4:]], working[-1]]
                message = await request(selection, tools=bool(available_tools))
                calls = message.get('tool_calls') if available_tools else None
                if catalog_enabled and calls:
                    catalog_calls = [call for call in calls if call.get('function', {}).get('name') == CATALOG_TOOL['function']['name']]
                    if catalog_calls:
                        args = None
                        try:
                            args = json.loads(catalog_calls[0]['function']['arguments'])
                            result = catalog_tool_result(args, jp_maimai_path=self.config.qianxia_maimai_jp_cache) if isinstance(args, dict) else None
                        except (OSError, ValueError, KeyError, TypeError) as exc:
                            logger.warning(f'千夏曲库工具查询失败（{type(exc).__name__}）')
                            result = None
                        trace('catalog_tool', question, matched=result is not None)
                        if result:
                            facts, maximum, list_maxima = result
                            if list_maxima:
                                return facts
                            return await style_catalog(facts, maximum, bool(maximum))
                        calls = [call for call in calls if call not in catalog_calls]
                        if not calls and not enabled:
                            return catalog_fallback or '曲库里没对上，你说的是哪款游戏或哪首歌呀？'
                        if not calls:
                            query = args.get('query') if isinstance(args, dict) else None
                            deferred_search = query if isinstance(query, str) and query.strip() else question
                if not calls and catalog_fallback and not deferred_search:
                    return catalog_fallback
                if enabled and not calls and (deferred_search or (not has_pictures and needs_lookup(message.get('content') or '', question))):
                    # Discard the uncertain draft; it is neither sent nor used as evidence.
                    calls = [{'id': 'uncertainty-web-search', 'type': 'function', 'function': {
                        'name': 'web_search', 'arguments': json.dumps({'query': (deferred_search or question).strip()[:160]})}}]
                    message = {'role': 'assistant', 'content': None, 'tool_calls': calls}
            if calls:
                first = calls[0].get('function',{}) if isinstance(calls,list) and isinstance(calls[0],dict) else {}
                if images_enabled and isinstance(first,dict) and first.get('name') == 'search_images':
                    try:
                        return ImageRequest.from_tool(first.get('arguments','{}'))
                    except (ValueError,TypeError):
                        return '关键词和张数没对上，一轮可以找1到5张，告诉我想看谁就好。'
                for index, call in enumerate(calls):
                    function = call.get('function', {})
                    if index > 0 or function.get('name') != 'web_search':
                        continue
                    else:
                        try:
                            arguments = json.loads(function.get('arguments', '{}'))
                            query = arguments.get('query')
                            sources = self.web.recall(query) if isinstance(query, str) else []
                            from_cache = bool(sources)
                            if from_cache:
                                trace('knowledge_hit', question, count=len(sources))
                            else:
                                sources = await self.web.search(query)
                            trace('search', question, count=len(sources), urls=[r.url for r in sources])
                            sources = await self.web.read(query, sources)
                            trace('read', question, kinds=[r.content_kind for r in sources], lengths=[len(r.snippet) for r in sources])
                        except EmptySearch:
                            self.web.note_unanswered(query)
                            return UNKNOWN
                        except (SearchError, ValueError, AttributeError, TypeError) as exc:
                            logger.warning(f'千夏联网搜索失败（{type(exc).__name__}）')
                            return FAILURE
                if not sources:
                    return UNKNOWN
                # A compact shared character voice keeps replies natural while
                # current evidence stays isolated from old answers in history.
                async def read_answer(search_query, rows, *, expanded=False):
                    if expanded:
                        from dataclasses import replace
                        rows = [replace(row, snippet=row.body if step_flash else row.body[:1800]) if row.body else row for row in rows]
                    reader_text = json.dumps({
                        'question': question[:1200], 'retrieval': json.loads(evidence(search_query, rows)),
                    }, ensure_ascii=False)
                    reader_content = (visual_content(reader_text, [p['image_url']['url'] for p in user_content
                                      if p.get('type') == 'image_url']) if has_pictures else reader_text)
                    return await request([
                        {'role': 'system', 'content': VOICE + '\n' + reading_instructions() + '\n' + game_note
                         + (VISION_NOTE + '图片也属于本轮证据。' if has_pictures else '')},
                        {'role': 'user', 'content': reader_content},
                    ], grounded=True)

                message = await read_answer(query, sources)
                draft = message.get('content')
                if isinstance(draft, str) and unverified(draft, sources) and any(r.body for r in sources):
                    message = await read_answer(query, sources, expanded=True)
                    draft = message.get('content')
                if from_cache and (not isinstance(draft, str) or unverified(draft, sources)):
                    try:
                        sources = await self.web.read(query, await self.web.search(query))
                    except EmptySearch:
                        return UNKNOWN
                    except SearchError:
                        return FAILURE
                    from_cache = False
                    message = await read_answer(query, sources, expanded=True)
                    draft = message.get('content')
                trace('reader', question, refused=not isinstance(draft, str) or unverified(draft, sources))
                if not has_pictures and isinstance(draft, str) and unverified(draft, sources):
                    retry_query = None
                    try:
                        extracted = await request([
                            {'role': 'system', 'content': quote_instructions()},
                            {'role': 'user', 'content': json.dumps({
                                'question': question[:1200], 'retrieval': json.loads(evidence(query, sources)),
                            }, ensure_ascii=False)},
                        ], grounded=True)
                        raw = extracted.get('content')
                        recovered = recover_quotes(raw, sources)
                        if not recovered:
                            retry_query = recovery_search_query(raw, query)
                    except (httpx.HTTPError, ValueError, KeyError, TypeError, IndexError):
                        recovered = None
                    trace('quote_recovery', question, accepted=bool(recovered))
                    if recovered:
                        draft = recovered
                        message = {'content': draft}
                    elif retry_query:
                        try:
                            retry_sources = await self.web.read(retry_query, await self.web.search(retry_query))
                            trace('search_retry', question, count=len(retry_sources), urls=[r.url for r in retry_sources])
                            if retry_sources:
                                candidate = await read_answer(retry_query, retry_sources, expanded=True)
                                text = candidate.get('content')
                                if isinstance(text, str) and text.strip() and not unverified(text, retry_sources):
                                    message, draft, sources = candidate, text, retry_sources
                        except (SearchError, httpx.HTTPError, ValueError, KeyError, TypeError, IndexError):
                            trace('search_retry', question, outcome='failed')
                if not from_cache and isinstance(draft, str) and not unverified(draft, sources):
                    self.web.remember(query, sources, draft)
                if (self.config.qianxia_web_persona_enabled and isinstance(draft, str)
                        and not unverified(draft, sources)):
                    # Facts are already read. The voice pass sees no raw webpages,
                    # and its output must preserve the listed names and numbers.
                    try:
                        styled = await request([
                            {'role': 'system', 'content': VOICE +
                             '下面是已经核对过的答案，只把它改成千夏自然对朋友说的话，不重新回答或补知识。'
                             '保留所有正确条目、曲名、型号、数字和地区版本。'
                             '原文里形如[1]的来源编号是内部校验标记，请原样保留在对应事实后，发送时程序会处理。'
                             '删掉报告开场、免责声明、完整性讨论、排除项分析和操作建议；不要引入被排除的项目。'
                             '直接接话给答案，不重复整句问题。只有对方明确问网址时保留正文对应链接，不写来源列表。'},
                            {'role': 'user', 'content': json.dumps({'question': question[:300], 'draft': fact_lines(draft)}, ensure_ascii=False)},
                        ], grounded=True, include_history=False)
                        text = styled.get('content')
                        message = {'content': text if isinstance(text, str) and valid_rephrase(draft, text)
                                   else short_fallback(draft)}
                    except (httpx.HTTPError, ValueError, KeyError, TypeError, IndexError):
                        message = {'content': short_fallback(draft)}
        answer = message.get('content')
        if not isinstance(answer, str) or not answer.strip():
            raise ValueError("模型返回空文本")
        if sources and unverified(answer, sources):
            self.web.note_unanswered(query)
            trace('final', question, outcome='unknown')
            return UNKNOWN
        if sources:
            trace('final', question, outcome='answer', length=len(answer))
        return display_search_answer(answer, question) if sources else answer.strip()


config = get_plugin_config(Config)
chat = Chat(config, memory_store())
matcher = on_message(priority=99, block=False)
pending: dict[tuple[int, int], asyncio.Task] = {}
last_auto: dict[tuple[int, int], float] = {}
last_question: dict[tuple[int, int], float] = {}


@event_preprocessor
async def cancel_pending_when_addressed(event: GroupMessageEvent | PrivateMessageEvent):
    # Runs before menu/Pixiv matchers too, so a direct call cannot leave an
    # older random reply queued behind the requested answer.
    if isinstance(event, GroupMessageEvent) and conversation_key(event, config.qianxia_groups) is not None:
        task = pending.pop((event.self_id, event.group_id), None)
        if task is not None:
            task.cancel()


async def send_text(text: str) -> None:
    await matcher.send(MessageSegment.text(text))


def proactive_allowed(event: GroupMessageEvent, text: str, settings: Config) -> bool:
    return (
        settings.qianxia_proactive_enabled
        and bool(text) and not text.startswith("/") and event.user_id != event.self_id
        and (not settings.qianxia_proactive_groups or event.group_id in settings.qianxia_proactive_groups)
        and (not settings.qianxia_groups or event.group_id in settings.qianxia_groups)
    )


RHYTHM_LOOKUP = re.compile(
    r'(?:哪|什么)(?:首|曲|歌|谱)|(?:哪张|哪些)(?:谱面|曲|歌)|(?:多少|几)级|'
    r'(?:谱面|难度|定数|等级|曲库|别名|收录|曲名|歌名).*(?:哪些|多少|几级|是什么|是啥|叫什么|多高)|'
    r'(?:最高|最难)(?:的)?(?:等级|难度|谱面)\s*[？?]$|'
    r'(?:查(?:一下)?|列出|列举).*(?:谱面|难度|定数|曲库|别名|收录)'
)
PROACTIVE_QUESTION = re.compile(
    r'[？?]|(?:吗|么)[。！!…\s]*$|怎么|如何|为什么|为啥|啥意思|是什么|是啥|是不是|有没有|能不能|要不要|'
    r'^\s*(?:来|想)?聊聊'
)


def rhythm_lookup_question(text: str) -> bool:
    return bool(RHYTHM_LOOKUP.search(text))


def matches_interest(text: str, settings: Config) -> bool:
    normalized = text.casefold()
    return any(keyword in normalized for value in settings.qianxia_proactive_keywords
               if (keyword := value.strip().casefold()))


def proactive_catalog_question(text: str, settings: Config) -> bool:
    if not (rhythm_lookup_question(text) or ASK_SUFFIX.search(text)):
        return False
    if games_in(text) and rhythm_lookup_question(text):
        return True
    try:
        return bool(chart_results([text], jp_maimai_path=settings.qianxia_maimai_jp_cache))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        logger.warning(f'千夏读取本地曲库失败（{type(exc).__name__}）')
        return False


def proactive_trigger(text: str, settings: Config) -> bool:
    if games_in(text) and not (rhythm_lookup_question(text) or PROACTIVE_QUESTION.search(text)):
        return False
    return matches_interest(text, settings) or random.random() < settings.qianxia_proactive_probability


async def proactive_reply(bot: Bot, key: ConversationKey, text: str, *, immediate=False, use_catalog=False) -> None:
    group = key[1]
    if group is None:
        return
    try:
        if not immediate:
            await asyncio.sleep(config.qianxia_proactive_delay)

        async def send(answer: str):
            await bot.send_group_msg(group_id=group, message=MessageSegment.text(answer))

        await chat.reply(key, text, send, allow_web=False, allow_catalog=use_catalog)
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, KeyError, IndexError, TypeError,
            ActionFailed, NetworkError) as exc:
        logger.warning(f"千夏主动接话失败（{type(exc).__name__}）")
    finally:
        scope = (key[0], group)
        if pending.get(scope) is asyncio.current_task():
            pending.pop(scope, None)


@matcher.handle()
async def handle_message(bot: Bot, event: PrivateMessageEvent | GroupMessageEvent):
    key = conversation_key(event, config.qianxia_groups)
    text = message_text(event)
    if event.get_plaintext().strip().startswith("/"):
        return
    if isinstance(event, GroupMessageEvent):
        scope = (event.self_id, event.group_id)
        if (event.user_id != event.self_id
                and (not config.qianxia_groups or event.group_id in config.qianxia_groups)):
            from plugins.qianxia_feed import video_share_reason
            reply_id = event.reply.message_id if event.reply is not None else None
            if reason := video_share_reason(event.group_id, text, reply_id=reply_id):
                if scope in pending:
                    pending.pop(scope).cancel()
                await send_text(reason)
                return
        if key is not None and scope in pending:
            pending.pop(scope).cancel()
        if key is None and proactive_allowed(event, text, config):
            now = time.monotonic()
            auto_key = (event.self_id, event.group_id, event.user_id)
            catalog_question = proactive_catalog_question(text, config)
            interest_question = PROACTIVE_QUESTION.search(text) and matches_interest(text, config)
            if catalog_question or interest_question:
                if now - last_question.get(scope, -float('inf')) >= 5:
                    last_question[scope] = last_auto[scope] = now
                    if scope in pending:
                        pending.pop(scope).cancel()
                    await proactive_reply(bot, auto_key, text, immediate=True, use_catalog=catalog_question)
                return
            if (scope not in pending
                    and now - last_auto.get(scope, -float("inf")) >= config.qianxia_proactive_cooldown
                    and proactive_trigger(text, config)):
                last_auto[scope] = now
                pending[scope] = asyncio.create_task(proactive_reply(bot, auto_key, text))
    if key is None:
        return
    try:
        picture_message = has_images(event)
        if not text and not picture_message:
            return
        await chat.reply(key, text, send_text,
                         load_pictures=(lambda: chat.vision.read(bot, event)) if picture_message else None)
    except httpx.TimeoutException as exc:
        logger.warning(f"千夏模型请求超时（{type(exc).__name__}）")
        await send_text("这次我想得有点久，没来得及回你。等会儿再试一下吧。")
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, KeyError, IndexError, TypeError) as exc:
        logger.warning(f"千夏模型请求失败（{type(exc).__name__}）")
        await send_text(CONNECT_FAILURE)
