"""Ranked USA singles checks against the configured Top Charts publisher."""
from pathlib import Path
import json
import requests

import validate_charts as validator
from chart_sampling import ranked_rows
from dashboard.screen_connection import usa_singles_sql

CHART = 'USA Singles Top 40'
URL = 'https://www.top-charts.com/songs/all-genres/united-states/total'


def monitor(connection, directory, day, *, sample='edges'):
    directory = Path(directory)
    raw = connection.execute_read(usa_singles_sql(day))
    rows = ranked_rows(raw, sample)
    (directory / 'database_samples.json').write_text(json.dumps(rows, ensure_ascii=False, indent=2))
    records, pages = [], {}
    state = 'NO RECORDS FOR VALIDATION DATE'
    if rows:
        targets = [dict(row, album_title=row.get('song_title')) for row in rows]
        try:
            page = validator.fetch_page(URL, targets, directory / 'evidence')
        except (requests.RequestException, RuntimeError, ValueError) as exc:
            page = {'entries': [], 'error': validator.redact(str(exc))}
        pages[URL] = page
        for db, target in zip(rows, targets):
            result = (validator.validate_record(target, error=page['error']) if page.get('error')
                      else validator.validate_record(target, page))
            result['source']['publisher_url'] = URL
            result['fields']['song_title'] = result['fields'].pop('album_title')
            result['database'] = db
            records.append(result)
        for entry in pages[URL]['entries']:
            if 'album_title' in entry:
                entry['song_title'] = entry.pop('album_title')
        statuses = {field['status'] for record in records for field in record['fields'].values()}
        state = 'MISMATCHES FOUND' if 'incorrect' in statuses else 'INCOMPLETE VERIFICATION' if 'unverified' in statuses else 'ALL FIELDS MATCH'
    return {'charts': [{'chart': CHART, 'count': len(raw), 'records': records, 'state': state}],
            'publisher_pages': pages, 'sample_mode': sample, 'sql': usa_singles_sql(day)}
