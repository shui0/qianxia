"""Look up CHUNITHM and ONGEKI charts in region-specific public catalogs."""
from functools import lru_cache
import html
import json
from pathlib import Path
import re
import unicodedata

from qianxia_web import SearchResult

DATA = Path(__file__).with_name('data')
JP = {'chuni': 'https://chunithm.sega.jp/storage/json/music.json',
      'ongeki': 'https://ongeki.sega.jp/assets/json/music/music.json'}
CN = 'https://maimai.lxns.net/api/v0/chunithm/song/list'
ONGEKI_NAME = re.compile(r'音[击撃擊]|オンゲキ|ongeki', re.I)
GAMES = re.compile(r'中二(?:节奏)?|chunithm|チュウニズム|舞萌|maimai|' + ONGEKI_NAME.pattern, re.I)
REGIONS = re.compile(r'国服|日服|日本版|日本服|国区')
FOLLOW = re.compile(r'那|呢|再问|这首|那首|谱面|难度|定数|等级|多少|别名|master|ultima|lunatic|日服|国服', re.I)
LEVELS = ('BASIC', 'ADVANCED', 'EXPERT', 'MASTER', 'ULTIMA', "WORLD’S END")
MAX_DIFFICULTY = re.compile(
    r'(?:请问|我想问)?\s*(?:目前|现在)?\s*的?\s*(?:(re:master|master|lunatic|ultima)\s*)?'
    r'(?:最高|最难|顶级)(?:的)?\s*(?:难度\s*谱面|谱面\s*难度|谱面|谱子|难度|标示等级|等级|定数|曲目|歌)?'
    r'\s*(?:是什么|是哪[首张]|是哪个|是多少|多少级|多少|几级|到几级)?\s*[呢啊呀？?。！!]*',
    re.I,
)


def ongeki_difficulty_summary(question: str) -> str | None:
    if not ONGEKI_NAME.search(question) or len(GAMES.findall(question)) != 1:
        return None
    topic = REGIONS.sub('', ONGEKI_NAME.sub('', question))
    topic = re.sub(r'分别|[和与及、，,]', '', topic).strip().removeprefix('那').strip()
    match = MAX_DIFFICULTY.fullmatch(topic)
    if not match or (match[1] and match[1].upper() not in {'MASTER', 'LUNATIC'}) or '定数' in topic:
        return None
    domestic = bool(re.search(r'国服|国区', question))
    japanese = bool(re.search(r'日服|日本版|日本服', question))
    unavailable = '音击国服的最高等级还查不到。'
    if domestic and not japanese:
        return '我手头只有音击日服的曲库，国服最高是什么等级还查不到。'

    path = DATA / 'ongeki.json'
    if not path.is_file():
        return '音击（ONGEKI）的常规最高难度叫 MASTER，部分曲目还有特殊谱面 LUNATIC。最高等级暂时查不到。'
    raw = json.loads(path.read_text(encoding='utf-8'))
    rows = raw['songs'] if isinstance(raw, dict) else raw
    chart_types = {'MASTER': 'lev_mas', 'LUNATIC': 'lev_lnt'}
    requested = match.group(1)
    if requested:
        chart_types = {requested.upper(): chart_types[requested.upper()]}
    results = []
    for label, field in chart_types.items():
        candidates = [
            (int(level.rstrip('+')), level.endswith('+'), level, html.unescape(row['title']))
            for row in rows if re.fullmatch(r'\d+\+?', level := str(row.get(field, '')))
        ]
        if candidates:
            _, _, level, title = max(candidates)
            results.append(f'{label} 最高 {level}，比如《{title}》')
    levels = '音击日服曲库里，' + '；'.join(results) + '。' if results else '音击日服最高等级暂时查不到。'
    return unavailable + '\n' + levels if domestic else levels


def norm(s):
    return ' '.join(unicodedata.normalize('NFKC', html.unescape(s)).casefold().split())


@lru_cache(maxsize=6)
def song_index(game, region, stamp):
    key = 'chunicn' if region == '国服' else game
    raw = json.loads((DATA / (key + '.json')).read_text(encoding='utf-8'))
    rows = raw['songs'] if isinstance(raw, dict) else raw
    aliases = {}
    alias_path = DATA / 'chunialias.json'
    if game == 'chuni' and region == '国服' and alias_path.exists():
        aliases = {str(a['song_id']): a['aliases'] for a in
                   json.loads(alias_path.read_text(encoding='utf-8'))['aliases']}
    by_name = {}
    for row in rows:
        title = html.unescape(row['title'])
        if region == '国服':
            charts = [(f"WORLD’S END {d.get('kanji', '')} ☆{d.get('star', '?')}" if d['difficulty'] == 5 else f"{LEVELS[d['difficulty']]} {d['level']}") for d in row['difficulties']
                      if d['difficulty'] in range(len(LEVELS))]
        else:
            fields = [('lev_bas','BASIC'),('lev_adv','ADVANCED'),('lev_exp','EXPERT'),
                      ('lev_exc','EXPERT'),('lev_mas','MASTER'),('lev_ult','ULTIMA'),('lev_lnt','LUNATIC')]
            charts = [f'{label} {row[k]}' for k,label in fields if row.get(k)]
            if row.get('we_kanji'):
                charts.append(f"WORLD’S END {row['we_kanji']} ☆{row['we_star']}")
        game_name = '中二节奏' if game == 'chuni' else '音击'
        result = SearchResult(title, CN if region == '国服' else JP[game],
                              f'{game_name}{region}，艺术家 {row["artist"]}。标示等级：' + '、'.join(charts),
                              content_kind='catalog')
        for name in {title, row.get('reading',''), row.get('title_sort',''), *aliases.get(str(row.get('id')), [])}:
            if name:
                by_name.setdefault(norm(name), []).append(result)
    return dict(sorted(by_name.items(), key=lambda item: len(item[0]), reverse=True))


def matches(index, turn):
    query = norm(REGIONS.sub(' ', GAMES.sub(' ', turn)))
    # Keep Latin titles intact. In particular "End" must not match "Endless".
    for name in index:
        if name not in query:
            continue
        if len(name) == 1 and query.strip(' ？?《》') != name:
            continue
        if re.search(r'(?<![a-z0-9])' + re.escape(name) + r'(?![a-z0-9])', query):
            return index[name]
    return []


def lookup(turns):
    """None delegates to maimai. A recognized game never delegates to another game's catalog."""
    latest = turns[-1]
    window = [latest]
    if FOLLOW.search(latest) or GAMES.search(latest):
        for prior in reversed(turns[:-1][-4:]):
            window.append(prior)
            if GAMES.search(prior) or not FOLLOW.search(prior):
                break
    game_token = next((m.group().lower() for t in window if (m := GAMES.search(t))), '')
    if not game_token or game_token in {'舞萌','maimai'}:
        return None
    game = 'ongeki' if game_token in {'音击','音撃','オンゲキ','ongeki'} else 'chuni'
    region = ''
    for turn in window:
        named = GAMES.search(turn)
        if named and named.group().lower() != game_token:
            break
        if found := REGIONS.search(turn):
            region = found.group()
            break
    domestic = region in {'国服','国区'} or (not region and game == 'chuni')
    if game == 'ongeki' and domestic:
        return [SearchResult('音击国服目录未接入', JP[game], '当前只有音击日服目录，不能确认国服谱面。', content_kind='catalog')]
    region = '国服' if domestic else '日服'
    path = DATA / (('chunicn' if domestic else game) + '.json')
    if not path.is_file():
        return []
    idx = song_index(game, region, path.stat().st_mtime_ns)
    for i,turn in enumerate(window):
        hits = matches(idx, turn)
        if hits:
            return hits
        # A region/game/difficulty-only follow-up can refer to the prior song.
        rest = REGIONS.sub('', GAMES.sub('',turn))
        if not re.fullmatch(r'(?:[\s的那呢呢呀啊？？?，。]|难度|等级|是多少|多少|什么|几级|谱面|紫谱|白谱|master|ultima|lunatic)*',rest,re.I):
            break
    return []
