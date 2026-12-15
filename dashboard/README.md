# Chart validation dashboard

Run from the project folder on Ubuntu:

```bash
bash start_dashboard.sh --prompt-credentials
```

Open **http://127.0.0.1:8765/**. Enter the music server SSH/sudo password and MySQL login password in the launch terminal. The process keeps the credentials in memory. Launch without the option to browse existing local reports without logging in. This dashboard uses the project’s own virtual environment.

## Live validation

Choose a date and chart and click **Run validation**. By default the dashboard checks the first five and last five records modified on the selected date, with deterministic primary-key tie breakers. Overlapping rows are compared once. “All records” selects all modifications for the selected chart and day. The chart catalog and its validated query templates are available locally. The optional Google Sheet refresh is a separate manual action.

Before SSH the app checks that the music server routes through the GlobalProtect interface. It checks the SSH host key, enters the authorized root shell, creates a uniquely named monitoring window in the existing **chartmonitor** Screen session and attaches directly to that window. The database client opens INTERNATIONAL_CHARTS with read-only transaction defaults and history disabled. Each allowlisted chart query runs inside a read-only transaction. An unexpected prompt stops the query. Disconnecting closes the owned window when the remote shell is reachable.

The dashboard groups database records by reference URL and uses the project’s source parsers to compare each available website field. **Comparison** shows the saved DB value, website value, evidence and field status. **Database records** exposes the sampled fields. **Website** opens a live source when selected; **Saved reports** and JSON/ZIP downloads work without the VPN.

**New database records** counts creations by date. It does not establish that a crawler completed successfully. Field comparisons check DB-to-publisher agreement; proving ingestion from a particular .queries file also requires the monitor-status file and loader checks.

Saved reports are discovered in the project’s `reports/` and `dashboard/runs/`. For tests, run `.venv/bin/python -m unittest discover -s dashboard -p 'test_*.py'`.


### Row selection

All four panels offer **Top 5**, **Bottom 5**, **Top 5 + bottom 5** and **All rows** per chart. Bottom means the highest numeric rank values in the selected data. Short charts count overlapping rows once. International also keeps its original modification-time options. Billboard uses the latest stored edition of each chart in its 30-day inventory. Billboard, USA Singles and Last.fm flag reads exceeding 1,000 rows instead of reporting partial results as complete.

### USA Singles and Last.fm

Select a modification date in the USA Singles or Last.fm panel. USA Singles compares selected rows with the first 40 songs in the US publisher chart. Last.fm defaults to the top five in both charts. Select Top Artists, Top Tracks or both. Each chart uses its latest crawl start among rows modified on the selected day. The shared database connection reads sequentially, and publisher requests run concurrently. It compares names, URI identifiers and ranks against the current global list of up to 100 entries per method. Regional or historical agreement requires additional edition evidence.

Enter the Last.fm API key at the optional hidden prompt when starting the local dashboard with `--prompt-credentials`. The JSON evidence and report download contain the publisher values used for comparison.

### Last.fm website comparison

Select **Check Last.fm**, then open **Compare a Last.fm website capture** on the report.
Import the English [Top artists](https://www.last.fm/charts/top-artists) listing (100 rows) or [Trending tracks](https://www.last.fm/charts/trending-tracks) listing (50 rows). Save the page as HTML or copy the heading and entire table with links. Import one chart at a time. Each comparison preserves the original DB sample time and the other chart. The database calls Trending Tracks “Top Tracks”. A fresh track import takes priority over the separate API ranking. Artist imports are used when the API key is absent. Captures expire for reuse one hour after import and apply only to the selected database day. Import a new listing when expired.

Match and Different describe names, Last.fm links and ranks against the captured global listing. Region remains unverified. The week field mirrors the database crawl start in both columns and counts as a match when present. The publisher period remains in the source capture. No unique identity means the rank stays unverified. A blank DB title stays unverified even when the track link identifies a website title.
