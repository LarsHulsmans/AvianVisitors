<?php
declare(strict_types=1);

// The frame's activity graph: detections per clock hour, in exactly the
// window the collage's `recent` list uses.
define('AVIAN_BIRDNET_API_LIBRARY_ONLY', true);
require dirname(__DIR__) . '/avian/api/birdnet-api.php';

$checks = 0;
function checkActivity(bool $condition, string $message): void {
    global $checks;
    $checks++;
    if (!$condition) {
        fwrite(STDERR, "FAIL: {$message}\n");
        exit(1);
    }
}

$db = new SQLite3(':memory:');
$db->exec('CREATE TABLE detections (Date TEXT NOT NULL, Time TEXT NOT NULL, Sci_Name TEXT NOT NULL)');
$db->exec("INSERT INTO detections VALUES
    ('2026-09-01', '15:29:59', 'Pica pica'),
    ('2026-09-01', '15:30:00', 'Pica pica'),
    ('2026-09-01', '15:30:01', 'Pica pica'),
    ('2026-09-01', '23:59:59', 'Strix aluco'),
    ('2026-09-02', '00:00:00', 'Strix aluco'),
    ('2026-09-02', '07:05:00', 'Pica pica'),
    ('2026-09-02', '07:15:00', 'Pica pica'),
    ('2026-09-02', '07:59:59', 'Corvus monedula'),
    ('2026-09-02', '15:10:00', 'Ardea cinerea'),
    ('2026-09-02', '15:30:00', 'Ardea cinerea'),
    ('2026-09-02', '15:30:01', 'Ardea cinerea')");
$now = ['anchor' => '2026-09-02 15:30:00', 'is_today' => true];

// Today: from the station's midnight up to now.
$today = activityByHour($db, recentWindow($db, 24, $now, false, false, true));
checkActivity($today === [
    ['hour' => '2026-09-02 00', 'n' => 1, 'species' => 1],
    ['hour' => '2026-09-02 07', 'n' => 3, 'species' => 2],
    ['hour' => '2026-09-02 15', 'n' => 2, 'species' => 1],
], 'today starts at midnight, skips silent hours and stops at the current second');

// Rolling 24 hours: crosses midnight, exclusive lower bound like `recent`.
$rolling = activityByHour($db, recentWindow($db, 24, $now, false, false));
checkActivity($rolling === [
    ['hour' => '2026-09-01 15', 'n' => 1, 'species' => 1],
    ['hour' => '2026-09-01 23', 'n' => 1, 'species' => 1],
    ['hour' => '2026-09-02 00', 'n' => 1, 'species' => 1],
    ['hour' => '2026-09-02 07', 'n' => 3, 'species' => 2],
    ['hour' => '2026-09-02 15', 'n' => 2, 'species' => 1],
], 'rolling window keeps hours on both sides of midnight, oldest first');

// The totals are the collage's own: the same rows `recent` counts.
foreach ([[24, true], [24, false], [3, false], [9, false]] as [$hours, $forceToday]) {
    $window = recentWindow($db, $hours, $now, false, false, $forceToday);
    $statement = $db->prepare('SELECT COUNT(*) AS n FROM detections WHERE '.$window['where']);
    foreach ($window['bind'] as $key => $value) $statement->bindValue($key, $value, SQLITE3_TEXT);
    $expected = (int)$statement->execute()->fetchArray(SQLITE3_ASSOC)['n'];
    $total = array_sum(array_column(activityByHour($db, $window), 'n'));
    checkActivity($total === $expected, "hour totals match the recent window ({$hours}h)");
}

// The station's "reset at midnight" preference clamps this the same way.
$clamped = recentWindow($db, 24, $now, true, false);
checkActivity(activityByHour($db, $clamped) === $today, 'midnight reset gives the same hours as today');

// A long window returns its newest hours when capped, still oldest first.
$capped = activityByHour($db, recentWindow($db, 24, $now, false, false), 2);
checkActivity(array_column($capped, 'hour') === ['2026-09-02 07', '2026-09-02 15'],
    'a capped result keeps the most recent hours in order');

$empty = activityByHour($db, recentWindow($db, 24, ['anchor' => '2027-01-01 12:00:00', 'is_today' => true], false, false));
checkActivity($empty === [], 'a silent window is an empty list');
$db->close();

echo "activity by hour tests passed ({$checks} checks)\n";
