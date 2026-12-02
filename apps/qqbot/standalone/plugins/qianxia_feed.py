"""Periodically share rhythm-game news and cosplay from public posts."""
import asyncio
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timedelta
from io import BytesIO
import json
from pathlib import Path
import random
import re
import time
from urllib.parse import urlsplit

import httpx
from bilibili_api import dynamic as bili_dynamic, search as bili_search, video as bili_video
from nonebot import get_bot, get_driver, get_plugin_config, logger
from nonebot.adapters.onebot.v11 import Message, MessageSegment
from PIL import Image
from pydantic import Field

from qianxia_account import AccountConfig
from qianxia_jp import SGT
from qianxia_web import Search, SearchConfig, SearchError, clean


class FeedConfig(SearchConfig):
    qianxia_feed_group: int | None = Field(default=None, gt=0)
    qianxia_feed_bangdream_enabled: bool = False
    qianxia_feed_bangdream_min_comments: int = Field(default=100, ge=0)
    qianxia_feed_bili_min_coins: int = Field(default=20, ge=0)
    qianxia_feed_bili_min_favorites: int = Field(default=50, ge=0)
    qianxia_feed_xhs_enabled: bool = False


config = get_plugin_config(FeedConfig)
account = get_plugin_config(AccountConfig)
driver = get_driver()
search = Search(config)
state = config.qianxia_maimai_jp_cache.with_name('feed-history.json')
bangdream_state = state.with_name('bangdream-feed-history.json')
task: asyncio.Task | None = None
bangdream_task: asyncio.Task | None = None
delivery_lock = asyncio.Lock()
bangdream_delivery_lock = asyncio.Lock()

TOPIC = re.compile(r'舞萌|maimai|中二节奏|chunithm|チュウニズム|音[击撃擊]|ongeki|オンゲキ|音游|日向千夏|皇城[刹剎]那|珠洲島有栖', re.I)
MAIMAI_ROLE = re.compile(r'白法院|百合咲|纱露朵|莎露朵|咪璐库|埃佩鲁|骑士盐|阿希德|みるく|しゃま|prism代看板娘', re.I)
MAIMAI = re.compile(r'舞萌|maimai|' + MAIMAI_ROLE.pattern, re.I)
MAIMAI_COSTUME = re.compile(r'看板娘|骑士盐|(?:KoP|PRISM|FESTiVAL).{0,12}(?:纱露朵|莎露朵|白法院|百合咲|咪璐库)', re.I)
VIRTUAL_COSTUME = re.compile(r'赛博出勤|模型|捏脸|MMD|虚拟换装|AI\s*cos', re.I)
MAIMAI_COS = re.compile(r'(?:舞萌(?:\s*DX)?|maimai)\s*[/·|｜：:\s]*\s*cos(?:play)?', re.I)
MAIMAI_GAMEPLAY = re.compile(r'(?:打|玩|后面有|游玩)\s*(?:舞萌|maimai)|舞萌(?:DX)?\s*手元|拼机', re.I)
BANGDREAM_NAME = re.compile(
    r'高松灯|凑企鹅|臭企鹅|香企鹅|爱音|愛音|千早|素世|爽世|长崎|長崎|立希|椎名|乐奈|楽奈|'
    r'若叶|若葉|小睦|睦头|睦頭|祥子|丰川|豐川|初华|初華|八幡|海铃|海鈴|喵梦|喵夢|弦卷心|凑友希那|'
    r'湊友希那|丸山彩|白鹭千圣|户山香澄|广町|母鸡卡'
)
BANGDREAM_TOPIC = re.compile(r'邦邦|邦多利|bang\s*dream|mygo|ave\s*mujica|颂乐人偶|母鸡卡', re.I)
BANGDREAM_MEME = re.compile(r'凑企鹅|臭企鹅|香企鹅|咕咕嘎嘎|五字(?:ID)?神人|神人五字(?:ID)?|祥袜|豪猫', re.I)
BANGDREAM_STYLE = re.compile(r'抽象|整活|神人|鬼畜|沙雕|恶搞|搞笑|填词|MAD|二创', re.I)
SHARE_QUESTION = re.compile(
    r'(?:为什么|为啥).{0,26}(?:刷|找|搜|看到|挑|分享|推|发)|'
    r'(?:怎么|咋|如何|哪(?:里|儿)).{0,24}(?:刷到|找到|搜到|看到|翻到|挑到|刷出来|搜出来)'
)
SHARE_REFERENCE = re.compile(r'这(?:个|条|段|部)|刚才|刚刚|视频|链接')
NEWS = re.compile(r'公告|更新|版更|新曲|追加乐曲|联动|赛事|报名|停机|维护|正式上线|大会')
COS = re.compile(r'(?<![a-z0-9])cos(?:play)?(?![a-z0-9])|出角|正片', re.I)
SKIP = re.compile(r'愚人节|整活|恶搞|假新闻|AI生成|禁止转载|未授权勿搬')
BILI_POST = re.compile(r'/(?:opus/[0-9]+|read/cv[0-9]+|video/(?:av[0-9]+|BV[a-zA-Z0-9]{10}))/?')
XHS_POST = re.compile(r'/(?:explore|discovery/item)/([a-f0-9]{24})/?')
IMAGE_LIMIT = 5 * 1024 * 1024
XHS_API = 'http://127.0.0.1:18060/api/v1'
XHS_COOKIES = Path(__file__).resolve().parents[1] / 'data/xiaohongshu-mcp/cookies.json'
SHARE_LINES = {
    'video': (
        '欸，刚刷到{author}《{title}》，这段舞萌 Cos 想给你们也看看！',
        '打歌歇口气，来看{author}《{title}》～',
        '舞萌同好来瞅一眼！{author}《{title}》我贴这儿啦。',
        '《{title}》来啦！{author}这段舞萌 Cos，想看的戳下面。',
    ),
    'bangdream': (
        '欸，{author}《{title}》我贴这儿了，蹲邦邦整活的来看看！',
        '这回刷到{author}《{title}》～你们也来瞅一眼。',
        '打歌歇口气，来点邦邦整活。{author}《{title}》在这儿！',
        '给你们递个邦邦视频：{author}《{title}》。',
    ),
    'photo': (
        '翻到张 Cos 照，想给你们也看看！',
        '我把这张 Cos 照也贴群里啦。',
        '欸，有张 Cos 照可以一起看看。',
    ),
    'news': (
        '刚看到一条音游消息，群里也说一声～',
        '蹲音游新消息的来瞅一眼！',
        '打歌前顺手瞄一眼这条消息呀。',
    ),
}
last_share_line: dict[str, str] = {}


@dataclass(frozen=True)
class Post:
    key: str
    url: str
    title: str
    platform: str
    author: str = ''
    xsec_token: str = ''


@dataclass(frozen=True)
class PostMedia:
    video_url: str = ''
    image_urls: tuple[str, ...] = ()
    author: str = ''


def public_post(url: str, title: str, *, author: str = '') -> Post | None:
    parsed = urlsplit(url)
    if parsed.scheme != 'https' or parsed.netloc != parsed.hostname:
        return None
    if parsed.hostname in {'bilibili.com', 'www.bilibili.com', 't.bilibili.com'}:
        path = '/opus' + parsed.path if parsed.hostname == 't.bilibili.com' else parsed.path
        match = BILI_POST.fullmatch(path)
        return Post('bili:' + path.strip('/'), url, title, 'B站', author) if match else None
    if parsed.hostname in {'xiaohongshu.com', 'www.xiaohongshu.com'} and (match := XHS_POST.fullmatch(parsed.path)):
        return Post('xhs:' + match[1], url, title, '小红书', author)
    return None


async def limited_get(client: httpx.AsyncClient, url: str, limit: int) -> bytes:
    async with client.stream('GET', url, follow_redirects=False) as response:
        response.raise_for_status()
        body = bytearray()
        async for chunk in response.aiter_bytes():
            body.extend(chunk)
            if len(body) > limit:
                return b''
        return bytes(body)


async def xhs_api(route: str, payload: dict) -> dict:
    async with httpx.AsyncClient(trust_env=False, timeout=35) as client:
        response = await client.post(XHS_API + route, json=payload)
        response.raise_for_status()
        return response.json()['data']


async def xhs_page(client: httpx.AsyncClient, post: Post) -> str:
    if not post.xsec_token:
        body = await limited_get(client, post.url, 2 * 1024 * 1024)
        return body.decode('utf-8', errors='replace')
    stored = json.loads(XHS_COOKIES.read_text(encoding='utf-8'))
    cookies = httpx.Cookies()
    for item in (stored.get('cookies', []) if isinstance(stored, dict) else stored) or []:
        domain = item.get('domain', '')
        if domain.lstrip('.') in {'xiaohongshu.com', 'www.xiaohongshu.com'}:
            cookies.set(item['name'], item['value'], domain=domain, path=item.get('path') or '/')
    if not any(cookie.name in {'web_session', 'web_session_v2'} and cookie.value for cookie in cookies.jar):
        return ''
    note_id = post.key.removeprefix('xhs:')
    if not re.fullmatch(r'[a-f0-9]{24}', note_id):
        return ''
    url = httpx.URL(f'https://www.xiaohongshu.com/explore/{note_id}', params={
        'xsec_token': post.xsec_token, 'xsec_source': 'pc_feed',
    })
    async with httpx.AsyncClient(timeout=8, proxy=config.qianxia_search_proxy or None, cookies=cookies) as reader:
        body = await limited_get(reader, str(url), 2 * 1024 * 1024)
    return body.decode('utf-8', errors='replace')


def xhs_note_from_page(html: str, note_id: str) -> dict:
    script = html.partition('window.__INITIAL_STATE__')[2].split('</script>', 1)[0]
    marker = re.search(r'"noteDetailMap"\s*:\s*', script)
    if marker is None:
        return {}
    # The surrounding JavaScript can contain new Map() and other non-JSON values.
    source = re.sub(r':\s*undefined(?=\s*[,}])', ':null', script[marker.end():])
    notes, _ = json.JSONDecoder().raw_decode(source)
    entry = notes.get(note_id) if isinstance(notes, dict) else None
    note = entry.get('note') if isinstance(entry, dict) else None
    return note if isinstance(note, dict) else {}


async def xhs_cosplay() -> list[Post]:
    if not config.qianxia_feed_xhs_enabled:
        return []
    keywords = ('音击 cos 正片', '舞萌 cos 正片', '中二节奏 cos 正片')
    keyword = keywords[(datetime.now(SGT).hour - 9) % len(keywords)]
    try:
        data = await xhs_api('/feeds/search', {
            'keyword': keyword, 'filters': {'sort_by': '最新', 'note_type': '图文', 'publish_time': '半年内'},
        })
    except (httpx.HTTPError, KeyError, ValueError, TypeError) as exc:
        logger.debug(f'小红书站内搜索失败（{type(exc).__name__}）')
        return []
    posts = []
    for row in data.get('feeds') or []:
        note_id, token = row.get('id', ''), row.get('xsecToken', '')
        card = row.get('noteCard') or {}
        title = clean(str(card.get('displayTitle') or ''), 100)
        if (not re.fullmatch(r'[a-f0-9]{24}', note_id) or not token or card.get('type') != 'normal'
                or not COS.search(title) or SKIP.search(title)):
            continue
        author = clean(str((card.get('user') or {}).get('nickname') or ''), 40)
        posts.append(Post(f'xhs:{note_id}', f'https://www.xiaohongshu.com/explore/{note_id}',
                          title, '小红书', author, token))
    return posts


def is_maimai_cos(title: str, description: str = '') -> bool:
    text = title + ' ' + description
    if (not MAIMAI.search(text) or not (COS.search(text) or MAIMAI_COSTUME.search(title))
            or SKIP.search(text) or VIRTUAL_COSTUME.search(title)):
        return False
    if MAIMAI_ROLE.search(title):
        return True
    if MAIMAI_GAMEPLAY.search(title):
        return False
    return bool((MAIMAI.search(title) and (COS.search(title) or MAIMAI_COSTUME.search(title))) or MAIMAI_COS.search(text))


async def search_bili_videos(queries, matches, *, comments_first: bool = False) -> list[Post]:
    workers = asyncio.Semaphore(3)

    async def lookup(query, order, page):
        async with workers:
            return await asyncio.wait_for(bili_search.search_by_type(
                query, search_type=bili_search.SearchObjectType.VIDEO,
                order_type=order, page=page, page_size=22,
            ), timeout=12)

    if comments_first:
        lookups = [(query, bili_search.OrderVideo.TOTALRANK, 1) for query in queries]
        lookups.extend((query, bili_search.OrderVideo.STOW, 1) for query in queries[:5])
        lookups.extend((query, bili_search.OrderVideo.TOTALRANK, 2) for query in queries[:6])
    else:
        lookups = [(query, bili_search.OrderVideo.STOW, 1) for query in queries]
    results = await asyncio.gather(*(lookup(query, order, page) for query, order, page in lookups), return_exceptions=True)
    candidates: dict[str, tuple[tuple[int, ...], Post]] = {}
    for result in results:
        if not isinstance(result, dict):
            continue
        for row in result.get('result') or []:
            title = clean(str(row.get('title') or ''), 100)
            description = clean(str(row.get('description') or ''), 450)
            author = clean(str(row.get('author') or ''), 40)
            if not matches(author, title, description, str(row.get('tag') or '')):
                continue
            post = public_post(f'https://www.bilibili.com/video/{row.get("bvid", "")}/', title,
                               author=author)
            if post is not None:
                favorites = str(row.get('favorites') or '')
                score = (int(favorites) if favorites.isdecimal() else 0,)
                if comments_first:
                    comments = str(row.get('review') or '')
                    score = (int(comments) if comments.isdecimal() else 0, *score)
                current = candidates.get(post.key)
                if current is None or score > current[0]:
                    candidates[post.key] = (score, post)
    return [post for _, post in sorted(candidates.values(), key=lambda item: item[0], reverse=True)]


async def search_bili_cosplay() -> list[Post]:
    queries = ('舞萌 cos 正片', 'maimai cosplay', '舞萌 看板娘 cos', '舞萌 百合咲 cos', '舞萌 纱露朵 cos')
    return await search_bili_videos(queries, lambda _author, title, desc, _tags: is_maimai_cos(title, desc))


def is_bangdream_meme(author: str, title: str, description: str, tags: str) -> bool:
    if not re.fullmatch(r'[\u3400-\u9fff]{5}', author) or not BANGDREAM_NAME.search(author):
        return False
    text = ' '.join((title, description, tags))
    return bool(BANGDREAM_MEME.search(text) or (
        (BANGDREAM_TOPIC.search(text) or BANGDREAM_NAME.search(title)) and BANGDREAM_STYLE.search(text)
    ))


async def search_bangdream_videos() -> list[Post]:
    queries = (
        '凑企鹅 高松灯', '五字神人 MyGO', '邦邦 五字ID 整活', '要乐奈 抽象', '若叶睦 抽象',
        '丰川祥子 整活', '千早爱音 鬼畜', '长崎素世 抽象', '椎名立希 整活', '喵梦亲 整活',
        '八幡海铃 抽象', '凑企鹅 咕咕嘎嘎', '豪猫 邦邦', '母鸡卡 神人',
    )
    return await search_bili_videos(queries, is_bangdream_meme, comments_first=True)


async def post_media(client: httpx.AsyncClient, post: Post) -> PostMedia:
    if post.key.startswith('bili:video/'):
        return PostMedia(video_url=post.url, author=post.author)
    if post.key.startswith('bili:opus/'):
        dynamic_id = int(post.key.removeprefix('bili:opus/'))
        try:
            detail = await asyncio.wait_for(bili_dynamic.Dynamic(dynamic_id).get_info(), timeout=12)
        except Exception as exc:
            logger.debug(f'B站动态读取失败（{type(exc).__name__}）')
            return PostMedia()
        modules = detail['item']['modules']
        author = modules.get('module_author', {}).get('name') or post.author
        major = modules['module_dynamic'].get('major') or {}
        if major.get('type') == 'MAJOR_TYPE_ARCHIVE':
            url = str((major.get('archive') or {}).get('jump_url') or '')
            candidate = public_post('https:' + url if url.startswith('//') else url, post.title)
            if candidate is not None and candidate.key.startswith('bili:video/'):
                return PostMedia(video_url=candidate.url, author=author)
        pictures = (major.get('opus') or {}).get('pics') or (major.get('draw') or {}).get('items') or []
        summary = (major.get('opus') or {}).get('summary') or {}
        if SKIP.search(str(summary.get('text') or '')):
            return PostMedia()
        return PostMedia(image_urls=tuple(pic.get('url') or pic.get('src') or '' for pic in pictures),
                         author=author)
    if not post.key.startswith('xhs:'):
        return PostMedia()
    note_id = post.key.removeprefix('xhs:')
    try:
        note = xhs_note_from_page(await xhs_page(client, post), note_id)
    except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError):
        note = {}
    if not note and post.xsec_token:
        data = await xhs_api('/feeds/detail', {'feed_id': note_id, 'xsec_token': post.xsec_token})
        note = data['data']['note']
    if not note:
        return PostMedia()
    note_title = str(note.get('title') or post.title)
    note_text = note_title + ' ' + str(note.get('desc') or '')
    if post.xsec_token and not TOPIC.search(note_text):
        return PostMedia()
    if SKIP.search(str(note.get('desc') or '')):
        return PostMedia()
    author = (note.get('user') or {}).get('nickname') or post.author
    if note.get('type') == 'video':
        if is_maimai_cos(note_title, str(note.get('desc') or '')):
            return PostMedia(video_url=post.url, author=author)
        return PostMedia()
    if note.get('type') == 'normal':
        pictures = note.get('imageList') or []
        return PostMedia(image_urls=tuple(pic.get('urlDefault') or pic.get('url') or '' for pic in pictures),
                         author=author)
    return PostMedia()


async def download_post_image(client: httpx.AsyncClient, url: str) -> bytes:
    if url.startswith('//'):
        url = 'https:' + url
    if url.startswith('http://'):
        url = 'https://' + url.removeprefix('http://')
    parsed = urlsplit(url)
    if (parsed.scheme != 'https' or parsed.netloc != parsed.hostname
            or not (parsed.hostname or '').endswith(('.hdslb.com', '.xhscdn.com'))):
        return b''
    payload = await limited_get(client, url, IMAGE_LIMIT)
    if payload:
        with Image.open(BytesIO(payload)) as image:
            if image.width * image.height > 20_000_000:
                return b''
            image.verify()
    return payload


async def indexed_posts(host: str, *, news: bool) -> list[Post]:
    terms = '最近7天 舞萌 maimai 中二节奏 音击 更新公告 新曲 音游赛事' if news else '音击 ONGEKI 舞萌 maimai 音游 cos 正片'
    if not news and 'bilibili' in host:
        terms = '舞萌 maimai 看板娘 cos 图文 正片'
    try:
        rows = await search.search(f'site:{host} {terms}')
    except SearchError:
        return []
    candidates = []
    for row in rows:
        title = re.split(r'_哔哩哔哩| - 小红书$', row.title)[0].strip()
        if not TOPIC.search(title + ' ' + row.snippet) or SKIP.search(title + ' ' + row.snippet):
            continue
        post = public_post(row.url, title)
        if post is None or post.platform != ('B站' if 'bilibili' in host else '小红书'):
            continue
        if news:
            try:
                published = datetime.fromisoformat((row.published_at or '').replace('Z', '+00:00'))
                published = published.replace(tzinfo=SGT) if published.tzinfo is None else published
            except ValueError:
                continue
            now = datetime.now(SGT)
            if not NEWS.search(title) or not now - timedelta(days=7) <= published <= now:
                continue
        elif post.platform == 'B站':
            if not post.key.startswith('bili:opus/') or not is_maimai_cos(title, row.snippet):
                continue
        elif not COS.search(title):
            continue
        candidates.append(post)
    return candidates


async def bili_video_engagement(post: Post, *, metric: str = 'coin') -> tuple[int, int] | None:
    video_id = post.key.removeprefix('bili:video/')
    try:
        target = bili_video.Video(bvid=video_id) if video_id.startswith('BV') else bili_video.Video(aid=int(video_id[2:]))
        info = await asyncio.wait_for(target.get_info(), timeout=8)
        stat = info['stat']
        return int(stat[metric]), int(stat['favorite'])
    except Exception as exc:
        logger.debug(f'B站视频数据读取失败（{type(exc).__name__}）')
        return None


def strong_bili_engagement(stats: tuple[int, int] | None) -> bool:
    return (stats is not None and stats[0] >= config.qianxia_feed_bili_min_coins
            and stats[1] >= config.qianxia_feed_bili_min_favorites)


async def rank_bili_videos(posts: list[Post], seen: set[str], *, bangdream: bool = False) -> list[Post]:
    unique = {}
    for post in posts:
        if post.key not in seen:
            unique.setdefault(post.key, post)
    limit = 40 if bangdream else 16
    videos = [post for post in unique.values() if post.key.startswith('bili:video/')][:limit]
    workers = asyncio.Semaphore(4)

    async def read(post):
        async with workers:
            if bangdream:
                return await bili_video_engagement(post, metric='reply')
            return await bili_video_engagement(post)

    stats = await asyncio.gather(*(read(post) for post in videos))
    if bangdream:
        ranked = sorted(
            ((post, pair) for post, pair in zip(videos, stats)
             if pair is not None and pair[0] >= config.qianxia_feed_bangdream_min_comments),
            key=lambda item: item[1], reverse=True,
        )
    else:
        ranked = sorted(
            ((post, pair) for post, pair in zip(videos, stats) if strong_bili_engagement(pair)),
            key=lambda item: (min(item[1]), sum(item[1])),
            reverse=True,
        )
    slots = iter(post for post, _ in ranked)
    candidates = []
    for post in unique.values():
        selected = next(slots, None) if post.key.startswith('bili:video/') else post
        if selected is not None:
            candidates.append(selected)
    return candidates


def share_line(kind: str, **fields: str) -> str:
    previous = last_share_line.get(kind)
    line = random.choice([line for line in SHARE_LINES[kind] if line != previous])
    last_share_line[kind] = line
    return line.format(**fields)


def video_share(post: Post, *, kind: str = 'video') -> Message:
    title = re.sub(r'^【舞萌\s*cos(?:/正片)?】\s*', '', post.title, flags=re.I) or post.title
    author = f'{post.author}的' if post.author else ''
    text = f'{share_line(kind, title=title, author=author)}\n{post.url}'
    return Message(MessageSegment.text(text))


async def collect(seen: set[str]) -> list[tuple[Message, list[str]]]:
    bili_cos, xn, bn, site_cos, xc, bili_pictures = await asyncio.gather(
        search_bili_cosplay(),
        indexed_posts('xiaohongshu.com/explore', news=True),
        indexed_posts('bilibili.com', news=True),
        xhs_cosplay(),
        indexed_posts('xiaohongshu.com/explore', news=False),
        indexed_posts('bilibili.com/opus', news=False),
    )
    deliveries = []
    seen = set(seen)
    if news := next((post for post in [*xn, *bn] if post.key not in seen), None):
        text = f'{share_line("news")}\n{news.title}'
        deliveries.append((Message(MessageSegment.text(text)), [news.key]))
        seen.add(news.key)
    candidates = await rank_bili_videos([*bili_cos, *site_cos, *xc, *bili_pictures], seen)
    async with httpx.AsyncClient(timeout=12, proxy=config.qianxia_search_proxy or None) as client:
        for post in candidates:
            try:
                media = await post_media(client, post)
            except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError):
                continue
            if media.video_url:
                video = public_post(media.video_url, post.title, author=media.author or post.author)
                if video is None or video.key in seen:
                    continue
                if (video.key.startswith('bili:video/') and post.key != video.key
                        and not strong_bili_engagement(await bili_video_engagement(video))):
                    continue
                deliveries.append((video_share(video), list(dict.fromkeys((post.key, video.key)))))
                break
            image = b''
            for url in media.image_urls:
                try:
                    image = await download_post_image(client, url)
                except (httpx.HTTPError, OSError, ValueError, Image.DecompressionBombError):
                    continue
                if image:
                    break
            if image:
                byline = f'（{post.platform} · {media.author}）' if media.author else f'（{post.platform}）'
                caption = MessageSegment.text(f'{share_line("photo")}\n{post.title}{byline}\n')
                deliveries.append((Message(caption + MessageSegment.image(image)), [post.key]))
                break
    return deliveries


def next_opening(now: datetime) -> datetime | None:
    opening = now.replace(hour=9, minute=0, second=0, microsecond=0)
    if now < opening:
        return opening
    if now >= opening.replace(hour=18):
        return opening + timedelta(days=1)
    return None


def write_history(history_file: Path, history: dict) -> None:
    history_file.parent.mkdir(parents=True, exist_ok=True)
    pending_file = history_file.with_suffix('.tmp')
    pending_file.write_text(json.dumps(history, ensure_ascii=False), encoding='utf-8')
    pending_file.replace(history_file)


def video_share_reason(group_id: int, text: str, *, reply_id: int | None = None) -> str | None:
    if group_id != config.qianxia_feed_group or not SHARE_QUESTION.search(text):
        return None
    shares = []
    for path in (state, bangdream_state):
        try:
            entries = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        shares.extend(entries.get('_shares', {}).get(str(group_id), []))
    shares.sort(key=lambda entry: entry['sent_at'], reverse=True)
    if reply_id is not None:
        share = next((entry for entry in shares if str(entry['message_id']) == str(reply_id)), None)
    else:
        share = next((entry for entry in shares if entry['url'] in text), None)
        if share is None and shares and SHARE_REFERENCE.search(text) and time.time() - shares[0]['sent_at'] <= 600:
            share = shares[0]
    if share is None:
        return None
    if share['kind'] == 'bangdream':
        return '我当时在翻邦邦五字 UP 的整活嘛，这条评论挺多，排到了前面，我就顺手发过来啦。'
    if share['kind'] == 'bili_cos':
        return '我在 B 站搜舞萌 Cos 的时候刷到的，这条角色对得上，投币和收藏也挺多，就挑它啦。'
    return '我在找舞萌 Cos 的时候翻到的，觉得群里也有人想看这个角色，就顺手发过来啦。'


async def publish(*, video_only: bool = False, bangdream: bool = False):
    manual_bangdream = video_only and bangdream
    if not manual_bangdream and next_opening(datetime.now(SGT)) is not None:
        return
    try:
        bot = get_bot(str(account.qianxia_bot_qq))
    except (KeyError, ValueError):
        return
    if config.qianxia_feed_group is None:
        return
    history_file = bangdream_state if bangdream else state
    lock = bangdream_delivery_lock if bangdream else delivery_lock
    async with lock:
        history = json.loads(history_file.read_text(encoding='utf-8')) if history_file.exists() else {}
        group = str(config.qianxia_feed_group)
        seen = history.get(group, [])
        if video_only or bangdream:
            posts = await (search_bangdream_videos() if bangdream else search_bili_cosplay())
            ranked = await rank_bili_videos(posts, set(seen), bangdream=bangdream)
            if not ranked:
                return
            post = ranked[0]
            deliveries = [(video_share(post, kind='bangdream' if bangdream else 'video'), [post.key])]
        else:
            deliveries = await collect(set(seen))
        for message, keys in deliveries:
            if not manual_bangdream and next_opening(datetime.now(SGT)) is not None:
                return
            # Remember the post before submission in case OneBot's acknowledgement is lost.
            seen = history[group] = [*seen, *keys][-256:]
            write_history(history_file, history)
            result = await bot.send_group_msg(group_id=config.qianxia_feed_group, message=message)
            last_line = message.extract_plain_text().split('\n')[-1].strip()
            shared = public_post(last_line, '') if last_line.startswith('https://') else None
            message_id = result.get('message_id') if isinstance(result, dict) else None
            if shared is not None and message_id is not None:
                group_shares = history.setdefault('_shares', {}).setdefault(group, [])
                kind = 'bangdream' if bangdream else 'bili_cos' if shared.platform == 'B站' else 'xhs_cos'
                group_shares.append({'message_id': message_id, 'url': shared.url, 'kind': kind,
                                     'sent_at': time.time()})
                del group_shares[:-40]
                write_history(history_file, history)
            if video_only:
                return {'message_id': message_id, 'title': post.title,
                        'url': post.url, 'text': message.extract_plain_text()}


async def publish_bangdream():
    await publish(bangdream=True)


async def feed_loop(run_round=None, *, label='定时分享'):
    run_round = publish if run_round is None else run_round
    while True:
        now = datetime.now(SGT)
        if (opening := next_opening(now)) is not None:
            await asyncio.sleep((opening - now).total_seconds())
            continue
        await asyncio.sleep(random.randint(30, 60) * 60)
        if next_opening(datetime.now(SGT)) is not None:
            continue
        try:
            await run_round()
        except Exception as exc:
            logger.warning(f'千夏{label}失败（{type(exc).__name__}）')


@driver.on_startup
async def start_feed():
    global task, bangdream_task
    if config.qianxia_feed_group is not None:
        task = asyncio.create_task(feed_loop())
        if config.qianxia_feed_bangdream_enabled:
            bangdream_task = asyncio.create_task(feed_loop(publish_bangdream, label='邦邦视频分享'))


@driver.on_shutdown
async def stop_feed():
    tasks = [active for active in (task, bangdream_task) if active is not None]
    for active in tasks:
        active.cancel()
    for active in tasks:
        with suppress(asyncio.CancelledError):
            await active
