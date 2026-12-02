"""Resolve rhythm-game names and aliases before asking the chat model."""
from functools import lru_cache
import html
import json
from pathlib import Path
import re

from qianxia_web import SearchResult
from qianxia_arcade import DATA as ARCADE_DATA, GAMES, LEVELS, MAX_DIFFICULTY, ONGEKI_NAME, REGIONS, norm, ongeki_difficulty_summary, song_index
from qianxia_jp import SOURCE as JP_SOURCE

DATA = Path(__file__).resolve().parents[2] / 'maimai/data'
SOURCE = 'https://www.diving-fish.com/api/maimaidxprober/music_data'
DIFFICULTIES = ('BASIC（绿）', 'ADVANCED（黄）', 'EXPERT（红）', 'MASTER（紫）', 'Re:MASTER（白）')
COLOR_CHARTS = dict(zip('绿黄红紫白', ('BASIC', 'ADVANCED', 'EXPERT', 'MASTER', 'RE:MASTER')))
GAME_LABELS = {'maimai': '舞萌', 'chuni': '中二节奏', 'ongeki': '音击'}
CATALOG_TOOL = {'type': 'function', 'function': {
    'name': 'lookup_rhythm_catalog',
    'description': '查舞萌、CHUNITHM（中二节奏）、ONGEKI（音击）的本地曲库。'
                   '用户问曲名、别名、收录、谱面、等级或定数，包括省略主语的追问时先调用。'
                   '从本轮和最近对话补齐游戏、区服、曲名或别名。普通闲聊不用查。',
    'parameters': {'type': 'object', 'properties': {
        'query': {'type': 'string', 'minLength': 1, 'maxLength': 160,
                  'description': '独立可读的简短查询，如「舞萌日服马戏是什么难度」「中二国服最高难度是什么」'
                                 '或「舞萌国服15难度有哪些谱面」。只写对话能确认的区服。'},
        'list_highest': {'type': 'boolean',
                         'description': '若要列出全部并列最高的谱面，query 写对应游戏和区服的「最高难度是什么」，此项设为 true。'},
    }, 'required': ['query'], 'additionalProperties': False},
}}
TERM = re.compile(r'(?:舞萌(?:DX)?|maimai(?:DX)?|谱面|别名叫|别名是|别名|俗称|外号|叫什么|是什么|是哪首|是哪个|哪张|哪首|那首|难度\s*\d+\+?|[？?。，！!「」“”])', re.I)
LIST_BY_LEVEL = re.compile(r'(\d{1,2}\+?)\s*(?:难度|级|等级)|(?:难度|等级)\s*(\d{1,2}\+?)')
CHART_LEVEL = re.compile(r"(?:BASIC|ADVANCED|EXPERT|Re:MASTER|MASTER|ULTIMA|LUNATIC)(?:（[^）]+）)?\s+(\d{1,2}\+?)(?![\d+])", re.I)
CHART_DETAILS = re.compile(
    r"(BASIC|ADVANCED|EXPERT|Re:MASTER|MASTER|ULTIMA|LUNATIC)(?:（[^）]+）)?\s+(\d{1,2}\+?)(?![\d+])",
    re.I,
)


def normal(s):
    return norm(s).strip(' 《》「」“”\"？?。！!')


@lru_cache(maxsize=1)
def index(song_stamp, alias_stamp):
    songs = json.loads((DATA / 'music_data.json').read_text(encoding='utf-8'))
    alias_path = DATA / 'lxns_aliases.json'
    aliases = json.loads(alias_path.read_text(encoding='utf-8'))['aliases'] if alias_path.exists() else []
    names = {row['song_id']: row['aliases'] for row in aliases}
    entries = {}
    for song in songs:
        if len(song['level']) > len(DIFFICULTIES):
            continue
        levels = '、'.join(f'{label} {level}' for label, level in zip(DIFFICULTIES, song['level']))
        result = SearchResult(song['title'], SOURCE, f'舞萌国服。{song["type"]} 谱面 {levels}。',
                              content_kind='catalog')
        for name in {song['title'], *names.get(int(song['id']) % 10000, [])}:
            if key := normal(name):
                entries.setdefault(key, []).append(result)
    return entries


ASK_PREFIX = re.compile(r'^(?:(?:我)?(?:再|想)?问(?:一下|下)|请问|所以|那)+')
ASK_SUFFIX = re.compile(
    r'(?:到底)?(?:指的是什么|指什么|是什么意思|(?:是)?(?:什么|啥)(?:歌|曲|谱(?:面)?|难度)?|'
    r'(?:是)?哪(?:首歌?|张谱(?:面)?))(?:呢|啊|呀|来着)?[？?。！!]*$'
)
CHART_TYPE_QUESTION = re.compile(r'(?:什么|啥|哪张)谱(?:面)?(?:呢|啊|呀|来着)?[？?。！!]*$')
MAIMAI_CHART_TYPE = re.compile(r'(?:^|。)(SD|标准|DX) 谱面')
LEVEL_SUFFIX = re.compile(
    r'\s*(?:的\s*)?(?:谱面\s*)?(?:难度|等级|定数)\s*(?:是\s*)?(?:多少|几级|是什么|什么)?'
    r'(?:呢|啊|呀|来着)?[？?。！!]*$',
)


def lookup_term(turn):
    title = LEVEL_SUFFIX.sub('', ASK_SUFFIX.sub('', turn.strip()))
    title = re.sub(r'国服|国区', '', title)
    return normal(TERM.sub('', ASK_PREFIX.sub('', title)).strip(' 《》「」“”"'))


def maimai_color_term(turn):
    term = lookup_term(REGIONS.sub('', GAMES.sub('', turn)).strip().removeprefix('里的').strip())
    if len(term) >= 3 and term[0] in COLOR_CHARTS:
        return term, COLOR_CHARTS[term[0]]
    return '', None


@lru_cache(maxsize=4)
def japanese_maimai_index(path, stamp):
    raw = json.loads(path.read_text(encoding='utf-8'))
    entries = {}
    for row in raw['songs']:
        title = html.unescape(row['title'])
        for prefix, chart_type in (('lev_', '标准'), ('dx_lev_', 'DX')):
            levels = [f'{label} {row[prefix + field]}' for field, label in
                      zip(('bas', 'adv', 'exp', 'mas', 'remas'), DIFFICULTIES) if row.get(prefix + field)]
            if levels:
                result = SearchResult(title, JP_SOURCE, f'舞萌日服。{chart_type} 谱面 ' + '、'.join(levels),
                                      content_kind='catalog')
                entries.setdefault(normal(title), []).append(result)
    return entries


def games_in(question):
    return {
        'maimai' if token.casefold() in {'舞萌', 'maimai'} else
        'ongeki' if ONGEKI_NAME.fullmatch(token) else 'chuni'
        for token in GAMES.findall(question)
    }


def file_stamp(path):
    return path.stat().st_mtime_ns if path.is_file() else None


def with_title_aliases(japanese, domestic):
    if not domestic:
        return japanese
    extended = dict(japanese)
    for alias, rows in domestic.items():
        if alias in japanese:
            continue
        counterparts = [entry for row in rows for entry in japanese.get(norm(row.title), ())
                        if norm(entry.title) == norm(row.title)]
        if counterparts:
            extended[alias] = list(dict.fromkeys(counterparts))
    return extended


def catalog_indexes(jp_maimai_path=None):
    maimai_stamp = file_stamp(DATA / 'music_data.json')
    domestic_maimai = {}
    if maimai_stamp is not None:
        domestic_maimai = index(maimai_stamp, file_stamp(DATA / 'lxns_aliases.json'))
        yield 'maimai', '国服', domestic_maimai
    jp_path = jp_maimai_path or ARCADE_DATA / 'maimai-jp.json'
    if (stamp := file_stamp(jp_path)) is not None:
        yield 'maimai', '日服', with_title_aliases(japanese_maimai_index(jp_path, stamp), domestic_maimai)
    domestic_chuni = {}
    for game, region, name in (('chuni', '国服', 'chunicn'), ('chuni', '日服', 'chuni'),
                               ('ongeki', '日服', 'ongeki')):
        path = ARCADE_DATA / f'{name}.json'
        if (stamp := file_stamp(path)) is not None:
            names = song_index(game, region, stamp)
            if game == 'chuni':
                if region == '国服':
                    domestic_chuni = names
                else:
                    names = with_title_aliases(names, domestic_chuni)
            yield game, region, names


def abbreviations(title):
    words = re.findall(r'[a-z0-9]+', norm(title))
    if len(words) >= 3:
        return ''.join(word[0] for word in words)
    return ''


def matching_rows(turn, catalogs, *, scoped=False):
    text = norm(REGIONS.sub(' ', GAMES.sub(' ', turn)))
    exact = lookup_term(turn)
    candidates = []
    for names in catalogs:
        for name, rows in names.items():
            if not name or (not scoped and name in {'hi', 'hello', '你好', '谢谢', '早安', '晚安'}):
                continue
            if name == exact:
                candidates.append((0, len(text), rows))
                continue
            if not scoped and len(name) < (4 if name.isascii() else 3):
                if not re.search(r'[《「“"]' + re.escape(name) + r'[》」”"]', text):
                    continue
            if len(name) > 1 and name in text:
                for match in re.finditer(r'(?<![a-z0-9])' + re.escape(name) + r'(?![a-z0-9])', text):
                    candidates.append((match.start(), match.end(), rows))
        if re.fullmatch(r'[a-z0-9]{3,12}', exact):
            for rows in names.values():
                if any(abbreviations(row.title) == exact for row in rows):
                    candidates.append((0, len(text), [row for row in rows if abbreviations(row.title) == exact]))
    # Keep every catalog match on the same span, but discard shorter overlapping names.
    accepted = []
    for start, end, rows in sorted(candidates, key=lambda item: (-(item[1] - item[0]), item[0])):
        if any(start < right and end > left and (start, end) != (left, right) for left, right, _ in accepted):
            continue
        accepted.append((start, end, rows))
    return list(dict.fromkeys(row for _, _, rows in sorted(accepted, key=lambda item: item[0]) for row in rows))


DETAIL = re.compile(
    r'(?:什么|啥|哪档|哪个|各个|各档|所有|分别|完整|最高|那|的|是|呢|呀|啊|这首|那首|这歌|'
    r'难度|等级|定数|多少|几级|谱面|[绿黄红紫白]谱|Re:MASTER|MASTER|ULTIMA|LUNATIC|'
    r'EXPERT|ADVANCED|BASIC|[\s？?。，])+', re.I)


def requested_regions(text):
    return {'国服' if token in {'国服', '国区'} else '日服' for token in REGIONS.findall(text)}


def maximum_match(text):
    topic = REGIONS.sub('', GAMES.sub('', text))
    topic = re.sub(r'分别|[和与及、，,]', '', topic).strip()
    return MAX_DIFFICULTY.fullmatch(topic.removeprefix('那').strip())


def maximum_list_followup(text):
    topic = REGIONS.sub('', text)
    topic = re.sub(r'\s+|[和与及、，,]', '', topic)
    return bool(re.fullmatch(
        r'(?:那(?!几))?(?:都|一共|具体)?(?:有|是|列一下|列出来)?'
        r'(?:[哪那]几(?:首(?:歌)?|张(?:谱面)?|个(?:谱面)?)|哪些(?:歌|曲目|谱面)?)(?:呢|呀|啊)?[？?。！!]*',
        topic,
    ))


def resolve_maximum_question(turns):
    resolved = None
    previous = ''
    for text in turns:
        latest = text.strip()
        game = GAMES.search(latest)
        regions = requested_regions(latest)
        match = maximum_match(latest)
        if game and match:
            resolved = latest
        else:
            rest = REGIONS.sub('', GAMES.sub('', latest)).strip()
            switch = (game or regions) and re.fullmatch(r'那?\s*[呢呀啊？?。\s]*', rest)
            prior_game = GAMES.search(resolved or previous)
            if resolved and prior_game and '定数' not in resolved and maximum_list_followup(latest):
                if regions:
                    resolved = prior_game[0] + ''.join(sorted(regions)) + maximum_match(resolved)[0]
            elif switch and resolved and prior_game:
                target = game or prior_game
                same_game = games_in(target[0]) == games_in(prior_game[0])
                selected = regions or (requested_regions(resolved) if same_game else set())
                prior_kind = maximum_match(resolved)[1]
                kind = prior_kind if prior_kind and same_game else ''
                metric = '定数' if '定数' in resolved else '难度'
                resolved = target[0] + ''.join(sorted(selected)) + kind + '最高' + metric
            elif not game and match and prior_game and (regions or resolved):
                selected = regions or requested_regions(resolved or '')
                resolved = prior_game[0] + ''.join(sorted(selected)) + latest
            else:
                resolved = None
        previous = latest
    return resolved


def maximum_constant_summary(question):
    games = games_in(question)
    if len(games) != 1 or '定数' not in question:
        return None
    game, = games
    name = GAME_LABELS[game]
    regions = requested_regions(question) or ({'日服'} if game == 'ongeki' else {'国服', '日服'})
    match = maximum_match(question)
    wanted = match[1].upper() if match and match[1] else None
    lines = []
    if '国服' in regions:
        entries = []
        if game == 'chuni':
            data = json.loads((ARCADE_DATA / 'chunicn.json').read_text(encoding='utf-8'))
            entries = [(d['level_value'], song['title'], LEVELS[d['difficulty']])
                       for song in data['songs'] for d in song['difficulties']
                       if 0 <= d['difficulty'] < 5 and isinstance(d.get('level_value'), (int, float))
                       and d['level_value'] > 0 and (not wanted or LEVELS[d['difficulty']] == wanted)]
        elif game == 'maimai':
            songs = json.loads((DATA / 'music_data.json').read_text(encoding='utf-8'))
            entries = [(value, song['title'], kind) for song in songs
                       if song['type'] in {'SD', 'DX'}
                       for kind, value in zip(COLOR_CHARTS.values(), song['ds'])
                       if isinstance(value, (int, float)) and value > 0 and (not wanted or kind == wanted)]
        if entries:
            highest = max(entry[0] for entry in entries)
            best = [entry for entry in entries if entry[0] == highest]
            _, title, kind = min(best, key=lambda entry: (len(entry[1]), entry[1]))
            if kind == 'RE:MASTER':
                kind = 'Re:MASTER'
            example = '比如' if len(best) > 1 else '是'
            lines.append(f'{name}国服最高定数 {highest:g}，{example}《{title}》的 {kind}。')
        else:
            lines.append(f'{name}国服曲库数据不足，暂时查不到最高定数。')
    if '日服' in regions:
        lines.append(f'{name}日服曲库只有标示等级，暂时查不到最高定数。')
    return '\n'.join(lines) or None


def detail_followup(text):
    rest = REGIONS.sub('', GAMES.sub('', text)).strip()
    if GAMES.search(text) and maximum_match(text):
        return False
    return bool(DETAIL.fullmatch(rest) or (not rest and REGIONS.search(text)))


def chart_results(user_turns, *, jp_maimai_path=None):
    if not user_turns:
        return []
    maximum_question = resolve_maximum_question(user_turns)
    latest = maximum_question or user_turns[-1].strip()
    games = games_in(latest)
    regions = requested_regions(latest)
    turn = latest
    if not maximum_question and detail_followup(latest) and len(user_turns) > 1:
        for prior in reversed(user_turns[:-1]):
            games = games or games_in(prior)
            regions = regions or requested_regions(prior)
            if detail_followup(prior):
                continue
            if not lookup_term(prior):
                break
            turn = prior
            break
    indexes = [(game, names) for game, area, names in catalog_indexes(jp_maimai_path)
               if not regions or area in regions]
    catalogs = [names for game, names in indexes if not games or game in games]
    color_term, chart = maimai_color_term(turn)
    color_hits = []
    if chart and not any(color_term in names for names in catalogs):
        color_hits = list(dict.fromkeys(
            row for game, names in indexes if game == 'maimai' for row in names.get(color_term[1:], ())
            if any(kind.upper() == chart for kind, _ in CHART_DETAILS.findall(row.snippet))
        ))
        if color_hits and (not games or 'maimai' in games):
            return color_hits
    hits = matching_rows(turn, catalogs, scoped=bool(games))
    if not hits and color_hits:
        return color_hits
    if hits or not games:
        return hits
    level_match = LIST_BY_LEVEL.search(latest)
    if level_match and re.search(r'有哪些|有哪几|列出|列举|哪些歌|哪些曲|哪些谱面', latest):
        level = next(value for value in level_match.groups() if value)
        return list(dict.fromkeys(
            row for names in catalogs for rows in names.values() for row in rows
            if level in CHART_LEVEL.findall(row.snippet)
        ))
    maximum = maximum_match(latest)
    if maximum and "定数" not in latest:
        wanted = maximum[1].upper() if maximum[1] else None
        results = []
        for names in catalogs:
            rows = dict.fromkeys(row for bucket in names.values() for row in bucket)
            pairs = [(int(level.rstrip('+')), level.endswith('+'), level, row)
                     for row in rows for kind, level in CHART_DETAILS.findall(row.snippet)
                     if not wanted or kind.upper() == wanted]
            if pairs:
                highest = max(item[:2] for item in pairs)
                results.extend(row for number, plus, _, row in pairs if (number, plus) == highest)
        return list(dict.fromkeys(results))
    return []


def maximum_catalog_reply(charts: list[SearchResult], chart_kind=None, *, level_only=False, list_all=False) -> str:
    """Give an example or list all charts tied at the highest marked level by region."""
    grouped = {}
    for row in charts:
        scope = row.snippet.split('，', 1)[0].split('。', 1)[0]
        chart_type = re.search(r'(DX|SD|标准) 谱面', row.snippet)
        version = 'DX' if chart_type and chart_type[1] == 'DX' else '标准谱' if chart_type else ''
        for kind, level in CHART_DETAILS.findall(row.snippet):
            if not chart_kind or kind.upper() == chart_kind.upper():
                grouped.setdefault(scope, set()).add((row.title, kind, level, version))

    replies = []
    listings = {}
    for scope, entries in grouped.items():
        rank = lambda item: (int(item[2].rstrip('+')), item[2].endswith('+'))
        highest = max(map(rank, entries))
        best = [entry for entry in entries if rank(entry) == highest]
        title, kind, level, _ = min(best, key=lambda entry: (len(entry[0]), entry))
        if list_all:
            charts_text = '、'.join(
                f'《{name}》' + (f'{version} ' if version else ' ') + label
                for name, label, _, version in sorted(best)
            )
            listings.setdefault((level, charts_text), []).append(scope)
            continue
        if level_only:
            replies.append(f'{scope}最高 {level}。')
            continue
        example = f'有多张并列，比如《{title}》的 {kind}' if len(best) > 1 else f'是《{title}》的 {kind}'
        replies.append(f'{scope}最高 {level}，{example}。')
    for (level, charts_text), scopes in listings.items():
        scope = '和'.join(scopes)
        if len(scopes) == 2 and scopes[0].removesuffix('国服') == scopes[1].removesuffix('日服'):
            scope = scopes[0] + '和日服'
        replies.append(f'{scope} {level} 级就这些呀：{charts_text}。')
    return '\n'.join(replies)


def preserves_region_maxima(facts: str, reply: str) -> bool:
    lines = facts.splitlines()
    if len(lines) == 2 and lines[0].replace('国服', '日服', 1) == lines[1]:
        shared = re.search(r'(?:国服|日服)(?:和|跟|及|、)(?:日服|国服)[^。！？\n]{0,12}(?:都|均)', reply)
        if shared and '国服' in shared[0] and '日服' in shared[0]:
            body = reply[shared.end():]
            reply = '国服' + body + '\n日服' + body
    scopes = list(re.finditer(r'国服|日服', reply))
    for line in lines:
        fact = re.search(r'(国服|日服)最高(?:定数)? (\d+(?:\.\d+|\+)?)(?:[，,].*《([^》]+)》的 (.+))?\。', line)
        unavailable = not fact and re.search(r'(国服|日服).*查不到最高定数', line)
        if not fact and not unavailable:
            return False
        region = fact[1] if fact else unavailable[1]
        for index, scope in enumerate(scopes):
            if scope[0] != region:
                continue
            end = scopes[index + 1].start() if index + 1 < len(scopes) else len(reply)
            part = reply[scope.end():end]
            if unavailable and '定数' in part and re.search(r'没|查不到|缺|只有|不清楚', part) and not re.search(r'\d', part):
                break
            if not fact:
                continue
            _, level, title, kind = fact.groups()
            if ((not title or title in part and kind in part) and
                    re.search(r'(?<![\d.])' + re.escape(level) + r'(?![\d.+])', part)):
                break
        else:
            return False
    return True


def catalog_reply(question: str, charts: list[SearchResult], *, list_maxima=False) -> str:
    """Select details from the matched records based on what the user asked."""
    if GAMES.search(question) and (maximum := maximum_match(question)):
        level_only = bool(re.search(r'(?:多少级|几级)\s*[？?。]*$', question))
        if summary := maximum_catalog_reply(charts, maximum[1], level_only=level_only, list_all=list_maxima):
            return summary
    shown = charts[:6]
    titles = list(dict.fromkeys(row.title for row in shown))
    record_scopes = [row.snippet.split('，', 1)[0].split('。', 1)[0] for row in shown]
    scopes = list(dict.fromkeys(record_scopes))
    asks_chart_type = bool(CHART_TYPE_QUESTION.search(question) or re.search(r'标准(?:谱|版)|DX\s*(?:谱|版)', question, re.I))
    wants_levels = asks_chart_type or re.search(r'谱面|难度|等级|定数|多少|几级|[绿黄红紫白]谱|MASTER|ULTIMA|LUNATIC', question, re.I)
    list_request = re.search(r'有哪些|有哪几|列出|列举|哪些歌|哪些曲|哪些谱面', question)
    alias = lookup_term(question)
    color_term, prefix_chart = maimai_color_term(question)
    if prefix_chart and all(scope.startswith('舞萌') for scope in scopes) and all(
        normal(row.title) != color_term and any(kind.upper() == prefix_chart for kind, _ in CHART_DETAILS.findall(row.snippet))
        for row in shown
    ):
        wants_levels = True
    else:
        prefix_chart = None
    if len(titles) == 1 and not wants_levels:
        title = titles[0]
        name = f'「{alias}」指的是《{title}》' if alias and alias != normal(title) else f'《{title}》'
        collection = '舞萌国服和日服' if set(scopes) == {'舞萌国服', '舞萌日服'} else '、'.join(scopes)
        reply = f'{name}，{collection}都收录了。' if len(scopes) > 1 else f'{name}，是{collection}的收录曲。'
    elif not wants_levels:
        reply = f'这个名字能对上{"、".join(f"《{title}》" for title in titles)}，你说的是哪首呀？'
    else:
        level_match = LIST_BY_LEVEL.search(question) if list_request else None
        wanted_level = next((value for value in level_match.groups() if value), None) if level_match else None
        color = re.search(r'([绿黄红紫白])谱', question)
        named_chart = re.search(r'\b(Re:MASTER|MASTER|ULTIMA|LUNATIC|EXPERT|ADVANCED|BASIC)\b', question, re.I)
        wanted_chart = (COLOR_CHARTS[color[1]] if color else named_chart[1].upper() if named_chart else prefix_chart)
        full_table = bool(re.search(r'什么难度|啥难度|各[个种档]?难度|所有难度|全难度|分别|完整', question))
        grouped = {}
        for row, scope in zip(shown, record_scopes):
            levels = CHART_DETAILS.findall(row.snippet)
            if wanted_chart:
                levels = [(kind, level) for kind, level in levels if kind.upper() == wanted_chart]
            if wanted_level:
                levels = [(kind, level) for kind, level in levels if level == wanted_level]
            if levels and not (full_table or wanted_level or wanted_chart):
                levels = [max(levels, key=lambda pair: (int(pair[1].rstrip('+')), pair[1].endswith('+')))]
            detail = '、'.join(f'{kind} {level}' for kind, level in levels)
            if detail and asks_chart_type and (chart_type := MAIMAI_CHART_TYPE.search(row.snippet)):
                label = 'DX 谱' if chart_type[1] == 'DX' else '标准谱'
                detail = f'{label} {detail}'
            if not detail:
                detail = row.snippet if not CHART_DETAILS.search(row.snippet) else '没查到这档谱面'
            groups = grouped.setdefault((row.title, detail), [])
            if scope not in groups:
                groups.append(scope)
        lines = [f'《{title}》在{"、".join(areas)}{"都是" if len(areas) > 1 else "是"} {detail}'
                 for (title, detail), areas in grouped.items()]
        reply = '。\n'.join(lines) + '。'
    if len(charts) > len(shown):
        reply += f'\n还有 {len(charts) - len(shown)} 条匹配，可以加游戏或区服缩小范围。'
    return reply


def catalog_tool_result(arguments, *, jp_maimai_path=None):
    query = arguments.get('query')
    if not isinstance(query, str) or not 1 <= len(query.strip()) <= 160:
        return None
    query = query.strip()
    maximum = resolve_maximum_question([query])
    games = games_in(query)
    if not maximum and arguments.get('list_highest') is True and len(games) == 1 and '定数' not in query:
        game, = games
        scope = ''.join(sorted(requested_regions(query)))
        kind = re.search(r'\b(Re:MASTER|MASTER|ULTIMA|LUNATIC|EXPERT|ADVANCED|BASIC)\b', query, re.I)
        maximum = f'{GAME_LABELS[game]}{scope}{kind[0] if kind else ""}最高难度'
        query = maximum
    list_maxima = bool(maximum and arguments.get('list_highest') is True and '定数' not in maximum)
    if maximum and (summary := maximum_constant_summary(maximum)):
        return summary, maximum, False
    if not list_maxima and (summary := ongeki_difficulty_summary(query)):
        return summary, None, False
    charts = chart_results([query], jp_maimai_path=jp_maimai_path)
    if charts:
        return catalog_reply(query, charts, list_maxima=list_maxima), maximum, list_maxima
    return None
