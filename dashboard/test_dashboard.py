import json
import io
import zipfile
from pathlib import Path
import sys
import threading
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent))
import server


class TemplateTests(unittest.TestCase):
    def setUp(self):
        self.catalog = server.read_catalog()

    def test_all_templates_are_from_column_c(self):
        self.assertGreater(len(self.catalog['charts']), 0)
        self.assertEqual([c['sheet_row'] for c in self.catalog['charts']], sorted(c['sheet_row'] for c in self.catalog['charts']))
        for item in self.catalog['charts']:
            with self.subTest(chart=item['name']):
                self.assertEqual(server.parse_template(item['query'])['chart'].strip(), item['name'])

    def test_selected_date_replaces_only_where_date(self):
        item = self.catalog['charts'][0]
        sql, params, preview = server.query_spec(item, '2026-11-09', 'first')
        self.assertEqual(params, ('2026-11-09%', 'Spain '))
        self.assertNotIn('2026-11-02', preview)
        self.assertIn("modified_at LIKE '2026-11-09%'", preview)
        self.assertIn("chart = 'Spain '", preview)
        self.assertNotIn('\\G', sql)

    def test_record_selection_changes_order_and_keeps_limit(self):
        sql, params, preview = server.query_spec(self.catalog['charts'][1], '2026-11-02', 'last')
        self.assertTrue(sql.endswith('ORDER BY modified_at DESC, this_week DESC, date DESC, album_title DESC LIMIT 5'))
        self.assertEqual(params, ('2026-11-02%', 'Sweden'))
        self.assertIn('DESC', preview)

    def test_all_records_keeps_date_and_chart_without_limit(self):
        item = self.catalog['charts'][0]
        self.assertEqual(server.selection('2026-11-20', 'Spain', 'all'), [item])
        sql, params, preview = server.query_spec(item, '2026-11-20', 'all')
        self.assertEqual(params, ('2026-11-20%', 'Spain '))
        self.assertTrue(sql.endswith('ORDER BY modified_at ASC'))
        self.assertNotIn('LIMIT', sql)
        self.assertIn("modified_at LIKE '2026-11-20%'", preview)
        self.assertIn("chart = 'Spain '", preview)
        self.assertNotIn('LIMIT', preview)
        from screen_connection import validate_read_query
        self.assertEqual(validate_read_query(preview), ' '.join(preview.split()).rstrip(';'))
        with self.assertRaises(ValueError):
            validate_read_query('SELECT * FROM charts ORDER BY modified_at ASC')

    def test_untrusted_spreadsheet_queries_cannot_write_or_expand_scope(self):
        query = self.catalog['charts'][0]['query']
        for malicious in [query+' DROP TABLE charts;', query.replace('SELECT *', 'DELETE'),
                          query.replace('LIMIT 2', 'LIMIT 20000'),
                          query.replace("'Spain '", "'Spain ' OR 1=1"), query.replace('FROM charts', 'FROM other_table')]:
            with self.assertRaises(ValueError):
                server.parse_template(malicious)

    def test_unknown_chart_and_invalid_dates_are_rejected(self):
        for day, chart in [('2026-02-30','Spain'), ('2026-11-02', "Spain' OR 1=1"), ('2026-11-02;DELETE','Spain')]:
            with self.assertRaises(ValueError):
                server.selection(day, chart, 'first')

    def test_missing_rank_requires_matching_chart_and_edition(self):
        fact = server.validator.fact
        url = 'https://publisher.example/albums'
        edition = '2026-11-21'
        def make(rank, chart, day):
            return {k: fact(v, 'fixture') for k, v in
                    zip(('this_week', 'chart', 'date'), (rank, chart, day))}
        pages = {url: {'entries': [make(1, 'Spain', edition), make(2, 'Spain', edition),
                                  make(3, 'Japan', edition), make(4, 'Spain', '2026-11-28')]}}
        results = [{'edition_status': 'matched', 'database': {'date': edition, 'reference_url': url}}]
        connection = Mock()
        connection.execute_read.return_value = [{'this_week': '1'}]
        missing, errors = server.international_missing(connection, 'Spain ', results, pages)
        self.assertEqual(missing, [{'rank': 2, 'edition': edition}])
        self.assertEqual(errors, [])

    def test_dashboard_captures_unsampled_ranks_and_failure(self):
        entries = [{'this_week': server.validator.fact(str(rank), 'Rank label')} for rank in range(1, 21)]
        page = {'entries': entries, 'evidence_file': 'evidence/0123456789abcdef.json',
                'backend': 'fixture', 'fetched_at': 'now', 'html': 'raw HTML'}
        captures = server.publisher_pages({'https://source.test': page}, {'https://missing.test': 'HTTP 404'})
        self.assertEqual(captures['https://source.test']['entries'][19], entries[19])
        self.assertNotIn('html', captures['https://source.test'])
        self.assertEqual(captures['https://missing.test'], {'entries': [], 'error': 'HTTP 404'})

    def test_publisher_trend_and_evidence_require_the_same_edition(self):
        fact = server.validator.fact
        db = {'this_week': '1', 'position_trend': 'stay', 'date': '2026-11-20'}
        entry = {'this_week': fact('1', 'rank 1'), 'position_trend': fact('STAY', 'title STAY')}
        page = {'entries': [entry], 'evidence_file': '', 'backend': 'fixture', 'fetched_at': 'now'}
        for day, expected in [(None, 'unverified'), ('2026-11-21', 'unverified'), ('2026-11-20', 'correct')]:
            with self.subTest(day=day):
                if day:
                    entry['date'] = fact(day, 'Published chart date')
                result = server.validator.validate_record(db, page)
                trend = result['fields']['position_trend']
                self.assertEqual(trend['status'], expected)
                self.assertEqual(trend['website'], 'STAY')
                self.assertEqual(trend['evidence'], 'title STAY')


class HTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.http=server.ThreadingHTTPServer(('127.0.0.1',0),server.Handler)
        server.PORT=cls.http.server_port
        cls.base='http://127.0.0.1:'+str(server.PORT)
        cls.thread=threading.Thread(target=cls.http.serve_forever,daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.http.shutdown()
        cls.http.server_close()

    def test_config_exposes_charts_without_credentials(self):
        body=urlopen(self.base+'/api/config').read().decode()
        value=json.loads(body)
        self.assertEqual(len(value['charts']),len(server.read_catalog()['charts']))
        self.assertEqual(value['database_mode'],'read-only')
        self.assertNotIn('PASSWORD',body)

    def test_query_preview_for_selected_date(self):
        value=json.load(urlopen(self.base+'/api/preview?date=2026-11-09&chart=Spain&sample=both'))
        self.assertEqual(len(value['queries']),2)
        self.assertIn('2026-11-09%',value['queries'][0]['sql'])
        self.assertIn('DESC',value['queries'][1]['sql'])

    def test_all_records_preview_uses_one_date_filtered_query(self):
        value=json.load(urlopen(self.base+'/api/preview?date=2026-11-20&chart=Spain&sample=all'))
        self.assertEqual(len(value['queries']),1)
        self.assertEqual(value['queries'][0]['sample'],'all')
        self.assertIn('2026-11-20%',value['queries'][0]['sql'])
        self.assertNotIn('LIMIT',value['queries'][0]['sql'])

    def test_static_server_cannot_serve_private_environment(self):
        for path in ['/../.env','/.env','/api/reports/../../.env']:
            with self.assertRaises(HTTPError) as caught:
                urlopen(self.base+path)
            self.assertEqual(caught.exception.code,404)

    def test_cross_origin_requests_cannot_start_database_work(self):
        request=Request(self.base+'/api/runs', data=json.dumps({'date':'2026-11-02','chart':'Spain'}).encode(),
                        headers={'Content-Type':'application/json','Origin':'https://untrusted.example'},method='POST')
        with self.assertRaises(HTTPError) as caught:
            urlopen(request)
        self.assertEqual(caught.exception.code,403)

    def test_unknown_chart_cannot_start_database_work(self):
        request=Request(self.base+'/api/runs',data=json.dumps({'date':'2026-11-02','chart':'unknown'}).encode(),
                        headers={'Content-Type':'application/json'},method='POST')
        with self.assertRaises(HTTPError) as caught:
            urlopen(request)
        self.assertEqual(caught.exception.code,400)

    def test_refresh_reads_catalog_without_opening_database(self):
        value = server.read_catalog()
        request = Request(self.base+'/api/charts/refresh', data=b'{}',
                          headers={'Content-Type':'application/json'}, method='POST')
        with patch.object(server, 'refresh_catalog', return_value=value) as refresh, patch.object(server, 'open_screen') as db:
            result = json.load(urlopen(request))
        self.assertEqual(len(result['charts']), len(value['charts']))
        refresh.assert_called_once()
        db.assert_not_called()

    def test_refresh_cannot_run_cross_origin_or_during_validation(self):
        for origin, active, status in [('https://untrusted.example', None, 403), (None, 'running', 409)]:
            headers = {'Content-Type':'application/json'}
            if origin: headers['Origin'] = origin
            request = Request(self.base+'/api/charts/refresh', data=b'{}', headers=headers, method='POST')
            with patch.object(server,'ACTIVE',active), patch.object(server,'refresh_catalog') as refresh:
                with self.assertRaises(HTTPError) as caught: urlopen(request)
            self.assertEqual(caught.exception.code,status)
            refresh.assert_not_called()

    def test_saved_report_and_its_source_links_are_served(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);report=root/'example';report.mkdir()
            (report/'report.json').write_text(json.dumps({'date':'2026-11-02','charts':[]}))
            (report/'report.html').write_text('<html lang="en"><a href="evidence/abcdef1234567890.json">Source</a></html>')
            (report/'evidence').mkdir();(report/'evidence/abcdef1234567890.json').write_text('{"source":"fixture"}')
            token=server.report_token(report/'report.json')
            with patch.object(server,'REPORT_ROOTS',[root]):
                html=urlopen(self.base+'/report/'+token+'/').read().decode()
                self.assertIn('<base href="/report/'+token+'/">',html)
                source=json.load(urlopen(self.base+'/report/'+token+'/evidence/abcdef1234567890.json'))
                self.assertEqual(source['source'],'fixture')

    def test_download_packages_only_report_artifacts_without_database_access(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);report=root/'example';report.mkdir()
            (report/'report.json').write_text('{"date":"2026-11-06","charts":[]}')
            (report/'report.html').write_text('<html lang="en"><h1>Saved report</h1><a href="evidence/abcdef1234567890.json">Evidence</a></html>')
            (report/'database_samples.json').write_text('[]')
            (report/'.env').write_text('DO_NOT_EXPORT=secret')
            (report/'evidence').mkdir()
            (report/'evidence/abcdef1234567890.json').write_text('{"html":"saved snapshot"}')
            (report/'evidence/unrelated.json').write_text('private')
            token=server.report_token(report/'report.json')
            with patch.object(server,'REPORT_ROOTS',[root]), patch.object(server,'open_screen') as db:
                with urlopen(self.base+'/api/reports/'+token+'/download') as response:
                    self.assertEqual(response.headers['Content-Type'],'application/zip')
                    self.assertIn('attachment;',response.headers['Content-Disposition'])
                    archive=zipfile.ZipFile(io.BytesIO(response.read()))
                self.assertEqual(set(archive.namelist()),{'report.html','report.json','database_samples.json','evidence/abcdef1234567890.json','READ_ME.txt'})
                self.assertNotIn('<base',archive.read('report.html').decode())
                html=urlopen(self.base+'/report/'+token+'/').read().decode()
                self.assertIn('/api/reports/'+token+'/download',html)
                db.assert_not_called()
        with self.assertRaises(HTTPError) as caught:
            urlopen(self.base+'/api/reports/'+'0'*20+'/download')
        self.assertEqual(caught.exception.code,404)


class RefreshTests(unittest.TestCase):
    def test_new_chart_and_trailing_space_are_imported(self):
        old = server.read_catalog()
        rows = [['Chart','Formula Query','CLE Execution Query'],
                ['Spain ','',old['charts'][0]['query']],
                ['New Chart','',old['charts'][1]['query'].replace('Sweden','New Chart')], ['', '', '']]
        value = server.catalog_from_rows(old,rows)
        self.assertEqual([c['name'] for c in value['charts']],['Spain','New Chart'])
        self.assertEqual(value['charts'][0]['database_name'],'Spain ')
        self.assertIn('refreshed_at',value)

    def test_padding_in_example_date_does_not_block_following_chart(self):
        old = server.read_catalog()
        query = "SELECT * FROM charts WHERE modified_at LIKE '2026-11-23 %' AND chart = 'Romania' ORDER BY modified_at ASC LIMIT 2"
        rows = [['A','','C'], ['Romania','',query], ['India','',query.replace('Romania','India').replace(' %','%')]]
        charts = server.catalog_from_rows(old,rows)['charts']
        self.assertEqual([c['name'] for c in charts], ['Romania','India'])
        self.assertEqual(server.query_spec(charts[0], '2026-12-02', 'first')[1], ('2026-12-02%', 'Romania'))
        with self.assertRaises(ValueError):
            server.catalog_from_rows(old, [rows[0], ['Romania','',query + '; SELECT 1']])

    def test_invalid_or_partial_rows_do_not_replace_saved_list(self):
        old = server.read_catalog()
        for row in [['Chart','', 'DELETE FROM charts'], ['Spain','',''], ['', '', old['charts'][0]['query']],
                    ['Other name','',old['charts'][0]['query']]]:
            with self.subTest(row=row), self.assertRaises(ValueError):
                server.catalog_from_rows(old,[['A','B','C'],row])
        with self.assertRaises(ValueError):server.catalog_from_rows(old,[['A','B','C']])
        with self.assertRaises(ValueError):
            server.catalog_from_rows(old,[['A','B','C']]+[['Spain','',old['charts'][0]['query']]]*2)

    def test_bad_response_keeps_previous_file(self):
        from unittest.mock import Mock
        response=Mock(content=b'<html>Sign in</html>',headers={'Content-Type':'text/html'})
        before=(server.HERE/'chart_queries.json').read_bytes()
        with patch('requests.get',return_value=response), self.assertRaises(ValueError):server.refresh_catalog()
        self.assertEqual(before,(server.HERE/'chart_queries.json').read_bytes())


class CreationSummaryTests(unittest.TestCase):
    def test_counts_all_rows_and_fills_missing_charts_without_using_samples(self):
        catalog={'charts':[{'name':'Spain'},{'name':'Sweden'},{'name':'Hungary'}]}
        rows=[{'chart_name':'Spain ','records_created':'100','first_created':'2026-11-10 01:00:00','last_created':'2026-11-10 02:00:00'},
              {'chart_name':'Sweden','records_created':'50'}, {'chart_name':'Other','records_created':'8'}]
        result=server.build_creation_summary('2026-11-10',rows,catalog)
        self.assertEqual(result['charts_with_new_records'],2)
        self.assertEqual(result['charts_without_new_records'],1)
        self.assertEqual(result['total_new_records'],150)
        self.assertEqual(result['charts'][2]['records_created'],0)
        self.assertEqual(result['other_charts'][0]['chart'],'Other')
        self.assertIn("created_at LIKE '2026-11-10%'",result['query'])
        self.assertNotIn('modified_at',result['query'])

    def test_zero_rows_is_zero_and_date_injection_is_rejected(self):
        result=server.build_creation_summary('2026-11-10',[],{'charts':[{'name':'Spain'}]})
        self.assertEqual(result['charts_with_new_records'],0)
        self.assertEqual(result['total_new_records'],0)
        for bad in ['2026-02-30',"2026-11-10' OR 1=1 --",'20261110']:
            with self.assertRaises(ValueError):server.creation_summary_sql(bad)

    def test_worker_runs_only_one_creation_select_and_releases_busy_state(self):
        from unittest.mock import Mock
        connection=Mock()
        connection.execute_read.return_value=[]
        jobs={'fixture':{'events':[]}}
        with patch.object(server,'JOBS',jobs), patch.object(server,'ACTIVE','fixture'), \
             patch.object(server,'open_screen',return_value=connection), \
             patch.object(server,'read_catalog',return_value={'charts':[{'name':'Spain'}]}):
            server.run_creation_summary('fixture','2026-11-10')
            self.assertIsNone(server.ACTIVE)
            self.assertEqual(jobs['fixture']['state'],'complete')
            self.assertEqual(jobs['fixture']['summary']['charts_without_new_records'],1)
        connection.execute_read.assert_called_once_with(server.creation_summary_sql('2026-11-10'))
        connection.close.assert_not_called()


if __name__ == '__main__':
    unittest.main()
