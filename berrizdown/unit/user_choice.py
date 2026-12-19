import re
import sys
from dataclasses import dataclass
from datetime import datetime
from typing import Any, TypedDict
from zoneinfo import ZoneInfo

from InquirerPy import get_style, inquirer
from InquirerPy.base.control import Choice
from InquirerPy.separator import Separator
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.rule import Rule
from rich.table import Table
from rich.text import Text

from berrizdown.static.color import Color
from berrizdown.static.parameter import paramstore
from berrizdown.unit.community.community import custom_dict, get_community
from berrizdown.unit.handle.handle_log import setup_logging

logger = setup_logging("user_choice", "fresh_chartreuse")


class SelectedMedia(TypedDict):
    vods: list[dict[str, Any]]
    photos: list[dict[str, Any]]
    lives: list[dict[str, Any]]
    post: list[dict[str, Any]]
    notice: list[dict[str, Any]]
    cmt: list[dict[str, Any]]


@dataclass(frozen=True)
class CategorySpec:
    key: str          # 內部類型鍵 (vod, photo, ...)
    output_key: str   # SelectedMedia 鍵 (vods, photos, ...)
    attr: str         # InquirerPySelector 屬性名稱
    media_attr: str   # media 物件屬性名稱
    quick_cmd: str    # 快捷全選指令
    label: str        # 顯示標籤
    color: str        # Rich 配色


CATEGORY_SPECS: tuple[CategorySpec, ...] = (
    CategorySpec("vod", "vods", "vod_items", "filter_vod_list", "vall", "VOD", "cyan"),
    CategorySpec("photo", "photos", "photo_items", "filter_photo_list", "pall", "PHOTO", "green"),
    CategorySpec("live", "lives", "live_items", "filter_live_list", "lall", "LIVE", "magenta"),
    CategorySpec("post", "post", "post_items", "filter_post_list", "ball", "POST", "yellow"),
    CategorySpec("notice", "notice", "notice_list", "filter_notice_list", "nall", "NOTICE", "blue"),
    CategorySpec("cmt", "cmt", "cmt_list", "filter_cmt_list", "call", "CMT", "bright_black"),
)
SPEC_BY_KEY: dict[str, CategorySpec] = {spec.key: spec for spec in CATEGORY_SPECS}
SPEC_BY_CMD: dict[str, CategorySpec] = {spec.quick_cmd: spec for spec in CATEGORY_SPECS}


@dataclass(frozen=True)
class Entry:
    category: str
    index: int
    raw: dict[str, Any]
    published_at: str


INQUIRER_STYLE = get_style(
    {
        "questionmark": "#729C1F bold",
        "answermark": "#729C1F bold",
        "answer": "#89B4FA bold",
        "input": "#CDD6F4",
        "question": "#CDD6F4 bold",
        "answered_question": "#A6ADC8",
        "instruction": "#6C7086",
        "long_instruction": "#6C7086",
        "pointer": "#729C1F bold",
        "checkbox": "#729C1F",
        "separator": "#45475A",
        "skipped": "#6C7086",
        "validator": "#F38BA8",
        "marker": "#729C1F bold",
        "fuzzy_prompt": "#729C1F bold",
        "fuzzy_info": "#6C7086",
        "fuzzy_border": "#45475A",
        "fuzzy_match": "#F9E2AF bold",
    },
    style_override=False,
)


class InquirerPySelector:
    ATTRS = [spec.attr for spec in CATEGORY_SPECS]
    KST_TZ = ZoneInfo("Asia/Seoul")

    def __init__(self, media: Any) -> None:
        self.vod_items: list[dict[str, Any]] = list(getattr(media, "filter_vod_list", None) or [])
        self.photo_items: list[dict[str, Any]] = list(getattr(media, "filter_photo_list", None) or [])
        self.live_items: list[dict[str, Any]] = list(getattr(media, "filter_live_list", None) or [])
        self.post_items: list[dict[str, Any]] = list(getattr(media, "filter_post_list", None) or [])
        self.notice_list: list[dict[str, Any]] = list(getattr(media, "filter_notice_list", None) or [])
        self.cmt_list: list[dict[str, Any]] = list(getattr(media, "filter_cmt_list", None) or [])
        self._community_cache: dict[Any, str] = {}
        self.console = Console()

    # ---------- Filter & Prepare ----------

    def _compile_title_regex(self) -> re.Pattern[str] | None:
        raw_value: str | None = paramstore.get("retitle")
        if not raw_value:
            return None

        cleaned = raw_value.strip()
        if cleaned.startswith("r") and len(cleaned) > 1 and cleaned[1] in ("'", '"'):
            cleaned = cleaned[1:]
        if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ("'", '"'):
            cleaned = cleaned[1:-1]

        try:
            return re.compile(cleaned, re.IGNORECASE | re.MULTILINE | re.DOTALL)
        except re.error as exc:
            logger.error(f"Invalid retitle regex {raw_value!r}: {exc}")
            return None

    def filter_all_by_regex(self) -> None:
        pattern = self._compile_title_regex()
        if pattern is None:
            return
        for spec in CATEGORY_SPECS:
            items: list[dict[str, Any]] = getattr(self, spec.attr)
            filtered = [item for item in items if pattern.search(item.get("title") or "")]
            setattr(self, spec.attr, filtered)

    def _build_entries(self) -> list[Entry]:
        entries: list[Entry] = []
        for spec in CATEGORY_SPECS:
            items: list[dict[str, Any]] = getattr(self, spec.attr)
            for idx, item in enumerate(items):
                entries.append(
                    Entry(
                        category=spec.key,
                        index=idx,
                        raw=item,
                        published_at=str(item.get("publishedAt") or ""),
                    )
                )
        entries.sort(key=lambda e: e.published_at)
        return entries

    async def _resolve_community_name(self, community_id: Any) -> str:
        if community_id in self._community_cache:
            return self._community_cache[community_id]
        raw_name = await get_community(community_id)
        cm_dict = await custom_dict(community_id)
        resolved = f"{cm_dict["name"]}" if cm_dict["name"] is not None else f"{raw_name}"
        self._community_cache[community_id] = resolved
        return resolved

    def _convert_to_korea_time(self, iso_string_utc: str) -> str:
        if not iso_string_utc:
            return "------_--:--"
        dt_utc = datetime.fromisoformat(iso_string_utc.replace("Z", "+00:00"))
        return dt_utc.astimezone(self.KST_TZ).strftime("%y%m%d_%H:%M")

    def format_core(self, item: dict[str, Any], t: str) -> str:
        try:
            if t == "vod":
                return f"{item['vod']['duration'] / 60:.1f}min"
            if t == "photo":
                return f"{item['photo']['imageCount']} imgs"
            if t == "live":
                status = item["live"]["liveStatus"]
                if status == "REPLAY":
                    artist = item["communityArtists"][0]["name"]
                    return f"{item['live']['replay']['duration'] / 60:.1f}min [{artist}]"
                if status == "END":
                    return "NO-REPLAY"
            if t == "post" and item.get("imageInfo"):
                image_count = len(item["imageInfo"][1])
                board = item["index"]["boardInfo"]["name"]
                writer = item["writer_name"]
                if image_count == 0:
                    return f"TEXT [{board} / {writer}]"
                return f"{image_count} imgs [{board} / {writer}]"
            if t == "notice":
                return ""
            if t == "cmt":
                board = item["board"]["boardName"]
                user = item["userNickname"]
                img_cnt = item.get("imageCount", 0)
                if img_cnt > 0:
                    return f"{img_cnt} imgs [{board} / {user}]"
                return f"[{board} / {user}]"
        except (TypeError, KeyError, IndexError):
            return ""
        return ""

    async def _build_choices(
        self, entries: list[Entry]
    ) -> tuple[dict[int, Entry], list[Choice], dict[str, int]]:
        display_map: dict[int, Entry] = {}
        item_choices: list[Choice] = []
        counts: dict[str, int] = {}

        comm_names: list[str] = []
        for entry in entries:
            comm_names.append(await self._resolve_community_name(entry.raw.get("communityId")))
        comm_width = min(max((len(n) for n in comm_names), default=4), 16)
        no_width = max(len(str(len(entries))), 2)

        for disp_no, (entry, comm_name) in enumerate(zip(entries, comm_names), start=1):
            display_map[disp_no] = entry
            counts[entry.category] = counts.get(entry.category, 0) + 1

            spec = SPEC_BY_KEY[entry.category]
            ts = self._convert_to_korea_time(entry.published_at)
            fanclub = "FC" if entry.raw.get("isFanclubOnly") else "  "
            comm_col = comm_name[:comm_width].ljust(comm_width)
            title = str(entry.raw.get("title") or "").replace("\n", " ").strip()
            core = self.format_core(entry.raw, entry.category)

            if core:
                line = f"{disp_no:>{no_width}} | {ts} | {comm_col} | {fanclub} | {spec.label:<6} | {core} — {title}"
            else:
                line = f"{disp_no:>{no_width}} | {ts} | {comm_col} | {fanclub} | {spec.label:<6} | {title}"

            item_choices.append(Choice(value=disp_no, name=line))

        return display_map, item_choices, counts

    # ---------- Rich TUI Views (無框線緊湊版) ----------
    def _render_preview_table(self, picks: set[int], display_map: dict[int, Entry]) -> None:
        table = Table(
            show_header=True,
            header_style="bold cyan",
            box=box.SIMPLE,
            pad_edge=False,
            padding=(0, 1),
        )
        table.add_column("#", justify="right", style="bright_black", no_wrap=True)
        table.add_column("Date", no_wrap=True, style="bright_black")
        table.add_column("Type", no_wrap=True)
        table.add_column("Info", no_wrap=True)
        table.add_column("Title", overflow="ellipsis", max_width=70)

        sorted_picks = sorted(picks)
        preview_limit = 25
        for n in sorted_picks[:preview_limit]:
            entry = display_map.get(n)
            if entry is None:
                continue
            spec = SPEC_BY_KEY[entry.category]
            ts = self._convert_to_korea_time(entry.published_at)
            core = self.format_core(entry.raw, entry.category)
            title = str(entry.raw.get("title") or "").replace("\n", " ").strip()
            table.add_row(
                str(n),
                ts,
                f"[{spec.color}]{spec.label}[/{spec.color}]",
                core or "-",
                title,
            )

        self.console.print(table)
        if len(sorted_picks) > preview_limit:
            self.console.print(
                f"[bright_black]  ... and {len(sorted_picks) - preview_limit} more items[/bright_black]"
            )

    async def _build_choices(
        self, entries: list[Entry]
    ) -> tuple[dict[int, Entry], list[Choice], dict[str, int]]:
        display_map: dict[int, Entry] = {}
        item_choices: list[Choice] = []
        counts: dict[str, int] = {}

        comm_names: list[str] = []
        for entry in entries:
            comm_names.append(await self._resolve_community_name(entry.raw.get("communityId")))
        comm_width = min(max((len(n) for n in comm_names), default=4), 14)
        no_width = max(len(str(len(entries))), 2)

        for disp_no, (entry, comm_name) in enumerate(zip(entries, comm_names), start=1):
            display_map[disp_no] = entry
            counts[entry.category] = counts.get(entry.category, 0) + 1

            spec = SPEC_BY_KEY[entry.category]
            ts = self._convert_to_korea_time(entry.published_at)
            fanclub = "FC" if entry.raw.get("isFanclubOnly") else "  "
            comm_col = comm_name[:comm_width].ljust(comm_width)
            title = str(entry.raw.get("title") or "").replace("\n", " ").strip()
            core = self.format_core(entry.raw, entry.category)

            if core:
                line = f"{disp_no:>{no_width}} {ts} {comm_col} {fanclub} {spec.label:<6} {core} · {title}"
            else:
                line = f"{disp_no:>{no_width}} {ts} {comm_col} {fanclub} {spec.label:<6} {title}"

            item_choices.append(Choice(value=disp_no, name=line))

        return display_map, item_choices, counts

    # ---------- Interactive Menus (無框線高密度版) ----------

    def _build_mode_choices(self, total: int, counts: dict[str, int]) -> list[Choice | Separator]:
        choices: list[Choice | Separator] = [
            Choice(value="fuzzy", name="Search single item          fuzzy"),
            Choice(value="multi", name="Manual multi-select         checkbox"),
            Choice(value="cat_multi", name="Browse by category          checkbox"),
            Separator(""),
            Choice(value="all", name=f"All items                   [{total:>4}]"),
        ]
        for spec in CATEGORY_SPECS:
            cnt = counts.get(spec.key, 0)
            if cnt > 0:
                choices.append(Choice(value=spec.quick_cmd, name=f"All {spec.label:<23} [{cnt:>4}]"))
        choices.append(Separator(""))
        choices.append(Choice(value="exit", name="Cancel / Exit"))
        return choices

    async def _prompt_category_filter(self, counts: dict[str, int]) -> str | None:
        cat_choices: list[Choice | Separator] = [
            Choice(value=spec.key, name=f"{spec.label:<8} [{counts[spec.key]:>4}]")
            for spec in CATEGORY_SPECS
            if counts.get(spec.key, 0) > 0
        ]
        cat_choices.append(Separator(""))
        cat_choices.append(Choice(value="back", name="Back"))

        picked: str | None = await inquirer.select(
            message="Category:",
            choices=cat_choices,
            border=False,
            cycle=False,
            mandatory=False,
            style=INQUIRER_STYLE,
            keybindings={"skip": [{"key": "escape"}]},
            instruction="Esc: back",
        ).execute_async()
        if picked is None or picked == "back":
            return None
        return picked

    async def _prompt_fuzzy_single(self, item_choices: list[Choice]) -> set[int] | None:
        picked = await inquirer.fuzzy(
            message="Search:",
            choices=item_choices,
            default="",
            cycle=False,
            border=False,
            max_height="75%",
            mandatory=False,
            style=INQUIRER_STYLE,
            keybindings={"skip": [{"key": "escape"}]},
            instruction="Enter: select · Esc: back",
        ).execute_async()
        if picked is None:
            return None
        return {picked} if isinstance(picked, int) else set()

    async def _prompt_checkbox_multi(
        self,
        item_choices: list[Choice],
        preselected: set[int] | None = None,
        title: str = "Select:",
    ) -> set[int] | None:
        if preselected:
            choices = [
                Choice(value=c.value, name=c.name, enabled=(c.value in preselected))
                for c in item_choices
            ]
        else:
            choices = item_choices

        selected: list[int] | None = await inquirer.checkbox(
            message=title,
            choices=choices,
            cycle=True,
            height=32,
            border=False,
            mandatory=False,
            style=INQUIRER_STYLE,
            validate=lambda res: len(res) > 0 or "Select at least one (Esc: back)",
            keybindings={
                "toggle-all-true": [{"key": "right"}],
                "toggle-all-false": [{"key": "left"}],
                "skip": [{"key": "escape"}],
            },
            instruction="Space toggle · → all · ← none · Esc back",
            transformer=lambda res: f"{len(res)} selected",
        ).execute_async()
        if selected is None:
            return None
        return {x for x in selected if isinstance(x, int)}

    async def _confirm_selection(self, picks: set[int], display_map: dict[int, Entry]) -> str:
        self._render_preview_table(picks, display_map)
        action = await inquirer.select(
            message=f"Proceed with {len(picks)} items?",
            choices=[
                Choice(value="confirm", name="Confirm & start"),
                Choice(value="back", name="Back (keep selection)"),
                Choice(value="clear_back", name="Clear & go back"),
                Separator(""),
                Choice(value="exit", name="Cancel / Exit"),
            ],
            border=False,
            cycle=False,
            mandatory=False,
            style=INQUIRER_STYLE,
            keybindings={"skip": [{"key": "escape"}]},
            instruction="Esc: back",
        ).execute_async()
        return action or "back"

    # ---------- Interactive Menus ----------

    def _build_mode_choices(self, total: int, counts: dict[str, int]) -> list[Choice | Separator]:
        choices: list[Choice | Separator] = [
            Choice(value="fuzzy", name="Search single item            (fuzzy)"),
            Choice(value="multi", name="Manual multi-select           (checkbox)"),
            Choice(value="cat_multi", name="Select inside one category    (checkbox)"),
            Separator("─" * 44),
            Choice(value="all", name=f"All items                     [{total:>4}]"),
        ]
        for spec in CATEGORY_SPECS:
            cnt = counts.get(spec.key, 0)
            if cnt > 0:
                choices.append(Choice(value=spec.quick_cmd, name=f"All {spec.label:<25} [{cnt:>4}]"))
        choices.append(Separator("─" * 44))
        choices.append(Choice(value="exit", name="Cancel / Exit"))
        return choices

    async def _prompt_category_filter(self, counts: dict[str, int]) -> str | None:
        cat_choices: list[Choice | Separator] = [
            Choice(value=spec.key, name=f"{spec.label:<8} [{counts[spec.key]:>4}]")
            for spec in CATEGORY_SPECS
            if counts.get(spec.key, 0) > 0
        ]
        cat_choices.append(Separator("─" * 24))
        cat_choices.append(Choice(value="back", name="Back"))

        picked: str | None = await inquirer.select(
            message="Choose category to browse:",
            choices=cat_choices,
            border=True,
            cycle=False,
            mandatory=False,
            style=INQUIRER_STYLE,
            keybindings={"skip": [{"key": "escape"}]},
            long_instruction="Enter: open category  |  Esc: back",
        ).execute_async()
        if picked is None or picked == "back":
            return None
        return picked

    async def _prompt_fuzzy_single(self, item_choices: list[Choice]) -> set[int] | None:
        picked = await inquirer.fuzzy(
            message="Search & select one item:",
            choices=item_choices,
            default="",
            cycle=False,
            border=True,
            mandatory=False,
            style=INQUIRER_STYLE,
            keybindings={"skip": [{"key": "escape"}]},
            instruction="Esc: back",
            long_instruction="Type to fuzzy search  |  Enter: select  |  Esc: back",
        ).execute_async()
        if picked is None:
            return None
        return {picked} if isinstance(picked, int) else set()

    async def _prompt_checkbox_multi(
        self,
        item_choices: list[Choice],
        preselected: set[int] | None = None,
        title: str = "Select items:",
    ) -> set[int] | None:
        if preselected:
            choices = [
                Choice(value=c.value, name=c.name, enabled=(c.value in preselected))
                for c in item_choices
            ]
        else:
            choices = item_choices

        selected: list[int] | None = await inquirer.checkbox(
            message=title,
            choices=choices,
            cycle=True,
            height=24,
            border=True,
            mandatory=False,
            style=INQUIRER_STYLE,
            validate=lambda res: len(res) > 0 or "Select at least one item (or press Esc to go back)",
            keybindings={
                "toggle-all-true": [{"key": "right"}],
                "toggle-all-false": [{"key": "left"}],
                "skip": [{"key": "escape"}],
            },
            instruction="→ all  ← none  Space toggle  Esc back",
            long_instruction="Space: toggle  |  →: all  |  ←: none  |  Enter: confirm  |  Esc: back",
            transformer=lambda res: f"{len(res)} selected",
        ).execute_async()
        if selected is None:
            return None
        return {x for x in selected if isinstance(x, int)}

    async def _confirm_selection(self, picks: set[int], display_map: dict[int, Entry]) -> str:
        self._render_preview_table(picks, display_map)
        action = await inquirer.select(
            message=f"Proceed with {len(picks)} selected items?",
            choices=[
                Choice(value="confirm", name="Confirm & start download"),
                Choice(value="back", name="Back to selection menu (keep selection)"),
                Choice(value="clear_back", name="Clear selection & go back"),
                Separator("─" * 36),
                Choice(value="exit", name="Cancel / Exit"),
            ],
            border=True,
            cycle=False,
            mandatory=False,
            style=INQUIRER_STYLE,
            keybindings={"skip": [{"key": "escape"}]},
            long_instruction="Enter: choose action  |  Esc: back",
        ).execute_async()
        return action or "back"

    # ---------- Entrypoint ----------

    def _render_overview_panel(
        self,
        total: int,
        counts: dict[str, int],
        selected_count: int,
        breadcrumb: str,
    ) -> None:
        self.console.clear()
        header = Text()
        header.append("Berriz Selector", style="bold cyan")
        header.append(f" › {breadcrumb}   ", style="bright_black")
        header.append(f"Total {total}", style="bold white")
        header.append(" · ", style="bright_black")
        header.append(
            f"Selected {selected_count}",
            style="#729C1F bold" if selected_count > 0 else "bright_black",
        )
        retitle = paramstore.get("retitle")
        if retitle:
            header.append(" · ", style="bright_black")
            header.append(f"Filter:{retitle}", style="yellow")

        stats = Text()
        first = True
        for spec in CATEGORY_SPECS:
            cnt = counts.get(spec.key, 0)
            if cnt > 0:
                if not first:
                    stats.append("   ")
                stats.append(f"{spec.label} ", style=spec.color)
                stats.append(f"{cnt}", style="bold white")
                first = False

        self.console.print(header)
        if not first:
            self.console.print(stats)
        self.console.print(Rule(style="bright_black"))

    async def run(self) -> SelectedMedia | None:
        self.filter_all_by_regex()

        entries = self._build_entries()
        if not entries:
            logger.info("No items found")
            return None

        display_map, item_choices, counts = await self._build_choices(entries)
        if not item_choices:
            logger.info("No items found")
            return None

        last_mode: str = "fuzzy"
        saved_picks: set[int] = set()

        try:
            with self.console.screen():
                while True:
                    self.console.print(Rule(style="bright_black"))
                    self._render_overview_panel(len(entries), counts, len(saved_picks), "Mode")

                    mode: str | None = await inquirer.select(
                        message="Choose selection mode:",
                        choices=self._build_mode_choices(len(entries), counts),
                        default=last_mode,
                        border=True,
                        cycle=False,
                        mandatory=False,
                        style=INQUIRER_STYLE,
                        keybindings={"skip": [{"key": "escape"}]},
                        long_instruction="↑/↓: navigate  |  Enter: enter  |  Esc: cancel",
                    ).execute_async()

                    if mode is None or mode == "exit":
                        logger.info(f"Program interrupted: {Color.fg('light_gray')}User canceled{Color.reset()}")
                        return None

                    last_mode = mode
                    picks: set[int] | None

                    if mode == "fuzzy":
                        self._render_overview_panel(len(entries), counts, len(saved_picks), "Mode › Search")
                        picks = await self._prompt_fuzzy_single(item_choices)
                    elif mode == "multi":
                        self._render_overview_panel(len(entries), counts, len(saved_picks), "Mode › Multi-select")
                        picks = await self._prompt_checkbox_multi(item_choices, preselected=saved_picks)
                    elif mode == "cat_multi":
                        self._render_overview_panel(len(entries), counts, len(saved_picks), "Mode › Category")
                        cat = await self._prompt_category_filter(counts)
                        if cat is None:
                            continue
                        cat_choices = [c for c in item_choices if display_map[c.value].category == cat]
                        cat_label = SPEC_BY_KEY[cat].label
                        self._render_overview_panel(
                            len(entries), counts, len(saved_picks), f"Mode › Category › {cat_label}"
                        )
                        cat_picks = await self._prompt_checkbox_multi(
                            cat_choices,
                            preselected={n for n in saved_picks if display_map[n].category == cat},
                            title=f"Select {cat_label} items:",
                        )
                        if cat_picks is None:
                            continue
                        # 合併其他類別原本已選的項目
                        picks = {n for n in saved_picks if display_map[n].category != cat} | cat_picks
                    elif mode == "all":
                        picks = set(display_map.keys())
                    elif mode in SPEC_BY_CMD:
                        target_cat = SPEC_BY_CMD[mode].key
                        picks = {n for n, entry in display_map.items() if entry.category == target_cat}
                    else:
                        picks = None

                    if picks is None:
                        continue

                    saved_picks = picks
                    self._render_overview_panel(len(entries), counts, len(saved_picks), "Mode › Confirm")
                    action = await self._confirm_selection(picks, display_map)
                    if action == "confirm":
                        return await self._collect(picks, display_map)
                    if action == "clear_back":
                        saved_picks.clear()
                        continue
                    if action == "exit":
                        from berrizdown.unit.http.request_berriz_api import BerrizAPIClient
                        await BerrizAPIClient().close_session()
                        logger.info(f"Program interrupted: {Color.fg('light_gray')}User canceled{Color.reset()}")
                        return None
        except KeyboardInterrupt:
            from berrizdown.unit.http.request_berriz_api import BerrizAPIClient
            await BerrizAPIClient().close_session()
            logger.info(f"Program interrupted: {Color.fg('light_gray')}User canceled{Color.reset()}")
            sys.exit(0)

    async def _collect(self, picks: set[int], display_map: dict[int, Entry]) -> SelectedMedia:
        result: SelectedMedia = {
            "vods": [],
            "photos": [],
            "lives": [],
            "post": [],
            "notice": [],
            "cmt": [],
        }

        for n in sorted(picks):
            entry = display_map.get(n)
            if entry is None:
                continue

            item = entry.raw
            if entry.category == "live":
                if item.get("live", {}).get("liveStatus") == "REPLAY":
                    result["lives"].append(item)
                else:
                    comm_name = await self._resolve_community_name(item.get("communityId"))
                    logger.warning(
                        f"{Color.fg('turquoise')}{comm_name} "
                        f"{Color.fg('light_magenta')}{item.get('title', 'Unknown Title')} "
                        f"{Color.fg('light_gray')}had no replay, try again later{Color.reset()}"
                        f"{Color.fg('gold')} Skip it.{Color.reset()}"
                    )
                continue

            spec = SPEC_BY_KEY[entry.category]
            result[spec.output_key].append(item)

        return result
