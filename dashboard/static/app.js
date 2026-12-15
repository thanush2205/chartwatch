'use strict';
const $ = (id) => document.getElementById(id);
const rankLabels = {top:'Top 5', bottom:'Bottom 5', edges:'Top 5 + bottom 5', all:'All rows'};
function setupRankControls(config) {
  $('selection-version').hidden = !!config.rank_selection;
  if (!config.rank_selection) return;
  for (const label of document.querySelectorAll('.rank-control')) label.hidden = false;
  for (const kind of ['billboard','singles','lastfm']) {
    const select = $(kind+'-sample');
    for (const [mode, label] of Object.entries(rankLabels)) select.add(new Option(label, mode));
    select.value = kind === 'lastfm' ? 'top' : 'edges';
  }
  const ranked = document.createElement('optgroup');
  ranked.label = 'By chart rank';
  for (const [mode, label] of Object.entries(rankLabels)) ranked.append(new Option(label, mode));
  const international = $('sample-select');
  international.querySelector('[value="all"]').remove();
  const modified = document.createElement('optgroup');
  modified.label = 'By modification time';
  modified.append(...international.options);
  international.replaceChildren(ranked, modified);
  international.value = 'both';
}

function restoreMonitor(kind, day, sample, chart) {
  if (kind !== 'billboard') $(kind+'-date').value = day;
  if (!state.config.rank_selection) return;
  if (Object.hasOwn(rankLabels, sample)) $(kind+'-sample').value = sample;
  if (kind === 'lastfm') $('lastfm-chart').value = chart || '__all__';
}
const state = { config: null, report: null, reportId: null, events: [], tab: 'comparison', busy: false, queries: [], history: [], poll: null, websiteRecords: [], crawlSummary: null, metricFilter: null };
const labels = {correct: ['✓', 'Match'], incorrect: ['✕', 'Different'], unverified: ['–', 'Unverified']};
const countries = {'Spain':'🇪🇸','Sweden':'🇸🇪','Hungary':'🇭🇺','Greece':'🇬🇷','Norway':'🇳🇴','Finland':'🇫🇮','Italy':'🇮🇹','Denmark':'🇩🇰','Austria':'🇦🇹','France':'🇫🇷','Germany':'🇩🇪','New Zealand':'🇳🇿','UK2':'🇬🇧','Switzerland':'🇨🇭','Australia':'🇦🇺','Australia 2':'🇦🇺','Japan':'🇯🇵','Netherlands':'🇳🇱','Belgium':'🇧🇪','Portugal':'🇵🇹','Malta':'🇲🇹','Bulgaria':'🇧🇬','Croatia':'🇭🇷','Czech Republic':'🇨🇿','Poland':'🇵🇱','Brazil':'🇧🇷','Cyprus':'🇨🇾','Slovakia':'🇸🇰','Lithuania':'🇱🇹','Romania':'🇷🇴','Estonia':'🇪🇪','Latvia':'🇱🇻','Slovenia':'🇸🇮','Luxembourg':'🇱🇺','Mexico':'🇲🇽','Ireland':'🇮🇪','Ireland 2':'🇮🇪'};
const esc = (value) => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const icon = (name, cls='') => `<svg class="${cls}" aria-hidden="true"><use href="#i-${name}"/></svg>`;
const safeURL = (value) => {try {const u = new URL(value); return ['http:', 'https:'].includes(u.protocol) ? u.href : null;} catch {return null;}};

async function api(path, options) {
  const response = await fetch(path, options);
  const body = await response.json();
  if (!response.ok) {const err = new Error(body.error || 'The request could not be completed.'); err.data = body; throw err;}
  return body;
}
function toast(message) {$('toast').textContent = message; $('toast').hidden = false; setTimeout(() => {$('toast').hidden = true;}, 2600);}
function notice(message) {$('notice').textContent = message; $('notice').hidden = !message;}
function dateLabel(value, options = {day:'numeric',month:'short',year:'numeric'}) {return new Date(value.length === 10 ? value+'T12:00:00+05:30' : value).toLocaleDateString('en-GB', {timeZone:'Asia/Kolkata', ...options});}
function statusPill(status) {const [symbol,label]=labels[status] || labels.unverified;return `<span class="status-pill ${esc(status)}"><span>${symbol}</span>${label}</span>`;}

function displayValue(value, field) {
  if (value === null || value === undefined) return '<span class="blank">Unavailable</span>';
  if (value === '') return '<span class="blank">(blank)</span>';
  const url = safeURL(value);
  if (url && ['cover_img','reference_url'].includes(field)) {
    const label = field === 'cover_img' ? 'Open cover image' : new URL(url).hostname.replace('www.','');
    return `<a target="_blank" rel="noopener noreferrer" href="${esc(url)}" title="${esc(value)}">${esc(label)} ↗</a>`;
  }
  return esc(value);
}

let previewSequence = 0;
async function refreshPreview() {
  const sequence = ++previewSequence;
  if (!$('date-input').value) return;
  try {
    const params = new URLSearchParams({date:$('date-input').value,chart:$('chart-select').value,sample:$('sample-select').value});
    const result = await api('/api/preview?'+params);
    if (sequence !== previewSequence) return;
    state.queries = result.queries;
    const text = result.queries.slice(0,2).map(q => (result.queries.length > 1 ? `-- ${q.chart} · ${q.sample === 'all' ? 'All records' : q.sample+' 5 records'}\n` : '') + q.sql).join('\n\n');
    const highlighted = esc(text).replace(/\b(SELECT|FROM|WHERE|LIKE|AND|ORDER BY|ASC|DESC|LIMIT)\b/g,'<span class="sql-keyword">$1</span>').replace(/(&#39;[^\n]*?&#39;)/g,'<span class="sql-string">$1</span>');
    $('query-preview').innerHTML = highlighted + (result.queries.length > 2 ? `\n\n<span class="field-note">+ ${result.queries.length - 2} more queries</span>` : '');
    $('query-number').textContent = result.queries.length+' '+(result.queries.length===1?'query':'queries');
    $('sample-help').textContent = ['top','bottom','edges'].includes($('sample-select').value) ? 'By chart rank · overlap counted once' : $('sample-select').value === 'all' ? 'Every record for the selected chart and date' : $('sample-select').value === 'both' ? 'Up to 10 distinct records per chart' : $('sample-select').value === 'last' ? 'Latest records, descending date' : 'Earliest modified records';
  } catch (error) {notice(error.message);}
}

function metricTotals(report) {
  const totals = {records:0,correct:0,incorrect:0,unverified:0};
  for (const chart of report.charts) for (const record of chart.records) {
    totals.records++;
    for (const field of Object.values(record.fields)) totals[field.status]++;
  }
  return totals;
}

function syncMetricFilters() {
  document.querySelectorAll('[data-metric-filter]').forEach(button => {
    button.disabled = !state.report;
    button.setAttribute('aria-pressed', String(state.metricFilter === button.dataset.metricFilter));
  });
}

function toggleMetricFilter(filter) {
  if (!state.report) return;
  state.metricFilter = state.metricFilter === filter ? null : filter;
  $('status-filter').value = state.metricFilter || 'all';
  syncMetricFilters();
  setTab('comparison');
  renderComparison();
}

function sourceDetails(source = {}) {
  const parts = [source.backend, source.fetched_at].filter(Boolean).map(esc);
  if (/^[a-f0-9]{20}$/.test(state.reportId) && /^evidence\/[a-f0-9]{16}\.json$/.test(source.evidence_file || '')) {
    parts.push(`<a href="/report/${state.reportId}/${source.evidence_file}" target="_blank" rel="noopener noreferrer">Saved source capture ↗</a>`);
  }
  return parts.length ? `<p class="capture-meta">${parts.join(' · ')}</p>` : '';
}

function fieldEvidence(evidence) {
  return evidence ? `<details class="field-evidence"><summary>Source evidence</summary><p>${esc(evidence)}</p></details>` : '';
}

function recordTitle(db) {
  const title = db.song_title || db.album_title;
  if (title) return title;
  if (state.report.origin === 'LASTFM_NEW') {
    if (db.song_sk) return 'Track URI key · ' + db.song_sk;
    if (db.artist_title) return db.artist_title;
    if (db.artist_sk) return 'Artist URI key · ' + db.artist_sk;
  }
  return 'Untitled';
}

// Older captures used worldwide endpoints, including for records with a country.
function legacyLastfmView(chart) {
  const worldwide = record => !record.source?.scope && /^chart\.gettop(artists|tracks)$/i.test(record.source?.method);
  if (!chart.records.some(worldwide)) return chart;
  const records = chart.records.map(record => {
    if (!worldwide(record)) return record;
    const found = record.matching_note?.startsWith('Matched a unique');
    const fields = {};
    for (const [key, cell] of Object.entries(record.fields)) {
      const comparable = found && !['rank', 'region', 'week'].includes(key);
      fields[key] = {...cell, website: comparable ? cell.website : null,
        evidence: comparable ? cell.evidence : '',
        current_comparison: comparable ? cell.current_comparison : 'unavailable',
        note: comparable ? 'Compared with the saved worldwide listing.' : 'Unavailable for this database edition.'};
    }
    const country = record.database.region || 'the stored region';
    const identity = found ? 'Found in the worldwide listing.' : 'No unique identity match.';
    return {...record, fields, matching_note: record.source.error ||
      identity + ' Stored rank unverified (' + country + ', ' + (record.database.week || 'date unavailable') + ').'};
  });
  const counts = {};
  for (const record of records) for (const cell of Object.values(record.fields))
    counts[cell.current_comparison] = (counts[cell.current_comparison] || 0) + 1;
  return {...chart, records, current_field_counts: counts,
    state: chart.error ? chart.state : 'Worldwide capture · regional edition unverified'};
}

function lastfmComparisonView(saved) {
  const chart = legacyLastfmView(saved);
  const records = chart.records.map(record => {
    const week = record.database.week;
    if (!record.fields.week || !String(week ?? '').trim()) return record;
    const fields = {...record.fields, week: {
      db: week, website: week, status: 'correct', current_comparison: 'matched',
      comparison_basis: 'database_crawl_start', evidence: '',
      note: 'Crawl start copied from the database for display. Last.fm does not publish this timestamp.'
    }};
    const matching_note = record.matching_note?.replace('The stored region and snapshot time are unverified.', 'Region is unverified. Week mirrors the database crawl start.');
    return {...record, fields, matching_note};
  });
  const counts = {};
  for (const record of records) for (const cell of Object.values(record.fields)) {
    const result = cell.current_comparison || 'unavailable';
    counts[result] = (counts[result] || 0) + 1;
  }
  return {...chart, records, current_field_counts: counts};
}

function renderComparison() {
  if (!state.report) return;
  const filter = $('status-filter').value;
  const term = $('field-search').value.toLowerCase().trim();
  const allCharts = state.report.charts.length > 1;
  let blocks = [], visible = 0;
  for (const chart of state.report.charts) {
    if (chart.summary_30_days && filter === 'all' && !term) {
      const {total_titles, latest_run} = chart.summary_30_days;
      blocks.push(`<div class="chart-empty"><strong>${esc(chart.chart)}</strong><p>${esc(total_titles)} distinct titles created in 30 days · latest creation timestamp ${esc(latest_run)} (DB time)</p>${chart.error ? `<p>${esc(chart.error)}</p>` : ''}</div>`);
    }
    if (state.report.origin === 'LASTFM_NEW' && filter === 'all' && !term) {
      const counts = chart.current_field_counts;
      const current = counts ? `<p>Fields · ${esc(counts.matched || 0)} matched (including crawl starts) · ${esc(counts.different || 0)} different · ${esc(counts.unavailable || 0)} unavailable</p>` : '';
      blocks.push(`<div class="chart-empty"><strong>${esc(chart.chart)}</strong><p>${esc(chart.state)}</p>${current}${chart.error ? `<p>${esc(chart.error)}</p>` : ''}</div>`);
    }
    if (!chart.records.length) {
      if (state.report.origin === 'LASTFM_NEW') continue;
      if (chart.summary_30_days || filter !== 'all' || term) continue;
      blocks.push(`<div class="chart-empty"><strong>${countries[chart.chart] || ''} ${esc(chart.chart)} · No records for this date</strong><p>The database returned no rows modified on ${esc(state.report.date)}.<br>Older data has not been substituted.</p></div>`);
      continue;
    }
    for (const issue of chart.confirmed_missing || []) {
      const detail = `${chart.chart} · ${issue.edition} · rank ${issue.rank}`;
      if ((filter === 'all' || filter === 'incorrect') && (!term || detail.toLowerCase().includes(term))) {
        blocks.push(`<div class="chart-empty"><strong>Published rank missing from database</strong><p>${esc(detail)}</p></div>`);
      }
    }
    for (const record of chart.records) {
      const db = record.database;
      const rows = Object.entries(record.fields).filter(([key,cell]) => (filter==='all'||cell.status===filter) && (!term || [key,cell.db,cell.website,cell.evidence,cell.note].some(v => String(v??'').toLowerCase().includes(term))));
      if (!rows.length) continue;
      visible += rows.length;
      const source = safeURL(state.report.origin === 'LASTFM_NEW' ? record.source?.publisher_url : db.reference_url || record.source?.publisher_url);
      const coverHTML = '<span class="album-placeholder">♪</span>';
      const header = `<div class="record-header">${coverHTML}<div class="record-title"><h3>${esc(db.song_title || record.fields.song_title?.website || recordTitle(db))}</h3><p>${esc(db.artist_title || 'Artist unavailable')}<span> · ${Object.hasOwn(rankLabels, db.sample) ? rankLabels[db.sample] : db.sample === 'one row' ? 'One-row sample' : db.sample === 'all' ? 'All records' : db.sample === 'both' ? 'Both boundaries' : ['last','latest'].includes(db.sample) ? 'Latest sample' : 'Earliest sample'}</span></p></div><span class="record-rank">#${esc(db.this_week)}</span>${source?`<a class="record-source" data-website="${esc(source)}" data-chart="${esc(chart.chart)}" data-rank="${esc(record.fields.this_week?.website ?? record.fields.rank?.website ?? db.this_week)}" href="${esc(source)}" target="_blank" rel="noopener noreferrer">Source ${icon('arrow')}</a>`:''}</div>`;
      const table = rows.map(([key,cell]) => `<tr class="${cell.status==='incorrect'?'incorrect-row':''}"><td>${esc(key)}</td><td>${displayValue(cell.db,key)}</td><td>${displayValue(cell.website,key)}${fieldEvidence(cell.evidence)}${cell.note ? `<span class="field-note">${esc(cell.note)}</span>`:''}</td><td title="${esc(cell.note || '')}">${statusPill(cell.status)}</td></tr>`).join('');
      blocks.push(`<article class="record-group">${allCharts?`<div class="chart-label">${countries[chart.chart]||''} ${esc(chart.chart)}</div>`:''}${header}${sourceDetails(record.source)}${record.edition_status ? `<p class="capture-meta">${record.source?.period ? "Website period · " + esc(record.source.period) : "Edition · " + esc(record.edition_status)}</p>` : ''}${record.matching_note?`<p class="record-matching-note">${esc(record.matching_note)}</p>`:''}<div class="comparison-scroll"><table class="comparison-table"><thead><tr><th>FIELD</th><th>DATABASE VALUE</th><th>WEBSITE VALUE</th><th>RESULT</th></tr></thead><tbody>${table}</tbody></table></div></article>`);
    }
  }
  $('comparison-content').innerHTML = blocks.join('') || '<div class="filter-empty">No fields match this filter. Try another result type or search.</div>';

}

function renderDatabase() {
  if (!state.report) return;
  $('database-content').className='';
  const rows = state.report.charts.flatMap(chart=>chart.records.map(record=>({chart:chart.chart,...record.database})));
  $('database-content').innerHTML = rows.length ? rows.map((row,i) => `<details class="db-record" ${i===0?'open':''}><summary>${esc(row.chart)} · Rank ${esc(row.this_week)} · ${esc(recordTitle(row))}</summary><table class="db-table"><tbody>${Object.entries(row).map(([key,value])=>`<tr><td>${esc(key)}</td><td>${displayValue(value,key)}</td></tr>`).join('')}</tbody></table></details>`).join('') : '<div class="empty-text">The selected date returned no database records.</div>';
}

function renderWebsiteRecords() {
  const pages = state.report.publisher_pages || {};
  if (state.report.origin === 'LASTFM_NEW') {
    state.websiteRecords = state.report.charts.filter(chart => chart.records.length || chart.publisher_capture).map(chart => {
      const samples = chart.records;
      const capture = chart.publisher_capture || samples[0].source;
      const url = capture.publisher_url;
      const entries = pages[url]?.entries.filter(entry => entry.chart?.value === chart.chart) || [];
      return {url, charts: new Set([chart.chart]), samples, page: {...capture, entries}};
    });
  } else {
    const sources = new Map(Object.entries(pages).map(([url,page]) => [url,{url,page,charts:new Set(),samples:[]}]));
    for (const chart of state.report.charts) {
      for (const record of chart.records) {
        const url = record.database.reference_url || record.source?.publisher_url;
        if (!url) continue;
        if (!sources.has(url)) sources.set(url,{url,page:null,charts:new Set(),samples:[]});
        const source = sources.get(url);
        source.charts.add(chart.chart);
        source.samples.push(record);
      }
    }
    state.websiteRecords = Array.from(sources.values());
  }
  const picker = $('website-record');
  picker.innerHTML = state.websiteRecords.map((source,i) => `<option value="${i}">${esc([...source.charts].join(', '))} · ${esc(source.url)}</option>`).join('');
  picker.disabled = !state.websiteRecords.length;
  $('website-empty').hidden = !!state.websiteRecords.length;
  $('website-external').hidden = true;
  $('website-db').innerHTML = '';
  if (state.tab === 'website') showWebsiteRecord();
}

function showWebsiteRecord(focusRank) {
  const source = state.websiteRecords[Number($('website-record').value)];
  if (!source) return;
  const url = safeURL(source.url);
  const external = $('website-external');
  external.hidden = !url;
  if (url) external.href = url;
  const {page,samples} = source;
  const entries = page ? page.entries : samples.map(record =>
    Object.fromEntries(Object.entries(record.fields).filter(([,cell]) => cell.website != null)
      .map(([key,cell]) => [key,{value:cell.website,evidence:cell.evidence}])));
  const title = page ? `${entries.length} captured publisher ${entries.length === 1 ? 'row' : 'rows'}` : 'Publisher fields saved with sampled records';
  $('website-db').innerHTML = `<h3>${esc(title)}</h3>${sourceDetails(page || samples[0]?.source)}${page?.error ? `<p>${esc(page.error)}</p>` : ''}` +
    entries.map((entry,index) => {
      const value = key => entry[key]?.value;
      const rank = value('this_week') ?? value('rank');
      const label = [rank != null && '#' + rank, value('song_title') || value('album_title'), value('artist_title'), value('date')].filter(Boolean).join(' · ');
      const fields = Object.entries(entry).filter(([,fact])=>fact && typeof fact==='object' && 'value' in fact);
      const rows = fields.map(([key,fact]) => `<tr><th scope="row">${esc(key)}</th><td>${displayValue(fact.value,key)}</td><td>${esc(fact.evidence)}</td></tr>`).join('');
      return `<details class="db-record publisher-row" ${(focusRank != null ? String(rank) === focusRank : index === 0) ? 'open' : ''}><summary>${esc(label || 'Publisher row ' + (index+1))}</summary><div class="comparison-scroll"><table class="comparison-table"><thead><tr><th>Field</th><th>Publisher value</th><th>Source evidence</th></tr></thead><tbody>${rows}</tbody></table></div></details>`;
    }).join('');
}

function renderActivity() {
  $('activity-content').className='';
  $('activity-content').innerHTML = state.events.length ? `<ol class="activity-list">${state.events.map(event=>`<li><time>${esc(event.time)}</time><span>${esc(event.message)}</span></li>`).join('')}</ol>` : '<div class="empty-text">This is a saved report. Its database and website values are shown as captured at the time of validation.</div>';
}

function showReport(report, id) {
  if (report.origin === 'LASTFM_NEW') {
    report = {...report, charts: report.charts.map(lastfmComparisonView),
      freshness_scope: 'Region is unverified. Week mirrors the database crawl start.'};
  }
  state.report=report;state.reportId=id;
  const lastfm = report.origin === 'LASTFM_NEW';
  $('status-filter').querySelector('option[value="incorrect"]').textContent = lastfm ? 'Differences only' : '❌ Incorrect only';
  $('metric-incorrect').previousElementSibling.firstChild.nodeValue = lastfm ? 'Different fields' : 'Incorrect fields';
  if (lastfm) {
    $('artist-message').textContent = !state.config.lastfm_import ? 'Restart the local dashboard to enable saving new website captures.' : report.recheck?.browser_import
      ? 'Showing a website comparison. The original database sample is retained.'
      : 'Selected database run · ' + report.started_at;
  }
  syncMetricFilters();
  const totals = metricTotals(report);
  for (const key of ['records','correct','incorrect','unverified']) $('metric-'+key).textContent = totals[key].toLocaleString('en-IN');
  $('metric-records-note').textContent = report.charts.length+' '+(report.charts.length===1?'chart':'charts')+' · '+(totals.correct+totals.incorrect+totals.unverified)+' fields checked';
  $('record-count').textContent = totals.records;
  $('run-context').textContent = (report.charts.length===1?report.charts[0].chart:'All '+report.charts.length+' charts')+' · '+dateLabel(report.date)+(['BILLBOARDRT','TOP40CHARTSDB','LASTFM_NEW'].includes(report.origin)?' · '+report.origin:'')+(report.recheck?(report.recheck.browser_import?' · Website capture · DB sample '+esc(report.recheck.database_snapshot):report.recheck.fresh_websites?' · Website recheck · Saved DB records':' · Saved-evidence recheck'):'');
  if (Object.hasOwn(rankLabels, report.sample_mode)) $('run-context').textContent += ' · '+rankLabels[report.sample_mode]+' per chart';
  $('report-link').href = '/report/'+id+'/';$('report-link').hidden=false;
  $('save-local').href='/api/reports/'+id+'/download';$('save-local').hidden=false;
  $('download-json').disabled=false;
  renderComparison();renderDatabase();renderActivity();renderWebsiteRecords();
}

function setBusy(busy) {
  state.busy=busy;
  $('run-button').disabled=busy;
  for(const select of document.querySelectorAll('.rank-control select')) select.disabled=busy;
  $('billboard-button').disabled=busy;
  $('singles-button').disabled=busy;
  $('singles-date').disabled=busy;
  $('lastfm-button').disabled=busy;
  $('lastfm-date').disabled=busy;
  $('refresh-charts').disabled=busy;
  $('load-crawl').disabled=busy;$('crawl-status-date').disabled=busy;
  $('run-button').innerHTML=busy?'<span class="spinner"></span><span>Validating…</span>':icon('play')+'<span>Run validation</span>';
  for(const id of ['date-input','chart-select','sample-select']) $(id).disabled=busy;
  $('activity-pulse').className=busy?'live-dot':'';
}

async function watchJob(id) {
  clearTimeout(state.poll);
  try {
    const job=await api('/api/jobs/'+encodeURIComponent(id));
    if(job.kind==='crawl-summary')return watchCreationSummary(id);
    state.events=job.events;renderActivity();
    $('progress-title').textContent=({queued:'Preparing validation…',screen:'Using shared server connection…',database:'Reading the monitoring window…',website:'Comparing reference websites…',complete:'Validation complete',error:'Validation could not finish'})[job.stage]||'Validating…';
    $('progress-percentage').textContent=job.progress+'%';$('progress-fill').style.width=job.progress+'%';
    $('progress-description').textContent=job.events.at(-1)?.message||'Checking for an active session; connecting only if needed.';
    if(job.state==='complete') {
      setBusy(false);$('progress-panel').hidden=true;showReport(job.report || await api('/api/reports/'+encodeURIComponent(job.report_id)),job.report_id);await loadHistory();toast('Validation complete. Report saved locally.');return;
    }
    if(job.state==='error') {setBusy(false);$('progress-panel').hidden=true;notice(job.error||'Unable to complete this validation.');return;}
    state.poll=setTimeout(()=>watchJob(id),1500);
  } catch(error) {setBusy(false);notice(error.message+' The server may have restarted.');}
}

async function runValidation(event, kind = 'international') {
  event.preventDefault();notice('');
  if(state.busy)return;
  if(kind==='singles' && !$('singles-date').reportValidity())return;
  if(kind==='lastfm' && !$('lastfm-date').reportValidity())return;
  setView('validation');setBusy(true);$('progress-panel').hidden=false;
  $('progress-fill').style.width='0%';$('progress-percentage').textContent='0%';$('progress-title').textContent='Preparing validation…';
  state.events=[];renderActivity();
  try {
    const selection = {date:$('date-input').value,chart:$('chart-select').value,sample:$('sample-select').value};
    const routes = {
      international: ['/api/runs', selection],
      singles: ['/api/usa-singles', {date: $('singles-date').value}],
      lastfm: ['/api/lastfm-runs', {date: $('lastfm-date').value}],
      billboard: ['/api/billboard-runs', {}]
    };
    const [path, body] = routes[kind];
    if (kind !== 'international' && state.config.rank_selection) {
      body.sample = $(kind+'-sample').value;
      if (kind === 'lastfm') body.chart = $('lastfm-chart').value;
    }
    const result=await api(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    watchJob(result.job_id);
  } catch(error) {
    if(error.data?.job_id){notice('Another validation is running. Showing its progress.');watchJob(error.data.job_id);return;}
    setBusy(false);$('progress-panel').hidden=true;notice(error.message);
  }
}

function setTab(tab) {
  state.tab=tab;
  if(tab==='website')showWebsiteRecord();
  for(const name of ['comparison','records','website','activity']) $(name+'-tab').hidden=name!==tab;
  document.querySelectorAll('.panel-tab').forEach(button=>{const selected=button.dataset.tab===tab;button.classList.toggle('selected',selected);button.setAttribute('aria-selected',String(selected));});
}

function setView(view) {
  const history=view==='history';
  $('history-view').hidden=!history;$('validation-view').hidden=history;
  $('nav-validation').classList.toggle('active',!history);$('nav-history').classList.toggle('active',history);
  $('page-title').textContent=history?'Saved reports':'Chart validation';
  $('breadcrumb-page').textContent=history?'Saved reports':'Chart validation';
  $('page-description').textContent=history?'Your previous comparisons, ready to revisit.':'One place to check your database against the official chart sources.';
}

async function openSavedReport(id, restoreSelection = () => true) {
  try {
    notice('');const report=await api('/api/reports/'+encodeURIComponent(id));
    const kind = {TOP40CHARTSDB:'singles', LASTFM_NEW:'lastfm', BILLBOARDRT:'billboard'}[report.origin];
    if (!state.busy && kind && restoreSelection()) restoreMonitor(kind, report.date, report.sample_mode, report.chart_selection);
    if(!state.busy && restoreSelection() && !['BILLBOARDRT','TOP40CHARTSDB','LASTFM_NEW'].includes(report.origin)) {
      $('date-input').value=report.date;
      $('chart-select').value=report.charts.length===1?report.charts[0].chart:'__all__';
      $('sample-select').value=report.sample_mode || 'both';
      await refreshPreview();
    }
    state.events=[];showReport(report,id);setView('validation');setTab('comparison');window.scrollTo({top:0,behavior:'smooth'});
  }catch(error){notice(error.message);}
}

async function loadHistory() {
  try {
    state.history=await api('/api/history');$('history-count').textContent=state.history.length;
    for (const [origin, linkId] of [['dashboard', 'latest-international'], ['BILLBOARDRT', 'latest-billboard'], ['TOP40CHARTSDB', 'latest-singles'], ['LASTFM_NEW', 'latest-lastfm']]) {
      const latest = state.history.find(item => item.origin === origin);
      const link = $(linkId);
      link.hidden = !latest;
      if (latest) link.href = '/?report=' + encodeURIComponent(latest.id);
    }
    $('recent-reports').className=state.history.length?'':'recent-empty';
    $('recent-reports').innerHTML=state.history.length?state.history.slice(0,3).map(item=>`<button class="recent-item" data-report="${esc(item.id)}"><span class="recent-icon">${icon('sheet')}</span><span><strong>${item.origin === 'BILLBOARDRT' ? 'Billboard · ' : item.origin === 'LASTFM_NEW' ? 'Last.fm · ' : ''}${esc(item.chart)}</strong><small>${esc(dateLabel(item.date))} · ${item.records} records</small></span><span class="recent-arrow">↗</span></button>`).join(''):'No saved reports yet.';
    $('history-content').innerHTML=state.history.length?`<div class="history-table"><table><thead><tr><th>DATE</th><th>CHART</th><th>RECORDS</th><th>FIELD RESULTS</th><th></th></tr></thead><tbody>${state.history.map(item=>`<tr><td>${esc(dateLabel(item.date))}</td><td>${item.origin === 'BILLBOARDRT' ? 'Billboard · ' : item.origin === 'LASTFM_NEW' ? 'Last.fm · ' : ''}${esc(item.chart)}${item.chart_count>1?` <small>(${item.chart_count})</small>`:''}</td><td>${item.records}</td><td><span class="history-counts"><span class="status-pill correct">✓ ${item.counts.correct||0}</span><span class="status-pill incorrect">✕ ${item.counts.incorrect||0}</span><span class="status-pill unverified">– ${item.counts.unverified||0}</span></span></td><td><button data-report="${esc(item.id)}">View report ↗</button></td></tr>`).join('')}</tbody></table></div>`:'<div class="empty-text">No validation reports saved yet. Run your first comparison to get started.</div>';
  }catch(error){$('recent-reports').textContent='Reports could not be loaded.';}
}

function todayInIST() {
  const parts=new Intl.DateTimeFormat('en-US',{timeZone:'Asia/Kolkata',year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(new Date());
  const part=type=>parts.find(p=>p.type===type).value;
  return `${part('year')}-${part('month')}-${part('day')}`;
}

function renderCreationSummary(summary) {
  state.crawlSummary=summary;
  const complete=summary.charts_with_new_records===summary.total_charts;
  const period=summary.date===todayInIST()?'today':'on '+dateLabel(summary.date);
  const itemStatus='New rows stored';
  const missingStatus='No new rows';
  $('crawl-day').textContent=dateLabel(summary.date);
  $('crawl-results').hidden=false;
  $('crawl-message').textContent='';
  $('crawl-results').innerHTML=`<div class="crawl-verdict ${complete?'complete':'incomplete'}"><strong>${summary.charts_with_new_records+' of '+summary.total_charts+' charts have new rows '+esc(period)}</strong></div><div class="crawl-status-grid">${summary.charts.map(row=>{
    // Keep the database wall time: created_at has no supplied timezone offset.
    const timestamp=String(row.last_created || '').match(/^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})/);
    const crawlTime=row.records_created?`<small class="crawl-timestamp" title="Latest created_at for this chart on the selected date; database time">${timestamp?`Latest: <time datetime="${esc(timestamp[1]+'T'+timestamp[2])}">${esc(dateLabel(timestamp[1]))} · ${esc(timestamp[2])}</time>`:'Creation time unavailable'}</small>`:'';
    return `<div class="crawl-status ${row.records_created?'done':'missing'}"><span aria-hidden="true">${row.records_created?'✅':'❌'}</span><strong>${esc(row.chart)}</strong><small>${row.records_created?itemStatus:missingStatus}</small>${crawlTime}</div>`;
  }).join('')}</div>`;
}

async function watchCreationSummary(id) {
  clearTimeout(state.poll);
  setBusy(true);$('run-button').innerHTML=icon('play')+'<span>Run validation</span>';$('progress-panel').hidden=true;
  try {
    const job=await api('/api/jobs/'+encodeURIComponent(id));
    if(job.kind!=='crawl-summary')return watchJob(id);
    $('crawl-day').textContent=dateLabel(job.date);
    $('crawl-status-date').value=job.date;
    $('crawl-message').textContent=job.events.at(-1)?.message||'Reading creation counts…';
    if(job.state==='complete'){setBusy(false);renderCreationSummary(job.summary);return;}
    if(job.state==='error'){setBusy(false);$('crawl-message').textContent=job.error||'Summary could not be loaded.';return;}
    state.poll=setTimeout(()=>watchCreationSummary(id),1500);
  }catch(error){setBusy(false);$('crawl-message').textContent=error.message;}
}

async function loadCreationSummary() {
  if(state.busy)return;
  const day=$('crawl-status-date').value;
  if(!day){$('crawl-message').textContent='Choose a date first.';return;}
  $('crawl-day').textContent=dateLabel(day);
  $('crawl-results').hidden=true;
  setBusy(true);$('run-button').innerHTML=icon('play')+'<span>Run validation</span>';
  $('crawl-message').textContent='Checking chart status for '+day+'…';
  try {
    while (true) {
      let activeId;
      try {
        const job = await api('/api/crawl-summary', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({date:day})});
        watchCreationSummary(job.job_id);
        return;
      } catch (error) {
        activeId = error.data?.job_id;
        if (!activeId) throw error;
      }
      let active = await api('/api/jobs/' + encodeURIComponent(activeId));
      if (active.kind === 'crawl-summary' && active.date === day) {
        watchCreationSummary(activeId);
        return;
      }
      $('crawl-message').textContent = 'Waiting for the active database task. Your status check will start automatically.';
      while (active.state === 'running' || active.state === 'queued') {
        await new Promise(resolve => setTimeout(resolve, 3000));
        active = await api('/api/jobs/' + encodeURIComponent(activeId));
      }
    }
  }catch(error){setBusy(false);$('crawl-message').textContent=error.message;}
}

function updateChartOptions(config) {
  const selected = $('chart-select').value;
  state.config = {...state.config, ...config};
  $('chart-select').innerHTML=config.charts.map(c=>`<option value="${esc(c.name)}">${countries[c.name]||'◉'} ${esc(c.name)}</option>`).join('')+`<option value="__all__">🌐 All ${config.charts.length} charts</option>`;
  if(selected==='__all__'||config.charts.some(c=>c.name===selected))$('chart-select').value=selected;
  $('source-count').textContent=config.charts.length+' chart queries · Google Sheets';
  $('chart-sync-status').textContent=config.charts.length+' charts · '+(config.refreshed_at?'Last refreshed '+dateLabel(config.refreshed_at,{day:'numeric',month:'short',hour:'2-digit',minute:'2-digit'}):'Saved chart list');
}

async function refreshCharts(automatic = false) {
  const button=$('refresh-charts');
  button.disabled=true;button.textContent='Refreshing charts…';$('run-button').disabled=true;notice('');
  try {
    const config=await api('/api/charts/refresh',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
    updateChartOptions(config);
    await refreshPreview();
    if(!automatic)toast(config.charts.length+' charts loaded from Google Sheet.');
  }catch(error){
    $('chart-sync-status').textContent='Showing saved chart list. '+error.message;
    if(automatic)await refreshPreview();
    else notice(error.message);
  }
  finally{button.disabled=state.busy;button.innerHTML=icon('refresh')+'Refresh charts from Google Sheet';$('run-button').disabled=state.busy;}
}

function readLastfmTable(html) {
  const template = document.createElement('template');
  template.innerHTML = html;
  const root = template.content;
  const heading = (root.querySelector('h1') || root).textContent.replace(/\s+/g, ' ').match(/(?:Top artists|Trending tracks), [0-9]{1,2} [A-Za-z]{3} [–-] [0-9]{1,2} [A-Za-z]{3}/i);
  const tracks = /^Trending tracks/i.test(heading?.[0] || '');
  const lines = [];
  for (const row of root.querySelectorAll('tr')) {
    const rank = row.querySelector('td.rank')?.textContent.trim();
    if (!rank) continue;
    const link = row.querySelector('a.chart-cover-link[href], a[href*="/music/"]');
    if (!link) throw new Error('Missing chart link. Copy the complete chart.');
    const url = new URL(link.getAttribute('href'), 'https://www.last.fm');
    if (url.origin !== 'https://www.last.fm' || !url.pathname.startsWith('/music/') || url.search || url.hash) throw new Error('Unexpected chart link.');
    const name = (row.querySelector('.chart-item__primary-name') || link).textContent.trim();
    const artist = row.querySelector('.chart-item__secondary-name')?.textContent.trim();
    if (!name || (tracks && !artist)) throw new Error('Missing title or artist. Choose the saved HTML page.');
    lines.push((tracks ? [rank,artist,name,url.pathname] : [rank,name,url.pathname]).join('\t'));
  }
  if (!heading || lines.length !== (tracks ? 50 : 100)) throw new Error('Include the English heading and all 100 artists or 50 tracks.');
  return [heading[0], ...lines].join('\n');
}

function setupArtistImport() {
  const message = $('artist-message'), table = $('artist-table');
  function parse(html) {
    table.value = '';
    try {
      if (html.length > 5000000) throw new Error('Page exceeds 5 MB.');
      table.value = readLastfmTable(html);
      message.textContent = table.value.startsWith('Trending') ? '50 track positions ready for comparison.' : '100 artist positions ready for comparison.';
    } catch (error) { message.textContent = error.message; }
  }
  table.addEventListener('paste', event => {
    const html = event.clipboardData.getData('text/html');
    if (html) { event.preventDefault(); parse(html); }
  });
  $('artist-file').addEventListener('change', async event => {
    const file = event.target.files[0];
    if (!file) return;
    if (file.size > 5000000) { message.textContent = 'Page exceeds 5 MB.'; table.value = ''; return; }
    parse(await file.text());
  });
  $('compare-artists').addEventListener('click', async () => {
    if (state.report?.origin !== 'LASTFM_NEW') { message.textContent = 'Open a Last.fm report first.'; return; }
    const report_id = state.reportId;
    const lines = table.value.trim().split(/\r?\n/);
    const tracks = /^Trending tracks,/i.test(lines[0]);
    if (tracks && !state.config.lastfm_tracks_import) {
      message.textContent = 'Restart ChartWatch to enable Trending Tracks imports.';
      return;
    }
    if (lines.length !== (tracks ? 51 : 101) || !lines.slice(1).every((line,i) => line.startsWith(String(i+1)+'\t') && line.includes('\t/music/'))) {
      message.textContent = 'Use the complete English chart table with Last.fm links.';
      return;
    }
    $('compare-artists').disabled = true;
    try {
      const result = await api(tracks ? '/api/lastfm-tracks' : '/api/lastfm-artists', {method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({report_id,text:table.value})});
      await openSavedReport(result.report_id);
      await loadHistory();
    } catch(error) { message.textContent = error.message; }
    finally { $('compare-artists').disabled = false; }
  });
}

async function init() {
  setupArtistImport();
  $('load-crawl').addEventListener('click',loadCreationSummary);
  $('crawl-status-date').addEventListener('change',()=>{$('crawl-results').hidden=true;$('crawl-message').textContent='Click Check status to read the selected date.';});
  $('refresh-charts').addEventListener('click',()=>refreshCharts());
  $('validation-form').addEventListener('submit',runValidation);
  $('singles-button').addEventListener('click',event=>runValidation(event,'singles'));
  $('lastfm-button').addEventListener('click',event=>runValidation(event,'lastfm'));
  $('billboard-button').addEventListener('click',event=>runValidation(event,'billboard'));
  let selectionChanged = false;
  for(const id of ['date-input','chart-select','sample-select']) $(id).addEventListener('change',()=>{selectionChanged=true;notice('');refreshPreview();});
  $('website-record').addEventListener('change',()=>showWebsiteRecord());
  document.addEventListener('click',event=>{const link=event.target.closest('[data-website]');if(!link)return;event.preventDefault();const index=state.websiteRecords.findIndex(source=>safeURL(source.url)===link.dataset.website && source.charts.has(link.dataset.chart));if(index<0)return;$('website-record').value=String(index);setTab('website');showWebsiteRecord(link.dataset.rank);});
  document.querySelectorAll('[data-metric-filter]').forEach(button => button.addEventListener('click', () => toggleMetricFilter(button.dataset.metricFilter)));
  $('status-filter').addEventListener('change',()=>{state.metricFilter=$('status-filter').value==='all'?null:$('status-filter').value;syncMetricFilters();renderComparison();});$('field-search').addEventListener('input',renderComparison);
  document.querySelectorAll('.panel-tab').forEach(button=>button.addEventListener('click',()=>setTab(button.dataset.tab)));
  $('nav-validation').addEventListener('click',()=>setView('validation'));
  for(const id of ['nav-history','view-all-reports']) $(id).addEventListener('click',()=>setView('history'));
  $('refresh-history').addEventListener('click',()=>loadHistory().then(()=>toast('Report list refreshed.')));
  document.addEventListener('click',event=>{const button=event.target.closest('[data-report]');if(button)openSavedReport(button.dataset.report);});
  $('copy-query').addEventListener('click',async()=>{try{await navigator.clipboard.writeText(state.queries.map(q=>q.sql).join('\n\n'));toast('Query copied.');}catch{toast('Select and copy the query from the preview.');}});
  $('download-json').addEventListener('click',()=>{if(!state.report)return;const url=URL.createObjectURL(new Blob([JSON.stringify(state.report,null,2)],{type:'application/json'}));const a=document.createElement('a');a.href=url;a.download='chart-validation-'+state.report.date+'.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),2000);});
  try {
    const config=await api('/api/config');state.config=config;
    setupRankControls(config);
    if (!config.lastfm_import) {
      $('artist-message').textContent = 'Restart the local dashboard to enable saving new website captures.';
      $('compare-artists').disabled = true;
    }
    $('date-input').value=config.today;
    $('singles-date').value=config.today;
    $('lastfm-date').value=config.today;
    $('crawl-day').textContent=dateLabel(config.today);
    $('crawl-status-date').value=config.today;
    updateChartOptions(config);
    for(const id of ['sidebar-sheet','source-link']) $(id).href=config.spreadsheet_url;
    const requestedReport = new URLSearchParams(location.search).get('report');
    await Promise.all([config.active_job || requestedReport ? refreshPreview() : refreshCharts(true),loadHistory()]);
    if (/^[a-f0-9]{20}$/.test(requestedReport || '')) {
      await openSavedReport(requestedReport);
      return;
    }
    if(config.active_job) {
      const job=await api('/api/jobs/'+config.active_job);
      if(job.kind==='crawl-summary'){watchCreationSummary(job.id);return;}
      if(['singles','lastfm','billboard'].includes(job.kind)) {
        restoreMonitor(job.kind, job.date, job.sample, job.chart);
      } else {
        $('date-input').value=job.date;
        $('chart-select').value=job.chart;
        $('sample-select').value=job.sample;
      }
      setBusy(true);
      $('progress-panel').hidden=false;
      watchJob(job.id);
    } else {
      const recent=state.history.find(item=>item.origin==='dashboard'&&item.date===config.today);
      if(recent)await openSavedReport(recent.id,()=>!selectionChanged);
    }
  }catch(error){notice('Dashboard configuration could not be loaded: '+error.message);$('run-button').disabled=true;}
}
init();
