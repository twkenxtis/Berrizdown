import http.cookiejar
import time
from http.cookiejar import Cookie, MozillaCookieJar
from typing import Optional

from berrizdown.lib.path import Path
from berrizdown.static.parameter import paramstore
from berrizdown.static.route import Route
from berrizdown.unit.handle.handle_log import setup_logging

logger = setup_logging("loadcookie", "sunrise")
DOMAIN = ".berriz.in"


def _cookie_path() -> Path:
    # 每次實例化才讀 paramstore，不在 import 時凍結
    if paramstore.get("cookies_userinput_bool") is True:
        return Path(paramstore.get("cookies_userinput"))
    return Route().default_cookie


DEFAULT_COOKIE: Path = _cookie_path()


class LoadCookie:
    def __init__(self, file_path: Optional[Path] = None):
        self.file_path: Path = file_path or _cookie_path()
        self.domain = DOMAIN
        self.path = "/"
        self.cj = MozillaCookieJar(str(self.file_path))
        self._load()
        self.cookie_bz_r = self._get_or_create_cookie("bz_r")
        self.cookie_bz_a = self._get_or_create_cookie("bz_a")

    def _load(self) -> None:
        try:
            self.file_path.parent.mkdir(parents=True, exist_ok=True)
            if not self.file_path.exists() or self.file_path.stat().st_size == 0:
                self.cj.save(ignore_discard=True, ignore_expires=True)
                return
            self.cj.load(ignore_discard=True, ignore_expires=True)
        except (http.cookiejar.LoadError, UnicodeDecodeError):
            # 格式壞掉不 exit、也不覆寫原檔，先當空 jar 用，save/update 時才寫入
            logger.warning(f"Cookie file {self.file_path} is not a Netscape format cookies file")
            self.cj = MozillaCookieJar(str(self.file_path))
        except OSError as e:
            logger.error(f"Failed to load cookie file {self.file_path}: {e}")
            self.cj = MozillaCookieJar(str(self.file_path))

    def _find(self, name: str) -> Optional[Cookie]:
        # 不用 cj._cookies[domain][path][name] 私有結構精確比對：
        # 瀏覽器匯出的 domain 可能是 berriz.in / www.berriz.in，path 也未必是 /
        candidates = [c for c in self.cj if c.name == name]
        if not candidates:
            return None
        # 優先：有值 > domain 符合 berriz.in
        return max(candidates, key=lambda c: (bool(c.value), c.domain.lstrip(".").endswith("berriz.in")))

    def _get_or_create_cookie(self, name: str, default_value: str = "") -> Cookie:
        if cookie := self._find(name):
            return cookie
        cookie = Cookie(
            version=0,
            name=name,
            value=default_value,
            port=None,
            port_specified=False,
            domain=self.domain,
            domain_specified=True,
            domain_initial_dot=True,
            path=self.path,
            path_specified=True,
            secure=True,
            expires=int(time.time()) + 3600,
            discard=False,
            comment=None,
            comment_url=None,
            rest={},
        )
        self.cj.set_cookie(cookie)
        return cookie

    def update_cookie(self, name: str, value: str) -> None:
        cookie = self._get_or_create_cookie(name, value)
        cookie.value = value
        cookie.expires = int(time.time()) + 3600
        self.cj.set_cookie(cookie)
        # 同步屬性參照，避免 cookie_bz_a 還指向舊物件
        if name == "bz_a":
            self.cookie_bz_a = cookie
        elif name == "bz_r":
            self.cookie_bz_r = cookie
        self.save()

    def save(self) -> None:
        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        self.cj.save(ignore_discard=True, ignore_expires=True)

    def find_all_cookiejars(self) -> list[str]:
        result: list[str] = []
        for folder in (Path.cwd() / "cookies" / "Berriz", Path.cwd() / "cookies"):
            for txt_file in folder.glob("*.txt"):
                if txt_file.name == "default.txt":
                    continue
                try:
                    MozillaCookieJar(str(txt_file)).load(ignore_discard=True, ignore_expires=True)
                except Exception:
                    continue
                result.append(str(txt_file))
        return result


loadcookie = LoadCookie()
cj = loadcookie.cj
