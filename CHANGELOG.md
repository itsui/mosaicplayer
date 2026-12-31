# Changelog

## Unreleased

- A playlist now always replaces the open videos, after asking whether to save
  them: also when it is dropped on the window, opened from the file manager or
  chosen with Ctrl+O. Before, those three added it to the open videos. Videos
  and folders are still added. A playlist that can't be read closes nothing.

## 0.5.0

- Control bar for all videos (View menu, or P; off at first): play or pause,
  restart, mute, and a seek bar that moves every video to the same part of its
  own length, so halfway is halfway through each one. Asked for by @bai-yongfei.
- Several windows, for example one per monitor: File > New window
  (Ctrl+Shift+N). Right-click a video > Move to a new window, or drag it out of
  the window onto another MosaicPlayer window. It keeps its position, sound,
  speed and size. Asked for by @bai-yongfei.
- Opening a playlist (File > Open playlist, Recent playlists, Open last session)
  while videos are open now asks whether to save the current ones, then replaces
  them. Before, answering No to its question added the playlist to the open
  videos. To add one on purpose, drop it on the window.
- Linux: the AppImage starts again on newer systems such as Arch and CachyOS,
  where it stopped with an error about libfontconfig or libmount.

## 0.4.0

- Seek bar: click or drag the bar at the bottom of a video to jump in it.
- `,` and `.` move one frame back or forward: the video under the mouse, or all
  of them when the mouse is outside. Thanks to @zhouchuanfu.
- File > Open last session (Ctrl+Shift+L) brings back the videos that were
  open last time, with their layout and positions, even if they were never
  saved as a playlist. They are saved on this computer while you watch, when
  you close them and when you quit.
- Opening videos while MosaicPlayer is running (from the file manager or a
  terminal) adds them to the open window instead of starting a second one.
  Launches with options such as `--layout` still get their own.
- Optional, for many 4K, 1440p or 60 fps videos: Settings > Decoding > Play
  heavy videos from lighter copies. Each one is copied once in the background
  at a smaller size, and its tile switches to the copy at the same moment. The
  originals are untouched. Needs ffmpeg installed; the copies use up to 30 GB
  in the cache folder, and the ones not used for longest go first.
- Windows: fixed crashes and freezes around sound (closing after reopening a
  playlist, and dropping or opening videos after muting or removing one), and
  playlists with `file:///C:/…` links or old Windows file names. A timed run
  no longer saves an extra blank screenshot. Thanks to @Cybornut.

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
