<img width="824" height="738" alt="Screenshot_2026-12-03_14-28-52" src="https://github.com/user-attachments/assets/bbcea65e-181f-44c3-948c-d13080b6479f" />










# Mpmax
An mp3 file utility written in Python
## Tools Included

- **`mpmax.py`** — utility for resizing/embedding MP3 cover art (`Pillow` + `mutagen`) and applying bass, mid, treble, gain, and loudness adjustments via `ffmpeg`.

  - Single-file and bulk-folder `.mp3` processing with file/folder pickers
  - Decode (PCM WAV) -> filter/fine-tune -> re-encode (`libmp3lame` CBR/VBR) workflow
  - Bass, mid, treble, gain, tempo, and loudness normalization (`loudnorm`) controls
  - Cover art embedding and square resizing (`JPEG` / `PNG`)
  - `yt-dlp` tab for downloading single songs, search queries, or playlists as MP3
- **`mpdetailsmax.py`** — Tkinter GUI that cleans/reads song names, queries MusicBrainz online, lets you review and confirm **Title**, **Artist**, **Album**, and **Year**, and writes ID3 tags into the `.mp3` file.

## System Dependencies (Linux)

Install `ffmpeg` and Tkinter support (Debian/Ubuntu example):

```bash
sudo apt update
sudo apt install -y ffmpeg python3-tk python3-venv
Currently on Linux is supported 

