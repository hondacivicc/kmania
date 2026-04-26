"""Rhythm game mode — notes fall to a hit zone, score by timing accuracy."""
from __future__ import annotations
import curses, json, os, time, datetime
from beatmap import Beatmap
from audio   import AudioPlayer, HIT_SOUND_TEMPLATES, play_hit_sound
from templates import RECT_W
from skins import load_skin, list_skins

CONFIG_PATH = os.path.expanduser('~/.config/shoot-rects.json')
BASE_APPROACH_SEC = 2.0     # seconds for a note to travel top → hit zone at speed 1x
PRESS_EFFECT_SEC = 0.18
HIT_W        = 0.040        # perfect  window (±s)
GREAT_W      = 0.080        # great    window
GOOD_W       = 0.120        # good     window (miss beyond this)
FRAME_CAP_OPTIONS = [60, 90, 120, 144, 165, 240, 0]

JUDGEMENTS = {
    'perfect': (curses.COLOR_CYAN,    '✦ PERFECT'),
    'great':   (curses.COLOR_GREEN,   '★ GREAT'),
    'good':    (curses.COLOR_YELLOW,  '● GOOD'),
    'miss':    (curses.COLOR_RED,     '✕ MISS'),
}
ACCURACY_WEIGHTS = {
    'perfect': 300,
    'great': 200,
    'good': 100,
    'miss': 0,
}

SCORE_MAX_ENTRIES = 5


def _score_path(bm_path: str) -> str:
    base = os.path.splitext(bm_path)[0]
    return base + '.score.json'


def _load_scores(bm_path: str) -> list[dict]:
    try:
        with open(_score_path(bm_path)) as f:
            data = json.load(f)
        return data.get('scores', [])
    except (OSError, json.JSONDecodeError, KeyError):
        return []


def _save_score(bm_path: str, score: int, counts: dict, max_combo: int) -> None:
    accuracy = _accuracy_percent(counts)
    entry = {
        'score': score,
        'accuracy': round(accuracy, 2),
        'max_combo': max_combo,
        'counts': dict(counts),
        'date': datetime.date.today().isoformat(),
    }
    scores = _load_scores(bm_path)
    scores.append(entry)
    scores.sort(key=lambda x: x['score'], reverse=True)
    scores = scores[:SCORE_MAX_ENTRIES]
    try:
        with open(_score_path(bm_path), 'w') as f:
            json.dump({'scores': scores}, f, indent=2)
    except OSError:
        pass


def _sadd(win, y, x, s, attr=0):
    h, w = win.getmaxyx()
    if y < 0 or y >= h or x < 0 or x >= w:
        return
    try:
        win.addstr(y, x, s[:w - x], attr)
    except curses.error:
        pass


def _lane_x(lane, num_lanes, field_w, field_offset=0):
    section = max(1, field_w // num_lanes)
    return field_offset + lane * section + max(0, (section - RECT_W) // 2)


def _lane_cx(lane, num_lanes, field_w, field_offset=0):
    section = max(1, field_w // num_lanes)
    return field_offset + lane * section + section // 2


def _draw_press_effect(win, lane, num_lanes, field_w, field_offset, hit_y, now, started, color_attr, skin=None):
    phase = (now - started) / PRESS_EFFECT_SEC
    if phase < 0.0 or phase >= 1.0:
        return

    section   = max(1, field_w // num_lanes)
    cx        = _lane_cx(lane, num_lanes, field_w, field_offset)
    lane_left  = field_offset + lane * section
    lane_right = field_offset + (lane + 1) * section

    if skin is not None:
        rows = skin.press_anim_rows(phase)
        if rows is not None:
            attr = color_attr | (curses.A_BOLD if phase < 0.35 else curses.A_DIM if phase > 0.65 else 0)
            start_y = hit_y - len(rows) + 1
            for i, row in enumerate(rows):
                w = max(1, len(row))
                x = max(lane_left, min(lane_right - w, cx - w // 2))
                _sadd(win, start_y + i, x, row, attr)
            return

    base_w = min(max(3, section // 4), max(3, section - 3))
    top_w  = min(max(1, base_w - 2), max(1, section - 4))
    mid_w  = min(max(2, base_w - 1), max(2, section - 4))

    if phase < 0.22:
        bands = [
            (hit_y - 4, top_w, "^"),
            (hit_y - 3, top_w, ":"),
            (hit_y - 2, mid_w, ".'."),
            (hit_y - 1, base_w, ". : ."),
            (hit_y, base_w, ": ^ :"),
        ]
        attr = color_attr | curses.A_BOLD
    elif phase < 0.52:
        bands = [
            (hit_y - 3, top_w, "^"),
            (hit_y - 2, mid_w, ".'."),
            (hit_y - 1, base_w, ". . ."),
            (hit_y, base_w, ". : ."),
        ]
        attr = color_attr | curses.A_BOLD | curses.A_DIM
    elif phase < 0.78:
        bands = [
            (hit_y - 2, top_w, "^"),
            (hit_y - 1, mid_w, ".'."),
            (hit_y, base_w, ". . ."),
        ]
        attr = color_attr | curses.A_DIM
    else:
        bands = [
            (hit_y - 1, top_w, "'"),
            (hit_y, mid_w, ".:."),
        ]
        attr = color_attr | curses.A_DIM

    for row, band_w, seed in bands:
        band_w = min(max(1, band_w), max(1, section - 1))
        left   = max(lane_left, cx - band_w // 2)
        right  = min(lane_right, left + band_w)
        band_w = max(1, right - left)
        _sadd(win, row, left, _effect_pattern(band_w, seed), attr)


def _effect_pattern(width, seed):
    if width <= 1:
        return seed[len(seed) // 2]
    return ''.join(seed[i * (len(seed) - 1) // (width - 1)] for i in range(width))


def _judge_from_err(err):
    if err < HIT_W:
        return 'perfect'
    if err < GREAT_W:
        return 'great'
    return 'good'


def _popup_for_judge(judge, show_hit_rating, now, popup_duration, label=''):
    if not show_hit_rating:
        return None
    text = JUDGEMENTS[judge][1] if not label else f'{label} {JUDGEMENTS[judge][1]}'
    return {
        'text': text,
        'attr': curses.color_pair({'perfect': 3, 'great': 2, 'good': 4, 'miss': 1}[judge]) | curses.A_BOLD,
        'expire': now + popup_duration,
    }


def _hold_tail_rows(note_rows):
    width = max(2, len(note_rows[0]) if note_rows else RECT_W)
    if len(note_rows) <= 2:
        return [
            '╭' + '─' * max(0, width - 2) + '╮',
            '╰' + '─' * max(0, width - 2) + '╯',
        ]
    return (
        ['╭' + '─' * max(0, width - 2) + '╮'] +
        ['│' + ' ' * max(0, width - 2) + '│'] * max(0, len(note_rows) - 2) +
        ['╰' + '─' * max(0, width - 2) + '╯']
    )


def _save_config(cfg):
    try:
        os.makedirs(os.path.dirname(CONFIG_PATH) or '.', exist_ok=True)
        with open(CONFIG_PATH, 'w') as fh:
            json.dump(cfg, fh, indent=2)
    except OSError:
        pass


def _accuracy_percent(counts):
    total_hits = sum(counts.values())
    if total_hits <= 0:
        return 100.0
    earned = sum(ACCURACY_WEIGHTS[judge] * counts[judge] for judge in JUDGEMENTS)
    return earned * 100.0 / (total_hits * ACCURACY_WEIGHTS['perfect'])


def _frame_cap_label(value: int) -> str:
    return 'Uncapped' if value == 0 else f'{value} FPS'


def _frame_budget(cfg: dict, default: int = 120) -> float:
    value = cfg.get('frame_cap', default)
    return 0.0 if value == 0 else 1.0 / max(1, int(value))


def _draw_game_stats(stdscr, bm_title: str, score: int, counts: dict,
                     max_combo: int, combo: int, w: int) -> None:
    """Draw minimal stats overlay at the top of the screen."""
    accuracy = _accuracy_percent(counts)
    line = f' Score: {score:>8}   Acc: {accuracy:>6.2f}%   Combo: {combo}x / {max_combo}   P:{counts["perfect"]} G:{counts["great"]} O:{counts["good"]} M:{counts["miss"]}'
    _sadd(stdscr, 0, 0, line[:w - 1], curses.A_DIM)


def run_rhythm(stdscr, cfg: dict, bm_path: str) -> None:
    curses.curs_set(0)
    stdscr.timeout(0)

    bm       = Beatmap.load(bm_path)
    audio    = AudioPlayer()
    resolved = bm.resolve_audio(bm_path)
    if not resolved or not audio.load(resolved):
        _show_error(stdscr, f'Cannot load audio: {bm.audio_file}')
        return

    keybinds = cfg.get('keybinds', ['d', 'f', 'j', 'k', 'g', 'h', 'v', 'n'])
    num_keys = 4
    speed = 1.5
    approach_sec = BASE_APPROACH_SEC
    skin = load_skin(cfg.get('skin', 'default'))
    note_rows = skin.note_rows(0.0)
    note_h = skin.note_h
    field_width = max(0.2, min(1.0, float(cfg.get('field_width', 1.0))))
    universal_offset = int(cfg.get('universal_offset', 0))
    show_hit_rating = True
    show_combo = True
    one_tap_holds = False
    song_volume = 0.8
    hitsound_volume = 0.14
    hitsound_template = HIT_SOUND_TEMPLATES[0]
    keymap = {}

    note_state = []
    note_times: list[float] = []
    tail_times: list[float] = []

    _lead_in    = 0.0   # seconds of silence before audio starts
    _lead_start = 0.0   # monotonic time when lead-in began
    _audio_live = False # True once audio.play() has been called
    _lead_at_pause = 0.0  # elapsed lead-in time at last pause

    score     = 0
    combo     = 0
    max_combo = 0
    counts    = {k: 0 for k in JUDGEMENTS}
    active_holds: dict[int, int] = {}

    press_effects: list[tuple] = []
    center_popup = None
    show_stats = False  # Toggle with Tab key
    skip_silence_available = False
    skip_to_time = 0.0

    popup_duration = max(0.05, 30.0 / max(1.0, bm.bpm))

    def sync_cfg():
        nonlocal keybinds, num_keys, speed, approach_sec, note_rows, note_h, show_hit_rating, show_combo, one_tap_holds, song_volume, hitsound_volume, hitsound_template, keymap, skin, field_width, universal_offset, note_times, tail_times, skip_silence_available, skip_to_time
        keybinds = cfg.get('keybinds', ['d', 'f', 'j', 'k', 'g', 'h', 'v', 'n'])
        num_keys = bm.num_lanes
        speed = max(0.5, float(cfg.get('speed', 1.5)))
        approach_sec = max(0.35, BASE_APPROACH_SEC / speed)
        skin = load_skin(cfg.get('skin', 'default'))
        note_rows = skin.note_rows(0.0)
        note_h = skin.note_h
        field_width = max(0.2, min(1.0, float(cfg.get('field_width', 1.0))))
        universal_offset = int(cfg.get('universal_offset', 0))
        _off = (universal_offset + bm.hit_offset) / 1000.0
        note_times = [bm.beat_to_sec(n.beat) + _off for n in bm.notes]
        tail_times = [bm.beat_to_sec(n.end_beat) + _off if n.is_hold else note_times[i]
                      for i, n in enumerate(bm.notes)]
        skip_silence_available = (note_times and note_times[0] > 7.0)
        skip_to_time = max(0.0, note_times[0] - 2.0) if skip_silence_available else 0.0
        show_hit_rating = cfg.get('show_hit_rating', True)
        show_combo = cfg.get('show_combo', True)
        one_tap_holds = cfg.get('one_tap_holds', False)
        song_volume = max(0.0, min(1.0, float(cfg.get('song_volume', 0.8))))
        hitsound_volume = max(0.0, min(1.0, float(cfg.get('hitsound_volume', 0.14))))
        hitsound_template = HIT_SOUND_TEMPLATES[cfg.get('hitsound_template', 0) % len(HIT_SOUND_TEMPLATES)]
        audio.set_volume(song_volume)
        keymap = {
            ord(keybinds[i]): i
            for i in range(num_keys)
            if i < len(keybinds)
        }

    def reset_run_state():
        nonlocal note_state, score, combo, max_combo, counts, press_effects, center_popup, active_holds
        nonlocal _lead_in, _lead_start, _audio_live, _lead_at_pause
        audio.stop()
        note_state = [
            {
                'status': 'pending',
                'head_judge': None,
                'tail_judge': None,
            }
            for _ in bm.notes
        ]
        score = 0
        combo = 0
        max_combo = 0
        counts = {k: 0 for k in JUDGEMENTS}
        active_holds = {}
        press_effects = []
        center_popup = None
        first_hit = min(note_times) if note_times else 0.0
        _lead_in = max(0.0, 1.5 - first_hit)
        _lead_start = time.monotonic()
        _lead_at_pause = 0.0
        _audio_live = False

    def apply_judge(judge, now, label=''):
        nonlocal score, combo, max_combo, center_popup
        if judge == 'miss':
            combo = 0
        else:
            pts = {'perfect': 300, 'great': 200, 'good': 100}[judge]
            score += pts * (1 + combo // 10)
            combo += 1
            max_combo = max(max_combo, combo)
        counts[judge] += 1
        popup = _popup_for_judge(judge, show_hit_rating, now, popup_duration, label)
        if popup is not None:
            center_popup = popup

    sync_cfg()
    reset_run_state()

    while True:
        t0   = time.monotonic()
        frame_time = _frame_budget(cfg)
        now  = time.monotonic()
        h, w = stdscr.getmaxyx()
        label_y = h - 1
        hit_bottom_y = h - 3
        target_y = hit_bottom_y - note_h + 1
        _elapsed = time.monotonic() - _lead_start
        if not _audio_live:
            if _elapsed >= _lead_in:
                audio.play(0.0)
                _audio_live = True
                ap = audio.position
            else:
                ap = _elapsed - _lead_in  # negative during lead-in
        else:
            ap = audio.position

        for i, st in enumerate(note_state):
            if st['status'] == 'pending' and ap > note_times[i] + GOOD_W:
                st['status'] = 'miss'
                apply_judge('miss', now, 'HEAD' if bm.notes[i].is_hold else '')
            elif st['status'] == 'holding' and ap > tail_times[i] + GOOD_W:
                if active_holds.get(bm.notes[i].lane) == i:
                    active_holds.pop(bm.notes[i].lane, None)
                if one_tap_holds:
                    st['status'] = 'done'
                else:
                    st['status'] = 'miss'
                    apply_judge('miss', now, 'TAIL')

        while True:
            ch = stdscr.getch()
            if ch == curses.ERR:
                break
            if ch == ord('q'):
                audio.stop()
                _save_score(bm_path, score, counts, max_combo)
                _show_score(stdscr, bm.display_title, score, counts, max_combo)
                return
            if ch == ord('s') and skip_silence_available and ap < skip_to_time:
                audio.position = skip_to_time
                _lead_in = max(0.0, skip_to_time)
                _lead_start = time.monotonic()
                _audio_live = True
            if ch == 9:  # Tab
                show_stats = not show_stats
            if ch == 27:
                if _audio_live:
                    audio.pause()
                else:
                    _lead_at_pause = time.monotonic() - _lead_start
                action = _run_pause_menu(stdscr, cfg, bm, bm_path)
                if action == 'quit':
                    audio.stop()
                    _save_score(bm_path, score, counts, max_combo)
                    _show_score(stdscr, bm.display_title, score, counts, max_combo)
                    return
                if action == 'restart':
                    sync_cfg()
                    reset_run_state()
                    break
                if action == 'settings':
                    sync_cfg()
                    if _audio_live:
                        audio.resume()
                    else:
                        _lead_start = time.monotonic() - _lead_at_pause
                    continue
                _run_resume_countdown(stdscr, bm.bpm_at_sec(audio.position) if _audio_live else bm.bpm)
                if _audio_live:
                    audio.resume()
                else:
                    _lead_start = time.monotonic() - _lead_at_pause
                break
            if ch == ord('`'):
                sync_cfg()
                reset_run_state()
                break
            if ch == ord('-'):
                speed = round(max(0.5, speed - 0.1), 1)
                approach_sec = max(0.35, BASE_APPROACH_SEC / speed)
                cfg['speed'] = speed
                _save_config(cfg)
            elif ch == ord('='):
                speed = round(min(10.0, speed + 0.1), 1)
                approach_sec = max(0.35, BASE_APPROACH_SEC / speed)
                cfg['speed'] = speed
                _save_config(cfg)
            elif ch == ord('['):
                field_width = round(max(0.2, field_width - 0.05), 2)
                cfg['field_width'] = field_width
                _save_config(cfg)
            elif ch == ord(']'):
                field_width = round(min(1.0, field_width + 0.05), 2)
                cfg['field_width'] = field_width
                _save_config(cfg)
            if ch in keymap:
                lane = keymap[ch]
                play_hit_sound(hitsound_template, hitsound_volume)
                press_effects.append((
                    lane,
                    now,
                    curses.color_pair(lane % 8 + 1),
                ))
                active_idx = active_holds.get(lane)
                if active_idx is not None:
                    err = abs(ap - tail_times[active_idx])
                    if err < GOOD_W:
                        judge = _judge_from_err(err)
                        note_state[active_idx]['tail_judge'] = judge
                        note_state[active_idx]['status'] = 'done'
                        active_holds.pop(lane, None)
                        apply_judge(judge, now, 'RELEASE')
                    continue

                best_i = -1
                best_err = 9999.0
                for i, (note, nt, st) in enumerate(zip(bm.notes, note_times, note_state)):
                    if st['status'] != 'pending' or note.lane != lane:
                        continue
                    err = abs(ap - nt)
                    if err < GOOD_W and err < best_err:
                        best_err = err
                        best_i = i
                if best_i == -1:
                    continue

                judge = _judge_from_err(best_err)
                note_state[best_i]['head_judge'] = judge
                if bm.notes[best_i].is_hold:
                    note_state[best_i]['status'] = 'holding'
                    if not one_tap_holds:
                        active_holds[lane] = best_i
                    apply_judge(judge, now, 'PRESS' if not one_tap_holds else '')
                else:
                    note_state[best_i]['status'] = 'done'
                    apply_judge(judge, now)

        stdscr.erase()

        if show_stats:
            _draw_game_stats(stdscr, bm.display_title, score, counts, max_combo, combo, w)

        accuracy = _accuracy_percent(counts)
        combo_hdr = f'   Combo:{combo:>4}' if show_combo else ''
        if ap < 0:
            hdr = f' {bm.display_title[:20]}   Get ready... {-ap:.1f}s'
        else:
            hdr = f' {bm.display_title[:20]}   Score:{score:>8}{combo_hdr}   {accuracy:>6.2f}%   {ap:.2f}s'
        _sadd(stdscr, 0, 0, hdr[:w - 1], curses.A_BOLD | curses.color_pair(5))

        jline = '  '.join(f'{JUDGEMENTS[k][1].split()[-1]}:{counts[k]}' for k in JUDGEMENTS)
        _sadd(stdscr, 1, max(0, (w - len(jline)) // 2), jline, curses.A_DIM)

        field_w      = max(RECT_W * num_keys, int(w * field_width))
        field_offset = max(0, (w - field_w) // 2)

        for lane in range(num_keys):
            section = max(1, field_w // num_keys)
            cx  = _lane_cx(lane, num_keys, field_w, field_offset)
            lbl = keybinds[lane].upper() if lane < len(keybinds) else '?'
            marker = _effect_pattern(max(3, min(5, section - 2)), skin.hit_marker_seed())
            mx = max(field_offset + lane * section, cx - len(marker) // 2)
            marker_attr = curses.color_pair(lane % 8 + 1) | (curses.A_BOLD if lane in active_holds else curses.A_DIM)
            _sadd(stdscr, hit_bottom_y, mx, marker, marker_attr)
            _sadd(stdscr, label_y, cx - 1, f'[{lbl}]',
                  curses.color_pair(lane % 8 + 1) | curses.A_BOLD)

        note_rows = skin.note_rows(now)

        for i, note in enumerate(bm.notes):
            if note_state[i]['status'] in ('done', 'miss'):
                continue
            if note.lane >= num_keys:
                continue
            head_t = note_times[i]
            age = ap - (head_t - approach_sec)
            span = max(1, target_y - 2)
            head_y = 2 + int((age / approach_sec) * span)
            x = _lane_x(note.lane, num_keys, field_w, field_offset)
            attr = curses.color_pair(note.lane % 8 + 1) | curses.A_BOLD
            if note.is_hold:
                tail_age = ap - (tail_times[i] - approach_sec)
                if age < 0 and tail_age < 0:
                    continue
                if age > approach_sec + GOOD_W and tail_age > approach_sec + GOOD_W:
                    continue
                tail_y = 2 + int((tail_age / approach_sec) * span)
                body_top = max(2, tail_y + note_h) if tail_age >= 0 else 2
                body_anchor = target_y if note_state[i]['status'] == 'holding' else head_y
                body_bottom = min(target_y + note_h - 1, max(body_anchor - 1, body_top - 1))
                body_x = x + max(0, RECT_W // 2 - 1)
                body_w = min(3, max(1, RECT_W - (body_x - x)))
                for ry in range(body_top, body_bottom + 1):
                    _sadd(stdscr, ry, body_x, skin.hold_body_char() * body_w, attr)
                if tail_age >= 0 and 2 <= tail_y <= target_y and 0 <= x:
                    for row_idx, tail_row in enumerate(skin.hold_tail_rows(note_rows)):
                        _sadd(stdscr, tail_y + row_idx, x, tail_row, attr)
            elif age < 0 or age > approach_sec + GOOD_W:
                continue
            if 2 <= head_y <= target_y and 0 <= x and note_state[i]['status'] == 'pending':
                for row_idx, row in enumerate(note_rows):
                    _sadd(stdscr, head_y + row_idx, x, row, attr)

        press_effects[:] = [
            (lane, started, attr)
            for lane, started, attr in press_effects
            if now - started < PRESS_EFFECT_SEC
        ]
        for lane, started, attr in press_effects:
            _draw_press_effect(stdscr, lane, num_keys, field_w, field_offset, hit_bottom_y, now, started, attr, skin)

        center_y = max(3, target_y // 2)
        if center_popup and now < center_popup['expire']:
            text = center_popup['text']
            px = max(0, (w - len(text)) // 2)
            _sadd(stdscr, center_y, px, text, center_popup['attr'])
        combo_text = f'{combo}x' if show_combo and combo > 1 else ''
        if combo_text:
            px = max(0, (w - len(combo_text)) // 2)
            _sadd(stdscr, center_y + 1, px, combo_text, curses.A_BOLD | curses.color_pair(5))

        if ap > (max(tail_times) + 3.0 if tail_times else 5.0):
            audio.stop()
            _save_score(bm_path, score, counts, max_combo)
            _show_score(stdscr, bm.display_title, score, counts, max_combo)
            return

        tap_hint = 'once at start' if one_tap_holds else 'head and tail'
        hold_hint = f' Q quit  TAB stats  Holds:{tap_hint}  -/= speed:{speed:.1f}x  [/] field:{field_width:.0%}'
        _sadd(stdscr, h - 1, 0, hold_hint[:w - 1], curses.A_DIM)
        stdscr.refresh()

        rem = frame_time - (time.monotonic() - t0)
        if rem > 0:
            time.sleep(rem)


def _run_pause_menu(stdscr, cfg, bm, bm_path=''):
    stdscr.nodelay(False)
    stdscr.timeout(-1)
    options = ['Continue', 'Restart', 'Settings', 'Quit']
    sel = 0

    while True:
        h, w = stdscr.getmaxyx()
        pw = min(34, w - 4)
        ph = 11
        px = max(0, (w - pw) // 2)
        py = max(0, (h - ph) // 2)

        stdscr.erase()
        _sadd(stdscr, py, px, '+' + '-' * (pw - 2) + '+', curses.A_BOLD)
        _sadd(stdscr, py + ph - 1, px, '+' + '-' * (pw - 2) + '+', curses.A_BOLD)
        for row in range(1, ph - 1):
            _sadd(stdscr, py + row, px, '|', curses.A_BOLD)
            _sadd(stdscr, py + row, px + pw - 1, '|', curses.A_BOLD)

        title = ' PAUSED '
        _sadd(stdscr, py, px + max(0, (pw - len(title)) // 2), title, curses.A_BOLD)
        _sadd(stdscr, py + 2, px + 2, 'Esc resumes with 4-beat count', curses.A_DIM)
        _sadd(stdscr, py + 3, px + 2, '` restarts immediately', curses.A_DIM)

        for idx, label in enumerate(options):
            attr = curses.A_REVERSE | curses.A_BOLD if idx == sel else curses.A_BOLD
            _sadd(stdscr, py + 5 + idx, px + 3, label.ljust(pw - 6), attr)

        stdscr.refresh()
        ch = stdscr.getch()
        if ch == curses.KEY_UP:
            sel = max(0, sel - 1)
        elif ch == curses.KEY_DOWN:
            sel = min(len(options) - 1, sel + 1)
        elif ch == 27:
            stdscr.timeout(0)
            return 'continue'
        elif ch == ord('`'):
            stdscr.timeout(0)
            return 'restart'
        elif ch in (curses.KEY_ENTER, 10, 13):
            choice = options[sel].lower()
            if choice == 'settings':
                _run_pause_settings(stdscr, cfg, bm, bm_path)
                continue
            stdscr.timeout(0)
            return choice


def _run_pause_settings(stdscr, cfg, bm, bm_path=''):
    stdscr.nodelay(False)
    stdscr.timeout(-1)
    sel = 0
    status = ''

    def items():
        return [
            ('skin_select', 'Skin'),
            ('option', 'Frame Cap'),
            ('float', 'Speed'),
            ('float', 'Field Width'),
            ('offset_ms', 'Universal Offset'),
            ('offset_ms', 'Local Offset'),
            ('float', 'Song Vol'),
            ('float', 'Hit Vol'),
            ('option', 'Hit Sound'),
            ('bool', 'Hit Rating'),
            ('bool', 'Combo'),
            ('bool', 'One-Tap Holds'),
            ('action', 'Save & Back'),
            ('action', 'Back'),
        ]

    while True:
        entries = items()
        h, w = stdscr.getmaxyx()
        pw = min(42, w - 4)
        ph = len(entries) + 5
        px = max(0, (w - pw) // 2)
        py = max(0, (h - ph) // 2)
        inner = pw - 4

        stdscr.erase()
        _sadd(stdscr, py, px, '+' + '-' * (pw - 2) + '+', curses.A_BOLD)
        _sadd(stdscr, py + ph - 1, px, '+' + '-' * (pw - 2) + '+', curses.A_BOLD)
        for row in range(1, ph - 1):
            _sadd(stdscr, py + row, px, '|', curses.A_BOLD)
            _sadd(stdscr, py + row, px + pw - 1, '|', curses.A_BOLD)

        _sadd(stdscr, py, px + max(0, (pw - 10) // 2), ' SETTINGS ', curses.A_BOLD)

        for idx, (kind, label) in enumerate(entries):
            attr = curses.A_REVERSE if idx == sel else 0
            if kind == 'skin_select':
                text = f'{"Skin":<10} < {cfg.get("skin", "default")} >'
            elif kind == 'offset_ms':
                if label == 'Universal Offset':
                    val_ms = cfg.get('universal_offset', 0)
                else:
                    val_ms = bm.hit_offset
                text = f'{label:<16} < {val_ms:+d}ms >'
            elif kind == 'option':
                if label == 'Frame Cap':
                    value = _frame_cap_label(cfg.get('frame_cap', 120))
                else:
                    value = HIT_SOUND_TEMPLATES[cfg.get('hitsound_template', 0) % len(HIT_SOUND_TEMPLATES)]
                text = f'{label:<10} < {value} >'
            elif kind == 'float':
                if label == 'Speed':
                    value = f'{cfg.get("speed", 1.5):.1f}'
                elif label == 'Field Width':
                    value = f'{cfg.get("field_width", 1.0) * 100:.0f}%'
                elif label == 'Song Vol':
                    value = f'{cfg.get("song_volume", 0.8) * 100:.0f}%'
                else:
                    value = f'{cfg.get("hitsound_volume", 0.14) * 100:.0f}%'
                text = f'{label:<10} < {value} >'
            elif kind == 'bool':
                value_key = {
                    'Hit Rating': 'show_hit_rating',
                    'Combo': 'show_combo',
                    'One-Tap Holds': 'one_tap_holds',
                }[label]
                default = value_key != 'one_tap_holds'
                text = f'{label:<14} < {"On" if cfg.get(value_key, default) else "Off"} >'
            else:
                text = label
            _sadd(stdscr, py + 2 + idx, px + 2, text[:inner].ljust(inner), attr)

        if status:
            _sadd(stdscr, py + ph - 2, px + 2, status[:inner], curses.A_DIM)
        stdscr.refresh()

        ch = stdscr.getch()
        if ch == curses.KEY_UP:
            sel = max(0, sel - 1)
        elif ch == curses.KEY_DOWN:
            sel = min(len(entries) - 1, sel + 1)
        elif ch in (curses.KEY_LEFT, curses.KEY_RIGHT):
            delta = -1 if ch == curses.KEY_LEFT else 1
            kind, _ = entries[sel]
            if kind == 'skin_select':
                skins = list_skins()
                cur = cfg.get('skin', 'default')
                try:
                    idx = skins.index(cur)
                except ValueError:
                    idx = 0
                cfg['skin'] = skins[(idx + delta) % len(skins)]
                _save_config(cfg)
            elif kind == 'offset_ms':
                if label == 'Universal Offset':
                    cfg['universal_offset'] = max(-500, min(500, cfg.get('universal_offset', 0) + delta))
                    _save_config(cfg)
                else:
                    bm.hit_offset = max(-500, min(500, bm.hit_offset + delta))
                    bm.save(bm_path)
            elif kind == 'option':
                if entries[sel][1] == 'Frame Cap':
                    cur = cfg.get('frame_cap', 120)
                    try:
                        idx = FRAME_CAP_OPTIONS.index(cur)
                    except ValueError:
                        idx = FRAME_CAP_OPTIONS.index(120)
                    cfg['frame_cap'] = FRAME_CAP_OPTIONS[(idx + delta) % len(FRAME_CAP_OPTIONS)]
                else:
                    cfg['hitsound_template'] = (cfg.get('hitsound_template', 0) + delta) % len(HIT_SOUND_TEMPLATES)
                _save_config(cfg)
            elif kind == 'float':
                label = entries[sel][1]
                if label == 'Speed':
                    cfg['speed'] = round(max(0.5, min(10.0, cfg.get('speed', 1.5) + 0.5 * delta)), 1)
                elif label == 'Field Width':
                    cfg['field_width'] = round(max(0.2, min(1.0, cfg.get('field_width', 1.0) + 0.05 * delta)), 2)
                elif label == 'Song Vol':
                    cfg['song_volume'] = round(max(0.0, min(1.0, cfg.get('song_volume', 0.8) + 0.05 * delta)), 2)
                else:
                    cfg['hitsound_volume'] = round(max(0.0, min(1.0, cfg.get('hitsound_volume', 0.14) + 0.05 * delta)), 2)
                _save_config(cfg)
            elif kind == 'bool':
                label = entries[sel][1]
                if label == 'Hit Rating':
                    cfg['show_hit_rating'] = not cfg.get('show_hit_rating', True)
                elif label == 'Combo':
                    cfg['show_combo'] = not cfg.get('show_combo', True)
                else:
                    cfg['one_tap_holds'] = not cfg.get('one_tap_holds', False)
                _save_config(cfg)
        elif ch == 27:
            return
        elif ch in (curses.KEY_ENTER, 10, 13):
            kind, label = entries[sel]
            if label == 'Save & Back':
                _save_config(cfg)
                return
            if label == 'Back':
                return


def _run_resume_countdown(stdscr, bpm):
    beat_sec = max(0.1, 60.0 / max(1.0, bpm))
    stdscr.nodelay(False)
    stdscr.timeout(-1)
    for beat in range(4, 0, -1):
        started = time.monotonic()
        while True:
            h, w = stdscr.getmaxyx()
            stdscr.erase()
            text = str(beat)
            sub = 'Get Ready'
            _sadd(stdscr, h // 2 - 1, max(0, (w - len(text)) // 2), text, curses.A_BOLD)
            _sadd(stdscr, h // 2 + 1, max(0, (w - len(sub)) // 2), sub, curses.A_DIM)
            stdscr.refresh()
            if time.monotonic() - started >= beat_sec:
                break
            time.sleep(0.01)
    stdscr.timeout(0)


def _show_score(stdscr, title, score, counts, max_combo):
    stdscr.nodelay(False)
    stdscr.timeout(-1)
    while True:
        h, w = stdscr.getmaxyx()
        stdscr.erase()
        lines = [
            '── RESULTS ──',
            '',
            title,
            '',
            f'Score    {score:>8}',
            f'Accuracy { _accuracy_percent(counts):>7.2f}%',
            f'Max combo {max_combo:>7}',
            '',
            f'PERFECT  {counts["perfect"]:>7}',
            f'GREAT    {counts["great"]:>7}',
            f'GOOD     {counts["good"]:>7}',
            f'MISS     {counts["miss"]:>7}',
            '',
            '  Press any key  ',
        ]
        sy = max(0, (h - len(lines)) // 2)
        for i, line in enumerate(lines):
            attr = curses.A_BOLD if i == 0 else 0
            _sadd(stdscr, sy + i, max(0, (w - len(line)) // 2), line, attr)
        stdscr.refresh()
        if stdscr.getch() != curses.ERR:
            return


def _show_error(stdscr, msg):
    stdscr.nodelay(False)
    stdscr.timeout(-1)
    h, w = stdscr.getmaxyx()
    stdscr.erase()
    _sadd(stdscr, h // 2, max(0, (w - len(msg)) // 2), msg, curses.color_pair(1))
    _sadd(stdscr, h // 2 + 1, max(0, (w - 20) // 2), '  Press any key  ', curses.A_DIM)
    stdscr.refresh()
    stdscr.getch()
