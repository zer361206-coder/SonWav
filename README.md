# SonWav — Offline Linux Music Player

SonWav is an offline music player for Linux, distributed as a portable `x86_64` AppImage. Built with Python 3.12+, GTK 4, Libadwaita, GStreamer 1.0, SQLite, and Mutagen.

## Install & Run

Download `SonWav-0.1.4-x86_64.AppImage` from the latest release, then:

```bash
chmod +x SonWav-0.1.4-x86_64.AppImage
./SonWav-0.1.4-x86_64.AppImage
```

On systems without FUSE 2, install `libfuse2` (for example `sudo apt install libfuse2`) or run the bundle with:

```bash
APPIMAGE_EXTRACT_AND_RUN=1 ./SonWav-0.1.4-x86_64.AppImage
```

To build the AppImage from source:

```bash
./packaging/build_appimage.sh
```

The AppImage uses the host Python, GTK/GStreamer libraries and desktop audio server. All user data (settings, library database, playlists, listening stats, lyrics cache, cover cache, and bundled font registration) is stored under standard XDG user directories, so it works from a read-only bundle.

## Running from Source
```bash
./run.sh
```

## Navigation
- The sidebar can be toggled with the header button or **F9**.
- Dedicated tabs: **Library**, **Albums**, **Artists**, **Playlists**, **Queue**, **Listening Stats**, and **Settings**.
- **Albums** and **Artists** have their own Sort menus (Title, Artist, Duration, Date Added).
- Albums and artists open dedicated detail pages with Back/breadcrumb navigation, cover and metadata fallbacks, and a queue built from the tracks on the page in the active sort order.
- Album details default to **Track Number**; artist details offer Title, Album, Release Year, Duration, and Date Added.
- Albums with the same name are grouped into a single entry even when track artists differ; multi-artist releases use **Various Artists**.

## Playback
- Press **F11** or the full-screen button in the mini player to enter the **immersive view** inside the current window, without requiring OS fullscreen. Press **Esc** or the top-right button to return. The immersive view also works when the window itself is fullscreened by the window manager.
- **Settings → Playback & Lyrics** provides an **Enable crossfade** switch and a 1–5 second duration. **Repeat: One** always replays the same track without crossfade, including when **Next** is pressed.
- With **Shuffle ON**, the Queue tab shows the actual upcoming shuffled order; turning Shuffle OFF restores the original queue order while keeping the current track. **Previous** during Shuffle steps back through real playback history.
- Startup shows only the SonWav logo and a circular loading indicator for about 2–3 seconds while the library is rescanned asynchronously.
- The last state (track, queue, position, Shuffle, Repeat) is saved on pause, track change, queue change, app close, and via a 7-second autosave while playing. Playback is restored **Paused**; missing files are skipped safely.
- Rescans are incremental: files whose `mtime` and size are unchanged are not re-read for metadata.

## Full Screen & Lyrics
- Song information (cover, title, artist, album, quality badges) is pinned to the left edge of the immersive panel and truncates long text with an ellipsis.
- Timestamped lyrics use smooth animated auto-scroll and a subtle zoom highlight on the active line. Manual scrolling temporarily suspends auto-scroll.
- Lyrics are read from a matching `.lrc` sidecar, a `lyrics/` folder, or tags embedded in the audio file.
- If no local lyrics exist, SonWav searches **lrc.red**, **Zarz-LRC**, **LyricsPlus**, **BetterLyrics**, and **LRCLIB**. Providers can be enabled or disabled in Settings.
- Lyrics use the bundled **Rubik** font at an enlarged size. Enhanced LRC (word timestamps and `v1:` prefixes) is supported with line-level highlighting.
- Japanese lines get **Romaji**, Mandarin gets **Pinyin**, and Korean gets **Romaja** directly below the original line in the same timestamp block. Results are cached locally. The **Transliteration** button toggles this display.
- `[x-romaji:...]` / `[x-translation:...]` tags are supported; English translations appear directly below the transliteration in the same line block.

## Multi-Select & Playlists
- Left-clicking a track row plays it; **right-clicking** a track row opens a **Quick Menu** with **Play**, **Add to Queue**, and **Add to Playlist**. The menu closes on outside click or after choosing an action.
- The **Select** button enables selection mode with a checkbox per track; `Ctrl+A` selects all displayed/filtered tracks, `Shift+Click` selects a range, and `Esc` exits selection mode.
- **Select All** / **Deselect All** only affect the currently displayed list. **Add to Playlist** adds multiple tracks in a single database transaction; duplicates are skipped with a notification.

## Appearance & Listening Stats
- **Settings → General** provides a **Custom accent color** picker and preset swatches, independent of the Light/Dark/System theme. Changes apply immediately and persist across restarts with readable contrast.
- The **Listening Stats** tab shows total listening time, total plays, and top tracks, artists, and albums. A play counts once it reaches at least 30 seconds or 50% of the track duration. History is stored locally and shows an empty state until the first qualified play.

## Asset License
- The **Rubik** font © 2015 The Rubik Project Authors is licensed under the **SIL Open Font License 1.1**. The license text is in `sonwav/assets/fonts/OFL.txt`.
