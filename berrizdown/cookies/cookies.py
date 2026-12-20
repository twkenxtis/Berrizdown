import asyncio
import base64
import os
import time
from functools import cached_property
from typing import Any, Optional

import jwt

from berrizdown.cookies.loadcookie import LoadCookie
from berrizdown.cookies.pcidgen import PCID
from berrizdown.cookies.Refresh_JWT import Refresh_JWT
from berrizdown.lib.path import Path
from berrizdown.static.color import Color
from berrizdown.static.parameter import paramstore
from berrizdown.static.route import Route
from berrizdown.unit.handle.handle_log import setup_logging

if paramstore.get("cookies_userinput_bool") is True:
    DEFAULT_COOKIE: Path = Path(paramstore.get("cookies_userinput"))
else:
    DEFAULT_COOKIE: Path = Route().default_cookie
file_lock = asyncio.Lock()
logger = setup_logging("cookies", "firebrick")


class Berriz_cookie:
    _instance: Optional["Berriz_cookie"] = None
    show_no_cookie_log = True

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._cookies: dict[str, Any] = {}
            cls._instance.Refresh_JWT = Refresh_JWT()
        return cls._instance

    @cached_property
    def loadCookie(self) -> LoadCookie:
        return LoadCookie()

    @property
    def cookie_bz_r(self) -> Any:
        return self.loadCookie.cookie_bz_r

    @property
    def cookie_bz_a(self) -> Any:
        return self.loadCookie.cookie_bz_a

    async def _load(self) -> dict[str, Any]:
        async with file_lock:
            if self._cookies or paramstore.get("no_cookie") is True:
                return self._cookies
            if not os.path.exists(DEFAULT_COOKIE):
                logger.info(f"{Color.fg('orange')}Cant find default.txt, trying to login to create default.txt{Color.reset()}")
                await self.Refresh_JWT.fsau4021()
                self.__dict__.pop("loadCookie", None)
            self._cookies = {"pcid": PCID, "bz_a": self.cookie_bz_a.value, "bz_r": self.cookie_bz_r.value}
            if paramstore.get("verbose"):
                logger.info(
                    f"{Color.fg('chartreuse')}Cookies loaded ({len(self._cookies)}):{Color.reset()} "
                    + " ".join(f"{Color.fg('cyan')}{k}{Color.reset()} {Color.fg('dark_gray')}{str(v)[:7]}...{Color.reset()}" for k, v in self._cookies.items())
                )
                print_jwt_json(self._cookies["bz_a"])
            return self._cookies

    async def load_cookies(self) -> None:
        await self._load()

    async def get_cookies(self) -> dict[str, Any]:  # 進入點
        return await self._load()

    async def check_hasattr(self) -> dict[str, Any]:
        return self._cookies or await self._load()

    async def get_valid_cookie(self) -> dict[str, Any]:
        if cookie := await self.check_hasattr():
            return cookie
        if paramstore.get("no_cookie") is True:
            return {}
        raise RuntimeError("Fail to get cookie")

    async def jwt_error_handle(self) -> None:
        await self.Refresh_JWT.refresh_token()
        async with file_lock:
            self._cookies = {}
            self.__dict__.pop("loadCookie", None)
        await self._load()

    def b64url_decode(self, data: str) -> bytes:
        return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def print_jwt_json(token: str) -> None:
    def parse(fn) -> dict[str, Any]:
        try:
            return fn()
        except Exception as e:
            return {"error": str(e)}

    header = parse(lambda: jwt.get_unverified_header(token))
    payload = parse(lambda: jwt.decode(token, options={"verify_signature": False}))

    def fmt(prefix: str, k: str, v: Any) -> str:
        if k in {"iat", "exp", "nbf"} and isinstance(v, (int, float)):
            v = time.strftime("%H:%M:%S", time.localtime(v))
        return f"{prefix}{k}: {v}"

    logger.info(" ".join([fmt("", k, v) for k, v in header.items()] + [fmt("*", k, v) for k, v in payload.items()]))
