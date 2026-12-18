import time
from typing import Any, Literal, Optional

from rich.console import Console
from rich.live import Live
from rich.table import Table
from rich.text import Text

BarMode = Literal["download", "merge", "subtitle"]


def _is_subtitle_track(track_type: str) -> bool:
    normalized = track_type.strip().lower()
    return normalized == "subtitle" or normalized.endswith(" subtitle") or normalized.endswith("_subtitle")


class MultiTrackProgressManager:
    _instance: Optional["MultiTrackProgressManager"] = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        if self._initialized:
            return
        self.console = Console()
        self.progress_bars: dict[str, ProgressBar] = {}
        self.live: Live | None = None
        self._last_render_ts: float = 0.0
        self._min_render_interval: float = 0.05
        self._initialized = True

    def create_progress_bar(self, track_type: str, total: int, video_duration: str) -> "ProgressBar":
        progress_bar = ProgressBar(total=total, video_duration=video_duration, prefix=track_type, manager=self)
        self.progress_bars[track_type] = progress_bar
        return progress_bar

    def create_merge_progress_bar(
        self,
        track_type: str,
        total_bytes: int,
        video_duration: str = "",
    ) -> Optional["ProgressBar"]:
        """為非字幕軌道建立獨立的 merge 進度條，不覆蓋既有下載列"""
        if _is_subtitle_track(track_type):
            return None

        merge_key = f"{track_type.strip()} merging"
        progress_bar = ProgressBar(
            total=max(1, total_bytes),
            video_duration=video_duration,
            prefix=merge_key,
            manager=self,
        )
        progress_bar.mode = "merge"
        progress_bar.total_size_mb = total_bytes / (1024 * 1024)
        progress_bar.downloaded_mb = 0.0
        self.progress_bars[merge_key] = progress_bar
        self.update(force=True)
        return progress_bar

    def create_subtitle_progress_bar(
        self,
        track_language: str,
        total: int,
        video_duration: str = "",
        auto_start: bool = True,
    ) -> "ProgressBar":
        """建立字幕進度條；若 Live 尚未啟動且 auto_start=True 則自動啟動以確保顯示"""
        sub_key = f"{track_language.strip()} subtitle"
        progress_bar = ProgressBar(
            total=max(1, total),
            video_duration=video_duration,
            prefix=sub_key,
            manager=self,
        )
        progress_bar.mode = "subtitle"
        self.progress_bars[sub_key] = progress_bar
        if auto_start and self.live is None:
            self.start()
        else:
            self.update(force=True)
        return progress_bar

    def _generate_table(self) -> Table:
        table = Table(show_header=False, show_edge=False, pad_edge=False, box=None, padding=(0, 0))
        table.add_column("Label", width=ProgressBar.LABEL_WIDTH + 3, no_wrap=True)
        table.add_column("Bar", width=ProgressBar.BAR_WIDTH, no_wrap=True)
        table.add_column("Count", width=ProgressBar.COUNT_WIDTH, justify="right", no_wrap=True)
        table.add_column("Sep1", width=3, no_wrap=True)
        table.add_column("Pct", width=4, justify="right", no_wrap=True)
        table.add_column("Sep2", width=3, no_wrap=True)
        table.add_column("Dur", width=ProgressBar.DUR_WIDTH, no_wrap=True)
        table.add_column("Sep3", width=3, no_wrap=True)
        table.add_column("Time", no_wrap=True)

        for pb in self.progress_bars.values():
            table.add_row(*pb._generate_row_cells())

        return table

    def start(self):
        if self.live is None:
            self.live = Live(
                self._generate_table(),
                console=self.console,
                refresh_per_second=10,
                transient=False,
            )
            self.live.start()

    def update(self, force: bool = False):
        if not self.live:
            return
        now = time.monotonic()
        if not force and (now - self._last_render_ts) < self._min_render_interval:
            return
        self._last_render_ts = now
        self.live.update(self._generate_table())

    def reset(self) -> None:
        """清空所有進度條並重設渲染計時器，供下一支影片或重試使用"""
        self.remove_all_progress_bars()
        self._last_render_ts = 0.0

    def stop(self):
        if self.live:
            self.update(force=True)
            self.live.stop()
            self.live = None
        self.progress_bars.clear()

    def remove_all_progress_bars(self):
        """移除所有進度條"""
        for pb in list(self.progress_bars.values()):
            unlink_fn = getattr(pb, "unlink", None)
            if callable(unlink_fn):
                unlink_fn()
        self.progress_bars.clear()
        self.update(force=True)


class ProgressBar:
    MERGE_KEYWORDS: tuple[str, ...] = ("merging", "merge", "mux")
    LABEL_WIDTH: int = 18
    BAR_WIDTH: int = 28
    COUNT_WIDTH: int = 16
    DUR_WIDTH: int = 14
    DOT_SEP: str = " · "

    def __init__(
        self,
        total: int,
        video_duration: str,
        prefix: str = "",
        length: int = 80,
        manager: MultiTrackProgressManager | None = None,
    ):
        self.total = max(0, total)
        self.prefix = prefix
        self.length = length
        self.current = 0
        self.manager = manager

        self.console = Console() if manager is None else manager.console

        self.speed_mbps: float = 0.0
        self.downloaded_mb: float = 0.0
        self.eta_seconds: float = 0.0
        self.start_time: float = time.time()

        self.fps: float = 0.0
        self.codec: str = ""
        self.ping_ms: float = 0.0
        self.total_size_mb: float = 0.0
        self.duration_seconds: str = video_duration

        self.mode: BarMode | None = None

    @property
    def _percent(self) -> float:
        if self.total <= 0:
            return 0.0
        return max(0.0, min(1.0, self.current / self.total))

    def _resolve_mode(self) -> BarMode:
        if self.mode is not None:
            return self.mode
        prefix_lower = self.prefix.lower().strip()
        if any(k in prefix_lower for k in self.MERGE_KEYWORDS):
            return "merge"
        if prefix_lower.endswith("subtitle"):
            return "subtitle"
        return "download"

    def _build_bar(self, percent: float, width: int | None = None) -> Text:
        bar_width = width or self.BAR_WIDTH
        filled = max(0, min(bar_width, int(round(percent * bar_width))))
        bar = Text()
        if filled > 0:
            bar.append("━" * filled, style="#729C1F")
        if filled < bar_width:
            bar.append("─" * (bar_width - filled), style="bright_black")
        return bar

    def _format_elapsed_hms(self) -> str:
        elapsed = max(0, int(time.time() - self.start_time))
        hours = elapsed // 3600
        minutes = (elapsed % 3600) // 60
        secs = elapsed % 60
        return f"{hours}:{minutes:02d}:{secs:02d}"

    def _generate_row_cells(self) -> tuple[Text, Text, Text, Text, Text, Text, Text, Text, Text]:
        percent = self._percent
        mode = self._resolve_mode()

        label = self.prefix[: self.LABEL_WIDTH]
        label_cell = Text(f"  {label:<{self.LABEL_WIDTH}} ", style="cyan")
        bar_cell = self._build_bar(percent)

        if mode == "merge":
            total_mb = self.total_size_mb if self.total_size_mb > 0 else self.downloaded_mb
            current_mb = self.downloaded_mb if self.downloaded_mb > 0 else total_mb * percent
            count_text = f"{current_mb:5.1f}/{total_mb:5.1f} MB"
            count_cell = Text(count_text.rjust(self.COUNT_WIDTH), style="yellow")
        else:
            width = max(len(str(self.total)), 1)
            count_text = f"{self.current:>{width}}/{self.total:>{width}}"
            seg_style = "gold1" if mode == "subtitle" else "yellow"
            count_cell = Text(count_text.rjust(self.COUNT_WIDTH), style=seg_style)

        sep1 = Text(self.DOT_SEP, style="bright_black")
        pct_style = "#729C1F" if percent >= 1.0 else "magenta"
        pct_cell = Text(f"{percent * 100:3.0f}%", style=pct_style)

        sep2 = Text(self.DOT_SEP, style="bright_black")
        dur_text = (self.duration_seconds or "")[: self.DUR_WIDTH].ljust(self.DUR_WIDTH)
        dur_cell = Text(dur_text, style="purple")

        sep3 = Text(self.DOT_SEP, style="bright_black")
        time_cell = Text()
        if percent < 1.0 and mode == "download":
            parts: list[str] = []
            if self.speed_mbps > 0:
                parts.append(f"{self.speed_mbps:.2f}MB/s")
            if self.eta_seconds > 0:
                parts.append(f"ETA {self._format_time(self.eta_seconds)}")
            time_cell.append(" ".join(parts) if parts else self._format_elapsed_hms(), style="green")
        else:
            time_cell.append(self._format_elapsed_hms(), style="dark_sea_green3")

        extra_info: list[tuple[str, str]] = []
        if self.codec:
            extra_info.append((self.codec, "cyan"))
        if self.fps > 0:
            extra_info.append((f"{self.fps:.1f}fps", "yellow"))
        if self.ping_ms > 0:
            extra_info.append((f"{self.ping_ms:.0f}ms", "red"))

        if extra_info:
            time_cell.append(self.DOT_SEP, style="bright_black")
            for i, (info_text, style) in enumerate(extra_info):
                if i > 0:
                    time_cell.append(" ")
                time_cell.append(info_text, style=style)

        return (label_cell, bar_cell, count_cell, sep1, pct_cell, sep2, dur_cell, sep3, time_cell)

    def _generate_rich_text(self) -> Text:
        cells = self._generate_row_cells()
        out = Text()
        for cell in cells:
            out.append_text(cell)
        return out

    def update(self, progress: int | None = None, download_progress: Any | None = None):
        if download_progress is not None:
            self.current = max(0, int(getattr(download_progress, "completed_segments", self.current)))
            self.speed_mbps = float(getattr(download_progress, "speed_mbps", self.speed_mbps))
            current_bytes = float(getattr(download_progress, "current_bytes", 0.0))
            self.downloaded_mb = current_bytes / 1024 / 1024
            self.eta_seconds = float(getattr(download_progress, "eta_seconds", self.eta_seconds))

            fps = getattr(download_progress, "fps", None)
            if fps is not None:
                self.fps = float(fps)
            codec = getattr(download_progress, "codec", None)
            if codec is not None:
                self.codec = str(codec)
            ping_ms = getattr(download_progress, "ping_ms", None)
            if ping_ms is not None:
                self.ping_ms = float(ping_ms)
            total_size_mb = getattr(download_progress, "total_size_mb", None)
            if total_size_mb is not None:
                self.total_size_mb = float(total_size_mb)

        elif progress is not None:
            self.current = max(0, progress)
        else:
            self.current += 1

        if self.manager:
            is_done = self.total > 0 and self.current >= self.total
            self.manager.update(force=is_done)

    def _format_time(self, seconds: float) -> str:
        """格式化時間顯示"""
        if seconds <= 0 or seconds > 86400:
            return "--:--"

        hours = int(seconds // 3600)
        minutes = int((seconds % 3600) // 60)
        secs = int(seconds % 60)

        if hours > 0:
            return f"{hours}h{minutes:02d}m"
        elif minutes > 0:
            return f"{minutes}m{secs:02d}s"
        else:
            return f"{secs}s"
