import asyncio
from typing import Any

from rich import box
from rich.console import Console
from rich.table import Table

from berrizdown.lib.__init__ import use_proxy
from berrizdown.lib.lock_cookie import Lock_Cookie, cookie_session
from berrizdown.static.color import Color
from berrizdown.static.parameter import paramstore
from berrizdown.unit.handle.handle_log import setup_logging
from berrizdown.unit.http.request_berriz_api import My, BerrizAPIClient

logger = setup_logging("parse_my", "sunrise")
MY: My = My()


async def request_my() -> None:
    """
    異步請求多個使用者相關的 API 端點，處理 Cookie，並記錄解析後的個人資訊
    """
    if not cookie_session:
        await Lock_Cookie.cookie_session()

    results: list[Any] = []
    try:
        results = await asyncio.gather(
            MY.fetch_my(use_proxy),
            MY.fetch_location(use_proxy),
            MY.notifications(use_proxy),
            MY.fetch_me(use_proxy),
            MY.get_me_info(use_proxy),
            return_exceptions=True,
        )
    except asyncio.CancelledError:
        raise

    exceptions = [r for r in results if isinstance(r, Exception)]
    if exceptions:
        logger.error(f"Exceptions occurred: {exceptions}")
        return
    data, locat, notif, my_data, me = results
    if None in (data, locat, notif, my_data, me):
        logger.warning("One or more API calls returned None")
        return

    my_id: str | None = data.get("data", {}).get("memberInfo", {}).get("memberKey")
    my_email: str | None = data.get("data", {}).get("memberInfo", {}).get("memberEmail")
    location: str | None = locat.get("data", {}).get("countryCode")

    me_info_1: dict[str, Any] = my_data.get("data", {})
    memberKey: str | None = me_info_1.get("memberKey")
    email: str | None = me_info_1.get("email")
    passwordRegistered: bool | None = me_info_1.get("passwordRegistered")
    passwordMismatchCount: int | None = me_info_1.get("passwordMismatchCount")
    status: str | None = me_info_1.get("status")
    createdAt: str | None = me_info_1.get("createdAt")
    updatedAt: str | None = me_info_1.get("updatedAt")

    me_info_2: dict[str, Any] = me.get("data", {})
    email2: str | None = me_info_2.get("email")
    contactEmail: str | None = me_info_2.get("contactEmail")
    country: str | None = me_info_2.get("country")
    phoneNumber: str | None = me_info_2.get("phoneNumber")

    join_community: list[dict[str, Any]] = notif.get("data", {}).get("contents", [])
    keys: list[str] = [key for item in join_community if (key := item.get("communityKey")) is not None]
    console = Console()

    table = Table(title="", show_header=False, box=box.ROUNDED, border_style="bright_blue")

    id_line = f"[red]{my_id}[/]"
    if memberKey and memberKey != my_id:
        id_line += f"  [dim]|[/]  [orange1]memberKey:[/] [navajo_white1]{memberKey}[/]"

    mail_line = f"[light_sky_blue1]{my_email}[/]"
    if contactEmail and contactEmail != my_email:
        mail_line += f"  [dim]|[/]  [dark_orange3]Contact:[/] [light_cyan]{contactEmail}[/]"

    status_line = (
        f"[bright_magenta]Loc:[/] [yellow]{location}[/]  |  "
        f"[light_sky_blue3]Country:[/] [gold1]{country}[/]  |  "
        f"[light_steel_blue]Status:[/] [light_goldenrod1]{status}[/]"
    )
    if phoneNumber:
        status_line += f"  |  [medium_orchid]Phone:[/] [light_goldenrod2]{phoneNumber}[/]"

    pwd_line = (
        f"[gold3]Registered:[/] [light_yellow]{passwordRegistered}[/]  |  "
        f"[light_salmon1]Mismatch:[/] [orange3]{passwordMismatchCount}[/]"
    )

    table.add_row("[bright_white]Login to[/]", id_line)
    table.add_row("[sky_blue1]Mail[/]", mail_line)
    table.add_row("[bright_magenta]Profile[/]", status_line)
    table.add_row("[gold3]Password[/]", pwd_line)
    table.add_row("[medium_spring_green]createdAt[/]", f"[light_sky_blue1]{createdAt}[/]")
    table.add_row("[deep_pink3]updatedAt[/]", f"[medium_purple]{updatedAt}[/]")
    if email2 and email2 not in (my_email, email):
        table.add_row("[light_sea_green]email (me_info_2)[/]", f"[red3]{email2}[/]")

    if keys and paramstore.get("verbose"):
        console.print(table)
        logger.info(f"{Color.fg('gray')}My joined community: {Color.fg('pink')}{' | '.join(keys)}")