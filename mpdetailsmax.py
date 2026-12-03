import json
import re
import threading
import tkinter as tk
import urllib.parse
import urllib.request
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, ttk

from mutagen.id3 import ID3, TALB, TDRC, TIT2, TPE1, error
from mutagen.mp3 import MP3

USER_AGENT = "MPDetailsMax/1.0 (https://example.local/mpmax)"
MB_SEARCH_URL = "https://musicbrainz.org/ws/2/recording/"


def clean_song_query(mp3_path: Path) -> str:
    audio = MP3(str(mp3_path), ID3=ID3)
    if audio.tags and audio.tags.get("TIT2"):
        title = str(audio.tags.get("TIT2")).strip()
        artist = str(audio.tags.get("TPE1")).strip() if audio.tags.get("TPE1") else ""
        return f"{title} {artist}".strip()

    name = re.sub(r"[_]+", " ", mp3_path.stem)
    name = re.sub(r"\s*[\(\[\{].*?[\)\]\}]\s*", " ", name)
    return re.sub(r"\s+", " ", name).strip()


def lookup_song_online(query: str, limit: int = 8) -> list[dict[str, str]]:
    params = urllib.parse.urlencode({
        "query": query,
        "fmt": "json",
        "limit": str(limit),
    })
    req = urllib.request.Request(
        f"{MB_SEARCH_URL}?{params}",
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        payload = json.loads(resp.read().decode("utf-8"))

    matches: list[dict[str, str]] = []
    for rec in payload.get("recordings", []):
        title = rec.get("title") or ""
        credits = rec.get("artist-credit") or []
        artist = "".join(
            (part.get("name") or part.get("artist", {}).get("name") or "") + (part.get("joinphrase") or "")
            for part in credits
        ).strip()

        releases = rec.get("releases") or []
        album = releases[0].get("title") or "" if releases else ""
        date_str = releases[0].get("date") or "" if releases else ""
        year = date_str[:4] if len(date_str) >= 4 else date_str

        matches.append({
            "title": title,
            "artist": artist,
            "album": album,
            "year": year,
        })
    return matches


def embed_details_into_mp3(mp3_path: Path, title: str, artist: str, album: str, year: str) -> None:
    audio = MP3(str(mp3_path), ID3=ID3)
    try:
        audio.add_tags()
    except error:
        pass

    if title.strip():
        audio.tags.delall("TIT2")
        audio.tags.add(TIT2(encoding=3, text=[title.strip()]))
    if artist.strip():
        audio.tags.delall("TPE1")
        audio.tags.add(TPE1(encoding=3, text=[artist.strip()]))
    if album.strip():
        audio.tags.delall("TALB")
        audio.tags.add(TALB(encoding=3, text=[album.strip()]))
    if year.strip():
        audio.tags.delall("TDRC")
        audio.tags.add(TDRC(encoding=3, text=[year.strip()]))

    audio.save(v2_version=3)


class MPDetailsMaxApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("MPDetailsMax — Online MP3 Metadata Lookup & Tagger")
        self.geometry("780x620")
        self.minsize(680, 540)

        self.results: list[dict[str, str]] = []
        self._build_ui()

    def _log(self, msg: str) -> None:
        self.log_box.configure(state=tk.NORMAL)
        self.log_box.insert(tk.END, msg + "\n")
        self.log_box.see(tk.END)
        self.log_box.configure(state=tk.DISABLED)

    def _build_ui(self) -> None:
        pad = {"padx": 10, "pady": 6}

        # File & Search frame
        top_frame = ttk.LabelFrame(self, text="MP3 File & Online Search", padding=8)
        top_frame.pack(fill=tk.X, **pad)

        self.mp3_var = tk.StringVar()
        ttk.Label(top_frame, text="MP3 File:").grid(row=0, column=0, sticky=tk.W, pady=3)
        ttk.Entry(top_frame, textvariable=self.mp3_var, width=62).grid(row=0, column=1, padx=4, pady=3)
        ttk.Button(top_frame, text="Pick MP3...", command=self._pick_mp3).grid(row=0, column=2, padx=2, pady=3)

        self.query_var = tk.StringVar()
        ttk.Label(top_frame, text="Song / Artist:").grid(row=1, column=0, sticky=tk.W, pady=3)
        q_entry = ttk.Entry(top_frame, textvariable=self.query_var, width=62)
        q_entry.grid(row=1, column=1, padx=4, pady=3)
        q_entry.bind("<Return>", lambda _e: self._start_search())
        self.search_btn = ttk.Button(top_frame, text="Search Online", command=self._start_search)
        self.search_btn.grid(row=1, column=2, padx=2, pady=3)

        # Matches list
        list_frame = ttk.LabelFrame(self, text="Online Matches (Click One to Load)", padding=8)
        list_frame.pack(fill=tk.BOTH, expand=True, **pad)

        cols = ("title", "artist", "album", "year")
        self.tree = ttk.Treeview(list_frame, columns=cols, show="headings", height=6)
        self.tree.heading("title", text="Title")
        self.tree.heading("artist", text="Artist")
        self.tree.heading("album", text="Album")
        self.tree.heading("year", text="Year")

        self.tree.column("title", width=210)
        self.tree.column("artist", width=180)
        self.tree.column("album", width=230)
        self.tree.column("year", width=70, anchor=tk.CENTER)

        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.tree.bind("<<TreeviewSelect>>", self._on_row_select)

        sb = ttk.Scrollbar(list_frame, orient=tk.VERTICAL, command=self.tree.yview)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree.configure(yscrollcommand=sb.set)

        # Details confirmation frame
        form_frame = ttk.LabelFrame(self, text="Confirm & Embed Details", padding=8)
        form_frame.pack(fill=tk.X, **pad)

        self.title_var = tk.StringVar()
        self.artist_var = tk.StringVar()
        self.album_var = tk.StringVar()
        self.year_var = tk.StringVar()

        ttk.Label(form_frame, text="Title:").grid(row=0, column=0, sticky=tk.W, pady=3)
        ttk.Entry(form_frame, textvariable=self.title_var, width=34).grid(row=0, column=1, padx=4, pady=3)

        ttk.Label(form_frame, text="Artist:").grid(row=0, column=2, sticky=tk.W, padx=(10, 0), pady=3)
        ttk.Entry(form_frame, textvariable=self.artist_var, width=34).grid(row=0, column=3, padx=4, pady=3)

        ttk.Label(form_frame, text="Album:").grid(row=1, column=0, sticky=tk.W, pady=3)
        ttk.Entry(form_frame, textvariable=self.album_var, width=34).grid(row=1, column=1, padx=4, pady=3)

        ttk.Label(form_frame, text="Year:").grid(row=1, column=2, sticky=tk.W, padx=(10, 0), pady=3)
        ttk.Entry(form_frame, textvariable=self.year_var, width=14).grid(row=1, column=3, sticky=tk.W, padx=4, pady=3)

        ttk.Button(form_frame, text="Confirm & Add to MP3", command=self._confirm_embed).grid(
            row=2, column=3, sticky=tk.E, pady=(6, 0)
        )

        # Activity log (same style as mpmax)
        log_frame = ttk.LabelFrame(self, text="Activity Log", padding=6)
        log_frame.pack(fill=tk.BOTH, expand=False, padx=10, pady=(0, 10))
        self.log_box = scrolledtext.ScrolledText(log_frame, height=6, state=tk.DISABLED, wrap=tk.WORD)
        self.log_box.pack(fill=tk.BOTH, expand=True)

    def _pick_mp3(self) -> None:
        chosen = filedialog.askopenfilename(
            title="Select MP3 File",
            filetypes=[("MP3 Files", "*.mp3"), ("All Files", "*.*")],
        )
        if not chosen:
            return
        p = Path(chosen)
        self.mp3_var.set(str(p))
        self.query_var.set(clean_song_query(p))
        self._log(f"Selected: {p.name}")

    def _start_search(self) -> None:
        query = self.query_var.get().strip()
        if not query:
            messagebox.showwarning("Missing Query", "Type a song name or artist to search online.")
            return

        self.search_btn.configure(state=tk.DISABLED)
        self._log(f"Searching online for: {query}")
        threading.Thread(target=self._search_worker, args=(query,), daemon=True).start()

    def _search_worker(self, query: str) -> None:
        try:
            items = lookup_song_online(query)
            self.after(0, lambda: self._show_results(items))
        except Exception as exc:
            self.after(0, lambda err=str(exc): self._show_error(err))

    def _show_results(self, items: list[dict[str, str]]) -> None:
        self.search_btn.configure(state=tk.NORMAL)
        self.results = items
        for iid in self.tree.get_children():
            self.tree.delete(iid)

        for idx, row in enumerate(items):
            self.tree.insert("", tk.END, iid=str(idx), values=(row["title"], row["artist"], row["album"], row["year"]))

        if items:
            self.tree.selection_set("0")
            self._load_row(0)
            self._log(f"Found {len(items)} matches. Confirm details below.")
        else:
            self._log("No matches found.")

    def _show_error(self, err: str) -> None:
        self.search_btn.configure(state=tk.NORMAL)
        self._log(f"Search error: {err}")
        messagebox.showerror("Lookup Failed", err)

    def _on_row_select(self, _event: object) -> None:
        sel = self.tree.selection()
        if sel:
            self._load_row(int(sel[0]))

    def _load_row(self, idx: int) -> None:
        if 0 <= idx < len(self.results):
            item = self.results[idx]
            self.title_var.set(item["title"])
            self.artist_var.set(item["artist"])
            self.album_var.set(item["album"])
            self.year_var.set(item["year"])

    def _confirm_embed(self) -> None:
        mp3_text = self.mp3_var.get().strip()
        if not mp3_text:
            messagebox.showwarning("No MP3", "Pick an MP3 file first.")
            return

        mp3_path = Path(mp3_text).expanduser()
        if not mp3_path.is_file():
            messagebox.showerror("Missing File", f"File not found:\n{mp3_path}")
            return

        title = self.title_var.get().strip()
        artist = self.artist_var.get().strip()
        album = self.album_var.get().strip()
        year = self.year_var.get().strip()

        confirmed = messagebox.askyesno(
            "Confirm Details",
            f"Add these details to {mp3_path.name}?\n\n"
            f"Title:  {title or '-'}\n"
            f"Artist: {artist or '-'}\n"
            f"Album:  {album or '-'}\n"
            f"Year:   {year or '-'}",
        )
        if not confirmed:
            self._log("Cancelled embedding.")
            return

        try:
            embed_details_into_mp3(mp3_path, title, artist, album, year)
            self._log(f"Embedded details into {mp3_path.name}")
            messagebox.showinfo("Saved", f"Updated metadata for {mp3_path.name}")
        except Exception as exc:
            self._log(f"Write error: {exc}")
            messagebox.showerror("Error", str(exc))


if __name__ == "__main__":
    app = MPDetailsMaxApp()
    app.mainloop()
