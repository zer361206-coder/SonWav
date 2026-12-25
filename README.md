# SonWav — Offline Linux Music Player

SonWav is an offline music player for Linux, supporting Debian/Ubuntu (`.deb`) and Arch Linux (`PKGBUILD`). Built with Python 3.12+, GTK 4, Libadwaita, GStreamer 1.0, SQLite, and Mutagen.

## Running the App
```bash
./run.sh
```

## Debian / Ubuntu (.deb)
```bash
./packaging/build_deb.sh      # produces sonwav_<version>.deb
sudo apt install ./sonwav_0.1.3.deb
```
The package uses the system Python and distro GTK/GStreamer packages; no `.venv` is required.

## Arch Linux
```bash
cd packaging
makepkg -si
```
To build the installer without installing it:
```bash
makepkg -s
sudo pacman -U sonwav-0.1.3-1-any.pkg.tar.zst
```
The `PKGBUILD` builds from the tagged `v0.1.3` source archive with a pinned SHA256. Dependencies are resolved from the official Arch repositories, and transliteration libraries are bundled in `sonwav/vendor`, so no extra AUR packages are needed.

## Navigation
- The sidebar can be toggled with the header button or **F9**.
- Library, Albums, and Artists have separate tabs, so album and artist lists are no longer mixed with the track list on the home page.
- The **Albums** and **Artists** tabs each have their own Sort menu (Title, Artist, Duration, Date Added).
- Albums and artists open dedicated detail pages with Back/breadcrumb navigation, cover and metadata fallbacks, and a queue built from the tracks on the page in the active sort order.
- Album details default to **Track Number**; artist details offer Title, Album, Release Year, Duration, and Date Added (no Artist sort).
- Album tracks are grouped by **Album Artist + Album Name** (case-insensitive and trimmed). Compilation albums without an Album Artist tag that share a physical folder or carry a compilation tag use **Various Artists**.

## Playback
- **Settings → Playback & Lyrics** provides an **Enable crossfade** switch plus a 1–5 second duration when enabled. With crossfade disabled, the next track starts as soon as the current one finishes. **Repeat: One** always replays the same track without crossfade, including when **Next** is pressed.
- On startup, a two-phase loading screen shows the SonWav logo and a spinner while the library is rescanned asynchronously, then fades to **"enjoy your music"** before entering the main view. If the scan is still running, it continues in the background.
- The last state (track, queue, position, Shuffle, Repeat) is saved on pause, track change, queue change, app close, and via a 7-second autosave while playing. On reopening, playback is restored in a **Paused** state; missing files are skipped to the next valid track or the player returns to idle.
- Rescans are incremental: files whose `mtime` and size are unchanged are not re-read for metadata.

## Full Screen & Lyrics
- Press **F11** or the full-screen button in the mini player to open the full-screen Now Playing view with large cover art and lyrics.
- Press **Esc** or the top-right button to return.
- The divider between cover art and lyrics is fixed and cannot be dragged; on short windows it is hidden together with the cover art.
- Audio quality chips under the title and artist show format, bit depth, sample rate, bitrate, and one dynamic **Lossless** or **Hi-Res** badge (mutually exclusive; a lossless file is treated as hi-res above 48 kHz or above 16-bit, and DSD is always hi-res).
- Lyrics are read from a matching `.lrc` sidecar (for example `song.flac` + `song.lrc`), from a `lyrics/` folder, or from tags embedded in the audio file.
- If no local lyrics exist, SonWav searches **lrc.red**, **Zarz-LRC**, **LyricsPlus**, **BetterLyrics**, and **LRCLIB**. Providers can be enabled or disabled in Settings.
- Lyrics use the bundled **Rubik** font at an enlarged size for readability.
- Timestamped LRC lines are highlighted and auto-scrolled with playback.
- Japanese lines (kanji/kana) get **Romaji**, Mandarin lines get **Pinyin**, and Korean lines (Hangul) get **Romaja** directly below the original line. The original and transliteration stay in one timestamp block so highlighting and auto-scroll remain accurate. The **Transliteration** button is always clickable as a display preference; on non-CJK tracks a tooltip explains that transliteration is unavailable and the original lyrics remain visible.
- Online lyrics and their transliterations are cached locally (`$XDG_CACHE_HOME/sonwav/lyrics`) so replaying a track needs no refetch or reconversion. The optional transliteration libraries (`pykakasi`, `pypinyin`, `korean-romanizer`) are bundled in `sonwav/vendor` for the `.deb` package.
- Enhanced LRC with per-word timestamps (`<mm:ss.xxx>`) and a `v1:` prefix is also supported; highlighting remains line-based rather than word-based.
- If lyrics contain `[x-romaji:...]` or `[x-translation:...]` tags (Base64 or plain text), romaji is used as a transliteration fallback and the English translation appears directly below the romaji/pinyin/romaja in the same line block, without a separate footer panel.

## Multi-Select & Playlists
- The **Select** button enables selection mode with a checkbox per track; `Ctrl+A` selects all displayed/filtered tracks, `Shift+Click` selects a range, and `Esc` exits selection mode.
- **Select All** / **Deselect All** only affect the currently displayed list. **Add to Playlist** adds multiple tracks in a single database transaction; duplicates are skipped with a notification.

## Asset License
- The **Rubik** font © 2015 The Rubik Project Authors is licensed under the **SIL Open Font License 1.1**. The license text is in `sonwav/assets/fonts/OFL.txt`.
