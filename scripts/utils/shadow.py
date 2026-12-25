"""Score every recording with a second model, next to the one that runs the station.

Set SHADOW_MODEL in birdnet.conf to the name of another installed model to
switch this on. The station keeps reporting what its own model (MODEL) hears;
the second model's results only go to a separate database, where the model
test page compares the two. Nothing here may stop the normal analysis: every
failure is logged and swallowed.

For each recording both models' candidates are stored from a low score up, so
the comparison can be made at any cutoff afterwards. A clip is kept for every
window that either model finds interesting and the station did not save.
"""
import datetime
import logging
import os
import sqlite3
import time

from .analysis import analyzeAudioData, loadCustomSpeciesList, load_global_model, readAudioData
from .helpers import get_language, get_settings
from .models import get_model
from .reporting import extract_safe

log = logging.getLogger(__name__)

STORE_FROM = 0.25   # candidates below this score are not stored
CLIP_FROM = 0.5     # a window gets a clip when either model scores a species this high
MAX_CLIPS_MB = 2000

SCHEMA = '''
CREATE TABLE IF NOT EXISTS recordings (
  recording TEXT PRIMARY KEY, date TEXT, time TEXT, main_model TEXT, shadow_model TEXT,
  main_seconds REAL, shadow_seconds REAL);
CREATE TABLE IF NOT EXISTS candidates (
  recording TEXT, date TEXT, time TEXT, start REAL, model TEXT,
  sci_name TEXT, com_name TEXT, confidence REAL);
CREATE TABLE IF NOT EXISTS clips (
  recording TEXT, start REAL, clip TEXT, PRIMARY KEY (recording, start));
CREATE INDEX IF NOT EXISTS candidates_date ON candidates (date);
CREATE INDEX IF NOT EXISTS candidates_window ON candidates (recording, start);
'''

_model = None
_failed = False
_clip_bytes = None


def shadow_dir(conf):
    # Next to the web root, not inside it: these clips are served to the station's admin only.
    return os.path.join(os.path.dirname(conf['EXTRACTED'].rstrip('/')), 'Shadow')


def candidates(file, model, conf):
    """Every species a model scores at STORE_FROM or higher, under the station's own species rules."""
    include = loadCustomSpeciesList(os.path.expanduser('~/BirdNET-Pi/include_species_list.txt'))
    exclude = loadCustomSpeciesList(os.path.expanduser('~/BirdNET-Pi/exclude_species_list.txt'))
    whitelist = loadCustomSpeciesList(os.path.expanduser('~/BirdNET-Pi/whitelist_species_list.txt'))
    overlap = conf.getfloat('OVERLAP')

    chunks = readAudioData(file.file_name, overlap, model.sample_rate, model.chunk_duration)
    raw, expected = analyzeAudioData(chunks, overlap, conf.getfloat('LATITUDE'), conf.getfloat('LONGITUDE'),
                                     file.week, model)
    found = []
    for time_slot, entries in raw.items():
        start, stop = (float(value) for value in time_slot.split(';'))
        for sci_name, confidence in entries:
            if confidence < STORE_FROM:
                continue
            if include and sci_name not in include:
                continue
            if sci_name in exclude:
                continue
            if expected and sci_name not in expected and sci_name not in whitelist:
                continue
            found.append((start, stop, sci_name, round(float(confidence), 4)))
    return found


def station_clip(file, detection, conf):
    """Where the station saves the clip of one of its own detections (reporting.extract_detection)."""
    name = (f'{detection.common_name_safe}-{detection.confidence_pct}-{detection.date}-birdnet-'
            f'{file.RTSP_id}{detection.time}.{conf["AUDIOFMT"]}')
    return f'By_Date/{detection.date}/{detection.common_name_safe}/{name}'


def save_clip(file, start, stop, conf):
    """Keep the audio of a window the station itself does not save. Returns its path, or None."""
    global _clip_bytes
    folder = os.path.join(shadow_dir(conf), 'clips')
    if _clip_bytes is None:
        _clip_bytes = sum(os.path.getsize(os.path.join(root, name))
                          for root, _, names in os.walk(folder) for name in names)
    if _clip_bytes > MAX_CLIPS_MB * 1024 * 1024:
        return None
    date = file.file_date.strftime('%Y-%m-%d')
    relative = f'{date}/{file.root}-{int(start)}.{conf["AUDIOFMT"]}'
    target = os.path.join(folder, relative)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    if not os.path.isfile(target):
        extract_safe(file.file_name, target, start, stop)
        _clip_bytes += os.path.getsize(target)
    return f'Shadow/{relative}'


def record(file, detections):
    """Compare this recording under both models. Called for every recording; does nothing unless enabled."""
    global _model, _failed
    try:
        conf = get_settings()
        name = (conf.get('SHADOW_MODEL', '') or '').strip()
        if not name or _failed or name == conf['MODEL']:
            return
        if _model is None:
            try:
                _model = get_model(name)
                if _model is None:
                    raise ValueError(f'unknown model {name}')
            except Exception:
                _failed = True
                log.exception('The shadow model %s cannot be loaded; shadow analysis is off until restart', name)
                return
        _record(file, detections, conf, name)
    except Exception:
        log.exception('Shadow analysis failed for %s; the station is not affected', file.file_name)


def _record(file, detections, conf, name):
    names = get_language(conf['DATABASE_LANG'])
    started = time.time()
    main = candidates(file, load_global_model(), conf)
    main_seconds = time.time() - started
    started = time.time()
    shadow = candidates(file, _model, conf)
    shadow_seconds = time.time() - started

    recording = os.path.basename(file.file_name)
    rows = []
    for model, found in (('main', main), ('shadow', shadow)):
        for start, _, sci_name, confidence in found:
            moment = file.file_date + datetime.timedelta(seconds=start)
            rows.append((recording, moment.strftime('%Y-%m-%d'), moment.strftime('%H:%M:%S'), start, model,
                         sci_name, names.get(sci_name, sci_name), confidence))

    clips = {}
    for detection in detections:
        clips.setdefault(detection.start, station_clip(file, detection, conf))
    for start, stop, _, confidence in main + shadow:
        if confidence >= CLIP_FROM and start not in clips:
            clip = save_clip(file, start, stop, conf)
            if clip:
                clips[start] = clip

    os.makedirs(shadow_dir(conf), exist_ok=True)
    con = sqlite3.connect(os.path.join(shadow_dir(conf), 'compare.db'), timeout=10)
    try:
        con.executescript(SCHEMA)
        with con:
            con.execute('INSERT OR REPLACE INTO recordings VALUES (?, ?, ?, ?, ?, ?, ?)',
                        (recording, file.file_date.strftime('%Y-%m-%d'), file.file_date.strftime('%H:%M:%S'),
                         conf['MODEL'], name, round(main_seconds, 2), round(shadow_seconds, 2)))
            con.execute('DELETE FROM candidates WHERE recording = ?', (recording,))
            con.executemany('INSERT INTO candidates VALUES (?, ?, ?, ?, ?, ?, ?, ?)', rows)
            con.executemany('INSERT OR REPLACE INTO clips VALUES (?, ?, ?)',
                            [(recording, start, clip) for start, clip in clips.items()])
    finally:
        con.close()
    log.info('Shadow %s: %d candidates against %d, %.1f s', name, len(shadow), len(main), shadow_seconds)
