import sys
from typing import Any, TypedDict

try:
    from async_lru import alru_cache
except KeyboardInterrupt:
    raise KeyboardInterrupt("KeyboardInterrupt")

from berrizdown.lib.__init__ import use_proxy
from berrizdown.static.color import Color
from berrizdown.unit.handle.handle_log import setup_logging
from berrizdown.unit.http.request_berriz_api import BerrizAPIClient, Community, My

logger = setup_logging("community", "ivory")


class CommunityDict(TypedDict):
    communityKey: str
    communityId: int


MY: My = My()
CM: Community = Community()


async def init_cm_for_main(input: str | int):
    community = await get_community(input)
    if community is None:
        logger.error(f"{Color.fg('black')}Input Community ID invaild{Color.reset()} → {Color.fg('gold')}【{input}】")
        logger.info(f"{Color.fg('sea_green')}Use {Color.fg('gold')}--community {Color.fg('sea_green')}for more info!{Color.reset()}")
        await get_community_print()
        await BerrizAPIClient().close_session()
        sys.exit(1)
    else:
        return community


def search_community(contents: list[CommunityDict], query: str | int | None) -> str | int | None:
    if query is None:
        return None
    query = int(query) if isinstance(query, str) and query.isdigit() else query
    logger.debug(f"{Color.fg('gold')}search_community {query}, {type(query)}{Color.reset()}")
    if isinstance(query, str):
        q = query.strip().lower()
        for item in contents:
            key = item.get("communityKey", "").lower()
            if q == key:
                return item.get("communityId")

    elif isinstance(query, int):
        for item in contents:
            if item.get("communityId") == query:
                return item.get("communityKey")
    return None


# custom_dict 的回傳值可以是 str (對應的 key/value) 或 None
_cached_home_response: dict[str, Any] | None = None


async def custom_dict(input_str: str | int | None) -> str | None:
    if input_str is None:
        return None
    mapping: dict[str, str] = {}
    normalized = str(input_str).strip().lower()
    data = mapping.get(normalized)

    if data is None:
        match normalized:
            case "crushology101":
                return "Crushology 101"
            case "tempest":
                return "Tempest"
            case "ke_actors_audition":
                return "2025 Kakao Ent. Actors Audition"
            case "ddeunddeun":
                return "Pinggyego"
            case "theballadofus":
                return "SM:ALL Voice"
            case "kpopsquarewithberriz":
                return "K-Pop Square with Berriz"
            case "perfectcrown":
                return "Perfect Crown"
            case _:
                global _cached_home_response
                if _cached_home_response is None:
                    try:
                        resp = await MY.fetch_home(use_proxy)
                        if resp is None:
                            return None
                        if resp.get("code") != "0000":
                            return None
                        _cached_home_response = resp
                    except AttributeError:
                        return None

                merged_dict = {}
                for i in _cached_home_response["data"]["active"]:
                    name = i["title"]
                    communityId = str(i["communityId"])
                    communityKey = str(i["communityKey"])
                    kv = {communityKey: name, communityId: name}
                    merged_dict.update(kv)

                data = merged_dict.get(normalized)

    return data


# get_community 的回傳值是 str (communityKey) 或 int (communityId) 或 None
async def get_community(query: str | int | None = None) -> str | int | None:
    data = await request_community_community_keys()
    if data == {}:
        return None
    contents: list[CommunityDict] = data.get("data", {}).get("contents", [])
    result = search_community(contents, query)
    if isinstance(result, str):
        return result.strip()
    # 回傳 int communityId 或 None
    return result


async def get_community_print() -> None:
    data = await request_community_community_keys()
    if data == {}:
        return None

    contents: list[CommunityDict] = data.get("data", {}).get("contents", [])

    from rich.console import Console
    from rich.table import Table

    PER_ROW = 4
    items: list[tuple[int, str]] = []

    for i in contents:
        community_key = i.get("communityKey") or ""
        raw_id = i.get("communityId")
        if raw_id is None:
            continue
        community_id = int(raw_id)
        if "test" not in community_key and community_id < 9999999:
            items.append((community_id, community_key))

    if items:
        table = Table(
            title="Communities",
            show_header=False,
            box=None,
            padding=(0, 1),
            pad_edge=False,
        )
        for _ in range(PER_ROW):
            table.add_column(no_wrap=True)

        for idx in range(0, len(items), PER_ROW):
            row = [
                f" [steel_blue1]{cid}[/steel_blue1]·[plum1]{key}[/plum1]    "
                for cid, key in items[idx : idx + PER_ROW]
            ]
            if len(row) < PER_ROW:
                row.extend([""] * (PER_ROW - len(row)))
            table.add_row(*row)

        Console().print(table)


@alru_cache(maxsize=1)
async def request_community_community_keys() -> dict[str, Any]:
    try:
        data: dict[str, Any] | None = await CM.community_keys(use_proxy)
        if data is None:
            return {}
        if data.get("code") == "0000":
            return data
        else:
            return {}
    except AttributeError:
        return {}
