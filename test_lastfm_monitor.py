import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, Mock, patch

import requests

import lastfm_monitor as monitor


def response(data, status=200):
    result = MagicMock()
    result.__enter__.return_value = result
    result.status_code = status
    result.iter_content.return_value = [json.dumps(data).encode()]
    return result


class LastfmTests(unittest.TestCase):
    key = 'synthetic-key-only'
    day = '2026-11-30'

    def test_current_rank_uses_independent_identity_and_preserves_scope(self):
        db = Mock()
        db.execute_read.side_effect = [[{
            'chart': 'Top Artists', 'rank': '2', 'region': 'United States', 'week': '2026-11-22',
            'artist_sk': 'Justin+Bieber', 'artist_title': 'Justin Bieber'}], [{
            'chart': 'Top Tracks', 'rank': '1', 'region': 'United States', 'artist_title': None,
            'artist_sk': 'AD%C3%89LA', 'song_sk': 'AD%C3%89LA/_/Nicole+Kidman', 'song_title': None}]]
        artist = {'name': 'Justin Bieber', 'url': 'https://www.last.fm/music/Justin%20Bieber'}
        track = {'name': 'Nicole Kidman', 'artist': {'name': 'ADÉLA'},
                 'url': 'https://www.last.fm/music/ADÉLA/_/Nicole%20Kidman'}
        responses = {'chart.gettopartists': {'artists': {'artist': [artist], '@attr': {'page': '1'}}},
                     'chart.gettoptracks': {'tracks': {'track': [track], '@attr': {'page': '1'}}}}

        def reply(url, **kwargs):
            return response(responses[kwargs['params']['method']])

        with TemporaryDirectory() as temp, patch.object(monitor.requests, 'get', side_effect=reply) as get:
            with patch.dict(os.environ, LASTFM_API_KEY=self.key):
                report = monitor.monitor(db, temp, self.day)
            self.assertCountEqual([c.kwargs['params']['method'] for c in get.call_args_list], responses.keys())
            for call in get.call_args_list:
                self.assertEqual(call.args, (monitor.API,))
                self.assertEqual(call.kwargs['params']['limit'], 100)
                self.assertNotIn('country', call.kwargs['params'])
                self.assertFalse(call.kwargs['allow_redirects'])
                self.assertEqual(call.kwargs['params']['api_key'], self.key)
            artists, tracks = report['charts']
            artist_record, = artists['records']
            track_record, = tracks['records']
            self.assertEqual(artist_record['fields']['rank']['current_comparison'], 'unavailable')
            self.assertEqual(artist_record['fields']['region']['current_comparison'], 'unavailable')
            self.assertEqual(track_record['fields']['song_sk']['current_comparison'], 'matched')
            self.assertEqual(track_record['fields']['rank']['current_comparison'], 'matched')
            self.assertEqual(track_record['fields']['song_title']['current_comparison'], 'unavailable')
            for record in (artist_record, track_record):
                artifact = record['source']['evidence_file']
                self.assertRegex(artifact, r'^evidence/[a-f0-9]{16}\.json$')
                self.assertTrue((Path(temp) / artifact).is_file())
                self.assertEqual(record['edition_status'], 'unknown')
            self.assertEqual(track_record['fields']['week']['status'], 'unverified')
            self.assertEqual(artist_record['fields']['rank']['status'], 'unverified')
            self.assertEqual(track_record['fields']['rank']['status'], 'correct')
            self.assertEqual(len(report['publisher_pages'][monitor.REFERENCE]['entries']), 2)
            for file in Path(temp).rglob('*.json'):
                self.assertNotIn(self.key, file.read_text())
            self.assertNotIn(self.key, json.dumps(report))

    def test_crawl_start_is_mirrored_independently_of_site_period(self):
        for chart in monitor.METHODS:
            for value in ('2026-12-14 10:20:32', '2026-12-14 11:05:18', '2026-12-14 12:10:03', None, ''):
                with self.subTest(chart=chart, value=value):
                    row = monitor.compare_row(chart, {'week': value}, {'entries': [], 'period': '4 Dec – 10 Dec'})
                    cell = row['fields']['week']
                    self.assertEqual(cell['website'], value or None)
                    self.assertEqual(cell['current_comparison'], 'matched' if value else 'unavailable')
                    self.assertEqual(cell['status'], 'correct' if value else 'unverified')
                    self.assertEqual(cell['comparison_basis'], 'database_crawl_start')

    def test_public_artist_chart_by_identity_and_coverage(self):
        text = 'Top artists, 4 Dec – 10 Dec' + ''.join(
            f'\n{i}\tArtist {i}\t/music/Artist+{i}' for i in range(1, 101))
        raw = {'artist_title': 'Artist 3', 'artist_sk': 'Artist%203', 'rank': '6',
               'chart': 'Top Artists', 'week': '2026-12-14', 'region': 'United States'}
        page = monitor.artist_capture(text)
        page['fetched_at'] = '2026-12-14T11:00:00+00:00'
        old = monitor.compare_row('Top Artists', dict(raw, week='2017-09-23 19:10:05'), page)
        self.assertEqual(old['fields']['rank']['status'], 'unverified')
        self.assertEqual(old['fields']['rank']['website'], '3')
        result = monitor.compare_row('Top Artists', raw, page)
        fields = result['fields']
        self.assertEqual(fields['rank']['website'], '3')
        self.assertEqual(fields['rank']['status'], 'incorrect')
        self.assertEqual(fields['artist_sk']['status'], 'correct')
        self.assertEqual(fields['region']['status'], 'unverified')
        self.assertEqual(fields['week']['website'], raw['week'])
        self.assertEqual(fields['week']['status'], 'correct')
        for invalid in (text.rsplit('\n', 1)[0], text.replace('/music/Artist+2\n', '/music/Artist+1\n'),
                        text.replace('/music/', 'https://example.org/'), text.replace('Top artists', 'Trending artists')):
            with self.assertRaises(ValueError):
                monitor.artist_capture(invalid)

    def test_saved_capture_fallback_has_time_and_day_boundaries(self):
        text = 'Top artists, 4 Dec – 10 Dec' + ''.join(
            f'\n{i}\tArtist {i}\t/music/Artist+{i}' for i in range(1, 101))
        raw = {'artist_title': 'Artist 1', 'artist_sk': 'Artist+1', 'rank': '1', 'chart': 'Top Artists'}
        db = Mock()
        db.execute_read.side_effect = [[raw], [], [raw], []]
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            report = monitor.monitor(db, root / 'original', self.day, api_key='')
            report.update(date=self.day, origin='LASTFM_NEW', started_at='2026-11-30T10:00:00+05:30')
            target = root / '2026-11-30_lastfm_check'
            monitor.recheck_artists(report, text, target)
            again = monitor.monitor(db, root / 'next', self.day, api_key='')
            self.assertEqual(again['charts'][0]['current_field_counts']['matched'], 4)
            self.assertEqual(len(again['publisher_pages'][monitor.ARTISTS_URL]['entries']), 100)
            self.assertIsNone(monitor.recent_artist_capture(root, '2026-12-01'))
            capture = next((target / 'evidence').glob('*.json'))
            data = json.loads(capture.read_text())
            data['fetched_at'] = '2000-01-01T00:00:00+00:00'
            capture.write_text(json.dumps(data))
            self.assertIsNone(monitor.recent_artist_capture(root, self.day))

    def test_wrong_country_cannot_verify_rank(self):
        data = {'tracks': {'track': [{'name': 'Example'}], '@attr': {'country': 'Spain'}}}
        with patch.object(monitor.requests, 'get', return_value=response(data)):
            with self.assertRaisesRegex(ValueError, 'regional'):
                monitor.fetch_chart('Top Tracks', self.key)

    def test_no_records_still_check_publisher(self):
        db = Mock()
        db.execute_read.return_value = []
        with TemporaryDirectory() as directory, patch.object(monitor, 'fetch_chart', return_value={'entries': [], 'publisher_url': monitor.REFERENCE}) as fetch:
            report = monitor.monitor(db, directory, self.day)
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual([c['count'] for c in report['charts']], [0, 0])

    def test_no_key_keeps_database_results(self):
        db = Mock()
        db.execute_read.side_effect = [[{'rank': 1, 'region': 'United States'}], []]
        with TemporaryDirectory() as d, patch.dict(os.environ, {}, clear=True), patch.object(monitor.requests, 'get') as get:
            chart = monitor.monitor(db, d, self.day)['charts'][0]
        get.assert_not_called()
        self.assertIn('key unavailable', chart['error'])
        self.assertEqual(len(chart['records']), 1)

    def test_no_echo_of_credential_in_errors(self):
        outcomes = [requests.ConnectionError('request at ?api_key=' + self.key),
                    response({'error': 10, 'message': self.key}),
                    response({'artists': {'artist': [{'name': self.key}], '@attr': {'page': '1'}}}),
                    response({}, 429), response({}, 302)]
        for i, outcome in enumerate(outcomes):
            with self.subTest(outcome=i):
                get = Mock(side_effect=outcome) if isinstance(outcome, Exception) else Mock(return_value=outcome)
                with patch.object(monitor.requests, 'get', get), self.assertRaises(ValueError) as raised:
                    monitor.fetch_chart('Top Artists', self.key)
                self.assertNotIn(self.key, str(raised.exception))

    def test_rank_selected_row_is_not_independent_rank_evidence(self):
        page = {'entries': [{'this_week': {'value': '1'},
                             'artist_title': {'value': 'Other artist'}}]}
        row = monitor.compare_row('Top Artists', {'rank': '1', 'artist_title': 'Stored artist'}, page)
        self.assertEqual(row['fields']['rank']['current_comparison'], 'unavailable')
        self.assertEqual(row['fields']['artist_title']['current_comparison'], 'unavailable')


if __name__ == '__main__':
    unittest.main()

class TrackWebsiteTests(unittest.TestCase):
    text = 'Trending tracks, 4 Dec – 10 Dec' + ''.join(
        f'\n{i}\tArtist\tTrack {i}\t/music/Artist/_/Track+{i}' for i in range(1, 51))

    def test_track_import_and_reuse(self):
        rows = [{'chart':'Top Tracks', 'rank':'5', 'artist_title':'Artist', 'artist_sk':'Artist',
                 'song_sk':'Artist/_/Track%202', 'song_title':None}]
        db = Mock()
        db.execute_read.return_value = rows
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            day = '2026-12-14'
            report = monitor.monitor(db, root/'source', day, api_key='', selection='Top Tracks')
            report.update(origin='LASTFM_NEW', date=day, started_at=day)
            monitor.recheck_chart(report, self.text, root/'2026_lastfm_import', 'Top Tracks')
            with patch.object(monitor, 'fetch_chart', side_effect=AssertionError):
                again = monitor.monitor(db, root/'again', day, api_key='', selection='Top Tracks')
            fields = again['charts'][0]['records'][0]['fields']
            self.assertEqual(fields['chart']['website'], 'Trending Tracks')
            self.assertEqual(fields['song_title']['website'], 'Track 2')
            self.assertEqual(fields['song_title']['status'], 'unverified')
            self.assertEqual(fields['rank']['status'], 'incorrect')
            self.assertEqual(fields['song_sk']['status'], 'correct')
            self.assertIsNone(monitor.recent_capture(root, '2026-12-15', 'Top Tracks'))
            self.assertIsNone(monitor.recent_capture(root, day, 'Top Artists'))

    def test_invalid_track_imports(self):
        for bad in [self.text.rsplit('\n', 1)[0], self.text.replace('/music/', 'https://wrong.example/'),
                    self.text.replace('Track+1\n', 'Track+2\n'), self.text.replace('/_/', '/'),
                    self.text.replace('Trending tracks', 'Trending artists'), self.text.replace('/_/', '/_/?')]:
            with self.assertRaises(ValueError):
                monitor.track_capture(bad)
