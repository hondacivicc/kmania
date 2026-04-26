"""Beatmap editor.

Layout:
  Rows 0..ov_h-1  : full-width overview track  (ruler / waveform / lane rows / viewport)
  Row  ov_h       : ══ separator ══
  Rows ov_h+1..h-2: left half = gameplay array │ right half = info + keybinds
  Row  h-1        : status / input prompt (full width)
"""
from __future__ import annotations
import curses, math, os, struct, subprocess, time
from beatmap import Beatmap, Note, BEATMAPS_DIR
from audio   import AudioPlayer, HIT_SOUND_TEMPLATES, play_hit_sound

VGUTTER      = 4        # left gutter in gameplay panel (beat labels)
TRK_LCOL     = 5        # left label column in top track  "[D]  "
FPS          = 60
FRAME        = 1.0 / FPS
STRAIGHT_SUBDIVS = [4, 8, 16, 32]
TRIPLET_SUBDIVS = [3, 6, 12, 24]
AUDIO_EXTS   = ('.mp3', '.wav', '.ogg', '.flac', '.m4a', '.aac')
WF_BARS      = ' ▁▂▃▄▅▆▇█'


def _snap_label(subdivision: int) -> str:
    return f'1/{subdivision}'


def _snap_family(subdivision: int) -> list[int]:
    return TRIPLET_SUBDIVS if subdivision in TRIPLET_SUBDIVS else STRAIGHT_SUBDIVS


def _compute_waveform(path: str, n_buckets: int = 1024) -> tuple[list[float], float]:
    """Return (amplitude_buckets 0..1 peak-normalised, duration_sec)."""

    def _normalise(buckets: list[float]) -> list[float]:
        peak = max(buckets) if buckets else 0.0
        if peak < 1e-6:
            return buckets
        return [b / peak for b in buckets]

    def _rms_buckets(samples, n_ch: int, n_buckets: int, scale: float) -> list[float]:
        # mix to mono by taking every n_ch-th sample
        mono = samples[::n_ch] if n_ch > 1 else samples
        bsz  = max(1, len(mono) // n_buckets)
        out  = []
        for i in range(n_buckets):
            chunk = mono[i * bsz: (i + 1) * bsz]
            if chunk:
                rms = math.sqrt(sum(x * x for x in chunk) / len(chunk)) / scale
                out.append(min(1.0, rms))
            else:
                out.append(0.0)
        return _normalise(out)

    # ── ffmpeg path ───────────────────────────────────────────────────────
    try:
        cmd = ['ffmpeg', '-loglevel', 'quiet', '-nostdin',
               '-i', path, '-f', 's16le', '-ar', '8000', '-ac', '1', 'pipe:1']
        result = subprocess.run(cmd, capture_output=True, timeout=30)
        raw = result.stdout
        if raw and len(raw) >= 2:
            count    = len(raw) // 2
            duration = count / 8000.0
            samples  = struct.unpack(f'<{count}h', raw[:count * 2])
            return _rms_buckets(samples, 1, n_buckets, 32768.0), duration
    except Exception:
        pass

    # ── wave fallback ─────────────────────────────────────────────────────
    if path.lower().endswith('.wav'):
        try:
            import wave as _wave
            with _wave.open(path) as wf:
                n_frames = wf.getnframes()
                n_ch     = wf.getnchannels()
                sw       = wf.getsampwidth()
                sr       = wf.getframerate()
                duration = n_frames / sr
                fmt      = {1: 'b', 2: 'h', 4: 'i'}.get(sw, 'h')
                max_val  = float(1 << (sw * 8 - 1))
                raw_all  = wf.readframes(n_frames)
                cnt      = len(raw_all) // sw
                samples  = struct.unpack(f'<{cnt}{fmt}', raw_all[:cnt * sw])
                return _rms_buckets(samples, n_ch, n_buckets, max_val), duration
        except Exception:
            pass

    return [], 0.0


def _sadd(win, y, x, s, attr=0):
    h, w = win.getmaxyx()
    if y < 0 or y >= h - 1 or x < 0 or x >= w:
        return
    try:
        win.addstr(y, x, s[:w - x], attr)
    except curses.error:
        pass


# ── File browser ──────────────────────────────────────────────────────────────

def _file_browser(stdscr, start: str = '~') -> str | None:
    curses.curs_set(0)
    stdscr.nodelay(False)
    stdscr.timeout(-1)

    curdir = os.path.expanduser(start)
    if not os.path.isdir(curdir):
        curdir = os.path.expanduser('~')
    sel = 0

    while True:
        entries: list[tuple[str, bool]] = [('..', True)]
        try:
            raw = sorted(
                os.listdir(curdir),
                key=lambda e: (not os.path.isdir(os.path.join(curdir, e)), e.lower()),
            )
            for e in raw:
                fp = os.path.join(curdir, e)
                if os.path.isdir(fp):
                    entries.append((e, True))
                elif e.lower().endswith(AUDIO_EXTS):
                    entries.append((e, False))
        except PermissionError:
            pass

        sel = max(0, min(sel, len(entries) - 1))
        h, w  = stdscr.getmaxyx()
        pw    = min(64, w - 2)
        ph    = min(len(entries) + 5, h - 2, 24)
        px    = (w - pw) // 2
        py    = (h - ph) // 2
        inner = pw - 2
        vis   = ph - 5
        off   = max(0, sel - vis + 1)

        stdscr.erase()
        stdscr.addstr(py, px, '╔' + '═' * (pw - 2) + '╗', curses.color_pair(5))
        title_s = '  SELECT AUDIO FILE  '
        stdscr.addstr(py, px + (pw - len(title_s)) // 2,
                      title_s, curses.color_pair(5) | curses.A_BOLD)
        for r in range(1, ph - 1):
            _sadd(stdscr, py + r, px,          '║', curses.color_pair(5))
            _sadd(stdscr, py + r, px + pw - 1, '║', curses.color_pair(5))
        stdscr.addstr(py + ph - 1, px, '╚' + '═' * (pw - 2) + '╝', curses.color_pair(5))
        _sadd(stdscr, py + 1, px + 1, f' {curdir}'[:inner].ljust(inner), curses.A_DIM)
        _sadd(stdscr, py + 2, px + 1, '─' * inner, curses.A_DIM)
        for i, (name, is_dir) in enumerate(entries[off: off + vis]):
            ry   = py + 3 + i
            idx  = i + off
            icon = '▸ ' if is_dir else '♪ '
            attr = (curses.A_REVERSE | curses.A_BOLD) if idx == sel else 0
            _sadd(stdscr, ry, px + 1, f' {icon}{name}'[:inner].ljust(inner), attr)
        hint = ' ↑↓ nav  Enter open/select  Backspace up  Q cancel '
        _sadd(stdscr, py + ph - 1, px + max(0, (pw - len(hint)) // 2), hint, curses.A_DIM)
        stdscr.refresh()

        ch = stdscr.getch()
        if ch == curses.KEY_UP:
            sel = max(0, sel - 1)
        elif ch == curses.KEY_DOWN:
            sel = min(len(entries) - 1, sel + 1)
        elif ch in (curses.KEY_ENTER, 10, 13):
            name, is_dir = entries[sel]
            if is_dir:
                curdir = os.path.normpath(os.path.join(curdir, name))
                sel    = 0
            else:
                return os.path.join(curdir, name)
        elif ch in (curses.KEY_BACKSPACE, 127, 8):
            curdir = os.path.dirname(curdir)
            sel    = 0
        elif ch in (ord('q'), ord('Q'), 27):
            return None


# ── Full-width top track ───────────────────────────────────────────────────────

def _draw_top_track(stdscr, bm, keybinds, cursor_beat, beats_visible,
                    waveform: list, wf_duration: float, base_row: int, w: int):
    """Draw the full-width overview track starting at base_row.
    Rows: ruler | waveform | lane×N | viewport.
    Returns the number of rows consumed (not counting the separator)."""
    num_lanes   = bm.num_lanes
    lane_rows   = min(num_lanes, 7)
    ov_w        = max(1, w - TRK_LCOL - 1)
    total_beats = max(32.0, cursor_beat + 8.0,
                      max((n.beat for n in bm.notes), default=0.0) + 8.0)

    def b2tc(beat):
        return TRK_LCOL + min(ov_w - 1, int(beat / total_beats * ov_w))

    ruler_row = base_row
    wf_row    = base_row + 1
    vp_row    = base_row + 2 + lane_rows

    # ── Beat ruler ────────────────────────────────────────────────────────
    # Compute how many columns one measure occupies and choose label step.
    cols_per_measure = max(1.0, ov_w * 4.0 / total_beats)
    if cols_per_measure >= 6:
        label_every = 1
    elif cols_per_measure >= 3:
        label_every = 2
    elif cols_per_measure >= 1.5:
        label_every = 4
    else:
        label_every = max(1, int(8 / cols_per_measure))

    # Fill background with fine dots at every beat
    for k in range(int(total_beats) + 1):
        col = b2tc(float(k))
        if TRK_LCOL <= col < w:
            _sadd(stdscr, ruler_row, col, '·', curses.A_DIM)

    # Draw measure ticks and labels only where they fit
    last_label_end = 0
    for m in range(int(total_beats // 4) + 2):
        beat = m * 4.0
        col  = b2tc(beat)
        if col >= w:
            break
        # Tick mark
        _sadd(stdscr, ruler_row, col, '|', curses.A_DIM)
        # Number label (only every label_every measures, and only if it fits)
        if m % label_every == 0:
            label = str(m + 1)
            lc    = col + 1          # write just after the tick
            if lc > last_label_end and lc + len(label) < w:
                _sadd(stdscr, ruler_row, lc, label, curses.A_BOLD)
                last_label_end = lc + len(label)

    # ── Waveform ──────────────────────────────────────────────────────────
    if waveform and wf_duration > 0:
        for ci in range(ov_w):
            beat = ci / ov_w * total_beats
            t    = bm.beat_to_sec(beat)
            wi   = int(t / wf_duration * len(waveform))
            amp  = waveform[wi] if 0 <= wi < len(waveform) else 0.0
            ch   = WF_BARS[int(amp * (len(WF_BARS) - 1))]
            _sadd(stdscr, wf_row, TRK_LCOL + ci, ch, curses.color_pair(5) | curses.A_BOLD)
    else:
        _sadd(stdscr, wf_row, TRK_LCOL, '─' * ov_w, curses.A_DIM)

    # Cursor on waveform row
    cc = b2tc(cursor_beat)
    _sadd(stdscr, wf_row, cc, '┃', curses.color_pair(4) | curses.A_BOLD)

    # ── Lane rows ─────────────────────────────────────────────────────────
    for lane in range(lane_rows):
        row = base_row + 2 + lane
        lbl = keybinds[lane].upper() if lane < len(keybinds) else str(lane)
        _sadd(stdscr, row, 0, f'[{lbl}]', curses.color_pair(lane % 8 + 1))
        _sadd(stdscr, row, TRK_LCOL, '─' * ov_w, curses.A_DIM)
        for note in bm.notes:
            if note.lane != lane:
                continue
            nc = b2tc(note.beat)
            ec = b2tc(note.end_beat) if note.is_hold else nc
            left, right = sorted((nc, ec))
            attr = curses.color_pair(lane % 8 + 1) | curses.A_BOLD
            if note.is_hold and left < w:
                span = max(0, min(w - 1, right) - max(TRK_LCOL, left) - 1)
                if span > 0:
                    _sadd(stdscr, row, max(TRK_LCOL, left) + 1, '═' * span, attr)
            if TRK_LCOL <= nc < w:
                _sadd(stdscr, row, nc, '◆' if note.is_hold else '▓', attr)
            if note.is_hold and TRK_LCOL <= ec < w:
                _sadd(stdscr, row, ec, '◇', attr)
        # Cursor tick on each lane row
        _sadd(stdscr, row, cc, '┃', curses.color_pair(4) | curses.A_BOLD)

    # ── Viewport indicator ────────────────────────────────────────────────
    vp_lo    = b2tc(max(0.0, cursor_beat - beats_visible / 2))
    vp_hi    = b2tc(cursor_beat + beats_visible / 2)
    vp_inner = max(0, vp_hi - vp_lo - 2)
    _sadd(stdscr, vp_row, TRK_LCOL, ' ' * ov_w, curses.A_DIM)
    _sadd(stdscr, vp_row, vp_lo,
          ('[' + '═' * vp_inner + ']')[:w - vp_lo],
          curses.color_pair(4) | curses.A_BOLD)

    return 3 + lane_rows   # rows used (ruler + wf + lanes + viewport)


# ── Left panel: vertical falling-notes gameplay ────────────────────────────────

def _draw_left_panel(stdscr, bm, keybinds, cursor_beat, audio_beat,
                     is_playing, beats_visible, subdivision,
                     lw: int, top: int, h: int):
    """Falling-notes view in left half, rows top..h-2."""
    num_lanes = bm.num_lanes
    hit_row   = h - 2
    note_area = max(1, hit_row - top - 1)
    lane_w    = max(2, (lw - VGUTTER) // max(1, num_lanes))
    view_bot  = audio_beat if is_playing else cursor_beat

    def b2r(beat):
        return hit_row - int((beat - view_bot) / beats_visible * note_area)

    # Lane headers
    for lane in range(num_lanes):
        lx = VGUTTER + lane * lane_w
        lbl = keybinds[lane].upper() if lane < len(keybinds) else str(lane)
        cx  = lx + lane_w // 2 - 1
        _sadd(stdscr, top, max(lx, cx), f'[{lbl}]',
              curses.color_pair(lane % 8 + 1) | curses.A_BOLD)

    # Beat grid
    snap_s = 4.0 / subdivision
    k_lo   = max(0, int(view_bot / snap_s) - 1)
    k_hi   = int((view_bot + beats_visible) / snap_s) + 2
    for k in range(k_lo, k_hi):
        b   = k * snap_s
        row = b2r(b)
        if row <= top or row >= hit_row:
            continue
        if k % subdivision == 0:
            lbl_s, ch_s, attr = f'M{k//subdivision+1:<3}', '═', curses.A_BOLD
        elif subdivision % 4 == 0 and k % (subdivision // 4) == 0:
            lbl_s, ch_s, attr = f' {(k//(subdivision//4))%4+1:<3}', '─', curses.A_DIM
        elif subdivision >= 8 and subdivision % 8 == 0 and k % (subdivision // 8) == 0:
            lbl_s, ch_s, attr = '    ', '╌', curses.A_DIM
        else:
            lbl_s, ch_s, attr = '    ', '·', 0
        _sadd(stdscr, row, 0, lbl_s, attr)
        for lane in range(num_lanes):
            lx  = VGUTTER + lane * lane_w
            seg = min(lane_w - 1, lw - lx)
            if seg > 0:
                _sadd(stdscr, row, lx, ch_s * (seg - 1) + '│', attr)

    # Notes
    note_h = max(2, int(note_area / beats_visible / 4))
    for note in bm.notes:
        if note.lane >= num_lanes:
            continue
        ny   = b2r(note.beat)
        ey   = b2r(note.end_beat) if note.is_hold else ny
        lx   = VGUTTER + note.lane * lane_w
        nw   = min(lane_w - 1, lw - lx)
        if nw < 2:
            continue
        attr = curses.color_pair(note.lane % 8 + 1) | curses.A_BOLD
        if note.is_hold:
            body_x = lx + max(0, nw // 2 - 1)
            body_w = max(1, min(3, nw - 1))
            body_top = min(ny, ey)
            body_bottom = max(ny, ey)
            for ry in range(body_top + 1, body_bottom):
                if top < ry < hit_row:
                    _sadd(stdscr, ry, body_x, '║' * body_w, attr)
        rows = (
            ['┌' + '─' * max(0, nw - 2) + '┐'] +
            ['│' + ' ' * max(0, nw - 2) + '│'] * max(0, note_h - 2) +
            ['└' + '─' * max(0, nw - 2) + '┘']
        )
        for di, rstr in enumerate(rows):
            ry = ny - (note_h - 1 - di)
            if top < ry < hit_row:
                _sadd(stdscr, ry, lx, rstr[:nw], attr)
        if note.is_hold:
            tail_rows = (
                ['╭' + '─' * max(0, nw - 2) + '╮'] +
                ['│' + ' ' * max(0, nw - 2) + '│'] * max(0, note_h - 2) +
                ['╰' + '─' * max(0, nw - 2) + '╯']
            )
            for di, rstr in enumerate(tail_rows):
                ry = ey - (note_h - 1 - di)
                if top < ry < hit_row:
                    _sadd(stdscr, ry, lx, rstr[:nw], attr)

    # Hit-zone line
    _sadd(stdscr, hit_row, 0, '━' * (lw - 1), curses.color_pair(4) | curses.A_BOLD)
    _sadd(stdscr, hit_row, 0, f'▶{cursor_beat:.2f}', curses.color_pair(4) | curses.A_BOLD)
    for lane in range(num_lanes):
        lx  = VGUTTER + lane * lane_w
        lbl = keybinds[lane].upper() if lane < len(keybinds) else '?'
        cx  = lx + lane_w // 2 - 1
        _sadd(stdscr, hit_row, cx, f'[{lbl}]', curses.color_pair(lane % 8 + 1))


# ── Right panel: title / info / keybinds ──────────────────────────────────────

def _draw_right_panel(stdscr, bm, keybinds, cursor_beat, beats_visible,
                      subdivision, rx: int, w: int, top: int, h: int,
                      dirty: bool, mode: str, inp_prompt: str, inp_buf: str,
                      audio_ok: bool, is_playing: bool,
                      hold_starts: dict[int, float]):
    rw = w - rx

    # Vertical divider
    for row in range(top, h - 1):
        _sadd(stdscr, row, rx - 1, '│', curses.A_DIM)

    # Title (live while typing T)
    is_title_mode = (mode == 'input' and inp_prompt.startswith('Title'))
    title_str  = inp_buf if is_title_mode else bm.title
    sym        = '▶' if is_playing else '⏸'
    dirty_sym  = ' ✱' if dirty else ''
    title_line = f' {sym} {title_str}{"█" if is_title_mode else ""}{dirty_sym}'
    title_attr = (curses.A_REVERSE | curses.A_BOLD) if is_title_mode \
                 else (curses.A_BOLD | curses.color_pair(5))
    _sadd(stdscr, top, rx, title_line[:rw], title_attr)

    is_diff_mode = (mode == 'input' and inp_prompt.startswith('Difficulty'))
    diff_str = inp_buf if is_diff_mode else bm.difficulty
    diff_attr = (curses.A_REVERSE | curses.A_BOLD) if is_diff_mode else curses.A_DIM
    _sadd(stdscr, top + 1, rx, f' Diff:{diff_str}{"█" if is_diff_mode else ""}'[:rw], diff_attr)

    # BPM (live while typing B)
    is_bpm_mode = (mode == 'input' and inp_prompt.startswith('BPM'))
    bpm_str     = inp_buf if is_bpm_mode else f'{bm.bpm:.1f}'
    bpm_cursor  = '█' if is_bpm_mode else ''
    bpm_attr    = (curses.A_REVERSE | curses.A_BOLD) if is_bpm_mode else curses.A_DIM
    timing_hint = f'  TP:{len(bm.timings)}' if len(bm.timings) > 1 else ''
    _sadd(stdscr, top + 2, rx,
          f' BPM:{bpm_str}{bpm_cursor}  Off:{bm.offset*1000:.0f}ms{timing_hint}',
          bpm_attr)

    audio_name = os.path.basename(bm.audio_file) if bm.audio_file else '(no audio)'
    off_s = f'  hit:{bm.hit_offset:+d}ms' if bm.hit_offset else ''
    _sadd(stdscr, top + 3, rx,
          f' Beat:{cursor_beat:.3f}  {"♫" if audio_ok else "✗"}{off_s}', curses.A_DIM)
    _sadd(stdscr, top + 4, rx, f' {audio_name}'[:rw], curses.A_DIM)

    prev_s = bm.preview_time
    prev_str = f'{prev_s*1000:.0f}ms' if prev_s >= 0 else '(not set)'
    _sadd(stdscr, top + 5, rx, f' Preview: {prev_str}'[:rw], curses.A_DIM)

    # Subdivision selector
    _sadd(stdscr, top + 6, rx, ' Snap:', curses.A_DIM)
    sx = rx + 6
    snap_values = _snap_family(subdivision)
    family_label = 'Triplet' if snap_values is TRIPLET_SUBDIVS else 'Straight'
    _sadd(stdscr, top + 6, rx + 34, f' \\:{family_label}'[:max(0, rw - 34)], curses.A_DIM)
    for key_n, div in zip('1234', snap_values):
        label = _snap_label(div)
        if div == subdivision:
            attr = curses.color_pair(4) | curses.A_BOLD | curses.A_REVERSE
        else:
            attr = curses.A_DIM
        btn = f' {key_n}:{label} '
        _sadd(stdscr, top + 6, sx, btn, attr)
        sx += len(btn)

    _sadd(stdscr, top + 7, rx, '─' * (rw - 1), curses.A_DIM)
    if hold_starts:
        arms = '  '.join(
            f'{keybinds[lane].upper()}@{beat:.2f}'
            for lane, beat in sorted(hold_starts.items())
            if lane < len(keybinds)
        )
        _sadd(stdscr, top + 8, rx, f' Hold armed: {arms}'[:rw], curses.color_pair(4) | curses.A_BOLD)

    keys = [
        ' ↑/↓  move snap',
        ' ,/.  ±beat',
        ' [/]  page jump',
        ' 1-4  snap in current family',
        ' \\    toggle straight/triplet',
        ' TAB  cycle within family',
        ' +/-  zoom',
        ' SPC  play/pause',
        ' F    difficulty',
        ' K    key count (lanes)',
        ' B    BPM',
        ' O    offset (type)',
        ' {/}  ±1ms offset',
        ' H    hit offset',
        ' Editing BPM/offset resets multi-BPM timing',
        ' T    title',
        ' A    audio file',
        ' S    save',
        ' Shift+lane hold note',
        ' DEL  erase beat',
        ' V    set preview point',
        ' P    play@start',
        ' Q    quit',
    ]
    for i, line in enumerate(keys):
        row = top + 9 + i
        if row >= h - 1:
            break
        _sadd(stdscr, row, rx, line[:rw], curses.A_DIM)


# ── Editor entry point ────────────────────────────────────────────────────────

def run_editor(stdscr, cfg: dict, path: str | None = None, template_path: str | None = None) -> None:
    curses.curs_set(0)
    stdscr.timeout(0)

    if path:
        bm = Beatmap.load(path)
        save_path = path
        save_dir_override = os.path.dirname(path)
    elif template_path:
        src = Beatmap.load(template_path)
        bm = Beatmap(
            title=src.title,
            difficulty='New Difficulty',
            audio_file=src.audio_file,
            bpm=src.bpm,
            offset=src.offset,
            num_lanes=src.num_lanes,
            timings=list(src.timings),
            notes=[],
        )
        save_path = None
        save_dir_override = os.path.dirname(template_path)
    else:
        bm = Beatmap()
        save_path = None
        save_dir_override = None
    audio     = AudioPlayer()
    audio.set_volume(cfg.get('song_volume', 0.8))
    audio_ok  = False

    waveform:    list[float] = []
    wf_duration: float      = 0.0

    resolved = bm.resolve_audio(path or template_path)
    if resolved:
        audio_ok      = audio.load(resolved)
        bm.audio_file = resolved
        # Show loading message while waveform is computed (can take 1-2 s)
        h, w = stdscr.getmaxyx()
        msg  = f' Loading waveform: {os.path.basename(resolved)} … '
        try:
            stdscr.erase()
            stdscr.addstr(h // 2, max(0, (w - len(msg)) // 2), msg, curses.A_BOLD)
            stdscr.refresh()
        except curses.error:
            pass
        waveform, wf_duration = _compute_waveform(resolved)
        # Drain any keys that accumulated during waveform load
        stdscr.timeout(0)
        while stdscr.getch() != curses.ERR:
            pass

    keybinds      = cfg.get('editor_keybinds', ['z', 'x', 'c', 'v', 'n', 'm', 'k', 'l'])
    hitsound_volume = max(0.0, min(1.0, float(cfg.get('hitsound_volume', 0.14))))
    hitsound_template = HIT_SOUND_TEMPLATES[cfg.get('hitsound_template', 0) % len(HIT_SOUND_TEMPLATES)]
    subdivision   = 8
    beats_visible = max(4.0, bm.bpm * 2.0 / 60.0)
    cursor_beat   = 0.0
    dirty         = False
    status        = ''
    hold_starts: dict[int, float] = {}

    mode       = 'edit'
    inp_prompt = ''
    inp_buf    = ''
    inp_cb     = None

    def snap(b: float) -> float:
        snap_s = 4.0 / subdivision
        return max(0.0, round(b / snap_s) * snap_s)

    def toggle_note(lane: int, beat: float) -> None:
        nonlocal dirty
        s   = 4.0 / subdivision
        hit = [n for n in bm.notes if n.lane == lane and abs(n.beat - beat) < s * 0.5]
        if hit:
            for n in hit: bm.notes.remove(n)
        else:
            bm.notes.append(Note(snap(beat), lane))
        dirty = True

    def toggle_hold_note(lane: int, beat: float) -> None:
        nonlocal dirty, status
        beat = snap(beat)
        if lane not in hold_starts:
            hold_starts[lane] = beat
            status = f'Hold start armed on {keybinds[lane].upper()} at {beat:.2f}'
            return
        start = hold_starts.pop(lane)
        if beat <= start:
            status = 'Hold end must be after the start.'
            return
        bm.notes.append(Note(start, lane, beat))
        dirty = True
        status = f'Hold note {start:.2f} → {beat:.2f}'

    def do_save() -> None:
        nonlocal save_path, dirty, status
        if not save_path:
            base_dir = save_dir_override or os.path.join(BEATMAPS_DIR, bm.song_folder_name)
            save_path = bm.default_map_path(base_dir)
        bm.save(save_path)
        dirty  = False
        status = f'Saved → {os.path.basename(os.path.dirname(save_path))}/{os.path.basename(save_path)}'

    def start_input(prompt, initial, cb) -> None:
        nonlocal mode, inp_prompt, inp_buf, inp_cb
        mode, inp_prompt, inp_buf, inp_cb = 'input', prompt, initial, cb

    while True:
        t0   = time.monotonic()
        h, w = stdscr.getmaxyx()

        if audio.playing:
            cursor_beat = max(0.0, bm.sec_to_beat(audio.position))

        num_lanes  = bm.num_lanes
        lane_rows  = min(num_lanes, 6)
        ov_rows    = 3 + lane_rows          # ruler + wf + lanes + viewport
        sep_row    = ov_rows                # separator line
        main_top   = ov_rows + 1            # first row below separator
        lw         = w // 2                 # left panel width
        rx         = lw + 1                 # right panel start col

        stdscr.erase()

        # Top track: full-width ruler + waveform + lanes + viewport
        _draw_top_track(stdscr, bm, keybinds, cursor_beat, beats_visible,
                        waveform, wf_duration, 0, w)

        # Separator
        _sadd(stdscr, sep_row, 0, '═' * (w - 1), curses.A_DIM)

        # Left panel: falling-notes gameplay
        _draw_left_panel(stdscr, bm, keybinds, cursor_beat,
                         bm.sec_to_beat(audio.position) if audio.playing else cursor_beat,
                         audio.playing, beats_visible, subdivision,
                         lw, main_top, h)

        # Right panel: info + keybinds
        _draw_right_panel(stdscr, bm, keybinds, cursor_beat, beats_visible,
                          subdivision, rx, w, main_top, h, dirty,
                          mode, inp_prompt, inp_buf, audio_ok, audio.playing,
                          hold_starts)

        # Status / input row
        if mode == 'input':
            _sadd(stdscr, h - 1, 0, f' {inp_prompt}{inp_buf}█'[:w - 1], curses.A_REVERSE)
        else:
            _sadd(stdscr, h - 1, 0,
                  (f' {status}' if status
                   else ' F=difficulty  B=BPM  O=offset  H=hit offset  A=audio  T=title  S=save  Q=quit')[:w - 1],
                  curses.A_DIM)

        stdscr.refresh()

        # ── Input ──────────────────────────────────────────────────────────
        ch = stdscr.getch()
        if ch == curses.ERR:
            status = ''
            rem = FRAME - (time.monotonic() - t0)
            if rem > 0: time.sleep(rem)
            continue

        if mode == 'input':
            if ch in (curses.KEY_ENTER, 10, 13):
                if inp_cb: inp_cb(inp_buf)
                mode = 'edit'
            elif ch == 27:
                mode = 'edit'
            elif ch in (curses.KEY_BACKSPACE, 127, 8):
                inp_buf = inp_buf[:-1]
            elif 32 <= ch < 127:
                inp_buf += chr(ch)
            rem = FRAME - (time.monotonic() - t0)
            if rem > 0: time.sleep(rem)
            continue

        status = ''
        s = 4.0 / subdivision

        if ch in (ord('q'), 27):
            if dirty: do_save()
            audio.stop(); return
        elif ch == ord('s'):
            do_save()
        elif ch == ord(' '):
            if not audio_ok:
                status = 'No audio — press A to load a file.'
            elif audio.playing:
                audio.pause()
            else:
                audio.play(bm.beat_to_sec(cursor_beat))
        elif ch in (ord('p'), ord('P')):
            if audio_ok:
                cursor_beat = 0.0
                audio.play(bm.beat_to_sec(0.0))
            else:
                status = 'No audio loaded.'
        elif ch in (ord('b'), ord('B')):
            def _bpm(v):
                nonlocal dirty, beats_visible
                try:
                    bm.set_base_timing(max(1.0, float(v)), bm.offset)
                    beats_visible = max(4.0, bm.bpm * 2.0 / 60.0)
                    dirty = True
                except ValueError: pass
            start_input('BPM: ', str(bm.bpm), _bpm)
        elif ch in (ord('o'), ord('O')):
            def _off(v):
                nonlocal dirty
                try:
                    bm.set_base_timing(bm.bpm, float(v) / 1000.0)
                    dirty = True
                except ValueError: pass
            start_input('Offset (ms): ', f'{bm.offset*1000:.1f}', _off)
        elif ch == ord('{'):
            bm.set_base_timing(bm.bpm, bm.offset - 0.001); dirty = True
            status = f'Offset: {bm.offset*1000:.1f} ms'
        elif ch == ord('}'):
            bm.set_base_timing(bm.bpm, bm.offset + 0.001); dirty = True
            status = f'Offset: {bm.offset*1000:.1f} ms'
        elif ch in (ord('h'), ord('H')):
            def _hoff(v):
                nonlocal dirty
                try:
                    bm.hit_offset = max(-500, min(500, int(round(float(v)))))
                    dirty = True
                except ValueError:
                    pass
            start_input('Hit Offset (ms): ', str(bm.hit_offset), _hoff)
        elif ch in (ord('v'), ord('V')):
            if audio_ok and audio.playing:
                bm.preview_time = audio.position
                dirty = True
                status = f'Preview point: {bm.preview_time*1000:.0f}ms'
            elif audio_ok:
                bm.preview_time = bm.beat_to_sec(cursor_beat)
                dirty = True
                status = f'Preview point: {bm.preview_time*1000:.0f}ms'
            else:
                status = 'No audio loaded — load audio first (A)'
        elif ch in (ord('t'), ord('T')):
            def _ttl(v):
                nonlocal dirty
                bm.title = v; dirty = True
            start_input('Title: ', bm.title, _ttl)
        elif ch in (ord('f'), ord('F')):
            def _diff(v):
                nonlocal dirty
                bm.difficulty = v.strip() or 'Normal'
                dirty = True
            start_input('Difficulty: ', bm.difficulty, _diff)
        elif ch in (ord('k'), ord('K')):
            def _lanes(v):
                nonlocal dirty
                try:
                    n = max(1, min(7, int(v)))
                    bm.num_lanes = n
                    dirty = True
                except ValueError:
                    pass
            start_input('Key count (1-7): ', str(bm.num_lanes), _lanes)
        elif ch in (ord('a'), ord('A')):
            stdscr.nodelay(False)
            start_dir = (os.path.dirname(save_path) if save_path
                         else os.path.expanduser('~/Music'))
            chosen = _file_browser(stdscr, start_dir)
            stdscr.timeout(0)
            if chosen:
                if audio.load(chosen):
                    bm.audio_file = chosen; audio_ok = True; dirty = True
                    waveform, wf_duration = _compute_waveform(chosen)
                    status = f'Loaded: {os.path.basename(chosen)}'
                else:
                    status = f'Failed: {os.path.basename(chosen)}'
        elif ch == ord('\\'):
            current_family = _snap_family(subdivision)
            family_idx = current_family.index(subdivision) if subdivision in current_family else 1
            next_family = STRAIGHT_SUBDIVS if current_family is TRIPLET_SUBDIVS else TRIPLET_SUBDIVS
            subdivision = next_family[min(family_idx, len(next_family) - 1)]
            family_name = 'Triplet' if next_family is TRIPLET_SUBDIVS else 'Straight'
            status = f'Snap family: {family_name} ({_snap_label(subdivision)})'
        elif ch == 9:   # Tab — cycle subdivision
            current_family = _snap_family(subdivision)
            idx = current_family.index(subdivision) if subdivision in current_family else 1
            subdivision = current_family[(idx + 1) % len(current_family)]
            status = f'Snap: {_snap_label(subdivision)}'
        elif ch == ord('1'):
            subdivision = _snap_family(subdivision)[0]; status = f'Snap: {_snap_label(subdivision)}'
        elif ch == ord('2'):
            subdivision = _snap_family(subdivision)[1]; status = f'Snap: {_snap_label(subdivision)}'
        elif ch == ord('3'):
            subdivision = _snap_family(subdivision)[2]; status = f'Snap: {_snap_label(subdivision)}'
        elif ch == ord('4'):
            subdivision = _snap_family(subdivision)[3]; status = f'Snap: {_snap_label(subdivision)}'

        elif not audio.playing:
            if ch in (curses.KEY_UP, curses.KEY_LEFT):
                cursor_beat = snap(cursor_beat + s)
            elif ch in (curses.KEY_DOWN, curses.KEY_RIGHT):
                cursor_beat = max(0.0, snap(cursor_beat - s))
            elif ch in (ord(','), ord('<')):
                cursor_beat = snap(cursor_beat + 1.0)
            elif ch in (ord('.'), ord('>')):
                cursor_beat = max(0.0, snap(cursor_beat - 1.0))
            elif ch == ord('['):
                cursor_beat = snap(cursor_beat + beats_visible)
            elif ch == ord(']'):
                cursor_beat = max(0.0, snap(cursor_beat - beats_visible))
            elif ch == curses.KEY_HOME:
                cursor_beat = 0.0
            elif ch in (ord('+'), ord('=')):
                beats_visible = max(2.0, beats_visible / 2)
                status = f'{beats_visible:.1f} beats visible'
            elif ch == ord('-'):
                beats_visible = min(64.0, beats_visible * 2)
                status = f'{beats_visible:.1f} beats visible'
            elif ch in (curses.KEY_DC, 127, 8):
                old = len(bm.notes)
                bm.notes = [
                    n for n in bm.notes
                    if not (
                        n.beat - s * 0.5 <= cursor_beat <= (n.end_beat or n.beat) + s * 0.5
                    )
                ]
                if len(bm.notes) < old: dirty = True
            else:
                for lane in range(num_lanes):
                    if lane >= len(keybinds):
                        continue
                    if ch == ord(keybinds[lane]):
                        toggle_note(lane, cursor_beat)
                        break
                    if keybinds[lane].isalpha() and ch == ord(keybinds[lane].upper()):
                        toggle_hold_note(lane, cursor_beat)
                        break

        else:
            for lane in range(num_lanes):
                if lane >= len(keybinds):
                    continue
                if ch == ord(keybinds[lane]):
                    play_hit_sound(hitsound_template, hitsound_volume)
                    ab = snap(bm.sec_to_beat(audio.position))
                    bm.notes.append(Note(ab, lane))
                    dirty = True
                    break
                if keybinds[lane].isalpha() and ch == ord(keybinds[lane].upper()):
                    play_hit_sound(hitsound_template, hitsound_volume)
                    toggle_hold_note(lane, bm.sec_to_beat(audio.position))
                    break

        rem = FRAME - (time.monotonic() - t0)
        if rem > 0:
            time.sleep(rem)
