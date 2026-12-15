"""Read chart data in a private, read-only MariaDB client in the chartmonitor screen."""
from __future__ import annotations
import os
import json
import shlex
import subprocess
import re
import threading
import time
import uuid
from collections import deque


LASTFM_SCHEMA_SQL = (
    "SELECT TABLE_NAME,COLUMN_NAME,DATA_TYPE,COLUMN_KEY FROM information_schema.COLUMNS "
    "WHERE TABLE_SCHEMA='LASTFM_NEW' AND TABLE_NAME IN "
    "('lfm_charts','lfm_artist','lfm_album','lfm_song','lfm_artist_album','lfm_album_song') "
    "ORDER BY TABLE_NAME,ORDINAL_POSITION LIMIT 200"
)
BILLBOARD_SCHEMA_SQL = (
    "SELECT TABLE_NAME,COLUMN_NAME,DATA_TYPE,COLUMN_KEY FROM information_schema.COLUMNS "
    "WHERE TABLE_SCHEMA='BILLBOARDRT' ORDER BY TABLE_NAME,ORDINAL_POSITION LIMIT 500"
)
BILLBOARD_SUMMARY_SQL = (
    "SELECT chart_name, COUNT(DISTINCT program_sk) AS total_titles, MAX(created_at) AS latest_run "
    "FROM BILLBOARDRT.Charts WHERE created_at >= CURDATE() - INTERVAL 30 DAY "
    "GROUP BY chart_name ORDER BY total_titles DESC"
)
BILLBOARD_ROWS_SQL = (
    "SELECT c.chart_name AS chart, c.week_end_date AS date, c.program_rank AS this_week, "
    "c.program_sk, c.crew_sk, c.modified_at, c.reference_url, c.peak_position, c.no_of_weeks, c.aux_info, "
    "(SELECT MIN(m.title) FROM BILLBOARDRT.OtherMedia m WHERE m.sk=c.program_sk "
    "AND m.program_type=c.program_type HAVING COUNT(DISTINCT m.title)=1) AS album_title, a.name AS artist_title "
    "FROM BILLBOARDRT.Charts c LEFT JOIN BILLBOARDRT.Crew a ON a.sk=c.crew_sk "
    "WHERE c.chart_name=CONVERT(0x{chart} USING utf8mb4) AND c.week_end_date=("
    "SELECT MAX(s.week_end_date) FROM BILLBOARDRT.Charts s "
    "WHERE s.chart_name=c.chart_name AND s.created_at >= CURDATE() - INTERVAL 30 DAY) "
    "ORDER BY c.modified_at ASC, c.program_rank ASC, c.program_sk ASC, c.crew_sk ASC LIMIT 1001"
)
INTERNATIONAL_EDITION_RANKS_SQL = (
    "SELECT DISTINCT this_week FROM INTERNATIONAL_CHARTS.charts "
    "WHERE chart=CONVERT(0x{chart} USING utf8mb4) AND date='{edition}' ORDER BY this_week LIMIT 1001"
)


def usa_singles_sql(day):
    from datetime import date
    if not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', day):
        raise ValueError('Expected an ISO date')
    date.fromisoformat(day)
    return ("SELECT * FROM TOP40CHARTSDB.charts WHERE modified_at LIKE '" + day
            + "%' AND chart = 'USA Singles Top 40' ORDER BY date DESC, this_week ASC, song_id ASC LIMIT 1001")


def lastfm_sql(chart, day):
    from datetime import date, timedelta
    charts = ('Top Artists', 'Top Tracks')
    if chart not in charts or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', day):
        raise ValueError('Expected a Last.fm chart and ISO date')
    following = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
    sample = (f"SELECT c.* FROM LASTFM_NEW.lfm_charts c WHERE c.chart='{chart}' "
            f"AND c.modified_at >= '{day}' AND c.modified_at < '{following}' "
            "AND c.week=(SELECT MAX(h.week) FROM LASTFM_NEW.lfm_charts h "
            f"WHERE h.chart='{chart}' AND h.modified_at >= '{day}' AND h.modified_at < '{following}') "
            "ORDER BY c.rank ASC,c.type,c.tag,c.entity_id LIMIT 1001")
    fields = "s.*,a.title AS artist_title"
    joins = " LEFT JOIN LASTFM_NEW.lfm_artist a ON a.uri_sk=BINARY s.artist_sk"
    if chart == 'Top Tracks':
        fields += ",t.title AS song_title"
        joins += " LEFT JOIN LASTFM_NEW.lfm_song t ON t.uri_sk=BINARY s.song_sk"
    return (f"SELECT {fields} FROM ({sample}) s" + joins
            + " ORDER BY s.modified_at DESC,s.rank ASC,s.type,s.week,s.tag,s.entity_id")


def tivo_creation_sql(database, day):
    """Build only the four configured, bounded daily creation reads."""
    from datetime import date, timedelta

    if not isinstance(day, str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', day):
        raise ValueError('Expected an ISO date')
    selected = date.fromisoformat(day)
    following = (selected + timedelta(days=1)).isoformat()
    discovery = {'BillboardRT': ('BILLBOARDRT.Charts', 'chart_name'),
                 'top40charts': ('TOP40CHARTSDB.charts', 'chart')}
    if database in discovery:
        since = (selected - timedelta(days=29)).isoformat()
        table, chart = discovery[database]
        return (f"SELECT TRIM({chart}) AS chart_name, "
                f"SUM(CASE WHEN created_at >= '{day}' THEN 1 ELSE 0 END) AS records_created "
                f"FROM {table} WHERE created_at >= '{since}' AND created_at < '{following}' "
                f"GROUP BY TRIM({chart}) ORDER BY chart_name LIMIT 501")
    sources = {
        'INTERNATIONAL_CHARTS': ('INTERNATIONAL_CHARTS.charts', ''),
        'lastfm': ('LASTFM_NEW.lfm_charts', " AND chart IN ('Top Artists', 'Top Tracks')"),
    }
    if database not in sources:
        raise ValueError('Unknown creation summary database')
    table, scope = sources[database]
    return (f"SELECT TRIM(chart) AS chart_name, COUNT(*) AS records_created FROM {table} "
            f"WHERE created_at >= '{day}' AND created_at < '{following}'{scope} "
            "GROUP BY TRIM(chart) ORDER BY chart_name LIMIT 501")


def validate_read_query(sql):
    """Only fixed date/chart reads and the creation summary may reach the terminal."""
    where = r"FROM charts WHERE modified_at LIKE '\d{4}-\d{2}-\d{2}%' AND chart = '[A-Za-z0-9 _-]+'"
    shapes = [r'SELECT \* ' + where + r' ORDER BY CAST\(this_week AS UNSIGNED\) (ASC|DESC), modified_at \1, date \1, album_title \1 LIMIT 5;?',
              r'SELECT \* ' + where + r' ORDER BY modified_at (ASC|DESC), this_week \1, date \1, album_title \1 LIMIT 5;?',
              r'SELECT \* ' + where + r' ORDER BY modified_at ASC;?',
              r'SELECT COUNT\(\*\) AS total ' + where + r';?',
              r"SELECT TRIM\(chart\) AS chart_name, COUNT\(\*\) AS records_created, MIN\(created_at\) AS first_created, MAX\(created_at\) AS last_created FROM charts WHERE created_at LIKE '\d{4}-\d{2}-\d{2}%' GROUP BY TRIM\(chart\) ORDER BY chart_name ASC;?"]
    # Reject terminal controls before canonicalizing whitespace.
    if any(ord(c) < 32 and c not in ('\n', '\r', '\t') for c in sql):
        raise ValueError('Terminal control characters are not allowed in SQL')
    normalized = ' '.join(sql.split())
    statement = normalized.removesuffix(';')
    tivo_day = re.search(r"created_at >= '([0-9]{4}-[0-9]{2}-[0-9]{2})'", statement)
    if tivo_day and any(statement == tivo_creation_sql(database, tivo_day[1])
                        for database in ('INTERNATIONAL_CHARTS', 'BillboardRT', 'top40charts', 'lastfm')):
        return statement
    lastfm = re.search(r"c.chart='(Top Artists|Top Tracks)' AND c.modified_at >= '([0-9]{4}-[0-9]{2}-[0-9]{2})'", statement)
    if lastfm and statement == lastfm_sql(*lastfm.groups()):
        return statement
    usa_day = re.search(r"modified_at LIKE '([0-9]{4}-[0-9]{2}-[0-9]{2})%'", statement)
    if usa_day and statement == usa_singles_sql(usa_day[1]):
        return statement
    if statement in (BILLBOARD_SCHEMA_SQL, BILLBOARD_SUMMARY_SQL, LASTFM_SCHEMA_SQL):
        return statement
    billboard_pattern = re.escape(BILLBOARD_ROWS_SQL).replace(re.escape('{chart}'), r'(?:[0-9a-f]{2}){1,400}')
    if re.fullmatch(billboard_pattern, statement):
        return statement
    ranks_pattern = (re.escape(INTERNATIONAL_EDITION_RANKS_SQL)
                     .replace(re.escape('{chart}'), r'(?:[0-9a-f]{2}){1,400}')
                     .replace(re.escape('{edition}'), r'[0-9]{4}-[0-9]{2}-[0-9]{2}'))
    if re.fullmatch(ranks_pattern, statement):
        return statement
    if not any(re.fullmatch(shape, normalized) for shape in shapes):
        raise ValueError('Only the fixed date/chart SELECT and COUNT queries are permitted in the monitoring window')
    return normalized.rstrip(';')


def verify_vpn(host):
    route = subprocess.run(['ip', '-j', 'route', 'get', host], capture_output=True,
                           text=True, check=True, timeout=5)
    if not any(re.fullmatch(r'gpd[0-9]+', row.get('dev', '')) and row.get('prefsrc')
               for row in json.loads(route.stdout)):
        raise RuntimeError('Connect GlobalProtect before reading the music server.')


def parse_vertical(body):
    if re.search(r'^\s*ERROR\s+\d+', body, re.M):
        error = re.search(r'^\s*ERROR[^\n]*', body, re.M).group().strip()
        raise RuntimeError('MariaDB returned: ' + error)
    rows = []
    current = None
    last_field = None
    for line in body.splitlines():
        if re.match(r'^\s*\*+\s*\d+\. row\s*\*+', line):
            if current:
                rows.append(current)
            current, last_field = {}, None
            continue
        field = re.match(r'^\s*([A-Za-z_][A-Za-z0-9_]*):(?: ?)(.*)$', line)
        if field:
            if current is None:
                current = {}
            name, value = field.groups()
            if name == 'chartwatch_marker':
                continue
            current[name] = None if value == 'NULL' else value
            last_field = name
        elif not line.strip() or re.search(r'\b(?:rows?|Empty)\s+(?:in )?set\b', line) or re.match(r'^\s*(?:MariaDB|mysql)\s*\[', line):
            last_field = None
        elif current is not None and last_field:
            # Terminal-wrapped long URLs/text continue without inventing a space.
            current[last_field] = (current[last_field] or '') + line.rstrip()
    if current:
        rows.append(current)
    return rows


class ScreenConnection:
    columns = 320
    lines = 120

    def __init__(self, on_event=None, ssh_password=None, db_password=None):
        import pyte
        self.screen = pyte.HistoryScreen(self.columns, self.lines, history=20000)
        self.stream = pyte.ByteStream(self.screen)
        self.ssh = None
        self.channel = None
        self.attached = False
        self.owns_window = False
        self.window = 'cw-' + uuid.uuid4().hex[:12]
        self.ssh_password = ssh_password
        self.db_password = db_password
        self.session_id = None
        self.received = 0
        self.lock = threading.RLock()
        self.on_event = on_event or (lambda message: None)

    def _pump(self):
        while self.channel and self.channel.recv_ready():
            data = self.channel.recv(65536)
            if not data:
                break
            self.received += len(data)
            self.stream.feed(data)

    def _wait(self, predicate, timeout=30):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self._pump()
            if predicate():
                return
            if not self.channel or self.channel.closed:
                raise RuntimeError('The SSH/screen connection closed')
            time.sleep(0.06)
        raise RuntimeError('Timed out waiting for the monitoring window. Check that it is at an idle MariaDB prompt.')

    def _quiet(self, seconds=.4):
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            self._pump()
            time.sleep(.04)

    def visible(self):
        width = self.content_width()
        return '\n'.join(line[:width].rstrip() for line in self.screen.display)

    def content_width(self):
        # GNU Screen can retain the shared window's 80-column size inside our
        # wider display, drawing a border. Read only that real window area.
        lines = self.screen.display
        for index, line in enumerate(lines[:-1]):
            border = re.match(r'^(.*?)[|│]\s*$', line)
            if border:
                width = len(border.group(1))
                below = lines[index + 1].rstrip()
                if width >= 40 and len(below) >= width and re.fullmatch(r'[-─]+', below):
                    return width
        return self.columns

    def transcript(self):
        history = []
        width = self.content_width()
        for line in self.screen.history.top:
            last = min(max(line.keys(), default=-1), width - 1)
            history.append(''.join(line[i].data for i in range(last + 1)).rstrip())
        return '\n'.join(history) + '\n' + '\n'.join(line[:width].rstrip() for line in self.screen.display)

    def current_line(self):
        return self.screen.display[self.screen.cursor.y][:self.content_width()].rstrip()

    def idle(self):
        return self.current_line().strip() == self.window + '[INTERNATIONAL_CHARTS]>'

    def idle_database(self):
        return bool(re.fullmatch(r'\s*(?:MariaDB|mysql)\s*\[[^\]\r\n]+\]>\s*', self.current_line()))

    def is_active(self):
        """Check the existing SSH channel without sending anything to MariaDB."""
        with self.lock:
            if not self.ssh or not self.channel:
                return False
            transport = self.ssh.get_transport()
            if not transport or not transport.is_active() or self.channel.closed or self.channel.exit_status_ready():
                return False
            try:
                self._pump()
                transport.send_ignore()
                return transport.is_active() and not self.channel.closed
            except (EOFError, OSError):
                return False

    def require_ready(self):
        with self.lock:
            self._quiet(.2)
            if not self.idle():
                raise RuntimeError('The monitoring window is busy or its private DB prompt is missing. No query was sent.')

    def connect(self):
        import paramiko
        with self.lock:
            host = os.environ['MUSIC_SSH_HOST']
            if not self.ssh_password or not self.db_password:
                raise RuntimeError('Start the dashboard in a terminal with --prompt-credentials for live checks.')
            verify_vpn(host)
            self.on_event('Connecting SSH to the music server…')
            self.ssh = paramiko.SSHClient()
            self.ssh.load_system_host_keys()
            if os.getenv('MUSIC_KNOWN_HOSTS'):
                self.ssh.load_host_keys(os.environ['MUSIC_KNOWN_HOSTS'])
            self.ssh.set_missing_host_key_policy(paramiko.RejectPolicy())
            self.ssh.connect(host,
                port=int(os.getenv('MUSIC_SSH_PORT', '22')),
                username=os.environ['MUSIC_SSH_USER'],
                password=self.ssh_password,
                key_filename=os.getenv('MUSIC_SSH_KEY') or None,
                timeout=20, auth_timeout=30, banner_timeout=30)
            self.ssh.get_transport().set_keepalive(30)
            self.channel = self.ssh.invoke_shell(term='xterm', width=self.columns, height=self.lines)
            self._wait(lambda: bool(re.search(r'[$#]\s*$', self.current_line())), 25)
            self.on_event('SSH connected. Running sudo -i…')
            self.channel.sendall('sudo -i\n')
            self._wait(lambda: 'password for' in self.visible().lower() or bool(re.search(r'root@.*#\s*$', self.current_line())), 20)
            if 'password for' in self.current_line().lower():
                password = self.ssh_password
                if not password:
                    raise RuntimeError('The sudo password is not configured')
                self.channel.sendall(password + '\n')
            self._wait(lambda: bool(re.search(r'root@.*#\s*$', self.current_line())), 20)
            self.on_event('Opening a dedicated monitoring window in chartmonitor…')
            before = self.received
            self.channel.sendall('screen -ls\n')
            self._wait(lambda: self.received > before and bool(re.search(r'root@.*#\s*$', self.current_line())), 15)
            matches = set(re.findall(r'\b(\d+\.chartmonitor)\s+\(', self.visible()))
            if len(matches) != 1:
                raise RuntimeError('Expected one existing GNU Screen session named chartmonitor.')
            self.session_id = matches.pop()
            # A distinct prompt and banner prove ownership before any input is sent.
            marker = 'READY_' + self.window
            prompt = self.window + r'[\d]> '
            mysql = ['env', 'MYSQL_HISTFILE=/dev/null', 'mysql', '--no-defaults', '--skip-reconnect',
                     '--no-auto-rehash', '--default-character-set=utf8mb4', '--prompt=' + prompt,
                     '--init-command=SET SESSION TRANSACTION READ ONLY', '-h', os.environ['MUSIC_MYSQL_HOST'],
                     '-u', os.environ['MUSIC_MYSQL_USER'], '-p', 'INTERNATIONAL_CHARTS']
            # Keep a failed login visible long enough to distinguish it from a slow prompt.
            failed = 'DB_LOGIN_FAILED_' + self.window
            start = ('echo ' + marker + '; ' + shlex.join(mysql) +
                     ' || { echo ' + failed + '; sleep 8; }')
            before = self.received
            self.channel.sendall(shlex.join(['screen', '-S', self.session_id, '-X', 'screen', '-t',
                                              self.window, 'sh', '-c', start]) + '\n')
            self._wait(lambda: self.received > before and bool(re.search(r'root@.*#\s*$', self.current_line())), 15)
            self.owns_window = True
            self.channel.sendall(shlex.join(['screen', '-p', self.window, '-x', self.session_id]) + '\n')
            self._wait(lambda: marker in self.visible().splitlines() and
                       self.current_line().strip() == 'Enter password:', 20)
            self.attached = True
            self.channel.sendall(self.db_password + '\n')
            self._wait(lambda: self.idle() or failed in self.visible().splitlines(), 25)
            if not self.idle():
                if 'ERROR 1045' in self.visible():
                    raise RuntimeError('MariaDB rejected the monitoring login. Check the database credential.')
                raise RuntimeError('The MariaDB client exited before the monitoring prompt opened.')
            self.on_event('Ready: chartmonitor → ' + self.window + ' → INTERNATIONAL_CHARTS')
            return self

    def execute_read(self, sql, timeout=180):
        statement = validate_read_query(sql)
        with self.lock:
            self.require_ready()
            nonce = uuid.uuid4().hex
            start, end = 'CW_BEGIN_' + nonce, 'CW_END_' + nonce
            payload = ("START TRANSACTION READ ONLY;\nSELECT '" + start + "' AS chartwatch_marker\\G\n" + statement + "\\G\nROLLBACK;\n"
                       "SELECT '" + end + "' AS chartwatch_marker\\G\n")
            # Retain the entire result until parsing, including results longer
            # than the normal terminal history. Restore bounded history afterward.
            history_limit = self.screen.history.top.maxlen
            self.screen.history = self.screen.history._replace(top=deque())
            try:
                self.channel.sendall(payload)
                marker = re.compile(r'chartwatch_marker:\s*' + re.escape(end))
                self._wait(lambda: bool(marker.search(self.visible())) and self.idle(), timeout)
                content = self.transcript()
                # Screen sometimes draws a vertical border without a bottom edge.
                # Use our nonce-bearing result line to identify its exact column.
                edge = re.search(r'^chartwatch_marker: ' + re.escape(start) + r' +[|│](?= *$)', content, re.M)
                if edge:
                    width = len(edge.group()) - 1
                    content = '\n'.join(line[:width].rstrip() for line in content.splitlines())
                begin = re.search(r'chartwatch_marker:\s*' + re.escape(start) + r'\s*\n', content)
                finish = marker.search(content)
                if not begin or not finish or begin.end() > finish.start():
                    raise RuntimeError('Could not identify this query output in the monitoring window; no result was accepted')
                return parse_vertical(content[begin.end():finish.start()])
            finally:
                self.screen.history = self.screen.history._replace(
                    top=deque(self.screen.history.top, maxlen=history_limit))

    def release_transport(self):
        """Leave the remote window untouched when its prompt cannot be verified."""
        if self.ssh:
            self.ssh.close()

    def close(self):
        # Address only the generated window. Other operators' clients are preserved.
        if self.channel:
            try:
                if self.attached and not self.channel.closed:
                    self.channel.sendall('\x01d')
                    self._wait(lambda: bool(re.search(r'root@.*#\s*$', self.current_line())), 4)
                if self.owns_window and not self.channel.closed and re.search(r'root@.*#\s*$', self.current_line()):
                    # The -p selector makes the command fail if our window has gone.
                    cmd = shlex.join(['screen', '-S', self.session_id, '-p', self.window, '-X', 'kill'])
                    self.channel.sendall(cmd + '\n')
                    self._quiet(.3)
            except (OSError, RuntimeError, EOFError):
                pass
            self.channel.close()
        if self.ssh:
            self.ssh.close()


class ScreenSession:
    """One reusable screen attachment for the lifetime of the dashboard process."""

    def __init__(self, factory=ScreenConnection):
        self.factory = factory
        self.connection = None
        self.lock = threading.RLock()

    def acquire(self, on_event=None):
        event = on_event or (lambda message: None)
        with self.lock:
            if self.connection and self.connection.is_active():
                self.connection.on_event = event
                try:
                    self.connection.require_ready()
                except RuntimeError:
                    event('Private DB prompt unavailable. Opening a fresh monitoring window.')
                    self.connection.release_transport()
                    self.connection = None
                else:
                    event('Reusing active SSH → chartmonitor → monitoring window connection.')
                    return self.connection
            if self.connection:
                event('Previous connection is inactive. Reconnecting…')
                self.close()
            candidate = self.factory(on_event=event)
            try:
                candidate.connect()
            except Exception:
                candidate.close()
                raise
            self.connection = candidate
            return candidate

    def close(self):
        with self.lock:
            connection, self.connection = self.connection, None
            if connection:
                connection.close()
