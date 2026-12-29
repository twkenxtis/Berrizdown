import asyncio
import av
import socket
import random
import sys
import shutil
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Never, Optional, Union

import aiohttp
import aiofiles
from aiohttp import ClientTimeout, ClientResponse

from berrizdown.lib.__init__ import (
    use_proxy, container, dl_folder_name, resolve_conflict_path,
      OutputFormatter, File_date_time_formact, get_artis_list,
      printer_video_folder_path_info
    )
from berrizdown.lib.Proxy import Proxy
from berrizdown.lib.load_yaml_config import CFG, ConfigLoader
from berrizdown.lib.mux.merge import MERGE
from berrizdown.lib.mux.parse_hls import HLS_Paser, HLSContent, HLSSubTrack, HLSVariant
from berrizdown.lib.mux.parse_mpd import MediaTrack, MPDParser, SubtitleTrack
from berrizdown.lib.mux.playlist_selector import PlaylistSelector
from berrizdown.lib.mux.mux import FFmpegMuxer
from berrizdown.lib.path import Path
from berrizdown.lib.processbar.processbar import MultiTrackProgressManager
from berrizdown.lib.name_metadata import meta_name, video_p2p_name
from berrizdown.lib.save_json_data import save_json_data
from berrizdown.static.color import Color
from berrizdown.static.parameter import paramstore
from berrizdown.static.PlaybackInfo import PlaybackInfo
from berrizdown.static.PublicInfo import PublicInfo
from berrizdown.unit.__init__ import USERAGENT, FilenameSanitizer
from berrizdown.unit.date.date import video_start2end_time
from berrizdown.unit.sub.subprocess import SubtitleProcessor
from berrizdown.unit.handle.handle_log import setup_logging

logger = setup_logging("download", "peach")


progress_manager = MultiTrackProgressManager()



async def _get_random_proxy() -> str:
    """Select a random proxy from the proxy list, throttled to one call per second."""
    if use_proxy is not True:
        return ""
    
    raw: str = random.choice(Proxy._load_proxies())
    raw = raw.strip().rstrip(",")
    try:
        host, port, user, password = raw.split(":", maxsplit=3)
        proxy_url: str = f"http://{user}:{password}@{host}:{port}"
    except ValueError:
        proxy_url: str = raw
    return proxy_url


@dataclass
class DownloadObjection:
    video: Path = Path("")
    audio: Path = Path("")
    subtitle: dict[Union["HLSSubTrack", "SubtitleTrack"], Path] = field(default_factory=dict)
    task_info: Optional[object] = None


@dataclass
class DownloadProgress:
    """進度追蹤資料類別 / 與 ProgressBar 整合"""

    completed_segments: int = 0
    total_segments: int = 0
    current_bytes: int = 0
    speed_mbps: float = 0.0
    eta_seconds: float = 0.0


class MediaDownloader:
    """媒體下載器 - 支援多軌同時下載與進度顯示"""

    MB_IN_BYTES = 1024 * 1024

    def __init__(self, media_id: str, output_dir: str, video_duration: float, savejsondata: save_json_data) -> None:
        self.media_id: str = media_id
        self.base_dir: Path = Path(output_dir)
        self.video_duration: float = video_duration
        self.dl_obj: DownloadObjection = DownloadObjection()
        self.savejsondata: save_json_data = savejsondata

        self._session: Optional[aiohttp.ClientSession] = None
        self._session_lock: asyncio.Lock = asyncio.Lock()
        self._thread_pool: Optional[ThreadPoolExecutor] = None

    @property
    def thread_pool(self) -> ThreadPoolExecutor:
        if self._thread_pool is None:
            self._thread_pool = ThreadPoolExecutor(max_workers=4)
        return self._thread_pool
    
    async def _ensure_session(self) -> None:
        """確保 aiohttp session 存在 使用 Lock 避免 race condition"""
        async with self._session_lock:
            if self._session is not None and not self._session.closed:
                return

            connector = aiohttp.TCPConnector(
                limit=CFG["VideoDownload"]["connector_limit"],
                limit_per_host=CFG["VideoDownload"]["connector_limit_per_host"],
                ttl_dns_cache=CFG["VideoDownload"]["connector_ttl_dns_cache"],
                use_dns_cache=CFG["VideoDownload"]["connector_use_dns_cache"],
                keepalive_timeout=CFG["VideoDownload"]["connector_keepalive_timeout"],
                enable_cleanup_closed=CFG["VideoDownload"]["connector_enable_cleanup_closed"],
                force_close=False,
                family=socket.AF_INET,
                resolver=aiohttp.AsyncResolver(),
            )

            timeout = ClientTimeout(
                total=CFG["VideoDownload"]["timeout_total"],
                connect=CFG["VideoDownload"]["timeout_connect"],
                sock_read=CFG["VideoDownload"]["timeout_sock_read"],
                sock_connect=CFG["VideoDownload"]["timeout_sock_connect"],
            )

            self._session = aiohttp.ClientSession(
                connector=connector,
                timeout=timeout,
                headers={
                    "user-agent": USERAGENT,
                    "accept": "*/*",
                    "accept-encoding": "gzip, deflate, br",
                    "connection": "keep-alive",
                },
                cookie_jar=aiohttp.DummyCookieJar(),
                auto_decompress=True,
                read_bufsize=256 * 1024,
            )

    async def close(self) -> None:
        """關閉 session 與 thread pool 釋放所有資源"""
        if self._session and not self._session.closed:
            await self._session.close()
        if self._thread_pool is not None:
            self._thread_pool.shutdown(wait=True)
            self._thread_pool = None

    async def download_file(self, url: str, save_path: Path) -> bool:
        """下載單一檔案 失敗時使用指數退避重試"""
        save_path.parent.mkdirp()
        max_retries: int = int(CFG["VideoDownload"]["max_retries"])

        for attempt in range(max_retries):
            await self._ensure_session()
            assert self._session is not None

            try:
                return await self.attempt_download(url, save_path, attempt)

            except asyncio.CancelledError:
                await self.cancel_cleanup(url, save_path)
                return False

            except (TimeoutError, aiohttp.ClientError) as exc:
                logger.warning(f"Download attempt {attempt + 1} failed: {exc}")
                if attempt + 1 < max_retries:
                    await asyncio.sleep(2 ** (attempt + 1))
                else:
                    logger.error(f"Download failed after {max_retries} retries: {url}")
                    return False

            except Exception as exc:
                if str(exc) == "Connection closed.":
                    return False
                logger.error(f"Unexpected error during download: {exc}")

        return False

    async def attempt_download(self, url: str, save_path: Path, attempt: int) -> bool:
        """發出單次 GET 請求並串流寫入磁碟"""
        proxy: str = await _get_random_proxy() or ""

        async with self._session.get(url, proxy=proxy) as response:
            if response.status not in (200, 206):
                logger.warning(
                    f"Request failed with status {response.status}, "
                    f"retrying (attempt {attempt + 1})..."
                )
                await asyncio.sleep(2 ** (attempt + 1))
                return False

            await self.stream_to_disk(response, save_path)
            return True
    
    async def stream_to_disk(
        self,
        response: aiohttp.ClientResponse,
        save_path: Path,
    ) -> None:
        async with aiofiles.open(save_path, "wb") as fh:
            async for chunk in response.content.iter_chunked(32 * 1024):
                await fh.write(chunk)

    async def cancel_cleanup(self, url: str, save_path: Path) -> None:
        progress_manager.remove_all_progress_bars()
        await self.close()
        try:
            if save_path.exists():
                save_path.unlink()
                logger.info(
                    f"{Color.fg('yellow_ochre')}Successfully removed "
                    f"{Color.fg('denim')}{save_path}{Color.reset()}"
                )
        except OSError as exc:
            logger.warning(f"Failed to remove file {save_path}: {exc}")
        logger.info(f"Download cancelled: {url}")
        
    def check_download_dir(self, folder_path: Path) -> bool:
        """檢查下載目錄是否存在"""
        if not folder_path.exists():
            paramstore.set("slice_path_fail", True)
            logger.warning(
                f"{Color.fg('light_gray')}Fail to create directory"
                f"{Color.reset()}: {folder_path}"
            )
            return False
        return True

    def mada_track_dir_path(
        self,
        track_type: str,
        track: Union[MediaTrack, HLSVariant, HLSSubTrack, SubtitleTrack],
        ) -> Path:
        """生成軌道的目錄路徑"""
        if track_type == "subtitle":
            return self.base_dir / track_type / track.language
        return self.base_dir / track_type

    async def merge_track(
        self,
        track_type: str,
        track: Union[MediaTrack, HLSVariant, HLSSubTrack, SubtitleTrack],
    ) -> bool:
        """合併初始化檔與所有分段 依軌道類型分派至對應合併方法"""
        track_dir: Path = self.mada_track_dir_path(track_type, track)

        init_files: list[Path] = list(track_dir.glob(f"init_{track_type}.*"))

        if not init_files:
            if paramstore.get("mpd_audio") is True and track_type == "audio":
                logger.warning(f"Could not find {track_type} initialization file")
                return False
            if paramstore.get("mpd_video") is True and track_type == "video":
                logger.warning(f"Could not find {track_type} initialization file")
                return False

        segments: list[Path] = sorted(
            [
                p for p in track_dir.glob("seg_*.*")
                if len(p.stem.split("_")) == 3 and p.stem.split("_")[2].isdigit()
            ],
            key=lambda x: int(x.stem.split("_")[2]),
        )

        if not segments:
            if paramstore.get("mpd_audio") is True and track_type == "audio":
                logger.warning(f"No {track_type} fragment files found")
                return False
            if paramstore.get("mpd_video") is True and track_type == "video":
                logger.warning(f"No {track_type} fragment files found")
                return False

        if track_type == "subtitle":
            return await self.merge_subtitle_track(track, init_files, segments)

        return await self.merge_media_track(track_type, init_files, segments)

    async def merge_media_track(
        self,
        track_type: str,
        init_files: list[Path],
        segments: list[Path],
    ) -> bool:
        """二進位合併 video / audio 分段"""
        result: bool = await MERGE.binary_merge(self.base_dir / f"{track_type}.{container}", init_files, segments, track_type)
        logger.debug(
            f"{Color.fg('light_gray')}Merge {track_type} tracks: "
            f"{len(segments)} segments{Color.reset()}"
        )

        if result:
            if track_type == "audio":
                self.dl_obj.audio = self.base_dir / f"{track_type}.{container}"
            elif track_type == "video":
                self.dl_obj.video = self.base_dir / f"{track_type}.{container}"

        return result

    async def merge_subtitle_track(
        self,
        track: Union[MediaTrack, HLSVariant, HLSSubTrack, SubtitleTrack],
        init_files: list[Path],
        segments: list[Path],
    ) -> bool:
        """處理字幕軌道並輸出 .srt 檔案"""
        subtitle_str: str = SubtitleProcessor(track, segments).process_subtitle(init_files)

        subtitle_path: Path = self.base_dir / f"{self.savejsondata.sub_meta(track.language)}.srt"
        if paramstore.get("nosubfolder") is True:
            subtitle_path = subtitle_path.parent / subtitle_path.name

        subtitle_path: Path = await resolve_conflict_path(subtitle_path)
        result: bool = await MERGE.save_subtitle(track.language, subtitle_str, subtitle_path)

        if result:
            # 如果使用者使用--ss --to字幕軌道拆分下合併完才能得知實際的字幕是否存在
            # 如果實際下載後字幕檔位元組為零, 則不添加到成功的self.dl.obj.subtitle字典中
            try:
                if subtitle_path.stat().st_size > 0:
                    self.dl_obj.subtitle[track.language] = subtitle_path
            except OSError:
                pass

        return result

    async def download_track(
        self,
        track: Union[MediaTrack, HLSVariant, HLSSubTrack, SubtitleTrack],
        track_type: str,
        progress_manager: MultiTrackProgressManager,
    ) -> bool:
        """建立軌道目錄 先下載 init 再啟動分段下載"""
        track_dir: Path = self.mada_track_dir_path(track_type, track)

        try:
            track_dir.mkdir(parents=True, exist_ok=True)
        except (FileNotFoundError, OSError) as exc:
            logger.info(
                f"{Color.bg('firebrick')}The folder name may contain spaces or "
                f"illegal characters and cannot meet the specifications.{Color.reset()}"
            )
            paramstore.set("slice_path_fail", True)
            logger.error(exc)
            return False

        if not self.check_download_dir(track_dir):
            return False

        # 下載初始化片段（init segment）
        init_path: Path = track_dir / f"init_{track_type}{Path(track.init_url).suffix}"
        is_init_url: bool = track.init_url.rstrip("/").split("/")[-1].split(".")[0] == "init"
        is_mp4: bool = track.mime_type in ("video/mp4", "audio/mp4", "application/mp4")

        if is_init_url and is_mp4:
            if not await self.download_file(track.init_url, init_path):
                logger.error(f"{track_type} initialization file download failed")
                return False

        if paramstore.get("verbose"):
            logger.info(
                f"{Color.fg('light_gray')}Start downloading{Color.reset()} "
                f"{Color.bg('cyan')}{track_type}{Color.reset()} track: "
                f"{Color.fg('cyan')}{track.id}{Color.reset()}"
            )

        if track.segment_urls:
            return await self.batch_download_segments(
                track, track_dir, track_type, progress_manager
            )

        return True

    async def batch_download_segments(
        self,
        track: Union[MediaTrack, HLSVariant, HLSSubTrack, SubtitleTrack],
        track_dir: Path,
        track_type: str,
        progress_manager: MultiTrackProgressManager,
    ) -> bool:
        """並行下載所有分段 透過 semaphore 控制併發數 並即時更新進度條"""
        total: int = len(track.segment_urls)
        success_count: int = 0
        semaphore: asyncio.Semaphore = asyncio.Semaphore(CFG["VideoDownload"]["semaphore"])
        progress_lock: asyncio.Lock = asyncio.Lock()

        progress: DownloadProgress = DownloadProgress(
            total_segments=total,
            completed_segments=0,
            current_bytes=0,
        )

        duration_label: str = (
            f"{int(self.video_duration / 60)} min "
            f"{int(self.video_duration % 60)} sec"
        )
        progress_bar = progress_manager.create_progress_bar(
            track_type, total, duration_label
        )

        async def _download_segment(index: int, url: str) -> bool:
            async with semaphore:
                seg_path: Path = track_dir / f"seg_{track_type}_{index}{Path(url).suffix}"
                success: bool = await self.download_file(url, seg_path)
                async with progress_lock:
                    progress.completed_segments += 1
                return success

        coros = [
            _download_segment(i, url)
            for i, url in enumerate(track.segment_urls)
        ]

        try:
            for fut in asyncio.as_completed(coros):
                success: bool = await fut
                success_count += int(success)
                progress_bar.update(download_progress=progress)
        except asyncio.CancelledError:
            progress_manager.remove_all_progress_bars()
            await self.close()
            logger.info("Download cancelled")
            return False

        return success_count == total

    async def download_content(
        self,
        mpd_content: Union[MediaTrack, HLSVariant, HLSSubTrack, SubtitleTrack],
    ) -> tuple[bool, DownloadObjection]:
        """下載所有軌道內容 完成後自動合併並清理資源"""
        try:
            track_tasks: list[tuple[str, Union[MediaTrack, HLSVariant, HLSSubTrack, SubtitleTrack]]] = (
                self.build_track_tasks(mpd_content)
            )

            if track_tasks:
                progress_manager.start()

            dl_tasks = [
                self.download_track(track, track_type, progress_manager)
                for track_type, track in track_tasks
            ]

            if dl_tasks:
                results = await asyncio.gather(*dl_tasks, return_exceptions=True)
                for res in results:
                    if isinstance(res, asyncio.CancelledError):
                        await self.close()
                        sys.exit(1)
                    if isinstance(res, Exception):
                        logger.error(f"Track download error: {res}")

            if track_tasks:
                progress_manager.stop()

            if paramstore.get("skip_merge") is True:
                logger.info(
                    f"{Color.fg('light_gray')}Skip merge because --skip-merge is "
                    f"{Color.fg('cyan')}True{Color.reset()}"
                )
                return False, self.dl_obj
            progress_manager.reset()
            return await self.merge_all_tracks(mpd_content, track_tasks)

        finally:
            await self.close()

    def build_track_tasks(
        self,
        mpd_content: Union[MediaTrack, HLSVariant, HLSSubTrack, SubtitleTrack],
    ) -> list[tuple[str, Union[MediaTrack, HLSVariant, HLSSubTrack, SubtitleTrack]]]:
        """依下載模式建立軌道任務清單"""
        track_tasks: list[tuple[str, Union[MediaTrack, HLSVariant, HLSSubTrack, SubtitleTrack]]] = []

        if paramstore.get("subs_only") is True:
            logger.info(f"{Color.fg('tomato')}【Subs only mode】{Color.reset()}")
            if mpd_content.sub_track:
                for sub in mpd_content.sub_track:
                    track_tasks.append(("subtitle", sub))
        else:
            if mpd_content.audio_track:
                track_tasks.append(("audio", mpd_content.audio_track))
            if mpd_content.video_track:
                track_tasks.append(("video", mpd_content.video_track))
            if mpd_content.sub_track:
                for sub in mpd_content.sub_track:
                    track_tasks.append(("subtitle", sub))

        return track_tasks

    async def merge_all_tracks(
        self,
        mpd_content: Union[MediaTrack, HLSVariant, HLSSubTrack, SubtitleTrack],
        track_tasks: list[tuple[str, Union[MediaTrack, HLSVariant, HLSSubTrack, SubtitleTrack]]],
    ) -> tuple[bool, DownloadObjection]:
        """依序合併 video audio，subtitle軌道併發合併"""
        merge_results: list[bool] = []

        if mpd_content.video_track:
            merge_results.append(await self.merge_track("video", mpd_content.video_track))
        if mpd_content.audio_track:
            merge_results.append(await self.merge_track("audio", mpd_content.audio_track))

        if mpd_content.sub_track:
            for sub in mpd_content.sub_track:
                try:
                    res = await self.merge_track("subtitle", sub)
                    merge_results.append(res)
                except Exception as e:
                    logger.error(f"Subtitle merge error: {e}")
                    merge_results.append(False)

        if all(merge_results):
            self.dl_obj.task_info = track_tasks

        return all(merge_results), self.dl_obj


class Start_Download_Queue:
    def __init__(
        self,
        decryption_key: list[str],
        public_info: PublicInfo,
        playback_info: PlaybackInfo,
        raw_mpd: ClientResponse,
        raw_hls: str,
        community_name: str,
        custom_community_name: str,
    ) -> None:
        self.decryption_key: list[str] = decryption_key
        self.public_info: PublicInfo = public_info
        self.playback_info: PlaybackInfo = playback_info
        self.raw_mpd: ClientResponse = raw_mpd
        self.raw_hls: str = raw_hls
        self.community_name: str = community_name
        self.custom_community_name: str = custom_community_name
        self.dl_obj: DownloadObjection = None

    async def task_of_info(
        self,
        output_dir: Path,
        custom_community_name: str,
        community_name: str,
        playlist_content: MediaTrack | HLSVariant | HLSSubTrack | SubtitleTrack,
    ) -> "save_json_data":
        savejsondata: save_json_data = save_json_data(
            output_dir,
            custom_community_name,
            community_name,
            self.public_info,
            self.playback_info,
        )
        await asyncio.gather(
            savejsondata.mpd_to_folder(self.raw_mpd),
            savejsondata.hls_to_folder(self.raw_hls),
            savejsondata.json_data_to_folder(),
            savejsondata.play_list_to_folder(playlist_content),
            savejsondata.dl_thumbnail(),
        )
        return savejsondata

    async def start_request_download(
        self,
        output_dir: Path,
        playlist_content: MediaTrack | HLSVariant | HLSSubTrack | SubtitleTrack,
        savejsondata: save_json_data,
    ) -> tuple[bool, DownloadObjection]:
        self.downloader: MediaDownloader = MediaDownloader(self.public_info.media_id, output_dir, self.playback_info.duration, savejsondata)
        success, dl_obj = await self.downloader.download_content(playlist_content)
        if success is False and not paramstore.get("skip_merge") is True:
            raise RuntimeWarning("an any content not succeeded")
        return dl_obj

    async def video_meta_name(self) -> tuple[str, dict]:
        video_meta: dict[str, str] = meta_name(
            File_date_time_formact(self.public_info, "VOD_LIVE").vod_live_time_str(),
            self.public_info.title,
            self.custom_community_name,
            get_artis_list(self.public_info.artists),
        )
        return OutputFormatter(CFG["output_template"]["video"]).format(video_meta), video_meta
    
    async def start_download_queue(self, playlist_content: MediaTrack | HLSVariant | HLSSubTrack | SubtitleTrack) -> None:
        """協調資料夾創建、資訊儲存、下載和後續處理的整個流程"""
        if playlist_content is None:
            logger.error("Failed to parse Playlist.")
            return
        
        if paramstore.get("savedir") is not None:
            output_dir: Path = Path(paramstore.get("savedir")).parent / FilenameSanitizer.sanitize_filename(Path(paramstore.get("savedir")).name) / self.custom_community_name / "Videos"
        else:
            output_dir: Path = Path.cwd() / Path(dl_folder_name) / self.custom_community_name / "Videos"

        video_meta_name, video_meta = await self.video_meta_name()
        output_dir: Path = await resolve_conflict_path(Path(output_dir) / video_meta_name)
        if paramstore.get("nosubfolder") is True:
            output_dir = Path(*[p for p in output_dir.parent.parts if p != "Videos"])
        output_dir.mkdirp()

        if output_dir is not None and output_dir.exists():
            savejsondata: save_json_data = await self.task_of_info(output_dir, self.custom_community_name, self.community_name, playlist_content)
            dl_obj = await self.start_request_download(output_dir, playlist_content, savejsondata)
            self.dl_obj: DownloadObjection = dl_obj

            stack = [v for k, v in self.dl_obj.__dict__.items() if k != "task_info" and str(v) != "."]

            video_file_name: str = await video_p2p_name(video_meta, self.get_media_info(stack))
            video_file_path: Path = await resolve_conflict_path(Path(output_dir) / video_file_name)

            muxer: FFmpegMuxer = FFmpegMuxer(video_file_path, self.playback_info.is_drm, self.dl_obj, self.decryption_key)
            if not await muxer.mux_main() and not (paramstore.get("skip_merge") or paramstore.get("skip_mux") or paramstore.get("subs_only")):
                raise RuntimeError("Mux Fail")

            if any(paramstore.get(k) for k in ("skip_merge", "skip_mux", "no_key_drm")) or (
                paramstore.get("clean_dl") is False
            ):
                self.put_console_output(
                    video_file_path,
                    str(stack),
                    f"{Color.fg('light_mint')}Save-to-dir {Color.reset()}",
                )
                if paramstore.get("subs_only"):
                    for sub_path in (self.dl_obj.__dict__.get("subtitle") or {}).values():
                        sub_path = Path(sub_path)
                        self.put_console_output(
                            sub_path,
                            sub_path.name,
                            f"{Color.fg('light_mint')}Subtitle {Color.reset()}",
                        )
            else:
                folders, kept_subs = set(), []
                while stack:
                    match stack.pop():
                        case Path() as p if p.name:
                            folders |= ({p.parent} if p.parent.name in {"subtitle", "video", "audio"} else set()) | {
                                p.parent / d for d in {"subtitle", "video", "audio"} if (p.parent / d).is_dir()
                            }
                            if paramstore.get("keep-subs") is True and p.is_file() and p.suffix.lower() in {".srt", ".vtt", ".ttml"}:
                                if p not in kept_subs:
                                    kept_subs.append(p)
                            elif not paramstore.get("subs_only") or p.parent.name in {"video", "audio"}:
                                shutil.rmtree(p, ignore_errors=True) if p.is_dir() else p.unlink(missing_ok=True)
                        case dict() as d:
                            stack += d.values()
                        case list() | tuple() | set() as c:
                            stack += c

                for folder in folders:
                    shutil.rmtree(folder, ignore_errors=True)

                sub_paths = (self.dl_obj.__dict__.get("subtitle") or {}).values()
                if paramstore.get("subs_only"):
                    for sub_path in sub_paths:
                        self.put_console_output(Path(sub_path), Path(sub_path).name, f"{Color.fg('light_mint')}Subtitle {Color.reset()}")
                else:
                    self.put_console_output(video_file_path, video_file_path.name, f"{Color.fg('light_mint')}Video {Color.reset()}")
                    if paramstore.get("keep-subs") is True:
                        for sub_file_path in dict.fromkeys(kept_subs + [Path(s) for s in sub_paths if Path(s).exists()]):
                            if sub_file_path.exists():
                                self.put_console_output(sub_file_path, sub_file_path.name, f"{Color.fg('light_mint')}Subtitle {Color.reset()}")

        else:
            logger.error("Failed to create output directory.")
            raise ValueError("No output directory")

    def get_media_info(self, stack: list[Path]) -> dict:
        info = {}

        for p in stack:
            if not isinstance(p, Path) or p.suffix.lower() not in {
                ".mkv", ".mp4", ".m4v", ".ts", ".mov"
            }:
                continue

            with av.open(str(p)) as container:
                for s in container.streams:
                    ctx = s.codec_context

                    if s.type == "video" and "video_codec" not in info:
                        info |= {
                            "video_codec": ctx.name,
                            "width": ctx.width,
                            "height": ctx.height,
                            "fps": float(s.average_rate) if s.average_rate else None,
                            "pix_fmt": ctx.pix_fmt,
                            "profile": ctx.profile,
                        }

                    elif s.type == "audio" and "audio_codec" not in info:
                        info |= {
                            "audio_codec": ctx.name,
                            "channels": ctx.channels,
                            "channel_layout": ctx.layout.name if ctx.layout else None,
                            "sample_rate": ctx.sample_rate,
                        }
        return info

    async def run_dl(self) -> Never:
        start_time = None
        end_time = None

        v_resolution_choice, a_resolution_choice, video_codec = ConfigLoader._check_hls_dash(CFG)

        if paramstore.get("start_time") is not None:
            start_time: float = self._video_start2end_time(paramstore.get("start_time"))
        if paramstore.get("end_time") is not None:
            end_time: float = self._video_start2end_time(paramstore.get("end_time"))
            
        hls_content: HLSContent = await HLS_Paser().parse_playlist(self.raw_hls, self.playback_info.hls_playback_url)
        if self.raw_mpd is None:
            mpd_parser = None
            mpd_content = None
        else:
            mpd_parser: MPDParser = MPDParser(self.raw_mpd, self.playback_info.dash_playback_url)
            mpd_content: MediaTrack | HLSVariant | HLSSubTrack | SubtitleTrack = await mpd_parser.parse_all_tracks()

        if self.playback_info.drm_info is None or self.playback_info.drm_info == {}:
            selector: PlaylistSelector = PlaylistSelector(hls_content, mpd_content, "all", start_time, end_time)
        else:
            selector: PlaylistSelector = PlaylistSelector(hls_content, mpd_content, "mpd", start_time, end_time)
            
        match paramstore.get("get_v_list"):
            case True:
                PlaylistSelector(hls_content, mpd_content, "all", start_time, end_time).print_parsed_content()
            case _:
                if paramstore.get("subs_only") is True:
                    playlist_content: HLSSubTrack | SubtitleTrack = await selector.select_tracks("None", "None", "H264", paramstore.get("slang"))
                else:
                    playlist_content: MediaTrack | HLSVariant | HLSSubTrack | SubtitleTrack = await selector.select_tracks(
                        v_resolution_choice, a_resolution_choice, video_codec, paramstore.get("slang"))

                if paramstore.get("nodl") is True:
                    logger.info(f"{Color.fg('light_gray')}Skip downloading{Color.reset()}")
                else:
                    await self.start_download_queue(playlist_content)
                        
    def _video_start2end_time(self, time: float | int | str) -> float:
        sort_time: float = video_start2end_time(time)
        return sort_time

    def put_console_output(self, new_path: Path, file_name: str, TAG: str) -> None:
        printer_video_folder_path_info(new_path, file_name, f"{TAG} ")
