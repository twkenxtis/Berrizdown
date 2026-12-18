from rich import box
from rich.console import Console
from rich.table import Table
from rich.text import Text

from berrizdown.static.PlaybackInfo import PlaybackInfo


def print_title(
    public_info: PlaybackInfo,
    playback_info: PlaybackInfo,
    key_handler: object | None = None,
    drm_key: str | None = None,
):
    rainbow = ["red", "dark_orange", "yellow", "green", "cyan", "blue", "magenta"]

    table = Table(show_header=False, show_lines=False, box=box.ROUNDED, border_style="bright_blue")
    table.add_column("Label", style="cyan", no_wrap=True)
    table.add_column("Value", style="white", overflow="fold")

    title_text = Text(str(public_info.title), style="yellow")
    media_id_text = Text(str(public_info.media_id), style="magenta")

    minutes = playback_info.duration // 60
    seconds = playback_info.duration % 60
    duration_text = Text()
    duration_text.append(f"{minutes}", style="green")
    duration_text.append(" min ", style="cyan")
    duration_text.append(f"{seconds}", style="green")
    duration_text.append(" second", style="yellow")

    drm_text = Text("DRM", style="red") if playback_info.is_drm else Text("")

    summary_text = Text()
    summary_text.append(str(public_info.title), style=rainbow[0])
    summary_text.append("  |  ", style="bright_black")
    summary_text.append("MediaType: ", style=rainbow[1])
    summary_text.append(str(public_info.media_type), style=rainbow[2])
    summary_text.append("  |  ", style="bright_black")
    summary_text.append("Fanclub Only: ", style=rainbow[3])
    summary_text.append(str(public_info.is_fanclub_only), style=rainbow[4])
    summary_text.append("  |  ", style="bright_black")
    summary_text.append("Community ID: ", style=rainbow[5])
    summary_text.append(str(public_info.community_id), style=rainbow[6])

    meta_text = Text()
    meta_text.append(str(public_info.published_at), style=rainbow[2])
    meta_text.append("  |  ", style="bright_black")
    meta_text.append("Duration: ", style=rainbow[3])
    meta_text.append_text(duration_text)
    meta_text.append("  |  ", style="bright_black")
    meta_text.append("Orientation: ", style=rainbow[4])
    meta_text.append(str(playback_info.orientation), style=rainbow[5])
    if playback_info.is_drm:
        meta_text.append("  |  ", style="bright_black")
        meta_text.append_text(drm_text)

    row_index = 0

    def add_rainbow_row(label: str, value: Text | str):
        nonlocal row_index
        color = rainbow[row_index % len(rainbow)]
        row_index += 1
        value_text = value if isinstance(value, Text) else Text(str(value), style=color)
        table.add_row(Text(label, style=color), value_text)

    add_rainbow_row("Overview", summary_text)
    add_rainbow_row("Meta", meta_text)
    add_rainbow_row("Media ID", media_id_text)
    add_rainbow_row("Thumbnail URL", str(public_info.thumbnail_url))
    if public_info.categories:
        add_rainbow_row("Category", str(public_info.categories[0]["name"]))

    # Artists
    for i, artist in enumerate(public_info.artists):
        prefix = f"Artist {i + 1}"
        artist_summary = Text()
        artist_summary.append(str(artist["name"]), style=rainbow[(i + 1) % len(rainbow)])
        artist_summary.append(f" (ID: {artist['id']})", style="bright_black")
        add_rainbow_row(prefix, artist_summary)
        add_rainbow_row(f"{prefix} Image", str(artist["image_url"]))

    def add_pssh_row(label: str, values: list[str] | None, color: str):
        if values:
            joined = " ".join(values)
            add_rainbow_row(f"{label} PSSH", Text(joined, style=color))

    if key_handler:
        add_pssh_row("Widevine", getattr(key_handler, "wv_pssh", None), "bright_green")
        add_pssh_row("PlayReady", getattr(key_handler, "msprpro", None), "bright_magenta")

    if getattr(playback_info, "dash_playback_url", None):
        add_rainbow_row(
            "MPD (DASH)",
            Text(str(playback_info.dash_playback_url), style="bright_cyan"),
        )
    if getattr(playback_info, "hls_playback_url", None):
        add_rainbow_row("HLS (m3u8)", Text(str(playback_info.hls_playback_url), style="bright_cyan"))
    if drm_key is not None:
        for key in drm_key:
            add_rainbow_row("Content Key", Text(key, style="bright_red"))

    console = Console()
    console.print(table)
