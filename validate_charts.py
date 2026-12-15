#!/usr/bin/env python3
"""Read-only music chart validation. Python 3.9+, macOS/Linux.

Direct HTML and browser parsers for all 37 configured charts.
No external extraction service or API key is used.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
import fcntl
import hashlib
import html
import json
import os
from pathlib import Path
import re
import shlex
import sys
import time
import unicodedata
from urllib.parse import urljoin, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

CHARTS = [
    'Spain', 'Sweden', 'Hungary', 'Greece', 'Norway', 'Finland', 'Italy',
    'Denmark', 'Austria', 'France', 'Germany', 'New Zealand', 'UK2',
    'Switzerland', 'Australia', 'Australia 2', 'Japan', 'Netherlands',
    'Belgium', 'Portugal', 'Malta', 'Bulgaria', 'Croatia', 'Czech Republic',
    'Poland', 'Brazil', 'Cyprus', 'Slovakia', 'Lithuania', 'Romania',
    'Estonia', 'Latvia', 'Slovenia', 'Luxembourg', 'Mexico', 'Ireland', 'Ireland 2',
]
FIELDS = ['chart', 'date', 'album_title', 'artist_title', 'this_week',
          'last_week', 'cover_img', 'position_trend', 'peak_position',
          'weeks_on_chart', 'reference_url']
DB_FIELDS = FIELDS + ['modified_at', 'album_id']
IST = ZoneInfo('Asia/Kolkata')
BASE = Path(__file__).resolve().parent
SYMBOLS = {'correct': '✅', 'incorrect': '❌', 'unverified': '⚪'}
NUMERIC = {'this_week', 'last_week', 'peak_position', 'weeks_on_chart'}
CHART_ALIASES = {
    'UK2': ['UK Official Compilations Chart', 'United Kingdom Compilations',
            'UK Compilations', 'Official Compilations Chart'],
    'Australia 2': ['Australia Compilation Albums', 'ARIA Compilation Albums Chart',
                    'Australian Compilation Albums'],
    'Ireland 2': ['Ireland Compilations', 'Irish Compilation Albums', 'Irish Compilations'],
}


def norm(value):
    return ' '.join(unicodedata.normalize('NFKC', str('' if value is None else value)).split()).casefold()


def trend(value):
    aliases = {
        'entry': 'new', 'ne': 'new', 'new entry': 'new', 'new': 'new',
        'entry_again': 're-entry', 'redo': 're-entry', 're': 're-entry',
        'reentry': 're-entry', 're-entry': 're-entry',
        'up': 'up', '↑': 'up', 'down': 'down', '↓': 'down',
        '=': 'same', '-': 'same', 'same': 'same', 'non-mover': 'same', 'stay': 'same', 'new!': 'new',
    }
    return aliases.get(norm(value), norm(value))


def canonical_url(value):
    p = urlsplit(str(value).strip())
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path, p.query, ''))


def compare(field, actual, expected, *, chart=None):
    if field == 'chart':
        return norm(expected) in {norm(actual), *[norm(a) for a in CHART_ALIASES.get(str(actual).strip(), [])]}
    if field in NUMERIC:
        if field == 'last_week':
            absent = {'', '-', '–', '—', 'new', 'ne', 'ny', 're', 're-entry', 'reentry', 'entry', 'entry_again'}
            if norm(actual) in absent and norm(expected) in absent:
                return True
        try:
            return int(str(actual).strip()) == int(str(expected).strip())
        except (ValueError, TypeError):
            return norm(actual) == norm(expected)
    if field == 'position_trend':
        if chart == 'Denmark':
            actual = {'opadlisten': 'up', 'nedadliste': 'down', 'nedadlisten': 'down',
                      'uaendret.p': 'same'}.get(norm(actual), actual)
        return trend(actual) == trend(expected)
    if field in ('cover_img', 'reference_url'):
        return canonical_url(actual or '') == canonical_url(expected or '')
    return norm(actual) == norm(expected)


def fact(value, evidence, note=''):
    return {'value': str(value), 'evidence': str(evidence), 'note': note}


def sql_quote(value):
    # Values are fixed chart names or ISO dates; reject unexpected SQL syntax.
    if not re.fullmatch(r'[A-Za-z0-9 _-]+', value):
        raise ValueError('Unexpected SQL input')
    return "'" + value + "'"


def build_sql(day, charts):
    start, end = day.isoformat(), (day + timedelta(days=1)).isoformat()
    names = ','.join(sql_quote(c) for c in charts)
    window = f"modified_at >= '{start}' AND modified_at < '{end}'"
    enc = lambda col: f"IFNULL(HEX(CAST({col} AS CHAR CHARACTER SET utf8mb4)), 'NULL')"
    # One read-only, consistent snapshot. HEX safely carries tabs/newlines/Unicode.
    statements = [
        'SET SESSION TRANSACTION READ ONLY',
        'START TRANSACTION WITH CONSISTENT SNAPSHOT',
        "SELECT 'COUNT', " + enc('TRIM(chart)') + ", COUNT(*), "
        + enc('MIN(modified_at)') + ', ' + enc('MAX(modified_at)')
        + f' FROM charts WHERE {window} AND TRIM(chart) IN ({names}) GROUP BY TRIM(chart)',
    ]
    for chart in charts:
        for sample, direction in [('first', 'ASC'), ('last', 'DESC')]:
            statements.append(
                f"SELECT 'ROW', '{sample}', " + ', '.join(enc(f) for f in DB_FIELDS)
                + f' FROM charts WHERE {window} AND TRIM(chart) = {sql_quote(chart)}'
                + f' ORDER BY modified_at {direction}, CAST(this_week AS UNSIGNED) {direction},'
                + f' album_id {direction}, reference_url {direction}, date {direction},'
                + f' album_title {direction}, artist_title {direction} LIMIT 5'
            )
    return ';\n'.join(statements + ['COMMIT']) + ';'


def parse_database_output(output):
    decode = lambda v: None if v == 'NULL' else bytes.fromhex(v).decode('utf-8')
    counts, rows = {}, []
    for line in output.splitlines():
        parts = line.split('\t')
        if parts[0] == 'COUNT' and len(parts) == 5:
            counts[decode(parts[1])] = {'count': int(parts[2]),
                'earliest_modified': decode(parts[3]), 'latest_modified': decode(parts[4])}
        elif parts[0] == 'ROW' and len(parts) == len(DB_FIELDS) + 2:
            row = dict(zip(DB_FIELDS, [decode(x) for x in parts[2:]]))
            row['sample'] = parts[1]
            rows.append(row)
        elif line.strip():
            raise ValueError('Unexpected MySQL output; check connection and character set')
    return counts, rows


def read_database(day, charts):
    from getpass import getpass
    from dashboard.screen_connection import ScreenConnection

    if not sys.stdin.isatty():
        raise RuntimeError('Live reads require an interactive terminal or a saved --snapshot')
    connection = ScreenConnection(ssh_password=getpass('Music server SSH/sudo password: '),
                                  db_password=getpass('Music database password: '))
    counts, records = {}, []
    try:
        connection.connect()
        for chart in charts:
            where = "FROM charts WHERE modified_at LIKE '" + day.isoformat() + "%' AND chart = " + sql_quote(chart)
            count, = connection.execute_read('SELECT COUNT(*) AS total ' + where)
            counts[chart] = {'count': int(count['total'])}
            selected = {}
            for end, direction in [('first', 'ASC'), ('last', 'DESC')]:
                order = ', '.join(field + ' ' + direction for field in ('modified_at', 'this_week', 'date', 'album_title'))
                rows = connection.execute_read('SELECT * ' + where + ' ORDER BY ' + order + ' LIMIT 5')
                if end == 'last':
                    rows.reverse()
                for row in rows:
                    key = tuple(row[f] for f in ('chart', 'date', 'this_week', 'album_title'))
                    if key in selected:
                        selected[key]['sample'] = 'both'
                    else:
                        selected[key] = dict(row, sample=end)
            records.extend(selected.values())
        return counts, records
    finally:
        connection.close()


def parse_spain(markup, url):
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(markup, 'html.parser')
    match = re.search(r'/top-100-albums/(\d{4})/(\d+)', url)
    if not match:
        raise ValueError('Unexpected Spain chart URL')
    year, week = map(int, match.groups())
    selected = soup.select_one(f'option[value="{week}"][selected]')
    date_fact = None
    if selected:
        label = selected.get_text(' ', strip=True)
        period = re.search(r'\d{2}/\d{2}\s+a\s+(\d{2})/(\d{2})', label)
        if period:
            day, month = map(int, period.groups())
            date_fact = fact(date(year, month, day).isoformat(), label, 'Chart week ending')
    result = []
    for item in soup.select('.list-view .item'):
        rank = item.select_one('.single-list-entry-rank-position')
        title = item.select_one('.publication_data .name')
        artist = item.select_one('.publication_data .related')
        if not all((rank, title, artist)):
            continue
        vals = {k: fact(n.get_text(' ', strip=True), str(n)) for k, n in
                [('this_week', rank), ('album_title', title), ('artist_title', artist)]}
        # URL pattern identifies this specific official Spain album chart.
        vals['chart'] = fact('Spain', url, 'Official Spain Top 100 Albums source')
        vals['reference_url'] = fact(url, url)
        if date_fact:
            vals['date'] = date_fact
        for key, selector in [('peak_position', '.max_pos'), ('weeks_on_chart', '.list_week')]:
            node = item.select_one(selector)
            if node:
                number = re.search(r'\d+', node.get_text(' ', strip=True))
                if number:
                    vals[key] = fact(number.group(), str(node))
        status = item.select_one('.single-list-entry-rank-image-status [title]')
        if status:
            vals['position_trend'] = fact(status['title'], str(status))
        cover = item.select_one('.cover')
        if cover:
            image = cover.get('data-bg')
            if not image:
                css = html.unescape(cover.get('style', ''))
                image_match = re.search(r'url\([\s\'"]*(.*?)[\s\'"]*\)', css)
                image = image_match.group(1) if image_match else None
            if image:
                vals['cover_img'] = fact(urljoin(url, image), str(cover))
        result.append(vals)
    if not result:
        raise ValueError('Spain chart entries were not found; layout may have changed')
    return result


def parse_kworb(markup, url):
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(markup, 'html.parser')
    table = soup.select_one('#simpletable')
    heading = soup.select_one('.pagetitle')
    if table is None or heading is None:
        raise ValueError('Kworb chart table/title missing')
    title = heading.get_text(' ', strip=True)
    country = re.match(r'(.+?)\s+(?:Apple Music|iTunes)\b', title)
    headers = [n.get_text(' ', strip=True) for n in table.select('thead th')]
    # This parser deliberately supports only inspected column semantics.
    if headers not in (['Pos', 'P+', 'Artist - Title'], ['Pos', 'Artist - Title']):
        raise ValueError('Kworb headers changed: ' + repr(headers))
    result = []
    for row in table.select('tbody tr'):
        cells = row.find_all('td', recursive=False)
        if len(cells) != len(headers):
            continue
        rank = cells[0].get_text(' ', strip=True)
        change = cells[1].get_text(' ', strip=True) if len(cells) == 3 else ''
        name = cells[-1].get_text(' ', strip=True)
        if not rank.isdigit() or ' - ' not in name:
            continue
        artist, album = name.split(' - ', 1)
        vals = {'this_week': fact(rank, str(cells[0])),
                'album_title': fact(album, str(cells[-1])),
                'artist_title': fact(artist, str(cells[-1])),
                'reference_url': fact(url, url)}
        if country:
            vals['chart'] = fact(country.group(1), str(heading))
        if re.fullmatch(r'[+-]\d+', change):
            vals['position_trend'] = fact('up' if change.startswith('+') else 'down', str(cells[1]))
        elif norm(change) in ('=', 'new', 're'):
            vals['position_trend'] = fact(trend(change), str(cells[1]))
        # P+ is change since the previous snapshot, NOT necessarily last week.
        # This page does not supply chart date, last_week, peak, weeks or covers.
        result.append(vals)
    if not result:
        raise ValueError('Kworb contained no readable album rows')
    return result


def fetch_page(url, targets, evidence_dir):
    from source_fetcher import fetch
    return fetch(url, targets, evidence_dir, parse_spain, parse_kworb)


def select_entry(db, entries):
    # Prefer a unique exact identity so moved chart entries are not compared
    # with unrelated albums. Rank remains an independently compared field.
    title, artist = norm(db.get('album_title')), norm(db.get('artist_title'))
    identity = [entry for entry in entries if title and artist
                and norm(entry.get('album_title', {}).get('value')) == title
                and norm(entry.get('artist_title', {}).get('value')) == artist]
    if len(identity) > 1:
        dated = [entry for entry in identity if entry.get('date') and db.get('date')
                 and compare('date', db['date'], entry['date']['value'])]
        candidates = dated or identity
        ranked = [entry for entry in candidates if compare(
            'this_week', db.get('this_week'), entry.get('this_week', {}).get('value'))]
        identity = ranked or candidates
        if len(identity) != 1:
            return None, 'Multiple source entries have the same album and artist; matching is ambiguous'
    if len(identity) == 1:
        entry = identity[0]
        if not compare('this_week', db.get('this_week'), entry.get('this_week', {}).get('value')):
            return entry, ('Exact album and artist found at website rank '
                + str(entry.get('this_week', {}).get('value')) + '; DB rank is ' + str(db.get('this_week'))
                + '. Chart snapshot differs; this does not establish a title/artist error.')
        return entry, ''
    # Without an exact identity, preserve title/artist error detection against
    # a unique source rank, subject to the period checks below.
    matches = [e for e in entries if compare('this_week', db.get('this_week'),
               e.get('this_week', {}).get('value'))]
    if len(matches) == 1:
        return matches[0], ''
    if len(matches) > 1:
        dated = [e for e in matches if e.get('date') and compare('date', db.get('date'), e['date']['value'])]
        if len(dated) == 1:
            return dated[0], ''
        return None, 'Multiple source entries share the rank; region or period is ambiguous'
    return None, 'Database rank was not found on the fetched reference page'


def validate_record(db, page=None, error=''):
    entry, reason = select_entry(db, page['entries']) if page else (None, error)
    result = {'database': db, 'fields': {}, 'source': {
        k: page[k] for k in ('evidence_file', 'backend', 'fetched_at')} if page else {}}
    if entry and reason:
        result['matching_note'] = reason
    # A live chart may have rolled over since the DB snapshot. Do not compare
    # different periods as though they were the same record.
    db_date = db.get('date')
    site_date = entry.get('date', {}).get('value') if entry else None
    same_period = bool(db_date and site_date and compare('date', db_date, site_date))
    if entry:
        result['edition_status'] = ('matched' if same_period else
                                    'different' if site_date and db_date else 'unknown')
    for field in FIELDS:
        cell = entry.get(field) if entry else None
        actual = db.get(field)
        if field == 'cover_img' and actual and db.get('reference_url'):
            actual = urljoin(db['reference_url'], actual)
        if field not in db:
            status, why = 'unverified', 'Field absent from saved database capture'
        elif not cell:
            status = 'unverified'
            if entry and (urlsplit(str(db.get('reference_url') or '')).hostname or '').removeprefix('www.') == 'kworb.net' and field in ('date', 'last_week', 'cover_img', 'peak_position', 'weeks_on_chart'):
                why = 'This Kworb chart does not publish ' + field + '; no value has been inferred'
            else:
                why = 'Field is not available with supporting source evidence' if entry else reason or 'Source unavailable'
        elif not same_period and field not in ('chart', 'reference_url'):
            why = ('Website chart period differs from database; historical source needed'
                   if site_date and db_date else 'Chart edition could not be confirmed from both sources')
            if norm(actual) and norm(cell.get('value')):
                observation = 'Values match' if compare(field, actual, cell['value'], chart=db.get('chart')) else 'Values differ'
                why = observation + ' on the captured page. ' + why
            status = 'unverified'
        else:
            status = 'correct' if compare(field, actual, cell['value'], chart=db.get('chart')) else 'incorrect'
            why = cell.get('note', '')
            if reason and field in ('this_week', 'position_trend'):
                why = ' '.join(part for part in (why, reason) if part)
        result['fields'][field] = {'status': status, 'db': db.get(field),
            'website': cell['value'] if cell else None,
            'evidence': cell.get('evidence', '') if cell else '', 'note': why}
    return result


def write_report(report, directory):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    esc = lambda v: html.escape('NULL' if v is None else str(v))
    chunks = ['<!doctype html><html lang="en"><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        '<title>Music chart validation</title><style>',
        'body{font:15px system-ui;max-width:1400px;margin:32px auto;padding:0 16px;color:#17202a}',
        'table{border-collapse:collapse;width:100%;margin:12px 0 28px}',
        'td,th{border:1px solid #d5d8dc;padding:9px;text-align:left;vertical-align:top;overflow-wrap:anywhere}',
        'th{background:#f0f3f4}.incorrect{background:#fdecea}.unverified{background:#f6f6f6}',
        '.correct{background:#edf8ef}details{margin:12px 0}small{color:#555}a{color:#1659ad}',
        '</style><h1>Music chart validation — ' + esc(report['date']) + '</h1>',
        '<p>✅ Correct · ❌ Incorrect · ⚪ Unable to verify. No database records were modified.</p>',
        '<p>Sample labels identify the selected modification-time boundaries. '
        'Different update batches can contain different periods. Text comparison ignores only '
        'case, Unicode width and repeated whitespace. Image URLs require an exact match.</p>',
        '<p>Live pages are compared as fetched; intraday changes can cause differences. '
        'A unique exact album/artist pair is matched across rank changes; rank differences remain flagged. '
        'Direct Python parsers use saved HTML evidence. Unpublished fields remain unverified.</p>',
        '<table><tr><th>Chart</th><th>Daily records</th><th>Samples</th><th>✅</th><th>❌</th><th>⚪</th><th>State</th></tr>']
    if report.get('origin') == 'LASTFM_NEW':
        chunks[-3:-1] = ['<p>Samples are selected by database modification date. Artist and track names, '
                          'Last.fm identifiers and ranks are compared with the captured global listing. '
                          'Results apply to the displayed listing only. Region is unverified. Week matches copy the database crawl start into both columns.</p>']
    if report.get('origin') in ('LASTFM_NEW', 'TOP40CHARTSDB'):
        chunks[-1] = chunks[-1].replace('Daily records', 'Rows selected')
    if report.get('recheck'):
        if report['recheck'].get('browser_import'):
            chunks.insert(-1, '<p>Last.fm browser import · saved database sample from ' + esc(report['recheck']['database_snapshot']) + '</p>')
        elif report['recheck'].get('fresh_websites'):
            chunks.insert(-1, '<p><strong>Website extraction recheck:</strong> Saved DB records were compared with freshly fetched websites. '
                          'No new database queries were performed. Website capture times are saved with the evidence.</p>')
        else:
            chunks.insert(-1, '<p><strong>Saved-evidence recheck:</strong> Existing DB records and website captures were re-compared. '
                          'No fresh database queries or website fetches were performed; source capture times are retained.</p>')
    for item in report['charts']:
        tally = Counter(f['status'] for r in item['records'] for f in r['fields'].values())
        anchor = hashlib.sha256(item['chart'].encode()).hexdigest()[:10]
        chunks.append('<tr><td><a href="#' + anchor + '">' + esc(item['chart']) + '</a></td>'
            + ''.join('<td>' + esc(v) + '</td>' for v in [item.get('count', 'Unknown'),
                len(item['records']), tally['correct'], tally['incorrect'], tally['unverified'], item['state']]) + '</tr>')
    chunks.append('</table>')
    for item in report['charts']:
        anchor = hashlib.sha256(item['chart'].encode()).hexdigest()[:10]
        chunks.append('<h2 id="' + anchor + '">' + esc(item['chart']) + '</h2><p>' + esc(item['state']) + '</p>')
        if item.get('summary_30_days'):
            summary = item['summary_30_days']
            chunks.append('<p>' + esc(summary.get('total_titles')) + ' distinct titles created in 30 days · latest creation timestamp '
                          + esc(summary.get('latest_run')) + ' (DB time)</p>')
        for issue in item.get('confirmed_missing', []):
            chunks.append('<p>Published rank missing from database · ' + esc(issue['edition'])
                          + ' · rank ' + esc(issue['rank']) + '</p>')
        for problem in item.get('rank_coverage_errors', []):
            chunks.append('<p>Rank coverage unverified · ' + esc(problem) + '</p>')
        if item.get('error'):
            chunks.append('<p>' + esc(item['error']) + '</p>')
        for record in item['records']:
            db = record['database']
            title = db.get('song_title') or db.get('album_title')
            identity = ' / '.join(str(value) for value in (title, db.get('artist_title')) if value)
            chunks.append('<details open><summary>' + esc(db['sample']) + ' — rank '
                + esc(db['this_week']) + ': ' + esc(identity or db.get('song_sk') or db.get('artist_sk')) + '</summary>')
            url = record['source'].get('publisher_url') or db.get('reference_url') or ''
            if urlsplit(url).scheme in ('http', 'https'):
                chunks.append('<p><a rel="noopener" href="' + esc(url) + '">Reference website</a></p>')
            chunks.append('<small>DB modified: ' + esc(db.get('modified_at')) + '</small>')
            if record['source'].get('evidence_file'):
                chunks.append('<p><a href="' + esc(record['source']['evidence_file'])
                    + '">Saved source snapshot</a> · ' + esc(record['source']['backend']) + '</p>')
            chunks.append('<table><tr><th>Field</th><th>Result</th><th>Database</th><th>Website</th><th>Notes / evidence</th></tr>')
            for field, cell in record['fields'].items():
                status = cell['status']
                chunks.append('<tr class="' + status + '"><td>' + field + '</td><td>' + SYMBOLS[status]
                    + ' ' + status.title() + '</td><td>' + esc(cell['db']) + '</td><td>'
                    + esc(cell['website']) + '</td><td>' + esc(cell['note'])
                    + '<details><summary>Source excerpt</summary><pre style="white-space:pre-wrap">'
                    + esc(cell['evidence']) + '</pre></details></td></tr>')
            chunks.append('</table></details>')
    chunks.append('</html>')
    (directory / 'report.html').write_text('\n'.join(chunks), encoding='utf-8')


def redact(message):
    for key in ('MUSIC_MYSQL_PASSWORD', 'MUSIC_SSH_PASSWORD', 'MUSIC_SUDO_PASSWORD'):
        if os.getenv(key):
            message = message.replace(os.environ[key], '[REDACTED]')
    return message


def run(day, charts, root, snapshot=None):
    directory = root / (day.isoformat() + '_' + datetime.now(IST).strftime('%H%M%S_%f'))
    evidence = directory / 'evidence'
    evidence.mkdir(parents=True)
    report = {'date': day.isoformat(), 'timezone': 'Asia/Kolkata',
              'started_at': datetime.now(IST).isoformat(), 'charts': []}
    try:
        if snapshot is None:
            counts, records = read_database(day, charts)
        else:
            data = json.loads(snapshot.read_text(encoding='utf-8'))
            if data.get('date') != day.isoformat():
                raise ValueError('Database capture date must match the selected date')
            counts = data['counts']
            records = [r for r in data['rows'] if r['chart'].strip() in charts]
            if any(not set(DB_FIELDS).issubset(r) for r in records):
                raise ValueError('Missing database fields in saved sample')
            report['database_capture'] = snapshot.name
    except Exception as exc:
        # Log failure class, never connection objects or environment variables.
        for chart in charts:
            report['charts'].append({'chart': chart, 'state': 'DATABASE ACCESS FAILED',
                                      'error': redact(str(exc)), 'records': []})
        write_report(report, directory)
        print('Database access failed. Report:', directory / 'report.html', file=sys.stderr)
        return 2
    (directory / 'database_samples.json').write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding='utf-8')
    by_url = defaultdict(list)
    for record in records:
        by_url[record.get('reference_url') or ''].append(record)
    pages, errors = {}, {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        pending = {pool.submit(fetch_page, url, targets, evidence): url for url, targets in by_url.items()}
        for number, future in enumerate(as_completed(pending), 1):
            url = pending[future]
            try:
                pages[url] = future.result()
                print(f'Checked source {number}/{len(by_url)}: {url}', flush=True)
            except Exception as exc:
                errors[url] = type(exc).__name__ + ': ' + redact(str(exc))
                print(f'Source unavailable {number}/{len(by_url)}: {url}', flush=True)
    for chart in charts:
        selected = [r for r in records if (r.get('chart') or '').strip() == chart]
        item = {'chart': chart, **counts.get(chart, {'count': 0}), 'records': [], 'state': 'CHECKED'}
        if not selected:
            item['state'] = 'NO RECORDS FOR VALIDATION DATE'
        for row in selected:
            url = row.get('reference_url') or ''
            item['records'].append(validate_record(row, pages.get(url), errors.get(url, 'Source unavailable')))
        if selected:
            statuses = [f['status'] for r in item['records'] for f in r['fields'].values()]
            item['state'] = ('MISMATCHES FOUND' if 'incorrect' in statuses else
                             'INCOMPLETE VERIFICATION' if 'unverified' in statuses else 'ALL FIELDS MATCH')
        report['charts'].append(item)
    report['finished_at'] = datetime.now(IST).isoformat()
    write_report(report, directory)
    print('Report:', directory / 'report.html')
    if errors or any(not c['records'] for c in report['charts']) or any(
            f['status'] == 'unverified' for c in report['charts'] for r in c['records'] for f in r['fields'].values()):
        return 2
    return 1 if any(f['status'] == 'incorrect' for c in report['charts'] for r in c['records'] for f in r['fields'].values()) else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--date', type=date.fromisoformat, help='Default: current date in India')
    parser.add_argument('--charts', nargs='+', choices=CHARTS, help='Default: all 37 charts; quote multiword names')
    parser.add_argument('--output', type=Path, default=BASE / 'reports')
    parser.add_argument('--snapshot', type=Path, help='Use a local read-only screen capture (date, counts, rows)')
    parser.add_argument('--scheduled', action='store_true', help='Daily once-only gate after 10:00 AM IST')
    args = parser.parse_args()
    if args.scheduled and (args.date or args.charts or args.snapshot):
        parser.error('--scheduled always uses today and all 37 charts')
    now = datetime.now(IST)
    args.output.mkdir(parents=True, exist_ok=True)
    with (args.output / '.run.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print('Another validation run is already active.')
            return 0
        marker = args.output / ('.attempted-' + now.date().isoformat())
        if args.scheduled and (now.hour < 10 or marker.exists()):
            return 0
        # One attempted scheduled run/day; failures still produce a report.
        # Use a manual run after fixing errors; it does not consume the daily gate.
        if args.scheduled:
            marker.write_text(now.isoformat(), encoding='utf-8')
        return run(args.date or now.date(), args.charts or CHARTS, args.output, args.snapshot)


if __name__ == '__main__':
    sys.exit(main())
