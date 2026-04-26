from __future__ import annotations
import json, os, re
from dataclasses import dataclass, field

BEATMAPS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'beatmaps')


def _safe_name(value: str) -> str:
    cleaned = re.sub(r'[^A-Za-z0-9._ -]+', '_', value).strip().strip('.')
    return cleaned or 'untitled'


def _split_legacy_title(title: str) -> tuple[str, str]:
    match = re.match(r'^(.*?)\s*\[([^\]]+)\]\s*$', title.strip())
    if match:
        return match.group(1).strip() or 'Untitled', match.group(2).strip() or 'Normal'
    return title.strip() or 'Untitled', 'Normal'


@dataclass
class Note:
    beat: float
    lane: int
    end_beat: float | None = None

    @property
    def is_hold(self) -> bool:
        return self.end_beat is not None and self.end_beat > self.beat


@dataclass
class TimingPoint:
    beat: float
    sec: float
    bpm: float


@dataclass
class Beatmap:
    title:      str   = 'Untitled'
    difficulty: str   = 'Normal'
    audio_file: str   = ''       # stored as relative path when possible
    bpm:        float = 120.0
    offset:     float = 0.0      # seconds before beat 0
    num_lanes:  int   = 4
    hit_offset: int   = 0        # per-map hit timing compensation in ms
    preview_time: float = -1.0   # seconds into song for audio preview; -1 = not set
    timings:    list  = field(default_factory=list)
    notes:      list  = field(default_factory=list)

    def __post_init__(self) -> None:
        self._normalize_identity()
        self._normalize_timings()

    def _normalize_identity(self) -> None:
        title, difficulty = _split_legacy_title(self.title)
        self.title = title
        self.difficulty = (self.difficulty or difficulty or 'Normal').strip() or 'Normal'

    @property
    def display_title(self) -> str:
        return f'{self.title} [{self.difficulty}]' if self.difficulty else self.title

    @property
    def song_folder_name(self) -> str:
        return _safe_name(self.title)

    @property
    def difficulty_file_name(self) -> str:
        return _safe_name(self.difficulty or 'Normal') + '.srmap'

    def default_map_path(self, root_dir: str | None = None) -> str:
        base_dir = root_dir or os.path.join(BEATMAPS_DIR, self.song_folder_name)
        return os.path.join(base_dir, self.difficulty_file_name)

    def _normalize_timings(self) -> None:
        if self.timings:
            raw = sorted(
                [
                    tp if isinstance(tp, TimingPoint) else TimingPoint(
                        float(tp.get('beat', 0.0)),
                        float(tp.get('sec', self.offset)),
                        max(1.0, float(tp.get('bpm', self.bpm))),
                    )
                    for tp in self.timings
                ],
                key=lambda tp: (tp.sec, tp.beat),
            )
            self.timings = raw
            first = raw[0]
            self.bpm = first.bpm
            self.offset = first.sec - first.beat * 60.0 / first.bpm
            return
        self.timings = [TimingPoint(0.0, self.offset, max(1.0, self.bpm))]

    def set_base_timing(self, bpm: float, offset: float) -> None:
        self.bpm = max(1.0, float(bpm))
        self.offset = float(offset)
        self.timings = [TimingPoint(0.0, self.offset, self.bpm)]

    def _timing_for_beat(self, beat: float) -> TimingPoint:
        best = self.timings[0]
        for tp in self.timings:
            if tp.beat <= beat:
                best = tp
            else:
                break
        return best

    def _timing_for_sec(self, sec: float) -> TimingPoint:
        best = self.timings[0]
        for tp in self.timings:
            if tp.sec <= sec:
                best = tp
            else:
                break
        return best

    def beat_to_sec(self, beat: float) -> float:
        tp = self._timing_for_beat(beat)
        return tp.sec + (beat - tp.beat) * 60.0 / tp.bpm

    def sec_to_beat(self, sec: float) -> float:
        tp = self._timing_for_sec(sec)
        return tp.beat + (sec - tp.sec) * tp.bpm / 60.0

    def bpm_at_sec(self, sec: float) -> float:
        return self._timing_for_sec(sec).bpm

    def resolve_audio(self, map_path: str | None) -> str:
        """Return an absolute audio path that actually exists, or ''."""
        if not self.audio_file:
            return ''
        candidates = [self.audio_file]
        if map_path:
            map_dir = os.path.dirname(os.path.abspath(map_path))
            candidates.append(os.path.join(map_dir, self.audio_file))
            candidates.append(os.path.join(map_dir, os.path.basename(self.audio_file)))
        candidates.append(os.path.join(BEATMAPS_DIR, os.path.basename(self.audio_file)))
        for c in candidates:
            if os.path.isfile(c):
                return os.path.abspath(c)
        return ''

    def save(self, path: str) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        # Store audio as relative path to the map file when possible
        audio_stored = self.audio_file
        if self.audio_file and os.path.isfile(self.audio_file):
            try:
                audio_stored = os.path.relpath(
                    self.audio_file, os.path.dirname(os.path.abspath(path)))
            except ValueError:
                pass
        with open(path, 'w') as f:
            json.dump({
                'title':      self.title,
                'difficulty': self.difficulty,
                'audio_file': audio_stored,
                'bpm':        self.bpm,
                'offset':     self.offset,
                'num_lanes':  self.num_lanes,
                'hit_offset': self.hit_offset,
                'preview_time': self.preview_time,
                'timings':    [
                    {
                        'beat': round(tp.beat, 6),
                        'sec': round(tp.sec, 6),
                        'bpm': round(tp.bpm, 6),
                    }
                    for tp in self.timings
                ],
                'notes':      sorted(
                    [
                        {
                            'beat': round(n.beat, 6),
                            'lane': n.lane,
                            **(
                                {'end_beat': round(n.end_beat, 6)}
                                if n.is_hold else {}
                            ),
                        }
                        for n in self.notes
                    ],
                    key=lambda x: (x['beat'], x['lane']),
                ),
            }, f, indent=2)

    @classmethod
    def load(cls, path: str) -> Beatmap:
        with open(path) as f:
            d = json.load(f)
        bm = cls(
            title      = d.get('title', 'Untitled'),
            difficulty = d.get('difficulty', ''),
            audio_file = d.get('audio_file', ''),
            bpm        = float(d.get('bpm', 120.0)),
            offset     = float(d.get('offset', 0.0)),
            num_lanes  = int(d.get('num_lanes', 4)),
            hit_offset = int(d.get('hit_offset', 0)),
            preview_time = float(d.get('preview_time', -1.0)),
            timings    = [
                TimingPoint(
                    float(tp.get('beat', 0.0)),
                    float(tp.get('sec', d.get('offset', 0.0))),
                    max(1.0, float(tp.get('bpm', d.get('bpm', 120.0)))),
                )
                for tp in d.get('timings', [])
            ],
        )
        bm.notes = [
            Note(
                float(n['beat']),
                int(n['lane']),
                float(n['end_beat']) if n.get('end_beat') is not None else None,
            )
            for n in d.get('notes', [])
        ]
        return bm

    @staticmethod
    def list_maps() -> list[str]:
        os.makedirs(BEATMAPS_DIR, exist_ok=True)
        return sorted(
            os.path.join(root, f)
            for root, _, files in os.walk(BEATMAPS_DIR)
            for f in files
            if f.endswith('.srmap')
        )

    @classmethod
    def grouped_maps(cls) -> list[dict]:
        groups: dict[str, dict] = {}
        for path in cls.list_maps():
            try:
                bm = cls.load(path)
            except Exception:
                continue
            group = groups.setdefault(
                bm.title,
                {
                    'title': bm.title,
                    'audio_file': bm.audio_file,
                    'preview_time': bm.preview_time,
                    'maps': [],
                },
            )
            group['maps'].append({
                'path': path,
                'beatmap': bm,
            })

        songs = list(groups.values())
        for group in songs:
            group['maps'].sort(key=lambda item: (len(item['beatmap'].notes), item['beatmap'].difficulty.lower()))
            group['preview_time'] = group['maps'][0]['beatmap'].preview_time if group['maps'] else -1.0
        songs.sort(key=lambda group: group['title'].lower())
        return songs
