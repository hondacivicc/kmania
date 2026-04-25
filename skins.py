"""Skin system — loads ASCII art note shapes from skins/<name>/ directories."""
from __future__ import annotations
import json, os

SKINS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'skins')

_DEFAULT_NOTE      = ['+-------+', '|       |', '+-------+']
_DEFAULT_HOLD_BODY = '║'
_DEFAULT_HIT_SEED  = '.:.'


def _parse_frames(text: str) -> list[list[str]]:
    """Split text into animation frames; frames are separated by a line of '---'."""
    frames: list[list[str]] = []
    current: list[str] = []
    for line in text.splitlines():
        if line.rstrip() == '---':
            if current:
                frames.append(current)
            current = []
        else:
            current.append(line)
    if current:
        frames.append(current)
    return [f for f in frames if f] or [_DEFAULT_NOTE]


def _auto_hold_tail(note_rows: list[str]) -> list[str]:
    w = max(2, len(note_rows[0]) if note_rows else 9)
    if len(note_rows) <= 2:
        return ['╭' + '─' * (w - 2) + '╮', '╰' + '─' * (w - 2) + '╯']
    return (
        ['╭' + '─' * (w - 2) + '╮']
        + ['│' + ' ' * (w - 2) + '│'] * (len(note_rows) - 2)
        + ['╰' + '─' * (w - 2) + '╯']
    )


class Skin:
    def __init__(self, name: str):
        self.name = name
        d = os.path.join(SKINS_DIR, name)
        meta: dict = {}
        meta_path = os.path.join(d, 'skin.json')
        if os.path.isfile(meta_path):
            try:
                with open(meta_path) as f:
                    meta = json.load(f)
            except Exception:
                pass
        self.display_name  = meta.get('display_name', name)
        self.animation_fps = max(1.0, float(meta.get('animation_fps', 8.0)))
        self._note_frames      = self._load_frames(d, 'note.txt')       or [_DEFAULT_NOTE]
        self._hold_tail_frames = self._load_frames(d, 'hold_tail.txt')  # None = auto-generate
        self._press_frames     = self._load_frames(d, 'press_anim.txt') # None = hardcoded
        self._hold_body = (self._load_text(d, 'hold_body.txt') or _DEFAULT_HOLD_BODY).strip() or _DEFAULT_HOLD_BODY
        self._hit_seed  = (self._load_text(d, 'hit_marker.txt') or _DEFAULT_HIT_SEED).strip() or _DEFAULT_HIT_SEED
        self.note_h = len(self._note_frames[0])

    @staticmethod
    def _load_frames(d: str, fn: str) -> list[list[str]] | None:
        path = os.path.join(d, fn)
        if not os.path.isfile(path):
            return None
        try:
            with open(path) as f:
                frames = _parse_frames(f.read())
            return frames or None
        except Exception:
            return None

    @staticmethod
    def _load_text(d: str, fn: str) -> str | None:
        path = os.path.join(d, fn)
        if not os.path.isfile(path):
            return None
        try:
            with open(path) as f:
                return f.read()
        except Exception:
            return None

    def note_rows(self, t: float = 0.0) -> list[str]:
        idx = int(t * self.animation_fps) % len(self._note_frames)
        return self._note_frames[idx]

    def hold_tail_rows(self, note_rows: list[str]) -> list[str]:
        if self._hold_tail_frames is None:
            return _auto_hold_tail(note_rows)
        return self._hold_tail_frames[0]

    def hold_body_char(self) -> str:
        return self._hold_body[0] if self._hold_body else '║'

    def hit_marker_seed(self) -> str:
        return self._hit_seed

    @property
    def max_press_rows(self) -> int:
        if self._press_frames is None:
            return 0
        return max(len(f) for f in self._press_frames)

    def press_anim_rows(self, phase: float) -> list[str] | None:
        """Rows for phase in [0,1). None = use hardcoded fallback."""
        if self._press_frames is None:
            return None
        idx = min(len(self._press_frames) - 1, int(phase * len(self._press_frames)))
        return self._press_frames[idx]

    def press_anim_frame(self, t: float) -> list[str] | None:
        """Rows for time t, cycling through frames. None = hardcoded."""
        if self._press_frames is None:
            return None
        idx = int(t * self.animation_fps) % len(self._press_frames)
        return self._press_frames[idx]


_cache: dict[str, Skin] = {}


def invalidate_skin(name: str) -> None:
    _cache.pop(name, None)


def load_skin(name: str) -> Skin:
    if name not in _cache:
        _cache[name] = Skin(name)
    return _cache[name]


def list_skins() -> list[str]:
    os.makedirs(SKINS_DIR, exist_ok=True)
    names: list[str] = []
    try:
        for e in sorted(os.scandir(SKINS_DIR), key=lambda e: e.name.lower()):
            if e.is_dir():
                names.append(e.name)
    except OSError:
        pass
    if 'default' not in names:
        names.insert(0, 'default')
    return names
