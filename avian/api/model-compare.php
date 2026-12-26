<?php
// AvianVisitors - model test page.
//
// Shows how a second model (SHADOW_MODEL in birdnet.conf) compares with the
// model that runs the station, from the database scripts/utils/shadow.py
// fills. Included by birdnet-api.php for ?action=model-compare; station
// admins only.
//
//   (no view)   the page
//   view=data   &days=N &main=<cutoff> &shadow=<cutoff>: the comparison as JSON
//   view=clip   &clip=<date>/<file>: one clip the station itself did not save

declare(strict_types=1);

require_once __DIR__ . '/admin-auth.php';
require_once __DIR__ . '/educator-scope.php';

avian_require_admin();

header('Cache-Control: no-store');
header('Referrer-Policy: no-referrer');
header('X-Content-Type-Options: nosniff');

$modelCompareExtracted = educator_configured_extracted_root($_SERVER);
$modelCompareDir = $modelCompareExtracted === null ? null : dirname($modelCompareExtracted) . '/Shadow';
$modelCompareView = is_string($_GET['view'] ?? null) ? $_GET['view'] : '';

function modelCompareCutoff(string $key): float {
    $value = $_GET[$key] ?? null;
    if (!is_string($value) || preg_match('/\A0?\.\d{1,2}\z|\A[01]\z/D', $value) !== 1) return 0.7;
    return min(1.0, max(0.25, (float)$value));
}

if ($modelCompareView === 'clip') {
    $clip = $_GET['clip'] ?? null;
    if ($modelCompareDir === null || !is_string($clip)
        || preg_match('~\A\d{4}-\d{2}-\d{2}/[A-Za-z0-9_:.-]{1,120}\.(mp3|wav|flac|ogg)\z~D', $clip, $match) !== 1) {
        avian_api_fail(400, 'invalid clip');
    }
    $root = realpath($modelCompareDir . '/clips');
    $path = realpath($modelCompareDir . '/clips/' . $clip);
    if (!is_string($root) || !is_string($path) || !str_starts_with($path, $root . '/') || !is_file($path)) {
        avian_api_fail(404, 'clip not found');
    }
    $size = filesize($path);
    $first = 0;
    $last = $size - 1;
    // Safari only plays audio it can request in ranges.
    if (preg_match('/\Abytes=(\d*)-(\d*)\z/D', (string)($_SERVER['HTTP_RANGE'] ?? ''), $range) === 1
        && ($range[1] !== '' || $range[2] !== '')) {
        if ($range[1] === '') {
            $first = max(0, $size - (int)$range[2]);
        } else {
            $first = (int)$range[1];
            if ($range[2] !== '') $last = min($last, (int)$range[2]);
        }
        if ($first > $last) {
            http_response_code(416);
            header("Content-Range: bytes */$size");
            exit;
        }
        http_response_code(206);
        header("Content-Range: bytes $first-$last/$size");
    }
    $types = ['mp3' => 'audio/mpeg', 'wav' => 'audio/wav', 'flac' => 'audio/flac', 'ogg' => 'audio/ogg'];
    header('Content-Type: ' . $types[$match[1]]);
    header('Accept-Ranges: bytes');
    header('Content-Length: ' . ($last - $first + 1));
    $handle = fopen($path, 'rb');
    fseek($handle, $first);
    echo fread($handle, $last - $first + 1);
    fclose($handle);
    exit;
}

if ($modelCompareView === 'data') {
    header('Content-Type: application/json; charset=utf-8');
    $dbPath = $modelCompareDir === null ? null : $modelCompareDir . '/compare.db';
    if ($dbPath === null || !is_file($dbPath)) {
        echo json_encode(['ok' => true, 'running' => false]);
        exit;
    }
    $days = (int)($_GET['days'] ?? 14);
    $days = min(90, max(1, $days));
    $main = modelCompareCutoff('main');
    $shadow = modelCompareCutoff('shadow');
    try {
        $db = new SQLite3($dbPath, SQLITE3_OPEN_READONLY);
        $db->busyTimeout(4000);
        $db->enableExceptions(true);
        $from = $db->querySingle("SELECT date(max(date), '-" . ($days - 1) . " days') FROM recordings");
        if (!is_string($from)) {
            echo json_encode(['ok' => true, 'running' => false]);
            exit;
        }

        // One row per window and species, with each model's score (0 when it stayed below 0.25).
        $pairs = "
          WITH m AS (SELECT * FROM candidates WHERE model = 'main' AND date >= :from),
               s AS (SELECT * FROM candidates WHERE model = 'shadow' AND date >= :from),
               pairs AS (
                 SELECT coalesce(m.recording, s.recording) AS recording, coalesce(m.start, s.start) AS start,
                        coalesce(m.date, s.date) AS date, coalesce(m.time, s.time) AS time,
                        coalesce(m.sci_name, s.sci_name) AS sci_name, coalesce(m.com_name, s.com_name) AS com_name,
                        coalesce(m.confidence, 0) AS main, coalesce(s.confidence, 0) AS shadow
                 FROM m FULL OUTER JOIN s
                   ON m.recording = s.recording AND m.start = s.start AND m.sci_name = s.sci_name)";
        $counts = "coalesce(sum(main >= :main AND shadow >= :shadow), 0) AS both,
                   coalesce(sum(main >= :main AND shadow < :shadow), 0) AS main_only,
                   coalesce(sum(main < :main AND shadow >= :shadow), 0) AS shadow_only";
        $run = function (string $sql, array $extra = []) use ($db, $from, $main, $shadow): array {
            $statement = $db->prepare($sql);
            $statement->bindValue(':from', $from, SQLITE3_TEXT);
            if (str_contains($sql, ':main')) $statement->bindValue(':main', $main, SQLITE3_FLOAT);
            if (str_contains($sql, ':shadow')) $statement->bindValue(':shadow', $shadow, SQLITE3_FLOAT);
            foreach ($extra as $key => $value) $statement->bindValue($key, $value);
            $result = $statement->execute();
            $rows = [];
            while (($row = $result->fetchArray(SQLITE3_ASSOC)) !== false) $rows[] = $row;
            return $rows;
        };

        $totals = $run("$pairs SELECT $counts FROM pairs")[0];
        $species = $run("$pairs SELECT sci_name, max(com_name) AS com_name, $counts FROM pairs
                         GROUP BY sci_name HAVING both + main_only + shadow_only > 0
                         ORDER BY both + main_only + shadow_only DESC");
        $daily = $run("$pairs SELECT date, $counts FROM pairs GROUP BY date ORDER BY date DESC");
        // Where exactly one model reports the species, and what the other one made of the same window.
        $differences = $run("$pairs
          SELECT pairs.*, clips.clip,
                 (SELECT com_name || ' ' || printf('%.2f', confidence) FROM candidates other
                   WHERE other.recording = pairs.recording AND other.start = pairs.start
                     AND other.model = CASE WHEN pairs.main >= :main THEN 'shadow' ELSE 'main' END
                     AND other.sci_name <> pairs.sci_name
                   ORDER BY confidence DESC LIMIT 1) AS other_heard
          FROM pairs LEFT JOIN clips ON clips.recording = pairs.recording AND clips.start = pairs.start
          WHERE (main >= :main) <> (shadow >= :shadow)
          ORDER BY date DESC, time DESC LIMIT 400");
        $station = $run("SELECT count(*) AS recordings, min(date) AS first, max(date || ' ' || time) AS last,
                                round(avg(main_seconds), 2) AS main_seconds,
                                round(avg(shadow_seconds), 2) AS shadow_seconds,
                                round(max(main_seconds + shadow_seconds), 1) AS slowest
                         FROM recordings WHERE date >= :from")[0];
        $models = $db->querySingle('SELECT main_model, shadow_model FROM recordings ORDER BY rowid DESC LIMIT 1', true);
        $db->close();
    } catch (Throwable $error) {
        avian_api_fail(503, 'the comparison is unavailable');
    }
    echo json_encode([
        'ok' => true, 'running' => true, 'from' => $from, 'days' => $days, 'main' => $main, 'shadow' => $shadow,
        'models' => $models, 'station' => $station, 'totals' => $totals, 'species' => $species,
        'daily' => $daily, 'differences' => $differences,
    ]);
    exit;
}

header('Content-Type: text/html; charset=utf-8');
header("Content-Security-Policy: default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    . "connect-src 'self'; media-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'");
?>
<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Model test</title>
<style>
  :root { --paper: #fcfcfb; --ink: #1a1612; --soft: #908576; --line: rgba(26,22,18,0.14); --track: #f3f2ee;
          --both: #4a3f31; --main: #b98a3e; --shadow: #3f7a8c; }
  * { box-sizing: border-box; }
  body { margin: 0 auto; padding: 2em 1.2em 4em; max-width: 900px; background: var(--paper); color: var(--ink);
         font: 16px/1.5 ui-serif, "Iowan Old Style", "Apple Garamond", Georgia, serif; }
  h1 { font-size: 1.8em; font-weight: 500; line-height: 1.2; margin: 0 0 .2em; }
  h2 { font-size: 1.15em; font-weight: 600; margin: 2.6em 0 .5em; padding-top: 1em; border-top: 1px solid var(--line); }
  p { margin: .4em 0 .9em; max-width: 46em; }
  a { color: inherit; text-decoration-color: var(--line); text-underline-offset: 3px; }
  .soft, small { color: var(--soft); }
  .mono, td.n, input, select, button { font-family: ui-monospace, "SF Mono", Menlo, monospace; font-size: .82em; }
  .controls { display: grid; grid-template-columns: auto repeat(2, minmax(0, 1fr)); gap: 1em 1.8em; align-items: end;
              margin: 1.4em 0 1em; padding: .9em 1.1em 1em; background: var(--track); border-radius: 10px; }
  .controls label { display: grid; gap: .35em; }
  .controls .mono { float: right; }
  input[type=range] { width: 100%; margin: 0; height: 2.2em; }
  #main { accent-color: var(--main); } #shadow { accent-color: var(--shadow); }
  select, button { min-height: 2.2em; padding: .3em .8em; border: 1px solid var(--line); border-radius: 6px;
                   background: var(--paper); color: var(--ink); cursor: pointer; }
  button.on { background: var(--ink); border-color: var(--ink); color: var(--paper); }
  .cards { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: .8em; }
  .card { border: 1px solid var(--line); border-radius: 10px; padding: .7em 1em .8em; line-height: 1.3; }
  .card b { display: block; font-size: 1.9em; font-weight: 500; line-height: 1.2; font-variant-numeric: tabular-nums; }
  .card b small { font-size: .45em; font-weight: 400; }
  .card.both { border-top: 4px solid var(--both); } .card.main { border-top: 4px solid var(--main); }
  .card.shadow { border-top: 4px solid var(--shadow); }
  #timing { font-size: .9em; margin-top: .9em; }
  table { border-collapse: collapse; width: 100%; font-variant-numeric: tabular-nums; }
  th, td { text-align: left; padding: .45em .9em .45em 0; border-bottom: 1px solid var(--line); vertical-align: top; }
  th { font-weight: 600; font-size: .85em; line-height: 1.3; color: var(--soft); vertical-align: bottom; }
  td.n, th.n { text-align: right; }
  td.n { white-space: nowrap; }
  th:last-child, td:last-child { padding-right: 0; }
  .counts th.n { width: 7em; }
  .counts th:last-child { width: 26%; }
  .bar { display: flex; height: .7em; border-radius: 4px; overflow: hidden; background: var(--track); margin-top: .45em; }
  .bar i { display: block; } .bar .both { background: var(--both); } .bar .main { background: var(--main); }
  .bar .shadow { background: var(--shadow); }
  .tag { display: inline-block; padding: 0 .5em; border-radius: 4px; color: #fff; font-size: .78em;
         font-family: ui-monospace, Menlo, monospace; white-space: nowrap; }
  .tag.main { background: var(--main); } .tag.shadow { background: var(--shadow); }
  .clip { padding: .8em 0; border-bottom: 1px solid var(--line); }
  .clip .head { display: flex; flex-wrap: wrap; gap: 0 .6em; align-items: baseline; }
  .clip .head small { margin-left: auto; font-variant-numeric: tabular-nums; }
  .clip .play { display: flex; flex-wrap: wrap; gap: .5em .9em; align-items: center; margin: .5em 0 .35em; }
  .clip audio { flex: 1 1 16em; max-width: 26em; min-width: 0; height: 32px; }
  .clip .answers { display: flex; }
  .clip .answers button { border-radius: 0; margin-left: -1px; white-space: nowrap; }
  .clip .answers button:first-child { border-radius: 6px 0 0 6px; margin-left: 0; }
  .clip .answers button:last-child { border-radius: 0 6px 6px 0; }
  .clip .scores { display: block; line-height: 1.4; }
  .filters { display: flex; flex-wrap: wrap; gap: .4em; margin: .8em 0 .2em; }
  #notice { padding: 1em; background: var(--track); border-radius: 10px; }
  @media (max-width: 800px) {
    /* Each row: the name, the three counts next to each other, the bar underneath. */
    .counts tr { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: .1em .6em; padding: .5em 0;
                 border-bottom: 1px solid var(--line); }
    .counts th, .counts td { border: 0; padding: 0; }
    .counts th.n { width: auto; }
    .counts th.n, .counts td.n { text-align: left; }
    .counts td:first-child, .counts td:last-child { grid-column: 1 / -1; }
    .counts th:first-child, .counts th:last-child { display: none; }
    .counts .bar { margin-top: .2em; }
  }
  @media (max-width: 600px) {
    body { padding: 1.4em .9em 3em; }
    .controls { grid-template-columns: 1fr; }
    .cards { gap: .5em; }
    .card { padding: .5em .6em .6em; font-size: .9em; }
    .card b { font-size: 1.6em; }
    .clip audio { flex-basis: 100%; max-width: none; }
    .clip .answers { flex: 1 1 100%; }
    .clip .answers button { flex: 1; padding: .3em .2em; }
  }
</style>
<h1>Model test</h1>
<p class="soft" id="subtitle">Loading…</p>
<div id="notice" hidden></div>
<div id="content" hidden>
  <div class="controls">
    <label><span>Period</span> <select id="days"><option value="1">last day</option><option value="7">7 days</option>
      <option value="14" selected>14 days</option><option value="30">30 days</option><option value="90">90 days</option>
    </select></label>
    <label><span><span class="tag main" id="mainName">main</span> cutoff <span class="mono" id="mainValue"></span></span>
      <input type="range" id="main" min="0.25" max="0.95" step="0.05" value="0.7"></label>
    <label><span><span class="tag shadow" id="shadowName">shadow</span> cutoff <span class="mono" id="shadowValue"></span></span>
      <input type="range" id="shadow" min="0.25" max="0.95" step="0.05" value="0.7"></label>
  </div>
  <div class="cards" id="cards"></div>
  <p class="soft" id="timing"></p>

  <h2>Your own ears</h2>
  <p>Neither model can grade itself. Listen to clips under “Where they differ” and say whether the named bird is
    really there. Your answers are kept in this browser and counted here.</p>
  <table id="ears"></table>

  <h2>By species</h2>
  <table id="species" class="counts"></table>

  <h2>By day</h2>
  <table id="daily" class="counts"></table>

  <h2>Where they differ</h2>
  <p class="soft">The newest 400 windows in which only one model reports the species. “The other model” shows what
    the other one heard in the same three seconds, if anything.</p>
  <div class="filters" id="filters"></div>
  <div id="differences"></div>
</div>
<script>
const api = location.pathname + '?action=model-compare';
const key = 'avian-model-test-answers';
const answers = JSON.parse(localStorage.getItem(key) || '{}');
const state = {filter: 'all', species: '', data: null};
const $ = id => document.getElementById(id);
const esc = text => String(text ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const pct = (part, whole) => whole ? (100 * part / whole).toFixed(whole >= 200 ? 1 : 0) + '%' : '–';
const shortName = name => /V3/.test(name) ? 'BirdNET+ 3.0' : /V2\.4/.test(name) ? 'BirdNET 2.4' : name;

function clipUrl(clip) {
  if (!clip) return '';
  if (clip.startsWith('By_Date/')) return '/' + clip.split('/').map(encodeURIComponent).join('/');
  return api + '&view=clip&clip=' + encodeURIComponent(clip.slice('Shadow/'.length));
}

function bar(row) {
  const total = row.both + row.main_only + row.shadow_only;
  if (!total) return '';
  return '<div class="bar">' + ['both', 'main', 'shadow'].map((kind, i) =>
    '<i class="' + kind + '" style="width:' + 100 * [row.both, row.main_only, row.shadow_only][i] / total + '%"></i>').join('') + '</div>';
}

function countsTable(target, first, rows, label) {
  $(target).innerHTML = '<tr><th>' + first + '</th><th class="n">Both</th><th class="n">Only ' + esc(state.names[0]) +
    '</th><th class="n">Only ' + esc(state.names[1]) + '</th><th></th></tr>' + rows.map(row =>
    '<tr><td>' + label(row) + '</td><td class="n">' + row.both + '</td><td class="n">' + row.main_only +
    '</td><td class="n">' + row.shadow_only + '</td><td>' + bar(row) + '</td></tr>').join('');
}

function renderEars() {
  const tally = {main: {yes: 0, no: 0}, shadow: {yes: 0, no: 0}};
  for (const row of state.data.differences) {
    const answer = answers[row.recording + '|' + row.start + '|' + row.sci_name];
    if (answer === 'yes' || answer === 'no') tally[row.main >= state.data.main ? 'main' : 'shadow'][answer]++;
  }
  $('ears').innerHTML = '<tr><th>Reported by</th><th class="n">You: bird is there</th><th class="n">You: it is not</th>' +
    '<th class="n">Right</th></tr>' + ['main', 'shadow'].map((kind, i) =>
    '<tr><td>Only ' + esc(state.names[i]) + '</td><td class="n">' + tally[kind].yes + '</td><td class="n">' + tally[kind].no +
    '</td><td class="n">' + pct(tally[kind].yes, tally[kind].yes + tally[kind].no) + '</td></tr>').join('');
}

function renderDifferences() {
  const rows = state.data.differences.filter(row => {
    const by = row.main >= state.data.main ? 'main' : 'shadow';
    return (state.filter === 'all' || state.filter === by) && (!state.species || row.sci_name === state.species);
  });
  $('differences').innerHTML = rows.length ? rows.map(row => {
    const by = row.main >= state.data.main ? 'main' : 'shadow';
    const id = row.recording + '|' + row.start + '|' + row.sci_name;
    const url = clipUrl(row.clip);
    return '<div class="clip" data-id="' + esc(id) + '"><div class="head"><span class="tag ' + by + '">only ' + esc(state.names[by === 'main' ? 0 : 1]) +
      '</span> <b>' + esc(row.com_name) + '</b> <small>' + esc(row.date) + ' ' + esc(row.time) + '</small></div><div class="play">' +
      (url ? '<audio controls preload="none" src="' + esc(url) + '"></audio>' : '<small>no clip kept</small>') +
      '<span class="answers">' + [['yes', 'It is there'], ['no', 'It is not'], ['unsure', "Can't tell"]].map(([value, text]) =>
        '<button data-answer="' + value + '"' + (answers[id] === value ? ' class="on"' : '') + '>' + text + '</button>').join(' ') +
      '</span></div><small class="scores">' + esc(state.names[0]) + ' ' + (row.main ? row.main.toFixed(2) : 'below 0.25') + ' · ' +
      esc(state.names[1]) + ' ' + (row.shadow ? row.shadow.toFixed(2) : 'below 0.25') +
      (row.other_heard ? ' · the other model: ' + esc(row.other_heard) : '') + '</small></div>';
  }).join('') : '<p class="soft">Nothing here for this selection.</p>';
}

function render() {
  const data = state.data;
  const total = data.totals.both + data.totals.main_only + data.totals.shadow_only;
  $('cards').innerHTML = [['both', 'Both models', data.totals.both], ['main', 'Only ' + state.names[0], data.totals.main_only],
    ['shadow', 'Only ' + state.names[1], data.totals.shadow_only]].map(([kind, label, count]) =>
    '<div class="card ' + kind + '"><b>' + (count || 0) + ' <small>' + pct(count, total) + '</small></b>' + esc(label) + '</div>').join('');
  $('timing').textContent = data.station.recordings + ' recordings compared since ' + data.from + ', last one ' + data.station.last +
    '. Extra work per 15-second recording: ' + (data.station.main_seconds + data.station.shadow_seconds).toFixed(1) +
    ' s on average, ' + data.station.slowest + ' s at most.';
  countsTable('species', 'Species', data.species, row =>
    '<a href="#differences" data-species="' + esc(row.sci_name) + '">' + esc(row.com_name) + '</a> <small><i>' + esc(row.sci_name) + '</i></small>');
  countsTable('daily', 'Day', data.daily, row => esc(row.date));
  $('filters').innerHTML = [['all', 'All'], ['main', 'Only ' + state.names[0]], ['shadow', 'Only ' + state.names[1]]].map(([value, text]) =>
    '<button data-filter="' + value + '"' + (state.filter === value ? ' class="on"' : '') + '>' + esc(text) + '</button>').join('') +
    (state.species ? '<button data-species="">' + esc(state.species) + ' ×</button>' : '');
  renderEars();
  renderDifferences();
}

async function load() {
  $('mainValue').textContent = (+$('main').value).toFixed(2);
  $('shadowValue').textContent = (+$('shadow').value).toFixed(2);
  const response = await fetch(api + '&view=data&days=' + $('days').value + '&main=' + (+$('main').value).toFixed(2) +
    '&shadow=' + (+$('shadow').value).toFixed(2), {credentials: 'same-origin'});
  const data = await response.json();
  if (!response.ok || !data.ok) throw new Error(data.error || 'request failed');
  if (!data.running) {
    $('subtitle').textContent = '';
    $('notice').hidden = false;
    $('notice').textContent = 'No comparison is running. Set SHADOW_MODEL in /etc/birdnet/birdnet.conf to a second ' +
      'installed model and restart birdnet_analysis; results appear here within a minute.';
    return;
  }
  state.data = data;
  state.names = [shortName(data.models.main_model), shortName(data.models.shadow_model)];
  $('mainName').textContent = state.names[0];
  $('shadowName').textContent = state.names[1];
  $('subtitle').textContent = state.names[0] + ' runs the station. ' + state.names[1] +
    ' listens to the same recordings without reporting anything.';
  $('content').hidden = false;
  render();
}

function refresh() {
  load().catch(error => { $('notice').hidden = false; $('notice').textContent = 'Could not load the comparison: ' + error.message; });
}

for (const id of ['days', 'main', 'shadow']) $(id).addEventListener('change', refresh);
for (const id of ['main', 'shadow']) $(id).addEventListener('input', () => { $(id + 'Value').textContent = (+$(id).value).toFixed(2); });
document.addEventListener('click', event => {
  const target = event.target.closest('[data-answer],[data-filter],[data-species]');
  if (!target) return;
  if (target.dataset.answer) {
    const id = target.closest('.clip').dataset.id;
    answers[id] = target.dataset.answer;
    localStorage.setItem(key, JSON.stringify(answers));
    target.parentNode.querySelectorAll('button').forEach(button => button.classList.toggle('on', button === target));
    renderEars();
    return;
  }
  if (target.dataset.filter) state.filter = target.dataset.filter;
  if (target.dataset.species !== undefined) state.species = target.dataset.species;
  render();
});
refresh();
</script>
</html>
