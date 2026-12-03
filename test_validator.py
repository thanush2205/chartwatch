import json
from datetime import date, datetime
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import validate_charts as v


class ValidatorTests(unittest.TestCase):
    def test_sql_is_read_only_and_rank_ties_are_numeric(self):
        sql = v.build_sql(date(2026, 10, 21), ['Spain', 'Ireland 2'])
        self.assertIn('SET SESSION TRANSACTION READ ONLY', sql)
        self.assertIn("modified_at >= '2026-10-21' AND modified_at < '2026-10-22'", sql)
        self.assertIn('CAST(this_week AS UNSIGNED) ASC', sql)
        self.assertIn('CAST(this_week AS UNSIGNED) DESC', sql)
        self.assertEqual(sql.count('LIMIT 5'), 4)
        self.assertIn('HEX(CAST(this_week AS CHAR CHARACTER SET utf8mb4))', sql)

    def test_hex_database_transport_preserves_unicode_and_numbers(self):
        values = {f: '' for f in v.DB_FIELDS}
        values.update(chart='Spain ', album_title='ARDE BOGOTÁ\tTitle\nNext', this_week='100')
        output = 'COUNT\t537061696e\t100\t323032362d31302d3231\t323032362d31302d3231\n'
        output += '\t'.join(['ROW', 'last'] + [values[f].encode().hex() for f in v.DB_FIELDS])
        counts, rows = v.parse_database_output(output)
        self.assertEqual(counts['Spain']['count'], 100)
        self.assertEqual(rows[0]['this_week'], '100')
        self.assertEqual(rows[0]['album_title'], values['album_title'])

    def test_missing_is_not_a_pass_and_reentry_blank_is_incorrect(self):
        db = {'this_week': '100', 'position_trend': '', 'date': '2026-10-15'}
        page = {'entries': [{'this_week': v.fact('100', 'rank 100'),
                  'date': v.fact('2026-10-15','issue date'), 'position_trend': v.fact('ENTRY_AGAIN', 'title="ENTRY_AGAIN"')}],
                'evidence_file': 'evidence/fixture.json', 'backend': 'test', 'fetched_at': 'now'}
        result = v.validate_record(db, page)
        self.assertEqual(result['fields']['position_trend']['status'], 'incorrect')
        self.assertEqual(result['fields']['last_week']['status'], 'unverified')

    def test_wrong_title_stays_detectable(self):
        db = {'date':'2026-10-15','this_week': '2', 'album_title': 'Wrong title'}
        page = {'entries': [{'date': v.fact('2026-10-15','issue date'),'this_week': v.fact('2', 'rank 2'),
                            'album_title': v.fact('Actual title', 'Actual title')}],
                'evidence_file': '', 'backend': 'test', 'fetched_at': 'now'}
        self.assertEqual(v.validate_record(db, page)['fields']['album_title']['status'], 'incorrect')

    def test_rank_movement_does_not_compare_unrelated_albums(self):
        db={'date':'2026-10-15','this_week':'3','album_title':'Songs in the Key of Life','artist_title':'Stevie Wonder'}
        entries=[{'date':v.fact(db['date'],'issue date'),'this_week':v.fact(rank,'rank '+rank),'album_title':v.fact(title,title),
                  'artist_title':v.fact(artist,artist)} for rank,title,artist in
                 [('3','Megadeth','Megadeth'),('17','Songs in the Key of Life','Stevie Wonder')]]
        page={'entries':entries,'evidence_file':'fixture','backend':'fixture','fetched_at':'now'}
        result=v.validate_record(db,page)
        self.assertEqual(result['fields']['album_title']['status'],'correct')
        self.assertEqual(result['fields']['artist_title']['status'],'correct')
        self.assertEqual(result['fields']['this_week']['status'],'incorrect')
        self.assertEqual(result['fields']['this_week']['website'],'17')
        self.assertIn('snapshot differs',result['matching_note'])

    def test_identity_matching_does_not_hide_wrong_titles_or_duplicate_entries(self):
        db={'date':'2026-10-15','this_week':'3','album_title':'Wrong title','artist_title':'Stevie Wonder'}
        entry={'date':v.fact(db['date'],'issue date'),'this_week':v.fact('3','3'),'album_title':v.fact('Actual title','Actual title'),
               'artist_title':v.fact('Stevie Wonder','Stevie Wonder')}
        page={'entries':[entry],'evidence_file':'fixture','backend':'fixture','fetched_at':'now'}
        self.assertEqual(v.validate_record(db,page)['fields']['album_title']['status'],'incorrect')
        db['album_title']='Actual title'
        page['entries']=[entry,entry.copy()]
        self.assertEqual(v.validate_record(db,page)['fields']['album_title']['status'],'unverified')

    def test_moved_identity_from_other_period_is_not_a_pass(self):
        db={'this_week':'3','album_title':'Album','artist_title':'Artist','date':'2026-10-22'}
        entry={key:v.fact(value,value) for key,value in
               [('this_week','17'),('album_title','Album'),('artist_title','Artist'),('date','2026-10-29')]}
        page={'entries':[entry],'evidence_file':'fixture','backend':'fixture','fetched_at':'now'}
        result=v.validate_record(db,page)
        self.assertEqual(result['fields']['date']['status'],'unverified')
        self.assertEqual(result['fields']['album_title']['status'],'unverified')
        self.assertEqual(result['fields']['this_week']['status'],'unverified')

    def test_different_period_does_not_produce_false_album_mismatches(self):
        db = {'this_week': '1', 'date': '2026-10-08', 'album_title': 'Old album'}
        page = {'entries': [{'this_week': v.fact('1', 'rank 1'),
            'date': v.fact('2026-10-15', '09/10 a 15/10'), 'album_title': v.fact('New album', 'New album')}],
            'evidence_file': '', 'backend': 'test', 'fetched_at': 'now'}
        result = v.validate_record(db, page)
        self.assertEqual(result['fields']['date']['status'], 'unverified')
        self.assertEqual(result['fields']['album_title']['status'], 'unverified')

    def test_ambiguous_rank_is_unverified(self):
        entries = [{'this_week': v.fact('1', 'rank 1')}] * 2
        selected, reason = v.select_entry({'this_week': '1'}, entries)
        self.assertIsNone(selected)
        self.assertIn('ambiguous', reason)

    def test_undated_publisher_keeps_observed_rank_without_a_verdict(self):
        db = {'this_week': '1', 'date': '2026-11-24'}
        page = {'entries': [{'this_week': v.fact('1', '<td>1</td>')}],
                'backend': 'fixture', 'evidence_file': 'fixture.json', 'fetched_at': 'now'}
        result = v.validate_record(db, page)
        self.assertEqual(result['edition_status'], 'unknown')
        self.assertEqual(result['fields']['this_week']['website'], '1')
        self.assertEqual(result['fields']['this_week']['status'], 'unverified')

    def test_no_paid_extraction_backend(self):
        import inspect
        import source_fetcher
        source = inspect.getsource(v) + inspect.getsource(source_fetcher)
        self.assertNotIn('FIRECRAWL_API_KEY', source)
        self.assertNotIn('api.firecrawl.dev', source)

    def test_spain_fixture(self):
        fixture = Path(__file__).parent / 'tests/fixtures/spain.html'
        if not fixture.is_file():
            self.skipTest('Publisher HTML capture is not bundled')
        entries = v.parse_spain(fixture.read_text(), 'https://www.elportaldemusica.es/lists/top-100-albums/2026/42')
        self.assertTrue(all('last_week' not in row for row in entries))
        stay = next(row for row in entries if row['position_trend']['value'] == 'STAY')
        db = {key: field['value'] for key, field in stay.items()}
        db['last_week'] = ''
        page = dict(entries=entries, evidence_file='', backend='fixture', fetched_at='')
        fields = v.validate_record(db, page)['fields']
        self.assertEqual(fields['last_week']['status'], 'unverified')
        self.assertEqual(fields['position_trend']['status'], 'correct')
        self.assertEqual(len(entries), 100)
        self.assertEqual(entries[0]['album_title']['value'], 'SORDO DE UN PIE')
        self.assertEqual(entries[0]['position_trend']['value'], 'ENTRY')
        self.assertEqual(entries[0]['date']['value'], '2026-10-15')
        self.assertEqual(entries[-1]['this_week']['value'], '100')
        self.assertEqual(entries[-1]['position_trend']['value'], 'ENTRY_AGAIN')
        self.assertIn('9e113d3ba6bfa25b265942af00066661.jpg', entries[-1]['cover_img']['value'])

    def test_kworb_does_not_invent_last_week_from_daily_change(self):
        fixture = Path(__file__).parent / 'tests/fixtures/kworb.html'
        if not fixture.is_file():
            self.skipTest('Publisher HTML capture is not bundled')
        entries = v.parse_kworb(fixture.read_text(), 'https://kworb.net/charts/apple_a/bg.html')
        self.assertEqual(entries[0]['chart']['value'], 'Bulgaria')
        self.assertEqual(entries[0]['artist_title']['value'], 'MONA')
        self.assertEqual(entries[1]['position_trend']['value'], 'up')
        for field in ('date', 'last_week', 'peak_position', 'weeks_on_chart', 'cover_img'):
            self.assertNotIn(field, entries[1])

    def test_html_report_escapes_source_content(self):
        db = {'sample': 'first', 'this_week': '1', 'album_title': '<script>bad()</script>',
              'artist_title': 'Artist', 'reference_url': 'javascript:bad()'}
        report = {'date': '2026-10-21', 'charts': [{'chart': 'Spain', 'state': 'CHECKED',
                  'count': 1, 'records': [v.validate_record(db, error='Source unavailable')]}]}
        with tempfile.TemporaryDirectory() as root:
            v.write_report(report, Path(root))
            document = (Path(root) / 'report.html').read_text()
            self.assertNotIn('<script>bad()', document)
            self.assertNotIn('href="javascript:', document)
            self.assertEqual(json.loads((Path(root) / 'report.json').read_text())['date'], '2026-10-21')

    def test_normalization_preserves_accents_and_url_case(self):
        self.assertTrue(v.compare('album_title', '  SORDO  DE UN PIE ', 'sordo de un pie'))
        self.assertFalse(v.compare('artist_title', 'BOGOTA', 'BOGOTÁ'))
        self.assertFalse(v.compare('cover_img', 'https://example.com/A.jpg', 'https://example.com/a.jpg'))
        self.assertTrue(v.compare('position_trend', 'NE', 'ENTRY'))
        self.assertFalse(v.compare('chart', 'Ireland 2', 'Ireland'))
        self.assertTrue(v.compare('chart', 'Ireland 2', 'Ireland Compilations'))

    def test_explicit_absent_weekly_rank_is_not_unknown_or_numeric_zero(self):
        self.assertTrue(v.compare('last_week','-',''))
        self.assertTrue(v.compare('last_week','NEW',''))
        self.assertFalse(v.compare('last_week','0',''))
        self.assertFalse(v.compare('last_week','2',''))
        db={'this_week':'1','last_week':''}
        page={'entries':[{'this_week':v.fact('1','rank')}],'evidence_file':'','backend':'fixture','fetched_at':'now'}
        self.assertEqual(v.validate_record(db,page)['fields']['last_week']['status'],'unverified')

    def test_scheduled_gate_runs_once_at_ten_in_india(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch('sys.argv', ['validator', '--scheduled', '--output', directory]), \
                    patch.object(v, 'datetime') as clock, patch.object(v, 'run', return_value=0) as run:
                clock.now.return_value = datetime(2026, 10, 22, 9, 59, tzinfo=v.IST)
                self.assertEqual(v.main(), 0)
                run.assert_not_called()
                clock.now.return_value = datetime(2026, 10, 22, 10, 0, tzinfo=v.IST)
                self.assertEqual(v.main(), 0)
                self.assertEqual(v.main(), 0)
                run.assert_called_once_with(date(2026, 10, 22), v.CHARTS, Path(directory), None)
                clock.now.assert_called_with(v.IST)


if __name__ == '__main__':
    unittest.main()
