#!/usr/bin/env python3
from __future__ import annotations

import argparse
import curses
import json
import os
import re
import shutil
import sys
import zipfile
from pathlib import Path

DEFAULT_IMPORT_OPTIONS = {
    'hold_mode': 'keep',      # keep | tap_head | tap_head_tail
    'out_dir': 'beatmaps/imported',
}


def _parse_sections(text: str) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    current = ''
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith('//'):
            continue
        if line.startswith('[') and line.endswith(']'):
            current = line[1:-1]
            sections.setdefault(current, [])
            continue
        sections.setdefault(current, []).append(line)
    return sections


def _kv(lines: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in lines:
        if ':' not in line:
            continue
        k, v = line.split(':', 1)
        out[k.strip()] = v.strip()
    return out


def _safe_name(value: str) -> str:
    cleaned = re.sub(r'[^A-Za-z0-9._ -]+', '_', value).strip().strip('.')
    return cleaned or 'untitled'


def _read_osu_text(path: Path) -> str:
    return path.read_text(encoding='utf-8', errors='replace')


def _lane_from_x(x: int, num_lanes: int) -> int:
    return min(num_lanes - 1, max(0, (x * num_lanes) // 512))


def _ms_to_beat(time_ms: int, offset_ms: float, beat_length_ms: float) -> float:
    return (time_ms - offset_ms) / beat_length_ms


def _base_timing_points(timing_lines: list[str]) -> list[tuple[float, float]]:
    points: list[tuple[float, float]] = []
    for line in timing_lines:
        parts = line.split(',')
        if len(parts) < 2:
            continue
        try:
            offset_ms = float(parts[0])
            beat_length_ms = float(parts[1])
        except ValueError:
            continue
        if beat_length_ms > 0:
            points.append((offset_ms, beat_length_ms))
    if not points:
        return [(0.0, 1000.0)]
    points.sort(key=lambda item: item[0])
    return points


def _srmap_timings(base_points: list[tuple[float, float]]) -> list[dict[str, float]]:
    timings: list[dict[str, float]] = []
    beat_anchor = 0.0
    prev_offset_ms = None
    prev_beat_length_ms = None
    for offset_ms, beat_length_ms in base_points:
        if prev_offset_ms is not None and prev_beat_length_ms is not None:
            beat_anchor += (offset_ms - prev_offset_ms) / prev_beat_length_ms
        timings.append({
            'beat': round(beat_anchor, 6),
            'sec': round(offset_ms / 1000.0, 6),
            'bpm': round(60000.0 / beat_length_ms, 6),
        })
        prev_offset_ms = offset_ms
        prev_beat_length_ms = beat_length_ms
    return timings


def _timing_index_for_time(time_ms: int, base_points: list[tuple[float, float]]) -> int:
    idx = 0
    for i, (offset_ms, _) in enumerate(base_points):
        if offset_ms <= time_ms:
            idx = i
        else:
            break
    return idx


def _append_note(notes: list[dict], lane: int, beat: float, end_beat: float | None,
                 hold_mode: str) -> None:
    beat = round(beat, 6)
    if end_beat is None or hold_mode == 'keep':
        note = {'beat': beat, 'lane': lane}
        if end_beat is not None:
            note['end_beat'] = round(end_beat, 6)
        notes.append(note)
        return

    notes.append({'beat': beat, 'lane': lane})
    if hold_mode == 'tap_head_tail':
        notes.append({'beat': round(end_beat, 6), 'lane': lane})


def _make_srmap(osu_name: str, text: str, audio_path: str,
                import_options: dict | None = None) -> tuple[str, dict]:
    options = dict(DEFAULT_IMPORT_OPTIONS)
    if import_options:
        options.update(import_options)
    sections = _parse_sections(text)
    general = _kv(sections.get('General', []))
    metadata = _kv(sections.get('Metadata', []))
    difficulty = _kv(sections.get('Difficulty', []))
    timing = sections.get('TimingPoints', [])
    hitobjects = sections.get('HitObjects', [])

    _preview_ms = int(general.get('PreviewTime', '-1'))
    preview_time = _preview_ms / 1000.0

    mode = int(general.get('Mode', '0'))
    if mode != 3:
        raise ValueError(f'{osu_name}: only osu!mania maps are supported (Mode={mode})')

    num_lanes = int(float(difficulty.get('CircleSize', '4')))
    if not (1 <= num_lanes <= 8):
        raise ValueError(f'{osu_name}: unsupported key count {num_lanes}, expected 1..8')

    title = metadata.get('TitleUnicode') or metadata.get('Title') or Path(osu_name).stem
    version = metadata.get('Version', '')
    difficulty_name = version or 'Normal'

    base_points = _base_timing_points(timing)
    timings = _srmap_timings(base_points)
    bpm = timings[0]['bpm']
    offset = timings[0]['sec'] - timings[0]['beat'] * 60.0 / timings[0]['bpm']

    notes: list[dict] = []
    for line in hitobjects:
        parts = line.split(',')
        if len(parts) < 5:
            continue
        x = int(parts[0])
        time_ms = int(parts[2])
        obj_type = int(parts[3])
        lane = _lane_from_x(x, num_lanes)
        timing_idx = _timing_index_for_time(time_ms, base_points)
        tp_offset_ms, tp_beat_length_ms = base_points[timing_idx]
        tp_beat_anchor = timings[timing_idx]['beat']
        note: dict[str, float | int] = {
            'beat': round(tp_beat_anchor + _ms_to_beat(time_ms, tp_offset_ms, tp_beat_length_ms), 6),
            'lane': lane,
        }
        note_end_beat = None
        if obj_type & 128:
            if len(parts) < 6:
                continue
            end_ms = int(parts[5].split(':', 1)[0])
            end_timing_idx = _timing_index_for_time(end_ms, base_points)
            end_offset_ms, end_beat_length_ms = base_points[end_timing_idx]
            end_beat_anchor = timings[end_timing_idx]['beat']
            note_end_beat = round(
                end_beat_anchor + _ms_to_beat(end_ms, end_offset_ms, end_beat_length_ms),
                6,
            )
        _append_note(notes, lane, note['beat'], note_end_beat, options['hold_mode'])

    if not notes:
        raise ValueError(f'{osu_name}: no hit objects found')

    srmap = {
        'title': title,
        'difficulty': difficulty_name,
        'audio_file': audio_path,
        'bpm': round(bpm, 6),
        'offset': round(offset, 6),
        'num_lanes': num_lanes,
        'preview_time': preview_time,
        'timings': timings,
        'notes': sorted(notes, key=lambda note: (note['beat'], note['lane'])),
    }
    return title, srmap


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding='utf-8')


def convert_osz(archive: Path, out_dir: Path,
                import_options: dict | None = None,
                skip_existing: bool = False) -> tuple[list[Path], int]:
    """Returns (created_paths, skipped_count)."""
    created: list[Path] = []
    skipped = 0
    options = dict(DEFAULT_IMPORT_OPTIONS)
    if import_options:
        options.update(import_options)

    with zipfile.ZipFile(archive) as zf:
        names = zf.namelist()
        osu_names = [n for n in names if n.lower().endswith('.osu')]
        if not osu_names:
            raise ValueError(f'{archive}: no .osu files found')

        audio_extracted: dict[str, Path] = {}   # target_name → extracted path, shared across diffs

        for osu_name in osu_names:
            try:
                text = zf.read(osu_name).decode('utf-8', errors='replace')
                sections = _parse_sections(text)
                general = _kv(sections.get('General', []))
                title, srmap = _make_srmap(osu_name, text, '', options)
            except Exception:
                continue

            song_dir = out_dir / _safe_name(title)
            out_name = _safe_name(srmap['difficulty']) + '.srmap'
            out_path = song_dir / out_name

            if skip_existing and out_path.exists():
                skipped += 1
                continue

            song_dir.mkdir(parents=True, exist_ok=True)

            audio_rel = ''
            audio_name = general.get('AudioFilename', '')
            archive_audio = None
            if audio_name:
                archive_audio = next(
                    (name for name in names if os.path.basename(name) == os.path.basename(audio_name)),
                    None,
                )
            if archive_audio is None:
                archive_audio = next(
                    (
                        name for name in names
                        if name.lower().endswith(('.mp3', '.ogg', '.wav', '.flac', '.m4a', '.aac'))
                    ),
                    None,
                )
            if archive_audio:
                target_name = os.path.basename(audio_name) if audio_name else os.path.basename(archive_audio)
                audio_target = song_dir / target_name
                if target_name not in audio_extracted:
                    with zf.open(archive_audio) as src, audio_target.open('wb') as dst:
                        shutil.copyfileobj(src, dst)
                    audio_extracted[target_name] = audio_target
                audio_rel = os.path.relpath(audio_extracted[target_name], song_dir)

            srmap['audio_file'] = audio_rel
            _write_json(out_path, srmap)
            created.append(out_path)

    return created, skipped


def convert_osu_file(osu_path: Path, out_dir: Path, audio_override: str = '',
                     import_options: dict | None = None,
                     skip_existing: bool = False) -> Path | None:
    """Returns created path, or None if skipped (skip_existing=True and file exists)."""
    options = dict(DEFAULT_IMPORT_OPTIONS)
    if import_options:
        options.update(import_options)
    text = _read_osu_text(osu_path)
    sections = _parse_sections(text)
    general = _kv(sections.get('General', []))
    title, srmap = _make_srmap(osu_path.name, text, '', options)
    song_dir = out_dir / _safe_name(title)
    out_path = song_dir / (_safe_name(srmap['difficulty']) + '.srmap')

    if skip_existing and out_path.exists():
        return None

    song_dir.mkdir(parents=True, exist_ok=True)

    audio_rel = ''
    audio_src = Path(audio_override).expanduser().resolve() if audio_override else None
    if audio_src and audio_src.is_file():
        audio_target = song_dir / audio_src.name
        if audio_src != audio_target:
            shutil.copy2(audio_src, audio_target)
        audio_rel = os.path.relpath(audio_target, song_dir)
    else:
        detected = general.get('AudioFilename', '')
        if detected:
            candidate = (osu_path.parent / detected).resolve()
            if candidate.is_file():
                audio_target = song_dir / candidate.name
                if candidate != audio_target:
                    shutil.copy2(candidate, audio_target)
                audio_rel = os.path.relpath(audio_target, song_dir)

    srmap['audio_file'] = audio_rel
    _write_json(out_path, srmap)
    return out_path


def _browse_input(stdscr, start: Path) -> str | None:
    stdscr.nodelay(False)
    stdscr.timeout(-1)
    curdir = start.expanduser().resolve()
    sel = 0

    while True:
        try:
            n_importable = sum(
                1 for p in curdir.iterdir()
                if p.is_file() and p.suffix.lower() in ('.osz', '.osu')
            )
        except OSError:
            n_importable = 0

        folder_label = f'[▶ Import this folder  ({n_importable} file{"s" if n_importable != 1 else ""})]'
        entries: list[tuple[str, bool, Path | None]] = [
            (folder_label, False, curdir),   # select current dir for bulk import
            ('..', True, curdir.parent),
        ]
        try:
            names = sorted(
                os.listdir(curdir),
                key=lambda name: (not os.path.isdir(curdir / name), name.lower()),
            )
            for name in names:
                path = curdir / name
                if path.is_dir():
                    entries.append((name, True, path))
                elif path.suffix.lower() in ('.osz', '.osu'):
                    entries.append((name, False, path))
        except OSError:
            pass

        sel = max(0, min(sel, len(entries) - 1))
        h, w = stdscr.getmaxyx()
        pw = min(76, w - 2)
        ph = min(max(10, len(entries) + 5), h - 2)
        px = max(0, (w - pw) // 2)
        py = max(0, (h - ph) // 2)
        inner = pw - 2
        visible = ph - 5
        top = min(max(0, sel - visible + 1), max(0, len(entries) - visible))

        stdscr.erase()
        stdscr.addstr(py, px, '╔' + '═' * (pw - 2) + '╗')
        stdscr.addstr(py + ph - 1, px, '╚' + '═' * (pw - 2) + '╝')
        for row in range(1, ph - 1):
            stdscr.addstr(py + row, px, '║')
            stdscr.addstr(py + row, px + pw - 1, '║')
        title = '  SELECT FILE OR FOLDER  '
        stdscr.addstr(py, px + max(0, (pw - len(title)) // 2), title, curses.A_BOLD)
        stdscr.addstr(py + 1, px + 1, f' {str(curdir)}'[:inner].ljust(inner), curses.A_DIM)

        for idx, (name, is_dir, _) in enumerate(entries[top: top + visible]):
            row = py + 3 + idx
            if idx + top == 0:
                icon = ''   # folder_label already has its own indicator
            elif is_dir:
                icon = '▸ '
            else:
                icon = '♪ '
            attr = curses.A_REVERSE | curses.A_BOLD if top + idx == sel else (
                curses.A_BOLD | curses.color_pair(2) if top + idx == 0 else 0
            )
            stdscr.addstr(row, px + 1, f' {icon}{name}'[:inner].ljust(inner), attr)

        hint = ' ↑↓ move  Enter open/select/import-folder  Backspace up  Q cancel '
        stdscr.addstr(py + ph - 1, px + max(0, (pw - len(hint)) // 2), hint, curses.A_DIM)
        stdscr.refresh()

        ch = stdscr.getch()
        if ch == curses.KEY_UP:
            sel = max(0, sel - 1)
        elif ch == curses.KEY_DOWN:
            sel = min(len(entries) - 1, sel + 1)
        elif ch in (curses.KEY_ENTER, 10, 13):
            name, is_dir, path = entries[sel]
            if path is None:
                continue
            if sel == 0:          # "Import this folder" selected
                return str(curdir)
            if is_dir:
                curdir = path.resolve()
                sel = 0
            else:
                return str(path)
        elif ch in (curses.KEY_BACKSPACE, 127, 8):
            curdir = curdir.parent
            sel = 0
        elif ch in (ord('q'), ord('Q'), 27):
            return None


def import_directory(
    src_dir: Path,
    out_dir: Path,
    options: dict | None = None,
    on_progress=None,   # callable(done, total, current_name) or None
) -> tuple[int, int, int]:
    """Recursively import all .osz/.osu files from src_dir.
    Returns (imported, skipped, errors).
    on_progress is called before each file with (done_so_far, total, filename).
    """
    files = sorted(
        p for p in src_dir.rglob('*')
        if p.is_file() and p.suffix.lower() in ('.osz', '.osu')
    )
    total   = len(files)
    imported = skipped = errors = 0
    for i, f in enumerate(files):
        if on_progress:
            on_progress(i, total, f.name)
        try:
            if f.suffix.lower() == '.osz':
                created, sk = convert_osz(f, out_dir, options, skip_existing=False)
                imported += len(created)
                skipped  += sk
            else:
                result = convert_osu_file(f, out_dir, '', options, skip_existing=False)
                if result is None:
                    skipped += 1
                else:
                    imported += 1
        except Exception:
            errors += 1
    return imported, skipped, errors


def _run_bulk_import(stdscr, src_dir: Path, out_dir: Path, options: dict) -> tuple[int, int, int]:
    """Run import_directory with a live curses progress display."""
    imported = skipped = errors = 0
    current  = ''
    done     = 0
    total    = sum(
        1 for p in src_dir.rglob('*')
        if p.is_file() and p.suffix.lower() in ('.osz', '.osu')
    )

    def draw(final=False):
        h, w = stdscr.getmaxyx()
        pw = min(64, w - 2)
        ph = 12
        px = max(0, (w - pw) // 2)
        py = max(0, (h - ph) // 2)
        inner = pw - 4
        bar_w = max(4, inner - 2)
        filled = int(bar_w * done / max(1, total))

        stdscr.erase()
        try:
            stdscr.addstr(py,        px, '╔' + '═' * (pw - 2) + '╗')
            stdscr.addstr(py + ph-1, px, '╚' + '═' * (pw - 2) + '╝')
            for row in range(1, ph - 1):
                stdscr.addstr(py + row, px,        '║')
                stdscr.addstr(py + row, px + pw-1, '║')
            hdr = '  IMPORTING FOLDER  ' if not final else '  IMPORT COMPLETE  '
            stdscr.addstr(py, px + max(0, (pw - len(hdr)) // 2), hdr, curses.A_BOLD)
            stdscr.addstr(py+2, px+2, f' {done}/{total} files'.ljust(inner))
            bar = '█' * filled + '░' * (bar_w - filled)
            stdscr.addstr(py+3, px+2, f' [{bar}]')
            stdscr.addstr(py+5, px+2, f' {current}'[:inner].ljust(inner), curses.A_DIM)
            stdscr.addstr(py+7, px+2, f' Imported : {imported}')
            stdscr.addstr(py+8, px+2, f' Skipped  : {skipped}')
            stdscr.addstr(py+9, px+2, f' Errors   : {errors}')
            if final:
                stdscr.addstr(py+ph-1, px + max(0, (pw-20)//2),
                              '  Press any key  ', curses.A_DIM)
        except curses.error:
            pass
        stdscr.refresh()

    def on_progress(i, tot, name):
        nonlocal done, current
        done    = i
        current = name
        draw()

    imported, skipped, errors = import_directory(src_dir, out_dir, options, on_progress)
    done = total
    draw(final=True)
    stdscr.nodelay(False)
    stdscr.getch()
    stdscr.timeout(0)
    return imported, skipped, errors


def _import_options_menu(stdscr, options: dict, src_label: str = '') -> tuple[dict | None, str]:
    stdscr.nodelay(False)
    stdscr.timeout(-1)
    sel = 0
    status = src_label
    hold_labels = {
        'keep': 'Keep long notes',
        'tap_head': 'Tap notes only: head',
        'tap_head_tail': 'Tap notes only: head + tail',
    }
    hold_modes = ['keep', 'tap_head', 'tap_head_tail']

    while True:
        h, w = stdscr.getmaxyx()
        pw = min(62, w - 4)
        ph = 12
        px = max(0, (w - pw) // 2)
        py = max(0, (h - ph) // 2)
        inner = pw - 4
        entries = [
            ('text', 'File', status or '(not selected)'),
            ('choice', 'Long notes', hold_labels[options['hold_mode']]),
            ('action', 'Import', 'Import'),
            ('action', 'Cancel', 'Cancel'),
        ]

        stdscr.erase()
        stdscr.addstr(py, px, '╔' + '═' * (pw - 2) + '╗')
        stdscr.addstr(py + ph - 1, px, '╚' + '═' * (pw - 2) + '╝')
        for row in range(1, ph - 1):
            stdscr.addstr(py + row, px, '║')
            stdscr.addstr(py + row, px + pw - 1, '║')
        title = '  IMPORT SONGS  '
        stdscr.addstr(py, px + max(0, (pw - len(title)) // 2), title, curses.A_BOLD)

        for idx, (kind, label, value) in enumerate(entries):
            attr = curses.A_REVERSE if idx == sel and kind != 'text' else 0
            if kind == 'action':
                text = label.center(inner)
            else:
                text = f'{label:<12} {value}'
            stdscr.addstr(py + 2 + idx, px + 2, text[:inner].ljust(inner), attr)

        hint = ' ↑↓ move  ←→ change  Enter confirm  Q back '
        stdscr.addstr(py + ph - 2, px + 2, hint[:inner].ljust(inner), curses.A_DIM)
        stdscr.refresh()

        ch = stdscr.getch()
        if ch == curses.KEY_UP:
            sel = max(1, sel - 1)
        elif ch == curses.KEY_DOWN:
            sel = min(len(entries) - 1, max(1, sel + 1))
        elif ch in (curses.KEY_LEFT, curses.KEY_RIGHT) and entries[sel][0] == 'choice':
            idx = hold_modes.index(options['hold_mode'])
            delta = -1 if ch == curses.KEY_LEFT else 1
            options['hold_mode'] = hold_modes[(idx + delta) % len(hold_modes)]
        elif ch in (curses.KEY_ENTER, 10, 13):
            if entries[sel][2] == 'Import':
                return options, status
            if entries[sel][2] == 'Cancel':
                return None, status
        elif ch in (ord('q'), ord('Q'), 27):
            return None, status


def run_import_ui(stdscr, out_dir: str = 'beatmaps/imported') -> list[Path]:
    options = dict(DEFAULT_IMPORT_OPTIONS)
    options['out_dir'] = out_dir
    chosen = _browse_input(stdscr, Path.cwd())
    if not chosen:
        return []

    chosen_path = Path(chosen).expanduser().resolve()
    out_path = Path(options['out_dir']).expanduser().resolve()
    out_path.mkdir(parents=True, exist_ok=True)

    # ── Directory bulk import ─────────────────────────────────────────────────
    src_label = chosen_path.name

    if chosen_path.is_dir():
        selected_options, _ = _import_options_menu(stdscr, options, src_label)
        if not selected_options:
            return []
        imported, skipped, errors = _run_bulk_import(stdscr, chosen_path, out_path, selected_options)
        return []   # caller only uses the return value for display; bulk import shows its own summary

    # ── Single file import ────────────────────────────────────────────────────
    selected_options, _ = _import_options_menu(stdscr, options, src_label)
    if not selected_options:
        return []

    try:
        if chosen_path.suffix.lower() == '.osz':
            created, _ = convert_osz(chosen_path, out_path, selected_options)
        elif chosen_path.suffix.lower() == '.osu':
            result = convert_osu_file(chosen_path, out_path, '', selected_options)
            created = [result] if result else []
        else:
            raise ValueError('input must be a .osz or .osu file')

        h, w = stdscr.getmaxyx()
        stdscr.erase()
        title = f'Imported {len(created)} map{"s" if len(created) != 1 else ""}'
        stdscr.addstr(max(0, h // 2 - 2), max(0, (w - len(title)) // 2), title, curses.A_BOLD)
        for idx, path in enumerate(created[: min(5, max(1, h - 6))]):
            label = f'{path.parent.name}/{path.name}'
            stdscr.addstr(h // 2 + idx, max(0, (w - len(label)) // 2), label[:w - 1], curses.A_DIM)
        stdscr.addstr(min(h - 1, h // 2 + min(5, len(created)) + 1),
                      max(0, (w - 20) // 2), '  Press any key  ', curses.A_DIM)
        stdscr.refresh()
        stdscr.getch()
        return created
    except Exception as exc:
        h, w = stdscr.getmaxyx()
        stdscr.erase()
        msg = f'Import failed: {exc}'
        stdscr.addstr(h // 2, max(0, (w - len(msg)) // 2), msg[:w - 1], curses.color_pair(1))
        stdscr.addstr(h // 2 + 1, max(0, (w - 20) // 2), '  Press any key  ', curses.A_DIM)
        stdscr.refresh()
        stdscr.getch()
        return []


def main() -> int:
    parser = argparse.ArgumentParser(description='Convert osu!mania .osu/.osz to s2hoo .srmap')
    parser.add_argument('input', nargs='?', help='Path to a .osz archive or .osu file')
    parser.add_argument('--out-dir', default='beatmaps/imported', help='Output directory for .srmap files')
    parser.add_argument('--audio', default='', help='Audio path to embed when converting a plain .osu file')
    parser.add_argument('--hold-mode', choices=('keep', 'tap_head', 'tap_head_tail'),
                        default='keep', help='How to import long notes')
    args = parser.parse_args()

    chosen_input = args.input
    if not chosen_input:
        chosen_input = curses.wrapper(_browse_input, Path.cwd())
        if not chosen_input:
            return 0

    src = Path(chosen_input).expanduser().resolve()
    out_dir = Path(args.out_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    options = dict(DEFAULT_IMPORT_OPTIONS)
    options['hold_mode'] = args.hold_mode

    try:
        if src.suffix.lower() == '.osz':
            created, skipped = convert_osz(src, out_dir, options)
            for path in created:
                print(path)
            if skipped:
                print(f'(skipped {skipped} existing)', file=sys.stderr)
            return 0
        if src.suffix.lower() == '.osu':
            result = convert_osu_file(src, out_dir, args.audio, options)
            if result:
                print(result)
            return 0
        if src.is_dir():
            imported, skipped, errors = import_directory(src, out_dir, options)
            print(f'imported={imported} skipped={skipped} errors={errors}')
            return 0 if errors == 0 else 1
        raise ValueError('input must be a .osz or .osu file')
    except Exception as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
