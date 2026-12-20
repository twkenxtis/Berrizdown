import asyncio

from berrizdown.lib.__init__ import OutputFormatter, dl_folder_name, resolve_conflict_path
from berrizdown.lib.load_yaml_config import CFG
from berrizdown.lib.name_metadata import fmt_dir, meta_name
from berrizdown.lib.path import Path
from berrizdown.static.parameter import paramstore

from berrizdown.unit.__init__ import FilenameSanitizer
from berrizdown.unit.community.community import get_community
from berrizdown.unit.date.date import get_formatted_publish_date
from berrizdown.unit.handle.handle_board_from import BoardFetcher
from berrizdown.unit.handle.handle_log import setup_logging
from berrizdown.unit.image.cache_image_info import CachePublicINFO
from berrizdown.unit.image.parse_public_contexts import IMG_PublicContext

logger = setup_logging("foldermanger", "soft_salmon")


if paramstore.get("savedir") is not None:
    BASEDIR: Path = Path(paramstore.get("savedir")).parent / FilenameSanitizer.sanitize_filename(Path(paramstore.get("savedir")).name)
else:
    BASEDIR: Path = Path.cwd() / Path(dl_folder_name)


class CMTFolderManager:
    def __init__(self, community_name: str, custom_community_name: str):
        self.community_name: str = community_name
        self.custom_community_name: str = custom_community_name
        self._lock = asyncio.Lock()

    async def create_folder(self, folder_name: str) -> tuple[str, str]:
        try:
            base_dir, community_name = await self.get_base_dir()
            async with self._lock:
                path = await self._make_unique_dir(base_dir, folder_name)
            return str(path.resolve()), community_name
        except Exception as e:
            logger.error(f"create_folder failed: {e!r}")
            return "Unknown", "Unknown Community"

    async def get_base_dir(self) -> tuple[Path, str]:
        base = BASEDIR / self.custom_community_name
        if paramstore.get("nosubfolder"):
            return base, self.custom_community_name
        return base / "CMT", self.custom_community_name

    async def _make_unique_dir(self, base_dir: Path, name: str) -> Path:
        if paramstore.get("nodl"):
            return base_dir
        base_dir.mkdirp()
        clean_candidate: Path = await resolve_conflict_path(Path.cwd() / base_dir / name)
        match paramstore.get("nosubfolder"):
            case True:
                return base_dir
            case _:
                clean_candidate.mkdir(exist_ok=False)
                return clean_candidate


class IMGFolderManager:
    def __init__(
        self,
        _IMG_PublicContext: IMG_PublicContext,
        communityname: str,
        custom_community_name: str,
    ) -> None:
        self.IMG_PublicContext: IMG_PublicContext = _IMG_PublicContext
        self.cachepublicINFO: CachePublicINFO = CachePublicINFO(self.IMG_PublicContext, communityname)
        self.title: str = FilenameSanitizer.sanitize_filename(self.cachepublicINFO.title)
        self.communityname: str = communityname
        self.custom_community_name: str = custom_community_name
        self.base_dir: Path = self.get_base_dir()

    def get_base_dir(self) -> Path:
        cm_folder_name = FilenameSanitizer.sanitize_filename(self.custom_community_name)
        match paramstore.get("nosubfolder"):
            case True:
                return BASEDIR / cm_folder_name
            case _:
                return BASEDIR / cm_folder_name / "Images"

    async def create_image_folder(self) -> tuple[Path | None, dict[str, str]]:
        self.base_dir.mkdirp()
        dt: str = get_formatted_publish_date(self.cachepublicINFO.published_at, fmt_dir)
        image_meta: dict[str, str] = meta_name(
            dt,
            self.title,
            self.communityname,
            self.custom_community_name,
        )
        folder_name: str = OutputFormatter(f"{CFG['donwload_dir_name']['dir_name']}").format(image_meta)
        match paramstore.get("nosubfolder"):
            case True:
                return self.base_dir, image_meta
            case _:
                data = await self._ensure_unique_folder(folder_name), image_meta
                return data

    async def _ensure_unique_folder(self, folder_name: str) -> Path | None:
        clean_candidate: Path = await resolve_conflict_path(Path.cwd() / self.base_dir / folder_name)
        if not clean_candidate.exists():
            clean_candidate.mkdirp()
            return clean_candidate


class NOTICEFolderManager:
    def __init__(self, community_name: str, custom_community_name: str):
        self.community_name: str = community_name
        self.custom_community_name: str = custom_community_name
        self._lock = asyncio.Lock()

    async def create_folder(self, folder_name: str) -> tuple[Path | str, str]:
        try:
            base_dir, community_name = await self.get_base_dir()
            async with self._lock:
                path = await self._make_unique_dir(base_dir, folder_name)
            return str(path.resolve()), community_name
        except Exception as e:
            logger.error(f"create_folder failed: {e!r}")
            return "Unknown", "Unknown Community"

    async def get_base_dir(self) -> Path:
        cm_folder_name = FilenameSanitizer.sanitize_filename(self.custom_community_name)

        base = BASEDIR / cm_folder_name
        match paramstore.get("nosubfolder"):
            case True:
                return base
            case _:
                return base / "Notice"

    async def _make_unique_dir(self, base_dir: Path, name: str) -> Path:
        if paramstore.get("nodl"):
            return base_dir
        base_dir.mkdirp()
        clean_candidate: Path = await resolve_conflict_path(Path.cwd() / base_dir / name)
        match paramstore.get("nosubfolder"):
            case True:
                return base_dir
            case _:
                clean_candidate.mkdir(exist_ok=False)
                return clean_candidate


class POSTFolderManager:
    def __init__(self, post_media: dict, custom_community_name: str):
        self.post_media: dict = post_media
        self.folder_name: str = FilenameSanitizer.sanitize_filename(post_media["folderName"])
        self.fetcher: BoardFetcher = post_media["fetcher"]
        self.community_name = self.post_media["communityName"]
        self.community_id: int = self.fetcher.get_board_community_id()
        self.custom_community_name: str = custom_community_name
        self._lock = asyncio.Lock()

    async def create_folder(self) -> Path:
        base_dir = await self.get_base_dir()
        if paramstore.get("nodl") is True:
            return base_dir
        async with self._lock:
            path = await self._make_unique_dir(base_dir)
        return path

    async def get_base_dir(self) -> Path:
        cm_folder_name = FilenameSanitizer.sanitize_filename(self.custom_community_name)
        match paramstore.get("nosubfolder"):
            case True:
                return BASEDIR / cm_folder_name
            case _:
                return BASEDIR / cm_folder_name / "Post"

    async def _make_unique_dir(self, base_dir: Path) -> Path:
        base_dir.mkdirp()
        clean_candidate: Path = await resolve_conflict_path(Path.cwd() / base_dir / self.folder_name)
        match paramstore.get("nosubfolder"):
            case True:
                return base_dir
            case _:
                clean_candidate.mkdirp()
                return clean_candidate
