# SonWav — Offline Linux Music Player

SonWav adalah music player offline untuk Linux Debian/Ubuntu menggunakan Python 3.12+, GTK 4, Libadwaita, GStreamer 1.0, SQLite, dan Mutagen.

## Menjalankan Aplikasi
```bash
./run.sh
```

## Paket .deb
```bash
./packaging/build_deb.sh      # menghasilkan sonwav_<versi>.deb
sudo apt install ./sonwav_0.1.2.deb
```
Package memakai Python sistem dan paket GTK/GStreamer dari distro; tidak perlu `.venv`.

## Navigasi
- Sidebar bisa dibuka/tutup lewat tombol di kiri header atau **F9**.
- Library, Albums, dan Artists punya tab terpisah, jadi daftar album/artist tidak lagi bercampur dengan daftar lagu di halaman utama.

## Playback
- Crossfade antar lagu bisa diatur dari **Settings → Playback & Lyrics** dengan rentang 1–5 detik.
- Saat aplikasi dibuka, layar loading singkat menampilkan logo SonWav dan teks **“Enjoy your music”**.

## Full Screen & Lirik
- Tekan **F11** atau tombol full screen di mini player untuk membuka tampilan Now Playing layar penuh dengan cover besar dan lirik.
- Tekan **Esc** atau tombol di kanan atas untuk kembali.
- Pemisah antara cover dan lirik permanen dan tidak bisa digeser; pada jendela pendek pemisah ikut hilang bersama cover.
- Di bawah judul dan artist tampil tag kualitas audio: format file, bit depth, sampling rate, bitrate, serta salah satu badge dinamis **Lossless** atau **Hi-Res** (saling eksklusif; file dianggap hi-res jika lossless dengan sample rate di atas 48 kHz atau bit depth di atas 16-bit, dan DSD selalu hi-res).
- Lirik dibaca dari file `.lrc` di samping file audio (nama sama, mis. `lagu.flac` + `lagu.lrc`), dari folder `lyrics/`, atau dari tag lirik di dalam file audio.
- Jika lirik lokal tidak ada, SonWav mencari lirik online dari **lrc.red**, **Zarz-LRC**, **LyricsPlus**, **BetterLyrics**, dan **LRCLIB**. Provider bisa diaktifkan/dinonaktifkan di Settings.
- Tipografi lirik memakai font **Rubik** yang ikut dibundel, dengan ukuran yang dinaikkan agar lebih mudah dibaca.
- LRC dengan timestamp akan menyorot baris aktif dan menggulir otomatis mengikuti playback.
- LRC enhanced dengan timestamp per kata (`<mm:ss.xxx>`) dan prefiks `v1:` juga didukung; sorotan lirik tetap dilakukan per baris, bukan per kata.
- Jika lirik punya tag `[x-romaji:...]` / `[x-translation:...]` (Base64 atau teks biasa), romaji dan terjemahan baris aktif ditampilkan di bawah lirik dengan transisi halus.

## Lisensi Aset
- Font **Rubik** © 2015 The Rubik Project Authors, dilisensikan di bawah **SIL Open Font License 1.1**. Teks lisensi ada di `sonwav/assets/fonts/OFL.txt`.

