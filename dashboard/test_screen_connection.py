import unittest
from unittest.mock import Mock, patch
from screen_connection import ScreenConnection, ScreenSession, parse_vertical, validate_read_query


class ScreenQueryTests(unittest.TestCase):
    def test_lastfm_samples_are_scoped_to_date_chart_and_limit(self):
        from screen_connection import lastfm_sql
        for name in ('Top Tracks', 'Top Artists'):
            sql = lastfm_sql(name, '2026-11-30')
            self.assertEqual(validate_read_query(sql), sql)
            for changed in (sql.replace('LIMIT ', 'LIMIT 99'), sql.replace('2026-12-01', '2026-12-02'),
                            sql.replace('a.uri_sk=BINARY s.artist_sk', '1=1'), sql + '; SELECT 1'):
                with self.assertRaises(ValueError):
                    validate_read_query(changed)
        with self.assertRaises(ValueError):
            lastfm_sql("Top Albums", "2026-11-30")

    def test_billboard_metadata_read_is_fixed(self):
        from screen_connection import BILLBOARD_SCHEMA_SQL

        self.assertEqual(validate_read_query(BILLBOARD_SCHEMA_SQL + ';'), BILLBOARD_SCHEMA_SQL)
        for sql in (
            BILLBOARD_SCHEMA_SQL.replace('BILLBOARDRT', 'mysql'),
            BILLBOARD_SCHEMA_SQL.replace('LIMIT 500', 'LIMIT 5000'),
            BILLBOARD_SCHEMA_SQL + '; SELECT 1',
            BILLBOARD_SCHEMA_SQL.replace('SELECT', '\x01SELECT'),
        ):
            with self.subTest(sql=sql), self.assertRaises(ValueError):
                validate_read_query(sql)

    def test_international_edition_ranks_cannot_change_scope_or_limit(self):
        from screen_connection import INTERNATIONAL_EDITION_RANKS_SQL

        query = INTERNATIONAL_EDITION_RANKS_SQL.format(chart='537061696e', edition='2026-11-26')
        self.assertEqual(validate_read_query(query), query)
        for altered in (query.replace("2026-11-26", "2026-11-26' OR '1'='1"),
                        query.replace('537061696e', "53) OR 1=1 --"),
                        query.replace('LIMIT 1001', 'LIMIT 100000'),
                        query.replace('INTERNATIONAL_CHARTS.charts', 'lastfm.charts')):
            with self.subTest(sql=altered), self.assertRaises(ValueError):
                validate_read_query(altered)

    def test_all_records_survive_terminal_history_limit(self):
        client=ScreenConnection()
        client.channel=Mock()
        client._quiet=lambda *_:None
        client.stream.feed((client.window + '[INTERNATIONAL_CHARTS]> ').encode())
        # A small terminal history exercises the same overflow as a large chart.
        from collections import deque
        client.screen.history=client.screen.history._replace(top=deque(maxlen=20))
        body=['\r\nchartwatch_marker: CW_BEGIN_test\r\n']
        for index in range(200):
            body.append('*************************** '+str(index+1)+'. row ***************************\r\n'
                        'chart: Spain\r\nalbum_title: Album '+str(index)+'\r\nthis_week: '+str(index+1)+'\r\n')
        body.append('chartwatch_marker: CW_END_test\r\n' + client.window + '[INTERNATIONAL_CHARTS]> ')
        def wait(predicate, timeout):
            client.stream.feed(''.join(body).encode())
            self.assertTrue(predicate())
        client._wait=wait
        with patch('screen_connection.uuid.uuid4',return_value=Mock(hex='test')):
            rows=client.execute_read("SELECT * FROM charts WHERE modified_at LIKE '2026-11-20%' AND chart = 'Spain ' ORDER BY modified_at ASC")
        self.assertEqual(len(rows),200)
        self.assertEqual(rows[0]['album_title'],'Album 0')
        self.assertEqual(rows[-1]['album_title'],'Album 199')
        self.assertEqual(client.screen.history.top.maxlen,20)

    def test_only_bounded_chart_reads_are_accepted(self):
        sql="SELECT *\nFROM charts WHERE modified_at LIKE '2026-11-02%' AND chart = 'Spain ' ORDER BY modified_at ASC, this_week ASC, date ASC, album_title ASC LIMIT 5;"
        self.assertTrue(validate_read_query(sql).startswith('SELECT * FROM charts'))
        count="SELECT COUNT(*) AS total FROM charts WHERE modified_at LIKE '2026-11-02%' AND chart = 'Spain '"
        self.assertEqual(validate_read_query(count),count)
        for bad in [sql+' DELETE FROM charts;', sql.replace('SELECT *','UPDATE charts SET chart=1'),
                    sql.replace('LIMIT 5','LIMIT 200'),sql.replace("'Spain '","'Spain ' OR 1=1"),
                    sql.replace('FROM charts','FROM credentials'),sql.replace('Spain','Sp\x01ain'),
                    'COMMIT', 'ROLLBACK', 'USE INTERNATIONAL_CHARTS']:
            with self.subTest(sql=bad):
                with self.assertRaises(ValueError):validate_read_query(bad)

    def test_parses_full_vertical_records_and_wrapped_urls(self):
        body='''1 row in set (0.00 sec)
MariaDB [INTERNATIONAL_CHARTS]> SELECT * FROM charts\\G
*************************** 1. row ***************************
         chart: Spain
   album_title: DOPAMINE CHAMBER
  artist_title: FONTAINES D.C.
     this_week: 2
     last_week: 
     cover_img: https://example.com/long/
cover.jpg
    created_at: 2026-11-02 06:11:00
*************************** 2. row ***************************
         chart: Greece
   album_title: Ελληνικά
      aux_info: NULL
2 rows in set (1.23 sec)
MariaDB [INTERNATIONAL_CHARTS]> SELECT 'marker' AS chartwatch_marker\\G
*************************** 1. row ***************************
'''
        rows=parse_vertical(body)
        self.assertEqual(len(rows),2)
        self.assertEqual(rows[0]['cover_img'],'https://example.com/long/cover.jpg')
        self.assertEqual(rows[0]['last_week'],'')
        self.assertEqual(rows[1]['album_title'],'Ελληνικά')
        self.assertIsNone(rows[1]['aux_info'])

    def test_empty_and_error_responses_are_distinct(self):
        self.assertEqual(parse_vertical('Empty set (0.00 sec)'),[])
        with self.assertRaisesRegex(RuntimeError,'ERROR 1064'):
            parse_vertical('ERROR 1064 (42000): Invalid SQL')

    def test_creation_summary_query_is_allowlisted_without_arbitrary_grouping(self):
        import server
        sql=server.creation_summary_sql('2026-11-10')
        self.assertEqual(validate_read_query(sql),sql)
        for bad in [sql+'; DELETE FROM charts',sql.replace('created_at LIKE','modified_at LIKE'),
                    sql.replace('GROUP BY TRIM(chart)','GROUP BY album_title'),sql.replace('FROM charts','FROM users')]:
            with self.assertRaises(ValueError):validate_read_query(bad)

    def test_unfinished_or_wrong_prompt_never_receives_sql(self):
        for prompt in ['root@server:~# ', 'MariaDB [BILLBOARDRT]> SELECT ', 'MariaDB [INTERNATIONAL_CHARTS]> SELECT ', '    -> ']:
            with self.subTest(prompt=prompt):
                client=ScreenConnection();client.channel=Mock();client._quiet=lambda *_:None
                client.stream.feed(prompt.encode())
                with self.assertRaisesRegex(RuntimeError,'No query was sent'):
                    client.execute_read("SELECT COUNT(*) AS total FROM charts WHERE modified_at LIKE '2026-11-02%' AND chart = 'Spain '")
                client.channel.sendall.assert_not_called()

    def test_another_clients_idle_prompt_never_receives_input(self):
        client=ScreenConnection(); client.channel=Mock(); client._quiet=lambda *_:None
        for name in ['BILLBOARDRT', 'INTERNATIONAL_CHARTS']:
            client.screen.reset()
            client.stream.feed(('MariaDB [' + name + ']> ').encode())
            with self.assertRaisesRegex(RuntimeError, 'No query was sent'):
                client.require_ready()
        client.channel.sendall.assert_not_called()

    def test_expected_database_does_not_send_use(self):
        client=ScreenConnection();client.channel=Mock();client._quiet=lambda *_:None
        client.stream.feed((client.window + '[INTERNATIONAL_CHARTS]> ').encode())
        client.require_ready()
        client.channel.sendall.assert_not_called()

    def test_expected_idle_window_acceptance(self):
        client=ScreenConnection()
        client.stream.feed((client.window + '[INTERNATIONAL_CHARTS]> ').encode())
        self.assertTrue(client.idle())

    def test_screen_border_does_not_look_like_pending_sql(self):
        client=ScreenConnection()
        prompt=client.window + '[INTERNATIONAL_CHARTS]> '
        client.stream.feed((prompt.ljust(80)+'|\r\n'+'-'*80+'\x1b[1;31H').encode())
        self.assertEqual(client.content_width(),80)
        self.assertTrue(client.idle())


class ScreenSessionTests(unittest.TestCase):
    def test_reuses_active_connection_without_setup_or_detachment(self):
        connection = Mock()
        factory = Mock(return_value=connection)
        session = ScreenSession(factory)
        first = session.acquire()
        events = []
        second = session.acquire(events.append)
        self.assertIs(first, second)
        factory.assert_called_once()
        connection.connect.assert_called_once()
        connection.require_ready.assert_called_once()
        connection.close.assert_not_called()
        self.assertTrue(any('Reusing' in event for event in events))

    def test_inactive_connection_reconnects(self):
        old, new = Mock(), Mock()
        old.is_active.return_value = False
        factory = Mock(side_effect=[old, new])
        session = ScreenSession(factory)
        session.acquire()
        self.assertIs(session.acquire(), new)
        old.close.assert_called_once()
        new.connect.assert_called_once()
        self.assertEqual(factory.call_count, 2)

    def test_reuse_replaces_busy_window_without_sending_input(self):
        old, new = Mock(), Mock()
        old.require_ready.side_effect = RuntimeError('Private prompt missing')
        session = ScreenSession(Mock(side_effect=[old, new]))
        session.acquire()
        self.assertIs(session.acquire(), new)
        old.release_transport.assert_called_once()
        old.channel.sendall.assert_not_called()
        old.close.assert_not_called()
        new.connect.assert_called_once()

    def test_setup_failure_is_closed_and_can_be_retried(self):
        failed, ready = Mock(), Mock()
        failed.connect.side_effect = OSError('Disconnected')
        session = ScreenSession(Mock(side_effect=[failed, ready]))
        with self.assertRaises(OSError):
            session.acquire()
        failed.close.assert_called_once()
        self.assertIsNone(session.connection)
        self.assertIs(session.acquire(), ready)

    def test_shutdown_detaches_only_once(self):
        connection = Mock()
        session = ScreenSession(Mock(return_value=connection))
        session.acquire()
        session.close()
        session.close()
        connection.close.assert_called_once()

    def test_inactive_transport_does_not_touch_terminal(self):
        connection = ScreenConnection()
        connection.ssh, connection.channel = Mock(), Mock()
        connection.ssh.get_transport.return_value.is_active.return_value = False
        self.assertFalse(connection.is_active())
        connection.channel.sendall.assert_not_called()


if __name__=='__main__':unittest.main()
