"""Read-only Billboard chart monitoring and edition-specific publisher comparison."""
from collections import defaultdict
from datetime import date, datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re

import requests
from bs4 import BeautifulSoup

from validate_charts import fact, norm, validate_record


def edition_url(reference, edition):
    """The observed DB base URL can select only a Billboard weekly chart edition."""
    if not re.fullmatch(r'https://www\.billboard\.com/charts/[a-z0-9-]+/', reference or ''):
        raise ValueError('Unsupported Billboard chart reference')
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', edition or ''):
        raise ValueError('Missing Billboard issue date')
    return reference + date.fromisoformat(edition).isoformat() + '/'


def parse_publisher(markup, reference, chart, edition):
    soup = BeautifulSoup(markup, 'html.parser')
    heading = soup.find('h1')
    dates = []
    for tag in soup.find_all('h2'):
        label = tag.get_text(' ', strip=True)
        if label.startswith('Week of '):
            try:
                dates.append(datetime.strptime(label, 'Week of %B %d, %Y').date().isoformat())
            except ValueError:
                pass
    if not heading or set(dates) != {edition}:
        raise ValueError('Publisher week heading missing or different from database edition')
    name = heading.get_text(' ', strip=True)
    if norm(name.replace('™', '')) != norm(chart.replace('™', '')):
        raise ValueError('Publisher chart heading differs from database chart name')
    artist_ranking = reference == 'https://www.billboard.com/charts/emerging-artists/'
    entries = []
    seen = set()
    for row in soup.select('ul.o-chart-results-list-row'):
        position = row.find('li', recursive=False)
        title = row.select_one('li.o-chart-results-list__item h3#title-of-a-story')
        # The first label holds the rank. A second label may say NEW or RE-ENTRY.
        rank_label = position.select_one('span.c-label') if position else None
        rank_node = rank_label if rank_label is not None else position
        rank = rank_node.get_text(' ', strip=True) if rank_node else ''
        if not title or not rank.isdigit():
            continue
        if int(rank) in seen:
            raise ValueError('Publisher chart contains duplicate displayed ranks')
        seen.add(int(rank))
        entry = {'chart': fact(chart, name, 'Verified publisher chart heading'),
                 'date': fact(edition, 'Week of ' + datetime.fromisoformat(edition).strftime('%B %d, %Y')),
                 'reference_url': fact(reference, edition_url(reference, edition), 'Archive for database reference'),
                 'this_week': fact(rank, str(rank_node))}
        heading_field = 'artist_title' if artist_ranking else 'album_title'
        entry[heading_field] = fact(title.get_text(' ', strip=True), str(title))
        if not artist_ranking:
            artist = title.find_next_sibling()
            if artist and artist.name == 'span' and 'c-label' in artist.get('class', []):
                if artist.get_text(' ', strip=True):
                    entry['artist_title'] = fact(artist.get_text(' ', strip=True), str(artist))
        for label in row.select('span.c-span'):
            field = {'LW': 'last_week', 'PEAK': 'peak_position',
                     'WEEKS ON CHART': 'weeks_on_chart'}.get(label.get_text(' ', strip=True))
            value = label.find_next_sibling() if field else None
            if value and value.name == 'ul':
                displayed = value.get_text(' ', strip=True)
                if displayed.isdigit() or (field == 'last_week' and displayed in ('-', '–', '—')):
                    entry[field] = fact(displayed, f'{label} {value}')
        entries.append(entry)
    if not entries:
        raise ValueError('Publisher did not expose ranked rows')
    return entries


def fetch_publisher(reference, chart, edition, directory):
    url = edition_url(reference, edition)
    with requests.get(url, timeout=(4, 12), allow_redirects=False, stream=True) as response:
        response.raise_for_status()
        if response.status_code != 200:
            raise ValueError('Publisher returned an unverified redirect or empty response')
        pieces = bytearray()
        for chunk in response.iter_content(65536):
            pieces.extend(chunk)
            if len(pieces) > 8 * 1024 * 1024:
                raise ValueError('Publisher response exceeded the chart-page size limit')
    markup = bytes(pieces)
    stamp = datetime.now(timezone.utc).isoformat()
    evidence = Path('evidence') / (sha256(url.encode()).hexdigest()[:16] + '.json')
    target = directory / evidence
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({'requested_url': url, 'fetched_at': stamp, 'status': 200,
                                  'html': markup.decode('utf-8', errors='replace')}, ensure_ascii=False))
    entries = parse_publisher(markup, reference, chart, edition)
    soup = BeautifulSoup(markup, 'html.parser')
    complete = (len(entries) == len(soup.select('ul.o-chart-results-list-row'))
                and not soup.select_one('.pmc-paywall.a-article-cropped, a[rel="next"]'))
    return {'entries': entries, 'archive_url': url, 'complete_captured_listing': complete,
            'evidence_file': str(evidence), 'fetched_at': stamp, 'backend': 'direct-http'}


def populate_history(db):
    """Resolve stored chart-history values and retain the physical columns for audit."""
    raw = db.get('aux_info')
    notes = {}
    try:
        aux = json.loads(raw) if isinstance(raw, str) and raw.strip() else raw
    except (ValueError, RecursionError):
        aux = None
    if not isinstance(aux, dict):
        if raw is not None and raw != '':
            notes['last_week'] = 'Charts.aux_info is not a readable JSON object.'
        aux = {}

    last_week = str(aux.get('LastWeekRank', '')).strip()
    if re.fullmatch(r'0*[1-9][0-9]*|[-–—]', last_week):
        db['last_week'] = last_week
    elif 'aux_info' in db:
        notes.setdefault('last_week', 'Charts.aux_info contains no valid LastWeekRank.')

    dedicated = db.get('no_of_weeks', db.get('weeks_on_chart'))
    stored = str(dedicated).strip()
    auxiliary = str(aux.get('WeeksOnCharts', '')).strip()
    valid_aux = bool(re.fullmatch(r'0*[1-9][0-9]*', auxiliary))
    conflict = False
    if re.fullmatch(r'0*[1-9][0-9]*', stored):
        db['weeks_on_chart'] = dedicated
        conflict = valid_aux and stored.lstrip('0') != auxiliary.lstrip('0')
        if conflict:
            notes['weeks_on_chart'] = f'Stored values conflict: no_of_weeks={stored}, aux_info.WeeksOnCharts={auxiliary}.'
    elif valid_aux:
        db['weeks_on_chart'] = auxiliary
        notes['weeks_on_chart'] = f'Used aux_info.WeeksOnCharts; stored no_of_weeks={dedicated}.'
    elif 'no_of_weeks' in db:
        db['weeks_on_chart'] = dedicated
        notes['weeks_on_chart'] = 'No positive weeks count found in no_of_weeks or aux_info.WeeksOnCharts.'
    return notes, conflict


def monitor(connection, directory, *, sample='both'):
    """Read the operator's 30-day summary and reconcile each latest weekly edition."""
    from chart_sampling import ranked_rows
    from dashboard.screen_connection import BILLBOARD_ROWS_SQL, BILLBOARD_SUMMARY_SQL

    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    inventory = connection.execute_read(BILLBOARD_SUMMARY_SQL)
    charts, samples = [], []
    pages = {}
    publisher_block = ''
    for summary in inventory:
        name = summary['chart_name']
        item = {'chart': name, 'count': 0, 'state': 'INCOMPLETE VERIFICATION',
                'records': [], 'confirmed_missing': [], 'summary_30_days': summary}
        charts.append(item)
        encoded = name.encode('utf-8').hex()
        try:
            rows = connection.execute_read(BILLBOARD_ROWS_SQL.format(chart=encoded))
        except (RuntimeError, OSError, ValueError) as exc:
            item['error'] = 'Latest issue read unavailable: ' + str(exc)
            continue
        item['count'] = len(rows)
        if not rows or len(rows) >= 1001:
            item['error'] = 'Latest issue missing or exceeds bounded edition read'
            continue
        scopes = defaultdict(list)
        chosen = ranked_rows(rows, sample) if sample != 'both' else rows
        for row in chosen:
            scopes[(row['date'], row['reference_url'])].append(row)
        edition_ranks = {int(row['this_week']) for row in rows if str(row['this_week']).isdigit()}
        missing_ranks = set()
        for (edition, reference), group in scopes.items():
            archive, page, problem = None, None, ''
            try:
                archive = edition_url(reference, edition)
                if publisher_block:
                    raise ValueError(publisher_block)
                page = fetch_publisher(reference, name, edition, directory)
                pages[reference] = page
            except requests.HTTPError as exc:
                problem = str(exc)
                if exc.response is not None and exc.response.status_code in (403, 429):
                    publisher_block = f'Billboard returned HTTP {exc.response.status_code}; further requests deferred'
            except (ValueError, requests.RequestException) as exc:
                problem = str(exc)
            if page:
                published = {int(e['this_week']['value']): e for e in page['entries']}
                if (page.get('complete_captured_listing') and published and edition_ranks
                        and max(published) >= max(edition_ranks)
                        and sorted(published) == list(range(1, max(published) + 1))):
                    for rank in sorted(set(published) - edition_ranks - missing_ranks):
                        item['confirmed_missing'].append({'edition': edition, 'rank': rank,
                            'title': (published[rank].get('album_title') or published[rank]['artist_title'])['value'], 'source': archive})
                        missing_ranks.add(rank)
            for index, row in enumerate(group):
                first, last = index < 5, index >= len(group) - 5
                if sample == 'both' and not (first or last):
                    continue
                db = row if sample != 'both' else dict(row, sample='first/last' if first and last else 'first' if first else 'last')
                notes, conflict = populate_history(db)
                samples.append(db)
                record = validate_record(db, page, problem)
                for field, note in notes.items():
                    cell = record['fields'][field]
                    cell['note'] = ' '.join(filter(None, (cell['note'], note)))
                if conflict and record['fields']['weeks_on_chart']['status'] == 'correct':
                    record['fields']['weeks_on_chart']['status'] = 'unverified'
                for field in ('album_title', 'artist_title'):
                    if not db.get(field):
                        record['fields'][field].update(status='unverified',
                            note='Database identity lookup yielded no unique populated value')
                item['records'].append(record)
        if item['confirmed_missing'] or any(
                cell['status'] == 'incorrect' for record in item['records'] for cell in record['fields'].values()):
            item['state'] = 'MISMATCHES FOUND'
    (directory / 'database_samples.json').write_text(json.dumps(samples, ensure_ascii=False, indent=2))
    return {'charts': charts, 'publisher_pages': pages, 'sample_mode': sample, 'summary_window': 'created_at >= CURDATE() - INTERVAL 30 DAY',
            'edition_selection': 'Latest stored week_end_date in the 30-day inventory; all stored ranks in that edition',
            'freshness_scope': 'Comparing a stored edition with its publisher archive leaves newer editions and load timeliness unverified.'}
