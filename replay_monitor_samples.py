"""Run the reference field comparison locally on previously captured monitoring evidence."""
import argparse
from collections import Counter, defaultdict
import csv
from datetime import datetime
import hashlib
import json
from pathlib import Path

import source_fetcher
import validate_charts as validator


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('samples', type=Path)
    parser.add_argument('catalog', type=Path, help='Prior report identifying the URL saved for each chart')
    parser.add_argument('pages', type=Path, help='Directory containing publisher HTML by chart name')
    parser.add_argument('--date', required=True, type=validator.date.fromisoformat)
    args = parser.parse_args()
    with args.catalog.open(newline='') as f:
        catalog = {r['chart']: r for r in csv.DictReader(f)}
    groups = defaultdict(list)
    for line in args.samples.read_text().splitlines():
        if line.strip():
            sample = json.loads(line)
            if sample['chart'] not in validator.CHARTS or not sample['capture'].startswith(args.date.isoformat()+' '):
                raise ValueError('Unexpected chart or capture date')
            groups[sample['chart']].append(sample)
    out = validator.BASE / 'reports' / (args.date.isoformat()+'_saved_'+datetime.now().strftime('%H%M%S_%f'))
    evidence = out / 'evidence'
    evidence.mkdir(parents=True)
    report = dict(date=args.date.isoformat(), recheck={'fresh_websites': False}, charts=[],
                  started_at=datetime.now(validator.IST).isoformat(), coverage='Saved monitoring samples; per-source modification-time boundaries')
    for chart, samples in sorted(groups.items()):
        source = catalog[chart]['source_url']
        html = args.pages / (chart+'.html')
        page, error = None, 'Publisher HTML was not captured for this URL'
        if html.is_file():
            raw = html.read_text()
            name = hashlib.sha256(source.encode()).hexdigest()[:16]+'.json'
            metadata = dict(requested_url=source, effective_url=source, html=raw, backend='saved-html',
                            fetched_at=datetime.fromtimestamp(html.stat().st_mtime, validator.IST).isoformat(),
                            time_basis='Saved HTML file timestamp')
            (evidence/name).write_text(json.dumps(metadata, ensure_ascii=False))
            try:
                page = dict(entries=source_fetcher.parse(raw, source, validator.parse_spain, validator.parse_kworb),
                            evidence_file='evidence/'+name,backend=metadata['backend'],fetched_at=metadata['fetched_at'])
            except ValueError as exc:
                error = str(exc)
        records = []
        for s in samples:
            db = dict(chart=chart, date=s['date'], album_title=s['album'], artist_title=s['artist'],
                      this_week=s['rank'], reference_url=s['url'], modified_at=s['modified_at'],sample=s['end'])
            result = validator.validate_record(db, page if s['url']==source else None, error)
            records.append(result)
        totals = Counter(cell['status'] for r in records for cell in r['fields'].values())
        state = 'MISMATCHES FOUND' if totals['incorrect'] else 'INCOMPLETE VERIFICATION' if totals['unverified'] else 'ALL FIELDS MATCH'
        report['charts'].append(dict(chart=chart,state=state,records=records))
    report['finished_at'] = datetime.now(validator.IST).isoformat()
    validator.write_report(report, out)
    print(out / 'report.html')


if __name__ == '__main__':
    main()
