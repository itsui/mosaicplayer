# Changelog

## Unreleased

- File > Open last session (Ctrl+Shift+L) brings back the videos that were
  open last time, with their layout and positions, even if they were never
  saved as a playlist. They are saved by themselves while you watch, when you
  close them and when you quit.
- Opening videos while MosaicPlayer is running (from the file manager, a
  terminal or another app) adds them to the open window instead of starting
  a second one. Launches with options such as `--layout` still get their own.

## 0.3.0 — first public release

- Puzzle layouts that fill the screen with mixed portrait and landscape videos:
  equal sizes, balanced, or fill first; justified rows/columns; auto and
  fixed grids.
- One OpenGL canvas with parallel render threads and GPU decoding only where
  it pays off: smooth with dozens of videos, including 4K and 60 fps.
- Make single videos bigger or smaller, drag to swap, focus one, sync,
  random positions, zoom.
- Reads and writes GridPlayer `.gpls` playlists, which also keep MosaicPlayer's
  layout settings; VLC `.m3u` playlists work too.
- Windows installer and portable zip, Linux AppImage.
