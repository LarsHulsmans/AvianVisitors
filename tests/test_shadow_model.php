<?php
declare(strict_types=1);

// The website's model switch: birdnet-api.php answering from what the second
// model heard (compare.db, scripts/utils/shadow.py) instead of birds.db.
define('AVIAN_BIRDNET_API_LIBRARY_ONLY', true);
require dirname(__DIR__) . '/avian/api/birdnet-api.php';

$checks = 0;
function checkShadow(bool $condition, string $message): void {
    global $checks;
    $checks++;
    if (!$condition) {
        fwrite(STDERR, "FAIL: {$message}\n");
        exit(1);
    }
}

$folder = sys_get_temp_dir() . '/avian-shadow-model-' . bin2hex(random_bytes(6));
mkdir($folder . '/Extracted/By_Date', 0700, true);
mkdir($folder . '/Shadow');
register_shutdown_function(function () use ($folder): void {
    foreach (['/Shadow/compare.db', '/birds.db', '/birdnet.conf'] as $file) @unlink($folder . $file);
    foreach (['/Shadow', '/Extracted/By_Date', '/Extracted', ''] as $dir) @rmdir($folder . $dir);
});
$server = ['AVIAN_EXTRACTED_ROOT' => $folder . '/Extracted'];
putenv('AVIAN_EXTRACTED_ROOT=' . $folder . '/Extracted');

checkShadow(shadow_model_db($server) === null, 'no second model without a comparison database');

// The schema shadow.py writes.
$compare = new SQLite3($folder . '/Shadow/compare.db');
$compare->exec('CREATE TABLE recordings (recording TEXT PRIMARY KEY, date TEXT, time TEXT, main_model TEXT,
    shadow_model TEXT, main_seconds REAL, shadow_seconds REAL)');
$compare->exec('CREATE TABLE candidates (recording TEXT, date TEXT, time TEXT, start REAL, model TEXT,
    sci_name TEXT, com_name TEXT, confidence REAL)');
$compare->exec('CREATE TABLE clips (recording TEXT, start REAL, clip TEXT, PRIMARY KEY (recording, start))');
checkShadow(shadow_model_names($folder . '/Shadow/compare.db') === null, 'no model names before the first recording');
$compare->exec("INSERT INTO recordings VALUES ('a.wav', '2026-12-26', '06:46:19',
    'BirdNET_GLOBAL_6K_V2.4_Model_FP16', 'BirdNET_GLOBAL_12K_V3.0_Model_FP16', 1.1, 5.8)");
$compare->exec("INSERT INTO candidates VALUES
    ('a.wav', '2026-12-26', '06:46:19', 0.0, 'main',   'Pica pica',          'Ekster',    0.91),
    ('a.wav', '2026-12-26', '06:46:19', 0.0, 'shadow', 'Pica pica',          'Ekster',    0.88),
    ('a.wav', '2026-12-26', '06:46:22', 3.0, 'shadow', 'Erithacus rubecula', 'Roodborst', 0.76),
    ('a.wav', '2026-12-26', '06:46:25', 6.0, 'shadow', 'Erithacus rubecula', 'Roodborst', 0.70),
    ('a.wav', '2026-12-26', '06:46:28', 9.0, 'shadow', 'Spinus spinus',      'Sijs',      0.41)");
$compare->exec("INSERT INTO clips VALUES
    ('a.wav', 0.0, 'By_Date/2026-12-26/Ekster/Ekster-91-2026-12-26-birdnet-06:46:19.mp3'),
    ('a.wav', 3.0, 'Shadow/2026-12-26/a-3.mp3')");
$compare->close();

checkShadow(shadow_model_db($server) === $folder . '/Shadow/compare.db', 'the comparison database is found next to the recordings');
checkShadow(shadow_model_names($folder . '/Shadow/compare.db') === ['main' => 'BirdNET 2.4', 'shadow' => 'BirdNET+ 3.0'],
    'the two models carry their short names');

$birds = new SQLite3($folder . '/birds.db');
$birds->exec('CREATE TABLE detections (Date DATE, Time TIME, Sci_Name TEXT, Com_Name TEXT, Confidence REAL, File_Name TEXT)');
$birds->exec("INSERT INTO detections VALUES ('2026-12-26', '06:46:19', 'Pica pica', 'Ekster', 0.91,
    'Ekster-91-2026-12-26-birdnet-06:46:19.mp3')");
$birds->close();

// As birdnet-api.php does it: read-only, attached before the transaction.
$db = new SQLite3($folder . '/birds.db', SQLITE3_OPEN_READONLY);
shadow_model_attach($db, $folder . '/Shadow/compare.db');
$db->exec('BEGIN');
$scope = null;
educator_scope_detection_table($db, $scope);
checkShadow($db->querySingle('SELECT COUNT(*) FROM detections') === 1, 'the station model answers until the second one is asked for');
shadow_model_detections($db, 0.7);

$rows = [];
$result = $db->query('SELECT Date, Time, Sci_Name, Com_Name, Confidence, File_Name FROM detections ORDER BY Time');
while ($row = $result->fetchArray(SQLITE3_NUM)) $rows[] = $row;
checkShadow($rows === [
    ['2026-12-26', '06:46:19', 'Pica pica', 'Ekster', 0.88, 'Ekster-91-2026-12-26-birdnet-06:46:19.mp3'],
    ['2026-12-26', '06:46:22', 'Erithacus rubecula', 'Roodborst', 0.76, ''],
    ['2026-12-26', '06:46:25', 'Erithacus rubecula', 'Roodborst', 0.70, ''],
], 'detections are the second model\'s candidates from the cutoff up, with audio only where the station kept a clip');
checkShadow($db->querySingle('SELECT COUNT(DISTINCT detection_id) FROM detections') === 3, 'every row has its own id');
checkShadow($db->querySingle('SELECT COUNT(*) FROM main.detections') === 1, 'the station\'s own table is untouched');

// The queries of birdnet-api.php run against it unchanged.
$window = recentWindow($db, 24, ['anchor' => '2026-12-26 07:00:00', 'is_today' => true], false, false, true);
checkShadow(activityByHour($db, $window) === [['hour' => '2026-12-26 06', 'n' => 3, 'species' => 2]],
    'the activity graph counts the second model\'s detections');
$db->exec('COMMIT');
$db->close();

file_put_contents($folder . '/birdnet.conf', "CONFIDENCE=0.7\nSENSITIVITY=1.25\n");
checkShadow(shadowModelCutoff($folder . '/birdnet.conf') === 0.7, 'the cutoff is the station\'s own by default');
file_put_contents($folder . '/birdnet.conf', "CONFIDENCE=0.7\nSHADOW_CONFIDENCE=\"0.65\"\n");
checkShadow(shadowModelCutoff($folder . '/birdnet.conf') === 0.65, 'SHADOW_CONFIDENCE sets a cutoff of its own');
file_put_contents($folder . '/birdnet.conf', "SHADOW_CONFIDENCE=0.05\n");
checkShadow(shadowModelCutoff($folder . '/birdnet.conf') === 0.25, 'the cutoff stays within what is stored');
checkShadow(shadowModelCutoff($folder . '/missing.conf') === 0.7, 'a missing configuration falls back to 0.7');

echo "shadow model tests passed ({$checks} checks)\n";
