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
        with TemporaryDirectory() as temp, patch.object(monitor.requests, 'get', side_effect=[
                response({'artists': {'artist': [artist], '@attr': {'page': '1'}}}),
                response({'tracks': {'track': [track], '@attr': {'page': '1'}}})]) as get:
            with patch.dict(os.environ, LASTFM_API_KEY=self.key):
                report = monitor.monitor(db, temp, self.day)
            for call, method in zip(get.call_args_list, monitor.METHODS.values()):
                self.assertEqual(call.args, (monitor.API,))
                self.assertEqual(call.kwargs['params']['method'], method)
                self.assertEqual(call.kwargs['params']['limit'], 100)
                self.assertNotIn('country', call.kwargs['params'])
                self.assertFalse(call.kwargs['allow_redirects'])
                self.assertEqual(call.kwargs['params']['api_key'], self.key)
            artists, tracks = report['charts']
            artist_record, = artists['records']
            track_record, = tracks['records']
            self.assertEqual(artist_record['fields']['rank']['current_comparison'], 'different')
            self.assertEqual(artist_record['fields']['region']['current_comparison'], 'unavailable')
            self.assertEqual(track_record['fields']['song_sk']['current_comparison'], 'matched')
            self.assertEqual(track_record['fields']['rank']['current_comparison'], 'matched')
            self.assertEqual(track_record['fields']['song_title']['current_comparison'], 'unavailable')
            for record in (artist_record, track_record):
                artifact = record['source']['evidence_file']
                self.assertRegex(artifact, r'^evidence/[a-f0-9]{16}\.json$')
                self.assertTrue((Path(temp) / artifact).is_file())
                self.assertEqual(record['edition_status'], 'unknown')
                self.assertEqual(record['fields']['rank']['status'], 'unverified')
            self.assertEqual(len(report['publisher_pages'][monitor.REFERENCE]['entries']), 2)
            for file in Path(temp).rglob('*.json'):
                self.assertNotIn(self.key, file.read_text())
            self.assertNotIn(self.key, json.dumps(report))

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
