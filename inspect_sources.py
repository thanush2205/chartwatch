"""Developer helper: capture public source HTML for parser verification."""
import concurrent.futures
import hashlib
import json
from pathlib import Path
import requests

ROOT = Path(__file__).resolve().parent
OUT = ROOT / 'reports' / 'source-check'
OUT.mkdir(parents=True, exist_ok=True)
def fetch(pair):
    chart, url = pair
    name = hashlib.sha256(url.encode()).hexdigest()[:16]
    try:
        r = requests.get(url, timeout=35, headers={'User-Agent': 'Mozilla/5.0 MusicChartValidator/2.0'})
        if r.encoding in (None, 'ISO-8859-1'):
            r.encoding = r.apparent_encoding
        (OUT / (name + '.html')).write_text(r.text, encoding='utf-8')
        return {'chart': chart, 'url': url, 'effective_url': r.url, 'status': r.status_code,
                'file': name + '.html', 'bytes': len(r.content)}
    except Exception as exc:
        return {'chart': chart, 'url': url, 'error': type(exc).__name__ + ': ' + str(exc)}
with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
    result = list(pool.map(fetch, json.loads((ROOT / 'sources.json').read_text()).items()))
(OUT / 'index.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
for row in result:
    print(row['chart'], row.get('status', 'ERROR'), row.get('bytes', ''), row.get('error', ''))
