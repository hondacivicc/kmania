Skins for s2hoo
===============

Each skin is a folder in this directory: skins/<name>/

Files inside a skin folder
--------------------------
  skin.json       Metadata (optional)
  note.txt        Note rectangle — lines of ASCII art, 9 chars wide
  hold_tail.txt   Hold note tail cap (optional; auto-generated if missing)
  hold_body.txt   Single character repeated for the hold note body connector
  hit_marker.txt  Short pattern string used for the hit zone marker

Animation
---------
Separate frames with a line containing only '---' (three dashes).
All frames must have the same number of rows.

  Example two-frame note.txt:
    ╔═══════╗
    ║  ● ●  ║
    ╚═══════╝
    ---
    ╔·······╗
    ║  ○ ○  ║
    ╚·······╝

  Control animation speed in skin.json:
    { "animation_fps": 4 }

skin.json fields
----------------
  display_name    Friendly name shown in settings (default: folder name)
  animation_fps   Frames per second for note animation (default: 8)

Note width
----------
All rows in note.txt should be exactly 9 characters wide (RECT_W = 9).
Rows that are too short will simply render as-is; too-long rows are clipped
by the terminal renderer.

To create a new skin
--------------------
  1. mkdir skins/myskin
  2. Create note.txt (and optionally the other files)
  3. Select it in Settings → Skin
