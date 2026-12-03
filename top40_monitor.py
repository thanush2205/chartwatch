"""One-row USA singles checks against the configured Top Charts publisher."""
from pathlib import Path
import json
import requests

import validate_charts as validator
from dashboard.screen_connection import usa_singles_sql

CHART = 'USA Singles Top 40'
URL = 'https://www.top-charts.com/songs/all-genres/united-states/total'


def monitor(connection, directory, day):
    directory = Path(directory)
    rows = connection.execute_read(usa_singles_sql(day))
    (directory / 'database_samples.json').write_text(json.dumps(rows, ensure_ascii=False, indent=2))
    records, pages = [], {}
    state = 'NO RECORDS FOR VALIDATION DATE'
    if rows:
        db = rows[0]
        # The shared comparison engine calls the title slot album_title.
        sample = dict(db, album_title=db.get('song_title'))
        try:
            page = validator.fetch_page(URL, [sample], directory / 'evidence')
            pages[URL] = page
            result = validator.validate_record(sample, page)
        except (requests.RequestException, RuntimeError, ValueError) as exc:
            reason = validator.redact(str(exc))
            pages[URL] = {'entries': [], 'error': reason}
            result = validator.validate_record(sample, error=reason)
        for entry in pages[URL]['entries']:
            if 'album_title' in entry:
                entry['song_title'] = entry.pop('album_title')
        result['source']['publisher_url'] = URL
        result['fields']['song_title'] = result['fields'].pop('album_title')
        result['database'] = dict(db, sample='one row')
        records.append(result)
        statuses = {field['status'] for field in result['fields'].values()}
        state = 'MISMATCHES FOUND' if 'incorrect' in statuses else 'INCOMPLETE VERIFICATION' if 'unverified' in statuses else 'ALL FIELDS MATCH'
    return {'charts': [{'chart': CHART, 'count': len(rows), 'records': records, 'state': state}],
            'publisher_pages': pages, 'sample_mode': 'one row', 'sql': usa_singles_sql(day)}
