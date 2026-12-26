<?php
// AvianVisitors - the second model that listens along with the station's own
// (SHADOW_MODEL in birdnet.conf, scripts/utils/shadow.py). Shared by the menu
// and by birdnet-api.php, which can answer from what that model heard.

declare(strict_types=1);

require_once __DIR__ . '/educator-scope.php';

/** The comparison database, or null when no second model has listened along. */
function shadow_model_db(array $server): ?string {
    $extracted = educator_configured_extracted_root($server);
    if ($extracted === null) return null;
    $path = dirname($extracted) . '/Shadow/compare.db';
    return is_file($path) ? $path : null;
}

function shadow_model_short_name(string $model): string {
    if (str_contains($model, 'V3.0')) return 'BirdNET+ 3.0';
    if (str_contains($model, 'V2.4')) return 'BirdNET 2.4';
    return $model;
}

/** The two models of the newest compared recording, as ['main' => name, 'shadow' => name], or null. */
function shadow_model_names(string $dbPath): ?array {
    try {
        $db = new SQLite3($dbPath, SQLITE3_OPEN_READONLY);
        $db->busyTimeout(2000);
        $row = @$db->querySingle('SELECT main_model, shadow_model FROM recordings ORDER BY rowid DESC LIMIT 1', true);
        $db->close();
    } catch (Throwable $error) {
        return null;
    }
    if (!is_array($row) || !is_string($row['main_model'] ?? null) || !is_string($row['shadow_model'] ?? null)) {
        return null;
    }
    return [
        'main' => shadow_model_short_name($row['main_model']),
        'shadow' => shadow_model_short_name($row['shadow_model']),
    ];
}

/** Open the comparison database next to birds.db. ATTACH does not run inside a transaction: call this before BEGIN. */
function shadow_model_attach(SQLite3 $db, string $dbPath): void {
    $statement = $db->prepare('ATTACH DATABASE :path AS shadow');
    if (!$statement) throw new RuntimeException('could not open the second model\'s results');
    $statement->bindValue(':path', $dbPath, SQLITE3_TEXT);
    if (!$statement->execute()) throw new RuntimeException('could not open the second model\'s results');
}

/**
 * Make `detections` in this connection what the second model heard at or above
 * the cutoff, in place of the station's own table.
 *
 * A window has audio when the station saved a clip of it for a detection of
 * its own; the other clips are for the station's admin only (model-compare.php).
 */
function shadow_model_detections(SQLite3 $db, float $cutoff): void {
    educator_scope_drop_temp_detections($db);
    $created = $db->exec(
        'CREATE TEMP TABLE detections AS '
        . 'SELECT c.rowid AS detection_id, c.date AS Date, c.time AS Time, c.sci_name AS Sci_Name, '
        . 'c.com_name AS Com_Name, c.confidence AS Confidence, '
        // The clip's file name: what is left after the folders in front of it.
        . "CASE WHEN substr(k.clip, 1, 8) = 'By_Date/' "
        . "THEN replace(k.clip, rtrim(k.clip, replace(k.clip, '/', '')), '') ELSE '' END AS File_Name "
        . 'FROM shadow.candidates c '
        . 'LEFT JOIN shadow.clips k ON k.recording = c.recording AND k.start = c.start '
        . "WHERE c.model = 'shadow' AND c.confidence >= " . sprintf('%.4F', $cutoff)
    );
    if (!$created) throw new RuntimeException('could not read the second model\'s results');
}
