# kmania

> Work in progress — expect bugs and missing features.

A terminal-based rhythm game written in Python, inspired by osu!mania. Runs entirely in your terminal using curses — no GUI needed.

Made with the help of Claude and Codex.

## Features

- Play beatmaps with timing-based scoring (Perfect / Great / Good / Miss)
- Built-in beatmap editor with live falling-notes view and waveform display
- Import osu!mania maps — supports `.osz` and `.osu` files, 1-7K
- Customizable ASCII art skin system — notes, holds, hit animations
- Audio playback with configurable hitsounds
- Adjustable speed, field width, keybinds, and offsets

## Requirements

- Python 3.10+
- `pygame` for audio
- `ffmpeg` for waveform display in the editor (optional)

```
pip install pygame
```

## Running

```
python3 kmania.py
```

## Importing maps

Main menu -> Import Songs -> browse to a `.osz` file or a folder full of them -> Enter. Maps land in `beatmaps/imported/`.

## Skins

Drop a folder into `skins/` with any of these files:

| File | What it does |
|---|---|
| `note.txt` | Note shape -- separate frames with `---` for animation |
| `hold_tail.txt` | Hold note tail |
| `hold_body.txt` | Hold body character |
| `hit_marker.txt` | Hit zone marker |
| `press_anim.txt` | Key press animation |
| `skin.json` | Name and animation FPS |

## Long notes

Long notes work differently than in osu!mania. In the original game you hold the key for the full duration and release at the end. In kmania you press at the head and press again at the tail, two separate inputs. This is a terminal limitation since curses can only detect key presses, not keys being held down.

One-Tap Holds mode is available in settings, which simplifies long notes to a single tap on the head only.

## Default keybinds

Play keys: `D F J K G H V`

| | |
|---|---|
| Pause | Esc |
| Quit | Q |
| Speed | `-` / `=` |
| Field width | `[` / `]` |
| Restart | `` ` `` |

Keybinds are configurable in Settings -> Keys.
