#!/usr/bin/env python3
"""Shoot rectangles in your terminal.

Game controls: your keys = shoot  |  S = settings  |  Q = back to menu
"""

import curses
import json
import os
import subprocess
import time
from audio import AudioPlayer, HIT_SOUND_TEMPLATES
from skins import SKINS_DIR, invalidate_skin, list_skins, load_skin
from templates import RECT_W, TEMPLATES

CONFIG_PATH = os.path.expanduser('~/.config/shoot-rects.json')

# ── Config ────────────────────────────────────────────────────────────────────

DEFAULT_CONFIG: dict = {
    'speed':    1.5,
    'num_keys': 4,
    'keybinds': ['d', 'f', 'j', 'k', 'g', 'h', 'v', 'n'],
    'editor_keybinds': ['z', 'x', 'c', 'v', 'n', 'm', 'k', 'l'],
    'template':         0,
    'skin':             'default',
    'skin_preview':     False,
    'field_width':      1.0,
    'universal_offset': 0,
    'frame_cap':        120,
    'show_hit_rating': True,
    'show_combo': True,
    'one_tap_holds': False,
    'song_volume': 0.8,
    'hitsound_volume': 0.14,
    'hitsound_template': 0,
    'song_preview': True,
}


def load_config() -> dict:
    try:
        with open(CONFIG_PATH) as fh:
            data = json.load(fh)
        cfg = dict(DEFAULT_CONFIG)
        cfg.update({k: data[k] for k in DEFAULT_CONFIG if k in data})
        return cfg
    except (FileNotFoundError, json.JSONDecodeError, KeyError):
        return dict(DEFAULT_CONFIG)


def save_config(cfg: dict) -> None:
    try:
        os.makedirs(os.path.dirname(os.path.expanduser(CONFIG_PATH)) or '.', exist_ok=True)
        with open(os.path.expanduser(CONFIG_PATH), 'w') as fh:
            json.dump(cfg, fh, indent=2)
    except OSError:
        pass


# ── Drawing helpers ───────────────────────────────────────────────────────────

def sadd(win, y: int, x: int, s: str, attr: int = 0) -> None:
    h, w = win.getmaxyx()
    if y < 0 or y >= h - 1 or x < 0 or x >= w:
        return
    s = s[: w - x]
    try:
        win.addstr(y, x, s, attr)
    except curses.error:
        pass


def lane_x(lane: int, num_keys: int, width: int) -> int:
    section = max(1, width // num_keys)
    return lane * section + max(0, (section - RECT_W) // 2)


def lane_center(lane: int, num_keys: int, width: int) -> int:
    section = max(1, width // num_keys)
    return lane * section + section // 2


# ── Game ──────────────────────────────────────────────────────────────────────

FRAME_CAP_OPTIONS = [60, 90, 120, 144, 165, 240, 0]


def frame_cap_label(value: int) -> str:
    return 'Uncapped' if value == 0 else f'{value} FPS'


def frame_budget(cfg: dict, default: int = 120) -> float:
    value = cfg.get('frame_cap', default)
    return 0.0 if value == 0 else 1.0 / max(1, int(value))


def run_game(stdscr, cfg: dict) -> str:
    """Returns 'menu' or 'settings'."""
    stdscr.timeout(0)   # fully non-blocking — no stall per getch() call

    keymap = {
        ord(cfg['keybinds'][i]): i
        for i in range(cfg['num_keys'])
        if i < len(cfg['keybinds'])
    }
    rects: list[dict] = []
    last_frame_at = time.monotonic()

    while True:
        frame_start = time.monotonic()
        delta_sec = max(0.0, frame_start - last_frame_at)
        last_frame_at = frame_start
        frame_time = frame_budget(cfg)
        height, width = stdscr.getmaxyx()
        num_keys  = cfg['num_keys']
        tmpl_rows = TEMPLATES[cfg['template']]['make'](RECT_W)
        rect_h    = len(tmpl_rows)

        # Drain the full input buffer so simultaneous key presses all register.
        while True:
            ch = stdscr.getch()
            if ch == curses.ERR:
                break
            if ch == ord('q'):
                return 'menu'
            if ch == ord('s'):
                return 'settings'
            if ch in keymap:
                rects.append({
                    'lane':   keymap[ch],
                    'y':      float(height - rect_h - 1),
                    'rows':   tmpl_rows,
                    'rect_h': rect_h,
                })

        # Advance and cull
        next_rects = []
        speed_scale = delta_sec * 60.0
        for r in rects:
            r['y'] -= cfg['speed'] * speed_scale
            if r['y'] + r['rect_h'] > 0:
                next_rects.append(r)
        rects = next_rects

        stdscr.erase()

        # Header
        keys_hint = '  '.join(
            cfg['keybinds'][i].upper()
            for i in range(num_keys)
            if i < len(cfg['keybinds'])
        )
        hint = f'  {keys_hint}  │  S settings  Q menu  '
        sadd(stdscr, 0, max(0, (width - len(hint)) // 2), hint, curses.A_DIM)

        # Lane labels at bottom row
        for lane in range(num_keys):
            cx = lane_center(lane, num_keys, width)
            label = cfg['keybinds'][lane].upper() if lane < len(cfg['keybinds']) else '?'
            sadd(stdscr, height - 1, max(0, cx - 1),
                 f'[{label}]', curses.color_pair(lane % 8 + 1) | curses.A_BOLD)

        # Rectangles
        for r in rects:
            lx  = lane_x(r['lane'], num_keys, width)
            att = curses.color_pair(r['lane'] % 8 + 1) | curses.A_BOLD
            for i, row in enumerate(r['rows']):
                sadd(stdscr, int(r['y']) + i, lx, row, att)

        stdscr.refresh()

        # Sleep only the remainder of the frame budget to hit TARGET_FPS exactly.
        elapsed = time.monotonic() - frame_start
        remaining = frame_time - elapsed
        if remaining > 0:
            time.sleep(remaining)


# ── Settings ──────────────────────────────────────────────────────────────────

def _restore_wal_colors() -> None:
    seq = os.path.expanduser('~/.cache/wal/sequences')
    if os.path.isfile(seq):
        with open(seq, 'rb') as f:
            os.write(1, f.read())


def _reinit_curses(stdscr) -> None:
    """Re-enter curses after endwin() without resetting terminal color palette."""
    _restore_wal_colors()
    curses.curs_set(0)
    stdscr.clearok(True)
    stdscr.refresh()


def run_settings(stdscr, cfg: dict) -> dict | None:
    cfg = dict(cfg)
    cfg['keybinds'] = list(cfg['keybinds'])
    while len(cfg['keybinds']) < 8:
        cfg['keybinds'].append('?')
    cfg['editor_keybinds'] = list(cfg.get('editor_keybinds', DEFAULT_CONFIG['editor_keybinds']))
    while len(cfg['editor_keybinds']) < 8:
        cfg['editor_keybinds'].append('?')

    expanded_group = ''
    sel            = 0
    scroll         = 0
    waiting_key    = False
    waiting_inline = False
    inline_buf     = ''
    inline_sel     = -1
    status_msg     = ''

    def _skin_dir() -> str:
        return os.path.join(SKINS_DIR, cfg.get('skin', 'default'))

    def _read_skin_file(filename: str) -> str | None:
        try:
            with open(os.path.join(_skin_dir(), filename)) as f:
                return f.read()
        except OSError:
            return None

    def _skin_fps() -> int:
        try:
            with open(os.path.join(_skin_dir(), 'skin.json')) as f:
                return max(1, int(json.load(f).get('animation_fps', 8)))
        except (OSError, ValueError, KeyError):
            return 8

    def _set_skin_fps(fps: int) -> None:
        sdir = _skin_dir()
        os.makedirs(sdir, exist_ok=True)
        path = os.path.join(sdir, 'skin.json')
        meta: dict = {}
        try:
            with open(path) as f:
                meta = json.load(f)
        except (OSError, ValueError):
            pass
        meta['animation_fps'] = fps
        with open(path, 'w') as f:
            json.dump(meta, f, indent=2)
        invalidate_skin(cfg.get('skin', 'default'))

    _SKIN_CHILDREN = [
        {'type': 'skin_select', 'label': 'Skin',        'group': 'skin'},
        {'type': 'skin_fps',    'label': 'Anim FPS',    'group': 'skin'},
        {'type': 'skin_file',   'label': 'Note Shape',  'file': 'note.txt',
         'multiline': True,  'default': '+-------+\n|       |\n+-------+', 'group': 'skin'},
        {'type': 'skin_file',   'label': 'Hold Tail',   'file': 'hold_tail.txt',
         'multiline': True,  'default': '╭───────╮\n╰───────╯',            'group': 'skin'},
        {'type': 'skin_file',   'label': 'Hold Body',   'file': 'hold_body.txt',
         'multiline': False, 'default': '║',                               'group': 'skin'},
        {'type': 'skin_file',   'label': 'Hit Marker',  'file': 'hit_marker.txt',
         'multiline': False, 'default': '.:.',                             'group': 'skin'},
        {'type': 'skin_file',   'label': 'Press Anim',  'file': 'press_anim.txt',
         'multiline': True,
         'default': ' .^.\n^.^.^\n .^.\n---\n . .\n. . .\n . .\n---\n.   .\n . \n---\n .: \n',
         'group': 'skin'},
        {'type': 'bool', 'label': 'Anim Preview', 'key': 'skin_preview', 'group': 'skin'},
    ]
    _GAMEPLAY_CHILDREN = [
        {'type': 'option', 'label': 'Frame Cap',    'key': 'frame_cap',
         'opts': FRAME_CAP_OPTIONS,                                       'group': 'gameplay'},
        {'type': 'float',  'label': 'Speed',        'key': 'speed',
         'min': 0.5, 'max': 10.0, 'step': 0.5,                           'group': 'gameplay'},
        {'type': 'float',  'label': 'Field Width',  'key': 'field_width',
         'min': 0.2, 'max': 1.0,  'step': 0.05,                          'group': 'gameplay'},
        {'type': 'int',    'label': 'Audio Offset', 'key': 'universal_offset',
         'min': -500, 'max': 500, 'step': 1, 'unit': 'ms',               'group': 'gameplay'},
        {'type': 'float',  'label': 'Song Vol',     'key': 'song_volume',
         'min': 0.0, 'max': 1.0, 'step': 0.05,                           'group': 'gameplay'},
        {'type': 'float',  'label': 'Hit Vol',      'key': 'hitsound_volume',
         'min': 0.0, 'max': 1.0, 'step': 0.05,                           'group': 'gameplay'},
        {'type': 'int',    'label': 'Num Keys',     'key': 'num_keys',
         'min': 1,   'max': 8,   'step': 1,                               'group': 'gameplay'},
        {'type': 'option', 'label': 'Hit Sound',    'key': 'hitsound_template',
         'opts': HIT_SOUND_TEMPLATES,                                     'group': 'gameplay'},
        {'type': 'bool',   'label': 'Hit Rating',   'key': 'show_hit_rating',  'group': 'gameplay'},
        {'type': 'bool',   'label': 'Combo',        'key': 'show_combo',       'group': 'gameplay'},
        {'type': 'bool',   'label': 'One-Tap Holds','key': 'one_tap_holds',    'group': 'gameplay'},
        {'type': 'bool',   'label': 'Song Preview', 'key': 'song_preview',     'group': 'gameplay'},
    ]

    def build_items() -> list[dict]:
        its: list[dict] = [
            {'type': 'group', 'key': 'skin',     'label': 'Skin'},
        ]
        if expanded_group == 'skin':
            its.extend(_SKIN_CHILDREN)
        its.append({'type': 'group', 'key': 'gameplay', 'label': 'Gameplay'})
        if expanded_group == 'gameplay':
            its.extend(_GAMEPLAY_CHILDREN)
        its.append({'type': 'group', 'key': 'keys', 'label': 'Keys'})
        if expanded_group == 'keys':
            for i in range(7):
                its.append({'type': 'keybind', 'label': f'Play {i+1}', 'idx': i,
                             'bind_key': 'keybinds', 'group': 'keys'})
            for i in range(7):
                its.append({'type': 'keybind', 'label': f'Edit {i+1}', 'idx': i,
                             'bind_key': 'editor_keybinds', 'group': 'keys'})
        its.append({'type': 'action', 'label': 'Back'})
        return its

    # Persistent layout state shared between full-redraw and anim-only ticks
    _needs_full  = True
    _pw = _inner = _px = _py = _ph = 0
    _max_vis     = 1
    _anim_y      = 0   # y of first animated row (0 = no anim area)
    _max_anim_h  = 0   # fixed reserved rows for animation

    def _draw_anim_rows(t: float) -> None:
        if _anim_y == 0 or _max_anim_h == 0:
            return
        sk     = load_skin(cfg.get('skin', 'default'))
        frame  = sk.press_anim_frame(t)
        for i in range(_max_anim_h):
            row  = frame[i] if frame and i < len(frame) else ''
            ry   = _anim_y + i
            if ry >= _py + _ph - 1:
                break
            attr = curses.color_pair(3) | curses.A_BOLD if row else 0
            sadd(stdscr, ry, _px + 1, ('  ' + row)[:_inner].ljust(_inner), attr)
        stdscr.refresh()

    while True:
        its = build_items()
        sel = max(0, min(sel, len(its) - 1))
        do_anim = expanded_group == 'skin' and cfg.get('skin_preview', False)
        stdscr.timeout(80 if do_anim else -1)

        # ── Full redraw (before getch, only when state changed) ───────────
        if _needs_full:
            _needs_full = False

            height, width = stdscr.getmaxyx()
            _pw    = min(54, width - 4)
            _inner = _pw - 2

            if expanded_group == 'skin':
                sk      = load_skin(cfg.get('skin', 'default'))
                p_note  = sk.note_rows(0.0)
                p_tail  = sk.hold_tail_rows(p_note)
                nt_rows = max(len(p_note), len(p_tail))
                half    = min(20, (_inner - 3) // 2)
                _max_anim_h = sk.max_press_rows if do_anim else 0
                _static_prev_h = 1 + nt_rows + 1 + (2 if _max_anim_h > 0 else 1)
                prev_h = _static_prev_h + _max_anim_h
            else:
                sk = p_note = p_tail = None
                nt_rows = half = 0
                _max_anim_h = _static_prev_h = prev_h = 0

            sep_h    = 1 if prev_h else 0
            _ph      = max(6, min(2 + len(its) + sep_h + prev_h + 1, height - 2))
            _max_vis = max(1, _ph - 2 - sep_h - prev_h - 1)
            if sel < scroll:
                scroll = sel
            elif sel >= scroll + _max_vis:
                scroll = sel - _max_vis + 1
            scroll = max(0, min(scroll, max(0, len(its) - _max_vis)))
            _px = max(0, (width - _pw) // 2)
            _py = max(0, (height - _ph) // 2)

            stdscr.erase()

            sadd(stdscr, _py,         _px, '╔' + '═' * (_pw - 2) + '╗', curses.color_pair(5))
            sadd(stdscr, _py + _ph-1, _px, '╚' + '═' * (_pw - 2) + '╝', curses.color_pair(5))
            for r in range(1, _ph - 1):
                sadd(stdscr, _py + r, _px,         '║', curses.color_pair(5))
                sadd(stdscr, _py + r, _px + _pw-1, '║', curses.color_pair(5))
            title = '  S E T T I N G S  '
            sadd(stdscr, _py, _px + (_pw - len(title)) // 2, title,
                 curses.color_pair(5) | curses.A_BOLD)

            for draw_i, item in enumerate(its[scroll: scroll + _max_vis]):
                flat_i = scroll + draw_i
                ry     = _py + 2 + draw_i
                is_sel = flat_i == sel
                attr   = (curses.A_REVERSE | curses.A_BOLD) if is_sel else 0
                t      = item['type']
                lbl    = item.get('label', '')
                if t == 'group':
                    text = f'  {"▼" if item["key"] == expanded_group else "▶"} {lbl}'
                elif t == 'skin_select':
                    text = f'    {lbl:<11} ◄ {cfg.get("skin","default"):^16} ►'
                elif t == 'skin_fps':
                    text = f'    {lbl:<11} ◄ {_skin_fps():^8} ►'
                elif t == 'skin_file':
                    content = _read_skin_file(item['file'])
                    preview = (content.splitlines()[0] if content else item.get('default', '')).rstrip()
                    if is_sel and waiting_inline:
                        text = f'    {lbl:<11}  [{inline_buf:<16}]'
                    elif item['multiline']:
                        text = f'    {lbl:<11}  {preview}  [↵ edit]'
                    else:
                        text = f'    {lbl:<11}  {preview}'
                elif t == 'option':
                    val = (frame_cap_label(cfg[item['key']]) if item['key'] == 'frame_cap'
                           else item['opts'][cfg[item['key']] % len(item['opts'])])
                    text = f'    {lbl:<11} ◄ {val:^14} ►'
                elif t == 'float':
                    val = (f"{cfg[item['key']]*100:.0f}%"
                           if 'volume' in item['key'] or item['key'] == 'field_width'
                           else f"{cfg[item['key']]:.1f}")
                    text = f'    {lbl:<11} ◄ {val:^8} ►'
                elif t == 'int':
                    raw  = cfg[item['key']]
                    unit = item.get('unit', '')
                    val  = f'{raw:+d}{unit}' if unit else str(raw)
                    text = f'    {lbl:<11} ◄ {val:^8} ►'
                elif t == 'bool':
                    val  = 'On' if cfg[item['key']] else 'Off'
                    text = f'    {lbl:<14} ◄ {val:^6} ►'
                elif t == 'keybind':
                    kb   = cfg[item['bind_key']][item['idx']]
                    text = (f'    {lbl:<11}  [ press a key  ]' if is_sel and waiting_key
                            else f'    {lbl:<11}  [ {kb:^14} ]')
                elif t == 'action':
                    text = lbl.center(_inner)
                else:
                    text = ''
                sadd(stdscr, ry, _px + 1, text[:_inner].ljust(_inner), attr)

            if prev_h and sk is not None:
                sep_y = _py + 2 + _max_vis
                sadd(stdscr, sep_y, _px, '╠' + '─' * (_pw - 2) + '╣',
                     curses.color_pair(5) | curses.A_DIM)
                ry = sep_y + 1
                sadd(stdscr, ry, _px + 1,
                     f'  {"Note":<{half}}  {"Hold Tail"}'[:_inner].ljust(_inner), curses.A_DIM)
                ry += 1
                for i in range(nt_rows):
                    l = p_note[i] if i < len(p_note) else ''
                    r = p_tail[i] if i < len(p_tail) else ''
                    sadd(stdscr, ry, _px + 1,
                         f'  {l:<{half}}  {r}'[:_inner].ljust(_inner),
                         curses.color_pair(1) | curses.A_BOLD)
                    ry += 1
                sadd(stdscr, ry, _px + 1,
                     f'  Body:{sk.hold_body_char()}  Hit:{sk.hit_marker_seed()}'[:_inner].ljust(_inner),
                     curses.A_DIM)
                ry += 1
                if _max_anim_h > 0:
                    sadd(stdscr, ry, _px + 1, ''.ljust(_inner), 0)
                    ry += 1
                    sadd(stdscr, ry, _px + 1,
                         '  Press anim:'[:_inner].ljust(_inner), curses.A_DIM)
                    ry += 1
                    _anim_y = ry
                else:
                    info = ('  Press anim: (preview off)'
                            if sk.max_press_rows > 0
                            else '  Press anim: (hardcoded – edit to customize)')
                    sadd(stdscr, ry, _px + 1, info[:_inner].ljust(_inner), curses.A_DIM)
                    _anim_y = 0
            else:
                _anim_y = 0

            if do_anim and _anim_y > 0:
                _draw_anim_rows(time.monotonic())

            cur_item = its[sel] if its else {}
            if waiting_inline:
                nav = ' type  Enter=confirm  Esc=cancel '
            elif waiting_key:
                nav = ' press new key  Esc=cancel '
            elif cur_item.get('type') == 'group':
                nav = ' ↑↓ navigate   Enter=expand/collapse   Q=back '
            elif cur_item.get('type') == 'skin_file' and cur_item.get('multiline'):
                nav = ' ↑↓ navigate   Enter=open editor   Q=collapse '
            else:
                nav = ' ↑↓ navigate   ←→=change   Q=collapse/back '
            if status_msg:
                sadd(stdscr, _py + _ph - 2, _px + 1,
                     f'  {status_msg}'[:_inner].ljust(_inner), curses.color_pair(1))
            sadd(stdscr, _py + _ph - 1, _px + max(0, (_pw - len(nav)) // 2), nav, curses.A_DIM)
            stdscr.refresh()

        # ── Wait for input ────────────────────────────────────────────────
        ch = stdscr.getch()

        if ch == curses.ERR:
            if do_anim:
                _draw_anim_rows(time.monotonic())
            continue

        _needs_full = True

        # ── Inline text edit ──────────────────────────────────────────────
        if waiting_inline:
            if ch == 27:
                waiting_inline = False
                inline_buf = ''
            elif ch in (curses.KEY_ENTER, 10, 13):
                sdir  = _skin_dir()
                os.makedirs(sdir, exist_ok=True)
                fpath = os.path.join(sdir, its[inline_sel]['file'])
                try:
                    with open(fpath, 'w') as f:
                        f.write(inline_buf)
                    invalidate_skin(cfg.get('skin', 'default'))
                except OSError as e:
                    status_msg = str(e)
                waiting_inline = False
                inline_buf = ''
            elif ch in (curses.KEY_BACKSPACE, 127, 8):
                inline_buf = inline_buf[:-1]
            elif 32 <= ch < 256:
                inline_buf += chr(ch)

        # ── Keybind capture ───────────────────────────────────────────────
        elif waiting_key:
            waiting_key = False
            if ch != 27 and 0 < ch < 256:
                char     = chr(ch)
                bind_key = its[sel]['bind_key']
                idx_kb   = its[sel]['idx']
                reserved = set('qs\n\r\x1b')
                if bind_key == 'editor_keybinds':
                    reserved.update('1234567abfopt[]{}+-,.\\')
                conflict = any(
                    cfg[bind_key][j] == char and j != idx_kb
                    for j in range(7))
                if char in reserved:
                    status_msg = f"'{char}' is reserved."
                elif conflict:
                    status_msg = f"'{char}' already used."
                else:
                    cfg[bind_key][idx_kb] = char
                    save_config(cfg)

        # ── Normal navigation ─────────────────────────────────────────────
        else:
            status_msg = ''
            if ch == curses.KEY_UP:
                sel = max(0, sel - 1)
            elif ch == curses.KEY_DOWN:
                sel = min(len(its) - 1, sel + 1)
            elif ch in (curses.KEY_LEFT, curses.KEY_RIGHT):
                item = its[sel]
                d    = 1 if ch == curses.KEY_RIGHT else -1
                t    = item['type']
                if t == 'skin_select':
                    skins = list_skins()
                    cur   = cfg.get('skin', 'default')
                    cfg['skin'] = skins[(skins.index(cur) + d) % len(skins) if cur in skins else 0]
                    save_config(cfg)
                elif t == 'skin_fps':
                    _set_skin_fps(max(1, min(60, _skin_fps() + d)))
                elif t == 'option':
                    if item['key'] == 'frame_cap':
                        opts = FRAME_CAP_OPTIONS
                        cur  = cfg.get('frame_cap', DEFAULT_CONFIG['frame_cap'])
                        idx  = opts.index(cur) if cur in opts else 0
                        cfg['frame_cap'] = opts[(idx + d) % len(opts)]
                    else:
                        cfg[item['key']] = (cfg[item['key']] + d) % len(item['opts'])
                    save_config(cfg)
                elif t == 'float':
                    cfg[item['key']] = round(
                        max(item['min'], min(item['max'], cfg[item['key']] + d * item['step'])), 2)
                    save_config(cfg)
                elif t == 'int':
                    cfg[item['key']] = max(item['min'],
                                           min(item['max'], cfg[item['key']] + d * item['step']))
                    save_config(cfg)
                elif t == 'bool':
                    cfg[item['key']] = not cfg[item['key']]
                    save_config(cfg)
            elif ch in (curses.KEY_ENTER, 10, 13):
                item = its[sel]
                t    = item['type']
                if t == 'group':
                    if item['key'] == expanded_group:
                        expanded_group = ''
                    else:
                        expanded_group = item['key']
                        sel += 1
                elif t == 'keybind':
                    waiting_key = True
                elif t == 'skin_file':
                    sdir  = _skin_dir()
                    os.makedirs(sdir, exist_ok=True)
                    fpath = os.path.join(sdir, item['file'])
                    if item['multiline']:
                        if not os.path.isfile(fpath):
                            with open(fpath, 'w') as f:
                                f.write(item.get('default', ''))
                        curses.endwin()
                        subprocess.call([os.environ.get('EDITOR', 'nano'), fpath])
                        invalidate_skin(cfg.get('skin', 'default'))
                        _reinit_curses(stdscr)
                    else:
                        content    = _read_skin_file(item['file']) or item.get('default', '')
                        inline_buf = content.strip()
                        inline_sel = sel
                        waiting_inline = True
                elif t == 'action':
                    save_config(cfg)
                    return cfg
            elif ch in (ord('q'), 27, curses.KEY_BACKSPACE, 127, 8):
                if expanded_group:
                    last = expanded_group
                    expanded_group = ''
                    for i, it in enumerate(build_items()):
                        if it['type'] == 'group' and it['key'] == last:
                            sel = i
                            break
                elif ch in (ord('q'), 27):
                    cfg['skin_preview'] = False
                    save_config(cfg)
                    return cfg


# ── Main menu ─────────────────────────────────────────────────────────────────

TITLE = [
    r"$$\                                         $$\           ",
    r"$$ |                                        \__|          ",
    r"$$ |  $$\ $$$$$$\$$$$\   $$$$$$\  $$$$$$$\  $$\  $$$$$$\  ",
    r"$$ | $$  |$$  _$$  _$$\  \____$$\ $$  __$$\ $$ | \____$$\ ",
    r"$$$$$$  / $$ / $$ / $$ | $$$$$$$ |$$ |  $$ |$$ | $$$$$$$ |",
    r"$$  _$$<  $$ | $$ | $$ |$$  __$$ |$$ |  $$ |$$ |$$  __$$ |",
    r"$$ | \$$\ $$ | $$ | $$ |\$$$$$$$ |$$ |  $$ |$$ |\$$$$$$$ |",
    r"\__|  \__|\__| \__| \__| \_______|\__|  \__|\__| \_______|",
]


def run_main_menu(stdscr, cfg: dict) -> str:
    stdscr.nodelay(False)
    stdscr.timeout(-1)
    options = [
        ('Rhythm Mode',     'rhythm'),
        ('Arcade',          'play'),
        ('Beatmap Editor',  'editor'),
        ('Import Songs',    'import'),
        ('Settings',        'settings'),
        ('Quit',            'quit'),
    ]
    sel = 0

    while True:
        height, width = stdscr.getmaxyx()
        stdscr.erase()

        ty = max(1, (height - len(TITLE) - len(options) - 4) // 2)
        title_palette = [6, 6, 5, 5, 2, 2, 3, 3]
        for i, line in enumerate(TITLE):
            x = max(0, (width - len(line)) // 2)
            sadd(stdscr, ty + i, x, line,
                 curses.color_pair(title_palette[i % len(title_palette)]) | curses.A_BOLD)

        my = ty + len(TITLE) + 2
        for i, (label, _) in enumerate(options):
            attr = (curses.A_REVERSE | curses.A_BOLD) if i == sel else curses.A_BOLD
            text = f'  {label}  '
            sadd(stdscr, my + i, max(0, (width - len(text)) // 2), text, attr)

        sadd(stdscr, height - 1,
             max(0, (width - 32) // 2),
             '  ↑↓ navigate   Enter select  ', curses.A_DIM)

        stdscr.refresh()
        ch = stdscr.getch()

        if ch == curses.KEY_UP:
            sel = max(0, sel - 1)
        elif ch == curses.KEY_DOWN:
            sel = min(len(options) - 1, sel + 1)
        elif ch in (curses.KEY_ENTER, 10, 13):
            return options[sel][1]
        elif ch == ord('q'):
            return 'quit'


# ── Beatmap selector ──────────────────────────────────────────────────────────

def _bpm_label(bm) -> str:
    if len(bm.timings) > 1:
        min_bpm = min(tp.bpm for tp in bm.timings)
        max_bpm = max(tp.bpm for tp in bm.timings)
        return f'{min_bpm:.1f}-{max_bpm:.1f}' if min_bpm != max_bpm else f'{min_bpm:.1f}'
    return f'{bm.bpm:.1f}'


# ── Global audio player state ──

class _PlayerState:
    """Tracks which song was last playing in song selection."""
    srmap_path: str = ''

_player_state = _PlayerState()

_duration_cache: dict[str, float] = {}


def _get_audio_duration(audio_path: str) -> float:
    """Get audio file duration in seconds, cached."""
    if not audio_path:
        return 0.0
    if audio_path in _duration_cache:
        return _duration_cache[audio_path]
    dur = 0.0
    try:
        result = subprocess.run(
            ['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
             '-of', 'default=noprint_wrappers=1:nokey=1', audio_path],
            capture_output=True, text=True, timeout=5)
        dur = float(result.stdout.strip())
    except Exception:
        pass
    _duration_cache[audio_path] = dur
    return dur


def _fmt_time(sec: float) -> str:
    """Format seconds as M:SS."""
    if sec <= 0:
        return '--:--'
    m, s = divmod(int(sec), 60)
    return f'{m}:{s:02d}'


SONG_STAT_PROVIDERS: list[tuple[str, any]] = [
    ('Keys',   lambda bm, path: str(bm.num_lanes)),
    ('Notes',  lambda bm, path: str(len(bm.notes))),
    ('BPM',    lambda bm, path: _bpm_label(bm)),
    ('Length', lambda bm, path: _fmt_time(_get_audio_duration(bm.resolve_audio(path)))),
]


def _draw_player_widget(stdscr, audio, srmap_title: str, audio_path: str, y: int, w: int) -> None:
    """Draw audio player widget at the bottom of the screen."""
    playing = audio.playing
    pos = audio.position if (playing or audio._paused_at > 0) else 0.0
    dur = _get_audio_duration(audio_path) if audio_path else 0.0
    sym = '⏸' if playing else '▶'
    controls = f' [Z◄] [,«] [{sym} SPC] [».]  [►X]'
    pos_s = _fmt_time(pos)
    dur_s = _fmt_time(dur) if dur > 0 else '--:--'
    info = f'  ♪ {srmap_title}  {pos_s}/{dur_s}' if srmap_title else '  ♪ (no song)'
    line = controls + info
    sadd(stdscr, y, 0, line[:w - 1], curses.A_DIM)


def _load_scores(bm_path: str) -> list[dict]:
    """Load score entries for a given .srmap path."""
    score_path = os.path.splitext(bm_path)[0] + '.score.json'
    try:
        with open(score_path) as f:
            data = json.load(f)
        return data.get('scores', [])
    except (OSError, json.JSONDecodeError):
        return []


def _draw_stats_panel(stdscr, bm_path: str, bm, rx: int, width: int, top: int, height: int) -> None:
    rw = width - rx
    if rw < 4:
        return
    scores = _load_scores(bm_path)
    sadd(stdscr, top, rx, '│', curses.A_DIM)
    sadd(stdscr, top, rx + 1, f' {bm.difficulty} — {bm.num_lanes}K'[:rw - 1], curses.A_BOLD | curses.color_pair(5))
    row = top + 1

    # ── Song statistics ──
    sadd(stdscr, row, rx, '│', curses.A_DIM)
    sadd(stdscr, row, rx + 1, ' Song stats:'[:rw - 1], curses.A_DIM | curses.A_BOLD)
    row += 1
    for label, getter in SONG_STAT_PROVIDERS:
        if row >= height - 1:
            break
        try:
            value = getter(bm, bm_path)
        except Exception:
            value = '?'
        sadd(stdscr, row, rx, '│', curses.A_DIM)
        sadd(stdscr, row, rx + 1, f'  {label:<8} {value}'[:rw - 1], curses.A_DIM)
        row += 1
    sadd(stdscr, row, rx, '│', curses.A_DIM)
    row += 1

    if not scores:
        sadd(stdscr, row, rx + 1, ' No plays yet'[:rw - 1], curses.A_DIM)
        return
    sadd(stdscr, row, rx + 1, ' Best plays:'[:rw - 1], curses.A_DIM)
    row += 1
    ranks = ['1st', '2nd', '3rd', '4th', '5th']
    for i, entry in enumerate(scores):
        if row >= height - 1:
            break
        rank = ranks[i] if i < len(ranks) else f'#{i+1}'
        line = f' {rank}  {entry["score"]:>8}  {entry["accuracy"]:>6.2f}%  {entry["date"]}'
        sadd(stdscr, row, rx, '│', curses.A_DIM)
        sadd(stdscr, row, rx + 1, line[:rw - 1], 0)
        row += 1
    if row < height - 1:
        sadd(stdscr, row, rx, '│', curses.A_DIM)
        row += 1
    best = scores[0]
    c = best.get('counts', {})
    for judge, label in [('perfect', 'Perfect'), ('great', 'Great'), ('good', 'Good'), ('miss', 'Miss')]:
        if row >= height - 1:
            break
        sadd(stdscr, row, rx, '│', curses.A_DIM)
        sadd(stdscr, row, rx + 1, f'  {label:<8} {c.get(judge, 0):>5}'[:rw - 1], curses.A_DIM)
        row += 1
    while row < height - 1:
        sadd(stdscr, row, rx, '│', curses.A_DIM)
        row += 1


def run_beatmap_select(stdscr, title: str, cfg: dict | None = None) -> str | None:
    """Show all songs with inline difficulty expansion. Returns path, 'new', or 'newdiff::<path>'."""
    from beatmap import Beatmap
    if cfg is None:
        cfg = load_config()
    stdscr.nodelay(True)
    stdscr.timeout(16)
    is_editor  = title == 'EDITOR'
    expanded   = -1   # song_idx currently expanded, -1 = none
    sel        = 0    # selection in flat item list
    scroll     = 0    # first visible item index
    _preview_audio = AudioPlayer()
    _preview_loaded_path = ''
    _last_sel_key = None
    _sel_changed_at = 0.0
    PREVIEW_DELAY = 0.8
    _preview_started = False
    _player_title = ''
    _player_audio_path = ''

    def build_items(songs):
        items = []
        if is_editor:
            items.append({'type': 'new'})
        for idx, group in enumerate(songs):
            items.append({'type': 'song', 'group': group, 'song_idx': idx})
            if idx == expanded:
                if is_editor and group['maps']:
                    items.append({'type': 'newdiff', 'path': group['maps'][0]['path']})
                for entry in group['maps']:
                    items.append({'type': 'diff', 'entry': entry, 'song_idx': idx})
        return items

    def collapse_to_song(items):
        nonlocal expanded, sel
        target = expanded
        expanded = -1
        for i, it in enumerate(items):
            if it['type'] == 'song' and it['song_idx'] == target:
                sel = i
                break

    def _find_sel_for_path(items, path):
        """Find the sel index for a given .srmap path."""
        for i, it in enumerate(items):
            if it.get('type') == 'diff' and it['entry']['path'] == path:
                return i
        return 0

    while True:
        songs = Beatmap.grouped_maps()
        items = build_items(songs)

        # Pre-select the currently playing song on first iteration
        if not items or scroll == 0 and sel == 0 and expanded == -1 and _player_state.srmap_path:
            for _g_idx, _group in enumerate(songs):
                for _entry in _group['maps']:
                    if _entry['path'] == _player_state.srmap_path:
                        expanded = _g_idx
                        items = build_items(songs)
                        sel = _find_sel_for_path(items, _player_state.srmap_path)
                        break

        height, width = stdscr.getmaxyx()
        list_w = max(20, width * 3 // 5)
        max_vis = max(1, height - 4)

        sel    = max(0, min(sel, len(items) - 1))
        if sel < scroll:
            scroll = sel
        elif sel >= scroll + max_vis:
            scroll = sel - max_vis + 1

        stdscr.erase()
        hdr = f'  ── {title} ──'
        sadd(stdscr, 0, 0, hdr[:width - 1], curses.A_BOLD | curses.color_pair(5))

        if not items:
            sadd(stdscr, height // 2,
                 max(0, (list_w - 36) // 2),
                 'No beatmaps found. Open the Editor first.',
                 curses.A_DIM)
        else:
            for row_i, item in enumerate(items[scroll:scroll + max_vis]):
                ry      = 2 + row_i
                flat_i  = scroll + row_i
                is_sel  = flat_i == sel
                attr    = (curses.A_REVERSE | curses.A_BOLD) if is_sel else 0

                if item['type'] == 'new':
                    sadd(stdscr, ry, 2, '[ New beatmap ]'[:list_w - 4], attr)

                elif item['type'] == 'song':
                    group   = item['group']
                    is_exp  = item['song_idx'] == expanded
                    bpms    = [_bpm_label(e['beatmap']) for e in group['maps']]
                    bpm_txt = bpms[0] if len(set(bpms)) == 1 else 'varied'
                    arrow   = '▼' if is_exp else '▶'
                    label   = f'{arrow} {group["title"]:<26}  {len(group["maps"])} diffs  BPM:{bpm_txt}'
                    sadd(stdscr, ry, 2, label[:list_w - 4], attr)

                elif item['type'] == 'newdiff':
                    sadd(stdscr, ry, 6, '[ New difficulty ]'[:list_w - 8], attr)

                elif item['type'] == 'diff':
                    bm_d  = item['entry']['beatmap']
                    off_s = f'  off:{bm_d.hit_offset:+d}ms' if bm_d.hit_offset else ''
                    label = (f'{bm_d.difficulty:<18}  Keys:{bm_d.num_lanes}'
                             f'  BPM:{_bpm_label(bm_d):<10}  {len(bm_d.notes)} notes{off_s}')
                    sadd(stdscr, ry, 6, label[:list_w - 8], attr)

        cur = items[sel] if items else None

        # ── Audio preview logic ──
        if cfg.get('song_preview', True):
            now = time.monotonic()
            if cur and cur['type'] == 'diff':
                entry = cur['entry']
                sel_key = entry['path']
                audio_path = entry['beatmap'].resolve_audio(entry['path'])
                preview_sec = entry['beatmap'].preview_time
            elif cur and cur['type'] == 'song':
                group = cur['group']
                sel_key = ('song', cur['song_idx'])
                if group['maps']:
                    first_entry = group['maps'][0]
                    audio_path = first_entry['beatmap'].resolve_audio(first_entry['path'])
                    preview_sec = first_entry['beatmap'].preview_time
                else:
                    audio_path = ''
                    preview_sec = -1.0
            else:
                sel_key = None
                audio_path = ''
                preview_sec = -1.0

            if sel_key != _last_sel_key:
                _last_sel_key = sel_key
                _sel_changed_at = now
                _preview_started = False
                _preview_audio.stop()

            if (not _preview_started and audio_path
                    and now - _sel_changed_at >= PREVIEW_DELAY):
                _preview_started = True
                if _preview_loaded_path != audio_path:
                    _preview_audio.load(audio_path)
                    _preview_loaded_path = audio_path
                    _preview_audio.set_volume(cfg.get('song_volume', 0.8))
                start_sec = preview_sec if preview_sec >= 0 else 0.0
                _preview_audio.play(start_sec)
                # Update global player state
                if isinstance(sel_key, str):
                    _player_state.srmap_path = sel_key
                    _player_audio_path = audio_path
                    _player_title = cur['entry']['beatmap'].display_title if cur['type'] == 'diff' else cur['group']['title']
        else:
            _preview_audio.stop()

        # ── Draw stats panel (right side) ──
        if not is_editor and cur and cur['type'] == 'diff':
            _draw_stats_panel(stdscr, cur['entry']['path'], cur['entry']['beatmap'],
                            list_w, width, 1, height)

        # Draw player widget
        _draw_player_widget(stdscr, _preview_audio, _player_title, _player_audio_path, height - 2, width)

        if cur and cur['type'] in ('diff', 'newdiff'):
            hint = '  ↑↓ navigate   Enter select   Backspace/Q collapse'
        elif cur and cur['type'] == 'song' and cur['song_idx'] == expanded:
            hint = '  ↑↓ navigate   Enter collapse   Q back'
        else:
            hint = '  ↑↓ navigate   Enter expand   Q back'
        sadd(stdscr, height - 1, 0, hint[:width - 1], curses.A_DIM)
        stdscr.refresh()

        ch = stdscr.getch()

        if ch == curses.ERR:
            continue

        if not items:
            if ch in (ord('q'), 27):
                return None
            continue

        if ch == curses.KEY_UP:
            sel = max(0, sel - 1)
        elif ch == curses.KEY_DOWN:
            sel = min(len(items) - 1, sel + 1)
        elif ch in (curses.KEY_ENTER, 10, 13):
            item = items[sel]
            if item['type'] == 'new':
                return 'new'
            elif item['type'] == 'newdiff':
                return f'newdiff::{item["path"]}'
            elif item['type'] == 'diff':
                return item['entry']['path']
            elif item['type'] == 'song':
                if item['song_idx'] == expanded:
                    collapse_to_song(items)
                else:
                    expanded = item['song_idx']
                    sel += 1   # land on first diff/newdiff row
        elif ch in (ord('q'), 27):
            if expanded != -1:
                collapse_to_song(items)
            else:
                return None
        elif ch in (curses.KEY_BACKSPACE, 127, 8):
            if expanded != -1:
                collapse_to_song(items)

        # Player controls
        elif ch == ord(' '):
            if _preview_audio.playing:
                _preview_audio.pause()
            elif _preview_started:
                _preview_audio.resume()

        elif ch == ord(','):
            if _preview_audio.playing or _preview_started:
                new_pos = max(0.0, _preview_audio.position - 10.0)
                _preview_audio.position = new_pos

        elif ch == ord('.'):
            if _preview_audio.playing or _preview_started:
                _preview_audio.position = _preview_audio.position + 10.0

        elif ch in (ord('z'), ord('Z')):
            # prev song
            if songs:
                curr_idx = expanded if expanded != -1 else 0
                next_idx = (curr_idx - 1) % len(songs)
                expanded = next_idx
                _last_sel_key = None
                _sel_changed_at = time.monotonic()
                _preview_started = False
                _preview_audio.stop()

        elif ch in (ord('x'), ord('X')):
            # next song
            if songs:
                curr_idx = expanded if expanded != -1 else 0
                next_idx = (curr_idx + 1) % len(songs)
                expanded = next_idx
                _last_sel_key = None
                _sel_changed_at = time.monotonic()
                _preview_started = False
                _preview_audio.stop()


# ── Entry point ───────────────────────────────────────────────────────────────

def main(stdscr) -> None:
    curses.curs_set(0)
    curses.start_color()
    curses.use_default_colors()
    for i, color in enumerate([
        curses.COLOR_RED, curses.COLOR_GREEN, curses.COLOR_CYAN,
        curses.COLOR_YELLOW, curses.COLOR_MAGENTA, curses.COLOR_BLUE,
        curses.COLOR_WHITE, curses.COLOR_RED,
    ], start=1):
        curses.init_pair(i, color, -1)

    cfg   = load_config()
    state = 'menu'

    while True:
        if state == 'menu':
            state = run_main_menu(stdscr, cfg)

        elif state == 'play':
            state = run_game(stdscr, cfg)

        elif state == 'settings':
            new_cfg = run_settings(stdscr, cfg)
            if new_cfg is not None:
                cfg = new_cfg
            state = 'menu'

        elif state == 'rhythm':
            from rhythm import run_rhythm
            choice = run_beatmap_select(stdscr, 'RHYTHM MODE', cfg)
            if choice and choice != 'new':
                run_rhythm(stdscr, cfg, choice)
            state = 'menu'

        elif state == 'editor':
            from editor import run_editor
            choice = run_beatmap_select(stdscr, 'EDITOR', cfg)
            if choice == 'new':
                run_editor(stdscr, cfg, path=None)
            elif choice and choice.startswith('newdiff::'):
                run_editor(stdscr, cfg, path=None, template_path=choice.split('::', 1)[1])
            elif choice:
                run_editor(stdscr, cfg, path=choice)
            state = 'menu'

        elif state == 'import':
            from import_osu import run_import_ui
            from beatmap import BEATMAPS_DIR
            run_import_ui(stdscr, out_dir=os.path.join(BEATMAPS_DIR, 'imported'))
            state = 'menu'

        elif state == 'quit':
            break


curses.wrapper(main)
_restore_wal_colors()
