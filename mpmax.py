import io
import queue
import shutil
import subprocess
import tempfile
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, ttk

from mutagen.id3 import APIC, ID3, error
from mutagen.mp3 import MP3
from PIL import Image, ImageOps
import yt_dlp


def ensure_ffmpeg() -> str:
    exe = shutil.which("ffmpeg")
    if not exe:
        raise RuntimeError("ffmpeg not found in PATH. Install ffmpeg first.")
    return exe


def prepare_cover_bytes(image_path: Path, size: int, fmt: str = "JPEG") -> tuple[bytes, str]:
    fmt_upper = fmt.upper()
    with Image.open(image_path) as img:
        img = ImageOps.exif_transpose(img)
        if fmt_upper == "PNG":
            img = img.convert("RGBA")
            mime = "image/png"
        else:
            img = img.convert("RGB")
            mime = "image/jpeg"

        fitted = ImageOps.fit(img, (size, size), method=Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        if fmt_upper == "PNG":
            fitted.save(buf, format="PNG", optimize=True)
        else:
            fitted.save(buf, format="JPEG", quality=92, optimize=True)
        return buf.getvalue(), mime


def resize_cover_bytes(raw_bytes: bytes, size: int, fmt: str = "JPEG") -> tuple[bytes, str]:
    fmt_upper = fmt.upper()
    with Image.open(io.BytesIO(raw_bytes)) as img:
        img = ImageOps.exif_transpose(img)
        if fmt_upper == "PNG":
            img = img.convert("RGBA")
            mime = "image/png"
        else:
            img = img.convert("RGB")
            mime = "image/jpeg"

        fitted = ImageOps.fit(img, (size, size), method=Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        if fmt_upper == "PNG":
            fitted.save(buf, format="PNG", optimize=True)
        else:
            fitted.save(buf, format="JPEG", quality=92, optimize=True)
        return buf.getvalue(), mime


def read_existing_cover(mp3_path: Path) -> tuple[bytes, str] | None:
    audio = MP3(str(mp3_path), ID3=ID3)
    if not audio.tags:
        return None
    frames = audio.tags.getall("APIC")
    if not frames:
        return None
    return frames[0].data, frames[0].mime


def write_cover_to_mp3(mp3_path: Path, cover_bytes: bytes, mime: str) -> None:
    audio = MP3(str(mp3_path), ID3=ID3)
    try:
        audio.add_tags()
    except error:
        pass
    audio.tags.delall("APIC")
    audio.tags.add(
        APIC(
            encoding=3,
            mime=mime,
            type=3,
            desc="Cover",
            data=cover_bytes,
        )
    )
    audio.save(v2_version=3)


def build_tempo_chain(tempo: float) -> list[str]:
    """ffmpeg atempo accepts values between 0.5 and 100.0; chain if below 0.5."""
    if abs(tempo - 1.0) < 1e-4:
        return []
    chain: list[str] = []
    val = tempo
    while val < 0.5:
        chain.append("atempo=0.5")
        val /= 0.5
    chain.append(f"atempo={val:.4f}")
    return chain


def decode_and_reencode_mp3(
    input_mp3: Path,
    output_mp3: Path,
    bass_db: float,
    bass_freq: float,
    mid_db: float,
    mid_freq: float,
    mid_q: float,
    treble_db: float,
    treble_freq: float,
    gain_db: float,
    tempo: float,
    normalize: bool,
    encoding_mode: str,
    bitrate: str,
    vbr_q: str,
) -> None:
    """Explicitly decodes input MP3 to PCM WAV, applies mixer/fine-tune filters, and re-encodes."""
    ffmpeg_exe = ensure_ffmpeg()
    output_mp3.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmpdir:
        wav_path = Path(tmpdir) / "decoded.wav"
        mixed_wav_path = Path(tmpdir) / "mixed.wav"

        # Step 1: Decode compressed MP3 to uncompressed PCM WAV
        subprocess.run(
            [ffmpeg_exe, "-y", "-i", str(input_mp3), "-vn", "-c:a", "pcm_s16le", str(wav_path)],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        # Step 2: Apply mixer + fine-tuning filters on decoded audio
        filters: list[str] = []
        if abs(bass_db) > 1e-4:
            filters.append(f"bass=g={bass_db}:f={bass_freq}:w=0.7")
        if abs(mid_db) > 1e-4:
            filters.append(f"equalizer=f={mid_freq}:width_type=q:w={mid_q}:g={mid_db}")
        if abs(treble_db) > 1e-4:
            filters.append(f"treble=g={treble_db}:f={treble_freq}:w=0.7")
        if abs(gain_db) > 1e-4:
            filters.append(f"volume={gain_db}dB")
        filters.extend(build_tempo_chain(tempo))
        if normalize:
            filters.append("loudnorm=I=-14:TP=-1.5:LRA=11")

        mix_cmd = [ffmpeg_exe, "-y", "-i", str(wav_path)]
        if filters:
            mix_cmd.extend(["-af", ",".join(filters)])
        mix_cmd.extend(["-c:a", "pcm_s16le", str(mixed_wav_path)])

        subprocess.run(
            mix_cmd,
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        # Step 3: Re-encode to MP3 via libmp3lame
        enc_cmd = [ffmpeg_exe, "-y", "-i", str(mixed_wav_path), "-c:a", "libmp3lame"]
        if encoding_mode == "VBR":
            enc_cmd.extend(["-q:a", str(vbr_q)])
        else:
            enc_cmd.extend(["-b:a", bitrate])
        enc_cmd.append(str(output_mp3))

        subprocess.run(
            enc_cmd,
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )


class MPMaxApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("MPMax — MP3 Mixer, Cover Tagger & yt-dlp Studio")
        self.geometry("820x700")
        self.minsize(740, 620)

        self.log_queue: queue.Queue[str] = queue.Queue()
        self._build_ui()
        self.after(100, self._flush_logs)

    def log(self, message: str) -> None:
        self.log_queue.put(message)

    def _flush_logs(self) -> None:
        while not self.log_queue.empty():
            msg = self.log_queue.get_nowait()
            self.log_box.configure(state=tk.NORMAL)
            self.log_box.insert(tk.END, msg + "\n")
            self.log_box.see(tk.END)
            self.log_box.configure(state=tk.DISABLED)
        self.after(100, self._flush_logs)

    def _build_ui(self) -> None:
        notebook = ttk.Notebook(self)
        notebook.pack(fill=tk.BOTH, expand=True, padx=10, pady=(10, 4))

        self.tweak_tab = ttk.Frame(notebook, padding=10)
        self.yt_tab = ttk.Frame(notebook, padding=10)

        notebook.add(self.tweak_tab, text="MP3 Mixer & Bulk Tagger")
        notebook.add(self.yt_tab, text="YouTube / Playlist Downloader (yt-dlp)")

        self._build_tweak_tab()
        self._build_yt_tab()

        # Shared activity log at bottom
        log_frame = ttk.LabelFrame(self, text="Activity Log", padding=6)
        log_frame.pack(fill=tk.BOTH, expand=False, padx=10, pady=(0, 10))
        self.log_box = scrolledtext.ScrolledText(log_frame, height=8, state=tk.DISABLED, wrap=tk.WORD)
        self.log_box.pack(fill=tk.BOTH, expand=True)

    def _build_tweak_tab(self) -> None:
        parent = self.tweak_tab

        # Mode & Source Selection
        src_frame = ttk.LabelFrame(parent, text="Source & Output (Single File or Bulk Folder)", padding=8)
        src_frame.pack(fill=tk.X, pady=(0, 8))

        self.mode_var = tk.StringVar(value="single")
        ttk.Radiobutton(src_frame, text="Single MP3 File", variable=self.mode_var, value="single").grid(row=0, column=0, sticky=tk.W)
        ttk.Radiobutton(src_frame, text="Bulk Folder (.mp3)", variable=self.mode_var, value="bulk").grid(row=0, column=1, sticky=tk.W)

        self.source_var = tk.StringVar()
        ttk.Label(src_frame, text="Input:").grid(row=1, column=0, sticky=tk.W, pady=4)
        ttk.Entry(src_frame, textvariable=self.source_var, width=62).grid(row=1, column=1, padx=4, pady=4)
        ttk.Button(src_frame, text="Pick File...", command=self._pick_mp3_file).grid(row=1, column=2, padx=2)
        ttk.Button(src_frame, text="Pick Folder...", command=self._pick_mp3_folder).grid(row=1, column=3, padx=2)

        self.out_dir_var = tk.StringVar(value="/home/goldy/mpmax/output")
        ttk.Label(src_frame, text="Output Folder:").grid(row=2, column=0, sticky=tk.W, pady=4)
        ttk.Entry(src_frame, textvariable=self.out_dir_var, width=62).grid(row=2, column=1, padx=4, pady=4)
        ttk.Button(src_frame, text="Browse...", command=self._pick_output_folder).grid(row=2, column=2, columnspan=2, padx=2)

        # Cover Art Section
        cov_frame = ttk.LabelFrame(parent, text="Cover Art & Resize", padding=8)
        cov_frame.pack(fill=tk.X, pady=(0, 8))

        self.cover_var = tk.StringVar()
        ttk.Label(cov_frame, text="New Art:").grid(row=0, column=0, sticky=tk.W)
        ttk.Entry(cov_frame, textvariable=self.cover_var, width=54).grid(row=0, column=1, padx=4)
        ttk.Button(cov_frame, text="Choose Image...", command=self._pick_cover_image).grid(row=0, column=2, padx=2)

        self.resize_existing_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(cov_frame, text="Resize existing art if no new image chosen", variable=self.resize_existing_var).grid(
            row=1, column=0, columnspan=2, sticky=tk.W, pady=4
        )

        self.cover_size_var = tk.StringVar(value="600")
        ttk.Label(cov_frame, text="Size (px):").grid(row=1, column=2, sticky=tk.E)
        ttk.Entry(cov_frame, textvariable=self.cover_size_var, width=8).grid(row=1, column=3, sticky=tk.W, padx=4)

        self.cover_fmt_var = tk.StringVar(value="JPEG")
        ttk.Combobox(cov_frame, textvariable=self.cover_fmt_var, values=["JPEG", "PNG"], width=7, state="readonly").grid(
            row=1, column=4, sticky=tk.W
        )

        # Mixer & Fine Tuner Section
        mix_frame = ttk.LabelFrame(parent, text="Mixer & Fine Tuner (Decode -> Filter -> Re-encode)", padding=8)
        mix_frame.pack(fill=tk.X, pady=(0, 8))

        self.bass_db = tk.DoubleVar(value=0.0)
        self.bass_hz = tk.DoubleVar(value=110.0)
        self.mid_db = tk.DoubleVar(value=0.0)
        self.mid_hz = tk.DoubleVar(value=1000.0)
        self.mid_q = tk.DoubleVar(value=1.0)
        self.treble_db = tk.DoubleVar(value=0.0)
        self.treble_hz = tk.DoubleVar(value=4500.0)
        self.gain_db = tk.DoubleVar(value=0.0)
        self.tempo_val = tk.DoubleVar(value=1.0)

        self._add_slider_row(mix_frame, 0, "Bass (dB)", self.bass_db, -12.0, 12.0, "Freq (Hz)", self.bass_hz, 40.0, 250.0)
        self._add_slider_row(mix_frame, 1, "Mid (dB)", self.mid_db, -12.0, 12.0, "Freq (Hz)", self.mid_hz, 250.0, 4000.0)
        self._add_slider_row(mix_frame, 2, "Treble (dB)", self.treble_db, -12.0, 12.0, "Freq (Hz)", self.treble_hz, 2000.0, 12000.0)
        self._add_slider_row(mix_frame, 3, "Gain (dB)", self.gain_db, -12.0, 12.0, "Tempo (x)", self.tempo_val, 0.5, 1.5)

        opt_row = ttk.Frame(mix_frame)
        opt_row.grid(row=4, column=0, columnspan=6, sticky=tk.W, pady=(6, 0))

        self.normalize_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(opt_row, text="Loudness Normalize (loudnorm)", variable=self.normalize_var).pack(side=tk.LEFT, padx=(0, 12))

        ttk.Label(opt_row, text="Mode:").pack(side=tk.LEFT)
        self.enc_mode_var = tk.StringVar(value="CBR")
        ttk.Combobox(opt_row, textvariable=self.enc_mode_var, values=["CBR", "VBR"], width=6, state="readonly").pack(side=tk.LEFT, padx=4)

        ttk.Label(opt_row, text="Bitrate:").pack(side=tk.LEFT, padx=(8, 0))
        self.bitrate_var = tk.StringVar(value="320k")
        ttk.Combobox(opt_row, textvariable=self.bitrate_var, values=["128k", "192k", "256k", "320k"], width=7, state="readonly").pack(
            side=tk.LEFT, padx=4
        )

        ttk.Label(opt_row, text="VBR q:").pack(side=tk.LEFT, padx=(8, 0))
        self.vbr_q_var = tk.StringVar(value="0")
        ttk.Combobox(opt_row, textvariable=self.vbr_q_var, values=["0", "1", "2", "4"], width=5, state="readonly").pack(side=tk.LEFT, padx=4)

        ttk.Button(opt_row, text="Reset Sliders", command=self._reset_sliders).pack(side=tk.LEFT, padx=14)
        ttk.Button(parent, text="Run Decode -> Mix -> Re-encode & Tag", command=self._start_tweak_job).pack(pady=4)

    def _add_slider_row(
        self,
        parent: ttk.LabelFrame,
        row: int,
        label_a: str,
        var_a: tk.DoubleVar,
        min_a: float,
        max_a: float,
        label_b: str,
        var_b: tk.DoubleVar,
        min_b: float,
        max_b: float,
    ) -> None:
        ttk.Label(parent, text=label_a).grid(row=row, column=0, sticky=tk.W)
        ttk.Scale(parent, from_=min_a, to=max_a, variable=var_a, orient=tk.HORIZONTAL, length=160).grid(row=row, column=1, padx=4)
        ttk.Label(parent, textvariable=var_a, width=6).grid(row=row, column=2)

        ttk.Label(parent, text=label_b).grid(row=row, column=3, sticky=tk.W, padx=(12, 0))
        ttk.Scale(parent, from_=min_b, to=max_b, variable=var_b, orient=tk.HORIZONTAL, length=160).grid(row=row, column=4, padx=4)
        ttk.Label(parent, textvariable=var_b, width=7).grid(row=row, column=5)

    def _reset_sliders(self) -> None:
        self.bass_db.set(0.0)
        self.bass_hz.set(110.0)
        self.mid_db.set(0.0)
        self.mid_hz.set(1000.0)
        self.treble_db.set(0.0)
        self.treble_hz.set(4500.0)
        self.gain_db.set(0.0)
        self.tempo_val.set(1.0)

    def _build_yt_tab(self) -> None:
        parent = self.yt_tab

        ttk.Label(parent, text="Enter YouTube Video/Playlist URL or Song Name (searches YouTube):").pack(anchor=tk.W)
        self.yt_input_var = tk.StringVar()
        ttk.Entry(parent, textvariable=self.yt_input_var, width=82).pack(fill=tk.X, pady=6)

        row1 = ttk.Frame(parent)
        row1.pack(fill=tk.X, pady=4)

        self.yt_type_var = tk.StringVar(value="auto")
        ttk.Radiobutton(row1, text="Auto (URL or Song Name)", variable=self.yt_type_var, value="auto").pack(side=tk.LEFT, padx=(0, 10))
        ttk.Radiobutton(row1, text="Playlist URL", variable=self.yt_type_var, value="playlist").pack(side=tk.LEFT, padx=(0, 10))
        ttk.Radiobutton(row1, text="Song Name Search", variable=self.yt_type_var, value="search").pack(side=tk.LEFT)

        row2 = ttk.Frame(parent)
        row2.pack(fill=tk.X, pady=4)

        ttk.Label(row2, text="Save To:").pack(side=tk.LEFT)
        self.yt_out_var = tk.StringVar(value="/home/goldy/mpmax/downloads")
        ttk.Entry(row2, textvariable=self.yt_out_var, width=54).pack(side=tk.LEFT, padx=6)
        ttk.Button(row2, text="Pick Folder...", command=self._pick_yt_folder).pack(side=tk.LEFT)

        ttk.Label(row2, text="MP3 Quality:").pack(side=tk.LEFT, padx=(10, 4))
        self.yt_bitrate_var = tk.StringVar(value="320")
        ttk.Combobox(row2, textvariable=self.yt_bitrate_var, values=["128", "192", "256", "320"], width=6, state="readonly").pack(
            side=tk.LEFT
        )

        ttk.Button(parent, text="Download MP3 with yt-dlp", command=self._start_yt_download).pack(pady=10)

    def _pick_mp3_file(self) -> None:
        path = filedialog.askopenfilename(title="Select MP3 File", filetypes=[("MP3 Audio", "*.mp3"), ("All Files", "*.*")])
        if path:
            self.mode_var.set("single")
            self.source_var.set(path)

    def _pick_mp3_folder(self) -> None:
        folder = filedialog.askdirectory(title="Select Folder Containing MP3 Files")
        if folder:
            self.mode_var.set("bulk")
            self.source_var.set(folder)

    def _pick_output_folder(self) -> None:
        folder = filedialog.askdirectory(title="Select Output Folder")
        if folder:
            self.out_dir_var.set(folder)

    def _pick_cover_image(self) -> None:
        img_path = filedialog.askopenfilename(
            title="Select Cover Artwork",
            filetypes=[("Images", "*.png *.jpg *.jpeg *.webp"), ("All Files", "*.*")],
        )
        if img_path:
            self.cover_var.set(img_path)

    def _pick_yt_folder(self) -> None:
        folder = filedialog.askdirectory(title="Select Download Folder")
        if folder:
            self.yt_out_var.set(folder)

    def _collect_mp3_targets(self) -> list[Path]:
        src = Path(self.source_var.get().strip()).expanduser()
        if not src.exists():
            raise FileNotFoundError(f"Source path does not exist: {src}")
        if self.mode_var.get() == "bulk":
            if not src.is_dir():
                raise NotADirectoryError(f"Expected a folder for bulk mode: {src}")
            files = sorted(src.glob("*.mp3"))
            if not files:
                raise FileNotFoundError(f"No .mp3 files found in {src}")
            return files
        if not src.is_file():
            raise FileNotFoundError(f"Expected an .mp3 file: {src}")
        return [src]

    def _start_tweak_job(self) -> None:
        try:
            targets = self._collect_mp3_targets()
            cover_size = int(self.cover_size_var.get().strip())
            if cover_size < 64 or cover_size > 4000:
                raise ValueError("Cover size must be between 64 and 4000 pixels.")
        except Exception as exc:
            messagebox.showerror("Input Error", str(exc))
            return

        out_dir = Path(self.out_dir_var.get().strip() or "/home/goldy/mpmax/output").expanduser()
        cover_path_str = self.cover_var.get().strip()
        new_cover_path = Path(cover_path_str).expanduser() if cover_path_str else None

        params = {
            "targets": targets,
            "out_dir": out_dir,
            "new_cover_path": new_cover_path,
            "resize_existing": self.resize_existing_var.get(),
            "cover_size": cover_size,
            "cover_fmt": self.cover_fmt_var.get(),
            "bass_db": round(self.bass_db.get(), 2),
            "bass_hz": round(self.bass_hz.get(), 1),
            "mid_db": round(self.mid_db.get(), 2),
            "mid_hz": round(self.mid_hz.get(), 1),
            "mid_q": round(self.mid_q.get(), 2),
            "treble_db": round(self.treble_db.get(), 2),
            "treble_hz": round(self.treble_hz.get(), 1),
            "gain_db": round(self.gain_db.get(), 2),
            "tempo": round(self.tempo_val.get(), 3),
            "normalize": self.normalize_var.get(),
            "enc_mode": self.enc_mode_var.get(),
            "bitrate": self.bitrate_var.get(),
            "vbr_q": self.vbr_q_var.get(),
        }

        threading.Thread(target=self._run_tweak_worker, args=(params,), daemon=True).start()

    def _run_tweak_worker(self, p: dict) -> None:
        try:
            prepared_new_cover: tuple[bytes, str] | None = None
            if p["new_cover_path"] is not None:
                prepared_new_cover = prepare_cover_bytes(p["new_cover_path"], p["cover_size"], p["cover_fmt"])

            total = len(p["targets"])
            for idx, mp3_file in enumerate(p["targets"], start=1):
                self.log(f"[{idx}/{total}] Decoding & mixing: {mp3_file.name}")
                out_file = p["out_dir"] / f"{mp3_file.stem}_mpmax.mp3"

                decode_and_reencode_mp3(
                    input_mp3=mp3_file,
                    output_mp3=out_file,
                    bass_db=p["bass_db"],
                    bass_freq=p["bass_hz"],
                    mid_db=p["mid_db"],
                    mid_freq=p["mid_hz"],
                    mid_q=p["mid_q"],
                    treble_db=p["treble_db"],
                    treble_freq=p["treble_hz"],
                    gain_db=p["gain_db"],
                    tempo=p["tempo"],
                    normalize=p["normalize"],
                    encoding_mode=p["enc_mode"],
                    bitrate=p["bitrate"],
                    vbr_q=p["vbr_q"],
                )

                cover_to_write: tuple[bytes, str] | None = prepared_new_cover
                if cover_to_write is None:
                    existing = read_existing_cover(mp3_file)
                    if existing is not None:
                        if p["resize_existing"]:
                            cover_to_write = resize_cover_bytes(existing[0], p["cover_size"], p["cover_fmt"])
                        else:
                            cover_to_write = existing

                if cover_to_write is not None:
                    write_cover_to_mp3(out_file, cover_to_write[0], cover_to_write[1])

                self.log(f"Saved -> {out_file}")

            self.log("Completed MP3 processing job.")
        except Exception as exc:
            self.log(f"ERROR: {exc}")

    def _start_yt_download(self) -> None:
        query_or_url = self.yt_input_var.get().strip()
        if not query_or_url:
            messagebox.showwarning("Missing Input", "Enter a song name, video URL, or playlist URL.")
            return

        out_dir = Path(self.yt_out_var.get().strip() or "/home/goldy/mpmax/downloads").expanduser()
        mode = self.yt_type_var.get()
        quality = self.yt_bitrate_var.get()

        threading.Thread(target=self._run_yt_worker, args=(query_or_url, out_dir, mode, quality), daemon=True).start()

    def _run_yt_worker(self, target: str, out_dir: Path, mode: str, quality: str) -> None:
        try:
            ensure_ffmpeg()
            out_dir.mkdir(parents=True, exist_ok=True)

            if mode == "search" or (mode == "auto" and not target.startswith(("http://", "https://"))):
                yt_target = f"ytsearch1:{target}"
                noplaylist = True
            elif mode == "playlist":
                yt_target = target
                noplaylist = False
            else:
                yt_target = target
                noplaylist = True

            self.log(f"Starting yt-dlp download: {yt_target}")

            def progress_hook(d: dict) -> None:
                if d.get("status") == "finished":
                    self.log(f"Downloaded stream: {Path(d.get('filename', '')).name}")

            ydl_opts = {
                "format": "bestaudio/best",
                "noplaylist": noplaylist,
                "outtmpl": str(out_dir / "%(title)s.%(ext)s"),
                "progress_hooks": [progress_hook],
                "quiet": True,
                "no_warnings": True,
                "postprocessors": [
                    {
                        "key": "FFmpegExtractAudio",
                        "preferredcodec": "mp3",
                        "preferredquality": quality,
                    }
                ],
            }

            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                ydl.download([yt_target])

            self.log(f"yt-dlp finished. Saved MP3s to: {out_dir}")
        except Exception as exc:
            self.log(f"yt-dlp ERROR: {exc}")


if __name__ == "__main__":
    app = MPMaxApp()
    app.mainloop()
