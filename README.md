# ChartWatch

This project validates the first five and last five database records modified on the current India calendar date for all 37 requested chart names. It uses Python HTTP requests, source-specific HTML parsers and normal Chromium rendering. **No paid extraction service, API key, or AI model is required.**

Each report keeps the requested format: **✅ Correct · ❌ Incorrect · ⚪ Unable to verify**, with database values, website values, supporting excerpts, per-chart totals and source links.

## Public checkout

Start the local dashboard with the included chart catalog:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
./start_dashboard.sh
```

For live reads, configure the SSH and database hosts and users in your environment using `.env.example`, then run `./start_dashboard.sh --prompt-credentials`. The sample assumes a remote GNU Screen session named `chartmonitor`. To refresh the catalog from your own Google Sheet, set the spreadsheet ID and URL in `dashboard/chart_queries.json` and export `CHARTWATCH_SHEET_GID` for the sheet tab.

The optional deployment examples require your own dashboard URL, service configuration, MSG91 sender, recipients and approved templates. The VPN alert uses `CHARTWATCH_VPN_ADMIN_NUMBER`. The outage sender checks `CHARTWATCH_TEAM_NUMBERS` against `CHARTWATCH_OUTAGE_ALLOWLIST`. The public source excludes generated database reports and captured third-party HTML. Offline tests that replay those captures require separately supplied fixtures.

## Chart selection

Choose Top 5, Bottom 5, both ends, or all rows per chart. Last.fm supports Top Artists and Top Tracks separately or together. The website capture workflow compares Top Artists and Trending Tracks with stored rows by Last.fm profile or song link, and saves the website evidence with the report.

## Included charts

Spain, Sweden, Hungary, Greece, Norway, Finland, Italy, Denmark, Austria, France, Germany, New Zealand, UK2, Switzerland, Australia, Australia 2, Japan, Netherlands, Belgium, Portugal, Malta, Bulgaria, Croatia, Czech Republic, Poland, Brazil, Cyprus, Slovakia, Lithuania, Romania, Estonia, Latvia, Slovenia, Luxembourg, Mexico, Ireland, Ireland 2.

The parser registry is in `direct_sources.py`; representative source addresses for diagnostics are in `sources.json`. Actual validation follows each sampled record’s `reference_url`, including its historical date and pagination path. It does not replace missing daily database data with a current website row.

## Fields checked

`chart`, `date`, `album_title`, `artist_title`, `this_week`, `last_week`, `cover_img`, `position_trend`, `peak_position`, `weeks_on_chart`, `reference_url`.

Text comparison ignores case, Unicode width and repeated whitespace; it preserves accents and punctuation. Numeric fields compare as numbers. Images require matching URLs, not merely similar artwork. New entry and re-entry are distinct movement states. Fields absent from the source remain ⚪ and never count as passing. NEW/RE/dash placeholders are not fabricated into a numeric previous-week rank.

## Run on this Ubuntu workstation

Open the dashboard at http://127.0.0.1:8765. To start it after it closes, run these commands in the project directory:

```bash
export MUSIC_CHROMIUM_PATH=/opt/google/chrome/chrome
./start_dashboard.sh --prompt-credentials
```

Enter the SSH/sudo and database passwords at the hidden terminal prompts. Omit the flag for local report browsing only. Live reads verify the corporate VPN route, check the SSH host key, and use a dedicated MariaDB window in the existing chartmonitor GNU Screen session. Select both sample ends to compare the earliest five and latest five modifications per chart for the selected database day. The dashboard merges overlapping samples. The database day filter uses the stored timestamp values; the report timestamp is displayed in India time.

Open History to view saved reports. In Comparison, each field shows its DB value, website value, result and source evidence. The Website tab lists all captured ranks for the chosen publisher, including entries outside the DB sample. Edition-dependent fields require a matching published date for a verification verdict. The validator checks DB-to-publisher agreement. Use monitor-status for file-line reconciliation and proof of loader execution.

## Source handling and current limits

* Parsers cover each configured source family, including Spain, Kworb, Sweden, Hungary, Greece, aCharts Norway/Switzerland, Finland, FIMI Italy, Denmark, Austria, SNEP France, ARIA, Official Charts UK, Oricon Japan, IRMA Ireland and New Zealand.
* Sweden’s rows obtain statistics through its own public statistics endpoint. All of Ireland’s rank blocks are fetched using the same public pagination endpoint used by Show More. Japan’s database reference links preserve the corresponding Oricon page.
* Dynamic/failed HTTP pages can be rendered by normal Playwright Chromium. The code does not bypass CAPTCHA or access restrictions. A page that remains inaccessible is ⚪, never a pass.
* Kworb layouts with or without the movement column are supported. These live charts may change several times daily. `P+` is a snapshot change, not necessarily last week’s position, so it is never used to invent `last_week`. Many Kworb pages do not publish chart date, covers, peak or weeks-on-chart; those fields remain ⚪.
* Website layouts and access policies can change. Captured source fixtures test the parser contracts; source failures and incomplete records remain visible for review. A fetched current chart difference is an observed difference, not proof that an earlier ingestion was wrong.

Source implementation follows the official [Playwright](https://playwright.dev/python/docs/library), [Paramiko](https://docs.paramiko.org/en/stable/api/transport.html) and [PyMySQL](https://pymysql.readthedocs.io/en/latest/modules/connections.html) documentation.

## Six-hour ChartWatch verification and WhatsApp

The isolated VM’s systemd timer invokes `.venv/bin/python chartwatch_hourly.py --send` at 00:00, 06:00, 12:00 and 18:00 IST. Keep the VM dashboard running with `--prompt-credentials` and an active corporate VPN. The dashboard serializes the jobs through its private read-only Screen connection. With no `--send`, the runner previews alerts locally.

INTERNATIONAL_CHARTS compares the earliest and latest five modified rows for the local report date. BILLBOARDRT inventories distinct programs and latest creation times for the last 30 database days, then compares its latest stored edition for each chart with the corresponding Billboard archive. The dashboard provides a **Run Billboard validation** button and saves separate reports. This validator compares database and publisher data. Production crawler artifacts and loader logs require the separate monitor-status workflow.

Verification logs live in `reports/hourly/`. High-priority alerts require a confirmed publisher edition and a title, artist or rank discrepancy, or a published rank proven absent from the scoped DB edition. Access blocks, absent edition evidence and metadata-only differences stay in the local report. Alerts are grouped and tracked by database, chart, edition and issue so repeated runs do not resend the same finding once MSG91 accepts it.

## MSG91 WhatsApp template

The six-hour team sender uses the English positional template `chartwatch_six_hour_status_v2` after provider approval. Set one dynamic URL button labeled **View more details** with an approved HTTPS destination ending in `/hourly/{{1}}`. Its URL variable is separate from the body variables.

```text
TiVo chart validation report for {{1}}
Billboard chart status: {{2}}
Top40Charts USA Singles status: {{3}}
Last.fm artists and tracks status: {{4}}
International Charts status: {{5}}
Open the report below for the individual chart results.
```

The first number is the chart count. The second counts unique charts with confirmed high-priority failures. A successful inventory with zero failures shows 0. Top40Charts displays the USA Singles Top 40 one-row result from TOP40CHARTSDB for the run date. Last.fm reports the current publisher comparison for Top Artists and Top Tracks separately. If an active database check fails to return an inventory, its value reads “verification unavailable”.

The details page provides one expandable chart summary per database. It is served locally at `/hourly/<run-id>/`. Before enabling delivery, provide an authorized, authenticated HTTPS route to the detail pages that works on the recipient's device. The runner uses `CHARTWATCH_DETAILS_BASE_URL` (the approved URL prefix ending in `/hourly/`) as a configuration gate. Match this prefix in the MSG91 button. The existing dashboard remains loopback-only.

On the ChartWatch VM, each six-hour run publishes its four-database summary to the private team queue, including when validation is unavailable. The dedicated team sender takes its Authkey from the alert account's kernel keyring and its opted-in recipients from the root-managed `CHARTWATCH_TEAM_NUMBERS` list in `/etc/chartwatch/team-recipients`. Each recipient receives a private copy. The sender records the slot before posting to prevent duplicate sends, then checks MSG91 delivery logs by request ID and recipient. A rejected or ambiguous send requires inspection before a manual retry. The VPN sign-in template has its own admin recipient and one-hour expiry threshold.
