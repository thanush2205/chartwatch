"""Deterministic, source-specific chart parsers. No extraction service or LLM."""
from __future__ import annotations
from datetime import datetime
import re
from urllib.parse import urljoin, urlsplit
from bs4 import BeautifulSoup


def fact(value, evidence, note=''):
    return {'value': str(value), 'evidence': str(evidence), 'note': note}


def text(node):
    return node.get_text(' ', strip=True) if node else ''


def put(row, field, node, numeric=False):
    if node is None:
        return
    value = text(node)
    if numeric:
        match = re.search(r'\d+', value)
        if not match:
            return
        value = match.group()
    if value:
        row[field] = fact(value, node)


def base(chart, url, evidence):
    return {'chart': fact(chart, evidence, 'Identified by source country/category and chart heading'),
            'reference_url': fact(url, url)}


def image(row, node, url):
    if node is None:
        return
    src = node.get('data-src') or node.get('data-original') or node.get('src') or node.get('data-bg')
    if not src:
        match = re.search(r'url\([\s\'"]*(.*?)[\s\'"]*\)', node.get('style', ''))
        src = match.group(1) if match else None
    if src and not src.startswith('data:'):
        row['cover_img'] = fact(urljoin(url, src), node)


def movement(row, value, evidence):
    key = str(value).strip().lower()
    labels = {'new': 'new', 'ny': 'new', 'új': 'new', 'ne': 'new', 'new!': 'new',
              're': 're-entry', 're-entry': 're-entry', 'same': 'same', 'none': 'same',
              '-': 'same', '=': 'same', 'up': 'up', 'down': 'down'}
    if key in labels:
        row['position_trend'] = fact(labels[key], evidence)


def derive_movement(row):
    try:
        current = int(row['this_week']['value'])
        previous = int(row['last_week']['value'])
    except (KeyError, ValueError):
        return
    row['position_trend'] = fact('up' if current < previous else 'down' if current > previous else 'same',
        row['last_week']['evidence'], 'Derived from explicitly stated current and last-week ranks')


def date_value(label):
    """Explicit calendar dates only; never turn a week number into a guessed day."""
    label = ' '.join(label.replace(',', ' ').split())
    month_words = {'jänner': 'January', 'januar': 'January', 'februar': 'February',
        'märz': 'March', 'mai': 'May', 'juni': 'June', 'juli': 'July',
        'oktober': 'October', 'dezember': 'December', 'janvier': 'January',
        'février': 'February', 'mars': 'March', 'avril': 'April', 'juin': 'June',
        'juillet': 'July', 'août': 'August', 'septembre': 'September',
        'octobre': 'October', 'novembre': 'November', 'décembre': 'December'}
    for source, target in month_words.items():
        label = re.sub(r'\b' + source + r'\b', target, label, flags=re.I)
    patterns = [(r'\d{4}-\d{2}-\d{2}', '%Y-%m-%d'),
        (r'\d{1,2}[.-]\d{1,2}[.-]\d{4}', None),
        (r'\d{4}\.\s*\d{1,2}\.\s*\d{1,2}\.', '%Y. %m. %d.'),
        (r'\d{4}年\d{1,2}月\d{1,2}日', '%Y年%m月%d日'),
        (r'\d{1,2}\.?\s+[A-Za-z]+\s+\d{4}', None),
        (r'[A-Za-z]+\s+\d{1,2}\s+\d{4}', '%B %d %Y')]
    found = []
    for pattern, fmt in patterns:
        for match in re.finditer(pattern, label):
            for form in ([fmt] if fmt else ['%d-%m-%Y', '%d.%m.%Y', '%d %B %Y', '%d. %B %Y', '%d %b %Y']):
                try:
                    found.append((match.start(), datetime.strptime(match.group(), form).date().isoformat()))
                    break
                except ValueError:
                    pass
    return found[-1][1] if found else None


def add_date(rows, label, note='Website chart date'):
    value = date_value(label)
    if value:
        for row in rows:
            row['date'] = fact(value, label, note)


def parse_sweden(soup, url):
    if not soup.select_one('.charts-pager__title') or 'Album' not in text(soup.select_one('.charts-pager__title')):
        raise ValueError('Swedish album chart heading missing')
    rows = []
    for index, item in enumerate(soup.select('li[data-liid="54"]'), 1):
        row = base('Sweden', url, soup.select_one('.charts-pager__title'))
        row['this_week'] = fact(index, str(item)[:350], 'Position from ordered chart list / CSS counter')
        put(row, 'album_title', item.select_one('.title-inner, h2.title'))
        put(row, 'artist_title', item.select_one('.artist'))
        image(row, item.select_one('.image-inner img'), url)
        badge = item.select_one('.badge-new')
        if badge:
            movement(row, text(badge), badge)
        status = item.select_one('.image-wrap .status')
        if status:
            for cl in status.get('class', []):
                movement(row, cl.lstrip('-'), status)
        stats = item.select_one('.stat-wrap-inner')
        if stats:
            for stat in stats.select('.stat-list li'):
                for field, label in [('last_week', 'Föregående placering'),
                                     ('peak_position', 'Högsta placering'), ('weeks_on_chart', 'Veckor på listan')]:
                    if label in text(stat):
                        put(row, field, stat.select_one('span'), numeric=True)
        derive_movement(row)
        rows.append(row)
    # The publisher gives an exact date for debuts. A debut in this
    # chart's own ISO week also identifies the current issue date.
    issue_dates = {}
    heading = text(soup.select_one('.charts-pager__title'))
    current_week = re.search(r'\bvecka (\d+)\b', heading, re.I)
    for item in soup.select('li[data-liid="54"]'):
        if not current_week or item.get('data-dspp') != current_week[1]:
            continue
        label = text(item.select_one('.stat-bottom__left'))
        debut = re.fullmatch(r'Första placering:\s*Vecka (\d+), (.+)', label, re.I)
        if debut and debut[1] == current_week[1]:
            value = date_value(debut[2])
            if value:
                year, week, _ = datetime.fromisoformat(value).isocalendar()
                if str(year) == item.get('data-dspy') and week == int(debut[1]):
                    issue_dates[value] = heading + ' · ' + label
    if len(issue_dates) == 1:
        value, evidence = next(iter(issue_dates.items()))
        for row in rows:
            row['date'] = fact(value, evidence, 'Debut date within the displayed chart week')
    return rows


def parse_hungary(soup, url):
    rows = []
    for rank in soup.select('.no_sor'):
        item = rank.find_parent('tr')
        row = base('Hungary', url, soup.title)
        for key, sel in [('this_week', '.no_sor'), ('last_week', '.mult_het_sor'),
                         ('weeks_on_chart', '.hetek_szama_sor'), ('peak_position', '.csucs_sor')]:
            put(row, key, item.select_one(sel), numeric=True)
        put(row, 'artist_title', item.select_one('.eloado'))
        title = item.select_one('.lemez_sor_album')
        if title:
            # Album title is direct text between artist/publisher child elements.
            value = ' '.join(str(t).strip() for t in title.find_all(string=True, recursive=False) if str(t).strip())
            if value:
                row['album_title'] = fact(value, title)
        image(row, item.select_one('.borito_sor img'), url)
        previous = item.select_one('.mult_het_sor')
        movement(row, text(previous), previous)
        if previous:
            icon = previous.select_one('i')
            classes = ' '.join(icon.get('class', [])) if icon else ''
            for token, status in [('caret-square-up', 'up'), ('caret-square-down', 'down'),
                                  ('arrows-alt-h', 'same'), ('undo', 're-entry')]:
                if token in classes:
                    row['position_trend'] = fact(status, previous)
        derive_movement(row)
        rows.append(row)
    # This page states both dates; use the final date from its chart period header.
    header = soup.find(string=re.compile(r'20\d{2}\.\s*\d{1,2}\.\s*\d{1,2}\.\s*-'))
    if header:
        add_date(rows, str(header), 'Chart period ending')
    return rows


def parse_greece(soup, url):
    rows = []
    for table in soup.select('table'):
        if not all(label in text(table)[:350] for label in ('Rank', 'Artist', 'Week-1', 'Best Position')):
            continue
        for tr in table.select('tr'):
            cells = tr.find_all('td', recursive=False)
            if len(cells) != 11 or not text(cells[0]).isdigit():
                continue
            row = base('Greece', url, 'IFPI Greece Top-100 Albums Sales Chart')
            for key, i in [('this_week', 0), ('artist_title', 1), ('album_title', 2),
                           ('last_week', 5), ('weeks_on_chart', 7), ('peak_position', 8)]:
                put(row, key, cells[i])
            movement(row, text(cells[10]), cells[10])
            rows.append(row)
    return rows


def parse_acharts(soup, url):
    heading = text(soup.select_one('h1'))
    chart = 'Norway' if 'Norway Albums' in heading else 'Switzerland' if 'Swiss Albums' in heading else None
    if chart is None:
        raise ValueError('Expected Norway/Swiss album chart heading')
    rows = []
    for item in soup.select('#ChartTable tr[itemprop="itemListElement"]'):
        row = base(chart, url, soup.select_one('h1'))
        put(row, 'this_week', item.select_one('[itemprop="position"]'), numeric=True)
        put(row, 'album_title', item.select_one('.cPrinciple > a [itemprop="name"]'))
        put(row, 'artist_title', item.select_one('[itemprop="byArtist"] [itemprop="name"]'))
        cells = item.find_all('td', recursive=False)
        if len(cells) == 6:
            put(row, 'last_week', cells[1])
            put(row, 'peak_position', cells[4], numeric=True)
            put(row, 'weeks_on_chart', cells[5], numeric=True)
            movement(row, text(cells[1]), cells[1])
        image(row, item.select_one('.cImg img'), url)
        derive_movement(row)
        rows.append(row)
    timestamp = soup.select_one('time[itemprop="datePublished"]')
    if timestamp:
        add_date(rows, timestamp.get('datetime', ''))
    return rows


def parse_finland(soup, url):
    if text(soup.select_one('.list-page-title')) != 'Albumit':
        raise ValueError('Expected Finland Albumit category')
    rows = []
    for item in soup.select('.chart-row'):
        row = base('Finland', url, soup.select_one('.list-page-title'))
        for field, sel in [('this_week', '.chart-position'), ('artist_title', '.chart-artist'),
                            ('album_title', '.chart-title'), ('weeks_on_chart', '.chart-woc')]:
            put(row, field, item.select_one(sel), numeric=field in ('this_week', 'weeks_on_chart'))
        image(row, item.select_one('.album-cover-art img'), url)
        icon = item.select_one('.chart-icon')
        if icon:
            for status in ('up', 'down', 'same', 'new', 're-entry'):
                if status in icon.get('class', []):
                    movement(row, status, icon)
        # chart-last-week explicitly labels a difference, not a previous rank.
        rows.append(row)
    return rows


def parse_top_charts(soup, url):
    """Read ranked rows and their labelled statistics for supported Top Charts series."""
    heading = text(soup.select_one('h1'))
    path = urlsplit(url).path.rstrip('/')
    if path == '/songs/all-genres/united-states/total' and ' '.join(heading.split()) == 'United States Top 100 Songs':
        chart = 'USA Singles Top 40'
    elif '/albums/' in path and 'Finland' in heading:
        chart = 'Finland'
    else:
        raise ValueError('Unexpected Top Charts country or category')
    rows = []
    for item in soup.select('.song-card[id]'):
        row = base(chart, url, soup.select_one('h1'))
        put(row, 'this_week', item.select_one('.info-detail-artist-numbers'), numeric=True)
        if chart == 'USA Singles Top 40' and not 1 <= int(row.get('this_week', {}).get('value', 0)) <= 40:
            continue
        put(row, 'album_title', item.select_one('.song-text [itemprop="name"]'))
        put(row, 'artist_title', item.select_one('.artist-text [itemprop="name"]'))
        image(row, item.select_one('img.image-on-bar'), url)
        for label in item.select('.info-card-song-stats'):
            field = {'Last week':'last_week', 'Peak Position':'peak_position',
                     'Weeks on chart':'weeks_on_chart'}.get(text(label))
            if field:
                put(row, field, label.find_next_sibling(class_='info-card-song-numbers'))
        icon = item.select_one('.rank-position-icon')
        if icon:
            match = re.search(r'/(up|down|same|new|re)_icon\.', icon.get('src', ''))
            if match:
                movement(row, match.group(1), icon)
        derive_movement(row)
        rows.append(row)
    # Use the date picker's selected week, not album release dates or an
    # unrelated timestamp elsewhere on this page. Never execute site scripts.
    for script in soup.select('script:not([src])'):
        selected = re.search(r"current_date\s*=\s*moment\(['\"](\d{4}-\d{2}-\d{2})['\"]\)", script.get_text())
        if selected:
            add_date(rows, selected.group(1), 'Top Charts selected week ending')
            break
    return rows


def parse_italy(soup, url):
    rows = []
    for item in soup.select('#tabs-1 table.table-list tbody tr'):
        row = base('Italy', url, 'FIMI Album & Compilation, tab 1')
        for field, sel in [('this_week', '[data-column="Posizione"] .txt28l'),
                           ('album_title', '[data-column="Titolo"] .txt22'),
                           ('artist_title', '[data-column="Titolo"] .txt18'),
                           ('weeks_on_chart', '[data-column="Numero di settimane"]')]:
            put(row, field, item.select_one(sel), numeric=field in ('this_week', 'weeks_on_chart'))
        image(row, item.select_one('.chart-image img'), url)
        move = item.select_one('[data-column="Posizione"] .classifica')
        icon = move.select_one('.material-symbols-outlined') if move else None
        direction = {'arrow_upward': 'up', 'arrow_downward': 'down', 'remove': 'same'}.get(text(icon))
        if direction:
            movement(row, direction, icon)
            label = ' '.join(s.strip() for s in move.find_all(string=True) if s.parent is not icon and s.strip()).strip()
            if label.casefold() == 'new':
                row['last_week'] = fact('NEW', move, 'FIMI marks this as a new entry')
            elif 'this_week' in row:
                current = int(row['this_week']['value'])
                if direction == 'same' and not label:
                    row['last_week'] = fact(current, move, 'Unchanged position on the weekly chart')
                elif re.fullmatch(r'[+-]?\d+', label):
                    delta = int(label)
                    if ((direction == 'up' and delta > 0) or (direction == 'down' and delta < 0)) and current + delta > 0:
                        row['last_week'] = fact(current + delta, move, 'Current rank plus the signed change in positions')
        rows.append(row)
    selected = soup.select_one('#numweekclassifche option[selected]')
    if selected:
        add_date(rows, text(selected), 'Chart period ending')
    return rows


def parse_denmark(soup, url):
    heading = soup.select_one('.listetitler')
    if 'Album Top-40' not in text(heading):
        raise ValueError('Expected Denmark album Top-40')
    rows = []
    for item in soup.select('#linien'):
        row = base('Denmark', url, heading)
        for field, sel in [('this_week', '#denneugeny, #denneuge, #denneugere'), ('album_title', '#titel'),
                           ('artist_title', '#artistnavn')]:
            put(row, field, item.select_one(sel))
        for field, sel in [('last_week', '#sidsteuge'), ('weeks_on_chart', '#ugerialt'), ('peak_position', '#peak')]:
            node = item.select_one(sel)
            if node:
                # Remove icon-font numerals, which are not chart statistics.
                copy = BeautifulSoup(str(node), 'html.parser')
                for icon in copy.select('#listeikon'):
                    icon.decompose()
                value = text(copy)
                if value:
                    row[field] = fact(value, node)
        previous = row.get('last_week', {})
        if previous.get('value', '').upper() in ('NY', 'RE'):
            row['last_week'] = fact('', previous['evidence'], 'No previous rank published for this entry')
        arrow = item.select_one('#pile img[src]')
        if arrow:
            filename = urlsplit(arrow['src']).path.rsplit('/', 1)[-1].lower()
            symbol = {'pil_opadlisten.png': '↑', 'pil_nedadlisten.png': '↓',
                      'pil_uaendret.png': '-'}.get(filename)
            if symbol:
                row['position_trend'] = fact(symbol, arrow)
        image(row, item.select_one('.covercontainer img'), url)
        rows.append(row)
    return rows


def parse_austria(soup, url):
    if 'Longplay' not in text(soup.title):
        raise ValueError('Expected Austrian Longplay chart')
    rows = []
    for item in soup.select('table.charts tr'):
        cells = item.find_all('td', recursive=False)
        if len(cells) != 6 or not text(cells[1]).isdigit():
            continue
        row = base('Austria', url, soup.title)
        for field, i in [('this_week', 1), ('last_week', 2), ('weeks_on_chart', 3),
                         ('album_title', 4), ('artist_title', 5)]:
            put(row, field, cells[i])
        for status in ('new', 'up', 'down', 'same'):
            if status in cells[0].get('class', []):
                movement(row, status, cells[0])
        derive_movement(row)
        rows.append(row)
    label = soup.find(string=re.compile(r'Charts vom'))
    if label:
        add_date(rows, str(label))
    return rows


def parse_france(soup, url):
    if 'Top Albums' not in text(soup.title):
        raise ValueError('Expected French Top Albums')
    rows = []
    for item in soup.select('.item'):
        if not item.select_one('.rang') or not item.select_one('.titre'):
            continue
        row = base('France', url, soup.title)
        for field, sel in [('this_week', '.rang'), ('album_title', '.titre'), ('artist_title', '.artiste'),
                           ('last_week', '.rang_precedent strong'), ('weeks_on_chart', '.week_in strong'),
                           ('peak_position', '.best_pos strong')]:
            put(row, field, item.select_one(sel), numeric=field in ('this_week','last_week','weeks_on_chart','peak_position'))
        if 'Nouvelle entrée' in text(item.select_one('.week_in')):
            row.pop('weeks_on_chart', None)
            movement(row, 'new', item.select_one('.week_in'))
        image(row, item.select_one('.cover'), url)
        derive_movement(row)
        rows.append(row)
    label = soup.select_one('.semaine .element.active')
    if label:
        add_date(rows, text(label))
    return rows


def parse_aria(soup, url):
    title = text(soup.title)
    if 'Albums Chart' not in title:
        raise ValueError('Expected ARIA album chart')
    compilation = 'compilation' in urlsplit(url).path.lower()
    if compilation != ('Compilation' in title):
        raise ValueError('ARIA source category differs from reference URL')
    chart = 'Australia 2' if compilation else 'Australia'
    rows = []
    for item in soup.select('.c-chart-item'):
        row = base(chart, url, soup.title)
        for field, sel in [('this_week', '.c-chart-item__rank > span'),
                           ('album_title', '.c-chart-item__title'), ('artist_title', '.c-chart-item__artist')]:
            put(row, field, item.select_one(sel))
        for node in item.select('.c-chart-item__week'):
            spans = node.find_all('span')
            if len(spans) < 2:
                continue
            field = {'last week': 'last_week', 'peak': 'peak_position', 'weeks in': 'weeks_on_chart'}.get(text(spans[1]))
            if field:
                row[field] = fact(text(spans[0]), node)
        image(row, item.select_one('.c-chart-item__cover img'), url)
        move = item.select_one('.c-chart-item__chart-movement')
        if move:
            for cl in move.get('class', []):
                if '--' in cl:
                    movement(row, cl.split('--')[-1], move)
        if 'New!' in text(item):
            movement(row, 'new', item)
        derive_movement(row)
        rows.append(row)
    # Restrict to heading area rather than dates elsewhere in news/navigation.
    heading = soup.select_one('h1 .js-chart-calendar')
    if heading:
        add_date(rows, heading.get('data-initial-date', '') or text(heading))
    return rows


def parse_uk(soup, url):
    if 'Official Compilations Chart' not in text(soup.select_one('h1')):
        raise ValueError('Expected UK Official Compilations Chart')
    rows = []
    for item in soup.select('.chart-item-content'):
        row = base('UK2', url, soup.select_one('h1'))
        for field, sel in [('this_week', '.position strong'), ('album_title', '.chart-name'),
                           ('artist_title', '.chart-artist'), ('last_week', '.movement span[title]'),
                           ('peak_position', '.peak'), ('weeks_on_chart', '.weeks')]:
            node = item.select_one(sel)
            if field == 'album_title' and node:
                copy = BeautifulSoup(str(node), 'html.parser')
                for badge in copy.select('.movement-icon'):
                    badge.decompose()
                row[field] = fact(text(copy), node)
            elif field == 'last_week' and node:
                value = re.sub(r'^LW:\s*', '', text(node))
                row[field] = fact(value, node)
                movement(row, value, node)
            else:
                put(row, field, node, numeric=field in ('this_week', 'peak_position','weeks_on_chart'))
        image(row, item.select_one('.chart-image-small'), url)
        derive_movement(row)
        rows.append(row)
    # Official Charts identifies an issue by the start date selected in its
    # chart date picker (also used in historical chart URLs), not week end.
    selected = soup.select_one('input[type="date"][name="date"]')
    if selected and re.fullmatch(r'\d{4}-\d{2}-\d{2}', selected.get('value', '')):
        add_date(rows, selected['value'], 'Official Charts issue date selected by website')
    return rows


def parse_japan(soup, url):
    if 'アルバムランキング' not in text(soup.title):
        raise ValueError('Expected Oricon album ranking')
    rows = []
    for item in soup.select('.box-rank-entry'):
        row = base('Japan', url, soup.title)
        for field, sel in [('this_week', '.num'), ('album_title', '.title'), ('artist_title', '.name')]:
            put(row, field, item.select_one(sel))
        image(row, item.select_one('[itemprop="image"]'), url)
        status = item.select_one('.status')
        movement(row, text(status), status)
        for li in item.select('.list li'):
            match = re.search(r'最高順位[：:]\s*(\d+)位', text(li))
            if match:
                row['peak_position'] = fact(match.group(1), li)
        rows.append(row)
    # Use the explicitly published issue date (日付), not album release dates.
    label = soup.find(string=re.compile(r'20\d{2}年\d{1,2}月\d{1,2}日付'))
    if label:
        add_date(rows, str(label), 'Oricon published chart issue date')
    return rows


def parse_ireland(soup, url):
    heading = soup.select_one('.chart-controls__title')
    is_compilation = 'compilation' in urlsplit(url).path.lower()
    if not heading or ('Compilation' not in text(heading) if is_compilation else 'Albums' not in text(heading)):
        raise ValueError('IRMA chart category missing or mismatched')
    chart = 'Ireland 2' if is_compilation else 'Ireland'
    rows = []
    for item in soup.select('.chart-card'):
        row = base(chart, url, heading)
        for field, sel in [('this_week', '.chart-card__num'), ('album_title', '.chart-card__title'),
                           ('artist_title', '.chart-card__artist')]:
            put(row, field, item.select_one(sel))
        for meta in item.select('.chart-card__meta > div'):
            field = {'This Week:': 'this_week', 'Last Week:': 'last_week', 'Peak:': 'peak_position',
                     'Weeks on Chart:': 'weeks_on_chart'}.get(text(meta.select_one('dt')))
            if field:
                put(row, field, meta.select_one('dd'))
        image(row, item.select_one('.chart-card__art'), url)
        move = item.select_one('.chart-card__movement')
        if move:
            for cl in move.get('class', []):
                if '--' in cl:
                    movement(row, cl.split('--')[-1], move)
        derive_movement(row)
        rows.append(row)
    label = soup.select_one('.week-nav__range')
    if label:
        add_date(rows, text(label), 'Chart period ending')
    return rows


def parse_nz(soup, url):
    rows = []
    for item in soup.select('div.screen\\:overflow-y-clip[id]'):
        row = base('New Zealand', url, soup.title)
        title = item.select_one('.truncate-3-lines')
        if not title:
            continue
        put(row, 'album_title', title)
        rank = item.select_one('.aspect-square.flex-1')
        put(row, 'this_week', rank, numeric=True)
        artist = item.select_one('[id$="-overflow"] > div > span')
        if artist:
            copy = BeautifulSoup(str(artist), 'html.parser')
            for child in copy.select('.screen\\:hidden'):
                child.decompose()
            row['artist_title'] = fact(text(copy), artist)
        stats = item.select_one('[id$="-overflow"] > span')
        for field, pattern in [('last_week', r'Last week:\s*(\d+)'),
                                ('peak_position', r'Peak:\s*(\d+)'), ('weeks_on_chart', r'Weeks\s*:\s*(\d+)')]:
            match = re.search(pattern, text(stats))
            if match:
                row[field] = fact(match.group(1), stats)
        image(row, item.select_one('img[data-nimg]'), url)
        icon = item.select_one('img[src*="/icons/"]')
        if icon:
            src = icon.get('src', '')
            for token, status in [('no-change', 'same'), ('arrow-up', 'up'), ('arrow-down', 'down'),
                                  ('new', 'new'), ('re-entry', 're-entry')]:
                if token in src:
                    movement(row, status, icon)
        derive_movement(row)
        rows.append(row)
    # The header shows an issue range, e.g. 06–12 November 2026. Its first
    # date is the chart issue date, also used by the site's archive links.
    month = r'(?:January|February|March|April|May|June|July|August|September|October|November|December)'
    period = re.compile(rf'^\s*(\d{{1,2}})(?: ({month}))?(?: (20\d{{2}}))?\s*[–-]\s*'
                        rf'(\d{{1,2}}) ({month}) (20\d{{2}})\s*$', re.I)
    label = soup.find(string=period)
    if label:
        day, start_month, start_year, end_day, end_month, end_year = period.fullmatch(label).groups()
        end = date_value(f'{end_day} {end_month} {end_year}')
        year = int(start_year or end_year)
        if not start_year and start_month and start_month.lower() == 'december' and end_month.lower() == 'january':
            year -= 1
        start = date_value(f'{day} {start_month or end_month} {year}')
        if start and end and (datetime.fromisoformat(end) - datetime.fromisoformat(start)).days == 6:
            for row in rows:
                row['date'] = fact(start, label.strip(), 'New Zealand chart issue date (range start)')
    return rows


def parse_germany(soup, url):
    if 'Access Denied' in text(soup.title) or 'Top 100 Album-Charts' not in text(soup.select_one('h2')):
        raise ValueError('Germany source blocked or album chart heading absent')
    rows = []
    for item in soup.select('.chart-table tr.drill-down-link'):
        row = base('Germany', url, soup.title)
        for field, sel in [('this_week', '.this-week'), ('album_title', '.info-title'),
                           ('artist_title', '.info-artist'), ('last_week', '.last-week')]:
            put(row, field, item.select_one(sel), numeric=field == 'this_week')
        if all(key in row for key in ('this_week', 'album_title', 'artist_title')):
            image(row, item.select_one('.cover-img'), url)
            for stat in item.select('.plus-data'):
                key = 'weeks_on_chart' if text(stat).startswith('In Charts:') else 'peak_position' if text(stat).startswith('Peak:') else None
                if key:
                    put(row, key, stat.select_one('b'), numeric=True)
            icon = item.select_one('.ch-trend i')
            if icon:
                for token, status in [('trend-new','new'),('trend-up','up'),('trend-down','down'),('trend-ree','re-entry')]:
                    if token in icon.get('class', []):
                        movement(row, status, icon)
            derive_movement(row)
            rows.append(row)
    selected = soup.select_one('.ch-header strong')
    if selected:
        add_date(rows, text(selected), 'Germany selected chart issue date')
    return rows


PARSERS = {'sverigetopplistan.se': parse_sweden, 'slagerlistak.hu': parse_hungary,
           'ifpi.gr': parse_greece, 'acharts.co': parse_acharts, 'ifpi.fi': parse_finland,
           'fimi.it': parse_italy, 'hitlisten.nu': parse_denmark, 'oe3.orf.at': parse_austria,
           'snepmusique.com': parse_france, 'aria.com.au': parse_aria,
           'officialcharts.com': parse_uk, 'oricon.co.jp': parse_japan,
           'irma.ie': parse_ireland, 'aotearoamusiccharts.co.nz': parse_nz,
           'offiziellecharts.de': parse_germany, 'top-charts.com': parse_top_charts}


def parse(markup, url):
    host = (urlsplit(url).hostname or '').removeprefix('www.')
    parser = PARSERS.get(host)
    if not parser:
        raise ValueError('No direct parser registered for reference host ' + host)
    rows = parser(BeautifulSoup(markup, 'html.parser'), url)
    rows = [r for r in rows if all(key in r for key in ('this_week','album_title','artist_title'))]
    for row in rows:
        # NEW, RE and dash placeholders describe movement, not a numeric last-week rank.
        if ('last_week' in row and not row['last_week']['value'].strip().isdigit()
                and not (parser is parse_denmark and row['last_week']['value'] == '')
                and not (parser is parse_italy and row['last_week']['value'] == 'NEW')):
            row.pop('last_week')
        # These registered sources are weekly charts. Explicit new/re-entry
        # labels establish absence of a previous-week rank, rather than an
        # extraction failure. Kworb is deliberately handled elsewhere because
        # its movement relates to snapshots, not necessarily last week.
        status = row.get('position_trend', {})
        if 'last_week' not in row and status.get('value') in ('new', 're-entry'):
            row['last_week'] = fact('', status['evidence'], 'No previous-week rank: source explicitly marks a new entry or re-entry')
    if not rows:
        raise ValueError('No valid chart rows parsed; source blocked or layout changed')
    return rows
