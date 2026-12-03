# Chart validation dashboard

Run from the project folder on Ubuntu:

```bash
bash start_dashboard.sh --prompt-credentials
```

Open **http://127.0.0.1:8765/**. Enter the music server SSH/sudo password and MySQL login password in the launch terminal. The process keeps the credentials in memory. Launch without the option to browse existing local reports without logging in. This dashboard uses the project’s own virtual environment.

## Live validation

Choose a date and chart and click **Run validation**. By default the dashboard checks the first five and last five records modified on the selected date, with deterministic primary-key tie breakers. Overlapping rows are compared once. “All records” selects all modifications for the selected chart and day. The chart catalog and its validated query templates are available locally. The optional Google Sheet refresh is a separate manual action.

Before SSH the app checks that the music server routes through the corporate GlobalProtect interface. It checks the SSH host key, enters the authorized root shell, creates a uniquely named monitoring window in the existing **chartmonitor** Screen session and attaches directly to that window. The database client opens INTERNATIONAL_CHARTS with read-only transaction defaults and history disabled. Each allowlisted chart query runs inside a read-only transaction. An unexpected prompt stops the query. Disconnecting closes the owned window when the remote shell is reachable.

The dashboard groups database records by reference URL and uses the project’s source parsers to compare each available website field. **Comparison** shows the saved DB value, website value, evidence and field status. **Database records** exposes the sampled fields. **Website** opens a live source when selected; **Saved reports** and JSON/ZIP downloads work without the VPN.

**New database records** counts creations by date. It does not establish that a crawler completed successfully. Field comparisons check DB-to-publisher agreement; proving ingestion from a particular .queries file also requires the monitor-status file and loader checks.

Saved reports are discovered in the project’s `reports/` and `dashboard/runs/`. For tests, run `.venv/bin/python -m unittest discover -s dashboard -p 'test_*.py'`.


### USA Singles and Last.fm

Select a modification date in the USA Singles or Last.fm panel. USA Singles checks one stored row against the first 40 songs in the US publisher chart. Last.fm reads up to five Top Artists rows and one Top Tracks row for that database calendar day. It compares names, URI identifiers and ranks against the current global list of up to 100 entries per method. Regional or historical agreement requires additional edition evidence.

Enter the Last.fm API key at the optional hidden prompt when starting the local dashboard with `--prompt-credentials`. The JSON evidence and report download contain the publisher values used for comparison.
