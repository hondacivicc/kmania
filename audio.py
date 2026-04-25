from __future__ import annotations
import math
import os
import struct
import tempfile
import time
import wave

try:
    import pygame
    pygame.mixer.pre_init(frequency=44100, size=-16, channels=2, buffer=256)
    pygame.mixer.init()
    pygame.mixer.set_num_channels(32)
    _OK = True
except Exception:
    pygame = None
    _OK = False

AVAILABLE = _OK
HIT_SOUND_TEMPLATES = ['Arc Click', 'Tight Snare']
_HIT_SOUND_CACHE = {}
_HIT_SOUND_PATHS = {
    'Arc Click': os.path.join(tempfile.gettempdir(), 's2hoo-hit-arc-click.wav'),
    'Tight Snare': os.path.join(tempfile.gettempdir(), 's2hoo-hit-tight-snare.wav'),
}


def _ensure_hit_sound(template: str):
    if not _OK:
        return None
    template = template if template in HIT_SOUND_TEMPLATES else HIT_SOUND_TEMPLATES[0]
    if template in _HIT_SOUND_CACHE:
        return _HIT_SOUND_CACHE[template]
    try:
        path = _HIT_SOUND_PATHS[template]
        _write_hit_sound(path, template)
        snd = pygame.mixer.Sound(path)
        _HIT_SOUND_CACHE[template] = snd
        return snd
    except Exception:
        return None


def _write_hit_sound(path: str, template: str) -> None:
    sample_rate = 44100
    duration = 0.070 if template == 'Arc Click' else 0.085
    frames = int(sample_rate * duration)
    with wave.open(path, 'wb') as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        data = bytearray()
        for i in range(frames):
            t = i / sample_rate
            if template == 'Tight Snare':
                env = max(0.0, 1.0 - (t / duration)) ** 5.5
                noise = math.sin(2 * math.pi * 3520 * t) * math.sin(2 * math.pi * 7190 * t)
                body = 0.28 * math.sin(2 * math.pi * 210 * t)
                crack = 0.42 * math.sin(2 * math.pi * 1840 * t)
                sample_f = (noise * 0.58 + crack + body) * env
                sample = int(max(-1.0, min(1.0, sample_f)) * 9500)
            else:
                env = max(0.0, 1.0 - (t / duration)) ** 2.4
                tone = 0.62 * math.sin(2 * math.pi * 980 * t)
                tone += 0.28 * math.sin(2 * math.pi * 1480 * t)
                tone += 0.12 * math.sin(2 * math.pi * 1980 * t)
                tone += 0.06 * math.sin(2 * math.pi * 2460 * t)
                sample = int(max(-1.0, min(1.0, tone / 1.08)) * env * 7000)
            data.extend(struct.pack('<h', sample))
        wav.writeframes(bytes(data))


def play_hit_sound(template: str = 'Arc Click', volume: float = 0.14) -> None:
    snd = _ensure_hit_sound(template)
    if snd is None:
        return
    try:
        channel = pygame.mixer.find_channel(True)
        if channel is None:
            return
        channel.set_volume(max(0.0, min(1.0, volume)))
        channel.play(snd)
    except Exception:
        pass


class AudioPlayer:
    def __init__(self):
        self._loaded     = False
        self._playing    = False
        self._start_mono = 0.0   # monotonic time at which position=0 would be
        self._paused_at  = 0.0
        self._volume     = 1.0

    @property
    def available(self) -> bool:
        return _OK

    def load(self, path: str) -> bool:
        if not _OK:
            return False
        try:
            pygame.mixer.music.load(path)
            pygame.mixer.music.set_volume(self._volume)
            self._loaded    = True
            self._playing   = False
            self._paused_at = 0.0
            return True
        except Exception:
            return False

    def set_volume(self, volume: float) -> None:
        self._volume = max(0.0, min(1.0, float(volume)))
        if _OK:
            try:
                pygame.mixer.music.set_volume(self._volume)
            except Exception:
                pass

    def play(self, start: float = 0.0) -> None:
        if not self._loaded:
            return
        start = max(0.0, start)
        pygame.mixer.music.play(start=start)
        self._start_mono = time.monotonic() - start
        self._playing    = True

    def pause(self) -> None:
        if self._playing:
            self._paused_at = self.position
            pygame.mixer.music.pause()
            self._playing = False

    def resume(self) -> None:
        if not self._playing and self._loaded:
            pygame.mixer.music.unpause()
            self._start_mono = time.monotonic() - self._paused_at
            self._playing    = True

    def stop(self) -> None:
        if _OK:
            pygame.mixer.music.stop()
        self._playing   = False
        self._paused_at = 0.0

    def toggle(self) -> None:
        if self._playing:
            self.pause()
        else:
            self.resume()

    @property
    def playing(self) -> bool:
        return self._playing

    @property
    def position(self) -> float:
        if self._playing:
            return time.monotonic() - self._start_mono
        return self._paused_at

    @position.setter
    def position(self, sec: float) -> None:
        if self._playing:
            self.play(sec)
        else:
            self._paused_at = max(0.0, sec)
