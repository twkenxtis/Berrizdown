import asyncio
import shutil
from dataclasses import dataclass, field

import aiofiles

from berrizdown.lib.load_yaml_config import CFG
from berrizdown.lib.path import Path
from berrizdown.lib.processbar.processbar import MultiTrackProgressManager
from berrizdown.static.color import Color
from berrizdown.static.parameter import paramstore
from berrizdown.unit.handle.handle_log import setup_logging

logger = setup_logging("merge", "blush")


@dataclass
class MergeProgressState:
    track_type: str
    total_bytes: int
    completed_bytes: int = 0
    _owns_live: bool = field(default=False, init=False, repr=False, compare=False)
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False, compare=False)
    _manager: MultiTrackProgressManager = field(default_factory=MultiTrackProgressManager, repr=False, compare=False)
    _bar: object | None = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        self._bar = self._manager.create_merge_progress_bar(
            track_type=self.track_type,
            total_bytes=self.total_bytes,
            video_duration="",
        )
        if self._bar is not None and self._manager.live is None:
            self._manager.start()
            self._owns_live = True

    async def advance(self, delta_bytes: int) -> None:
        if self._bar is None:
            return
        async with self._lock:
            self.completed_bytes = min(self.total_bytes, self.completed_bytes + max(0, delta_bytes))
            self._bar.downloaded_mb = self.completed_bytes / (1024 * 1024)
            target = self.completed_bytes if self.total_bytes > 0 else 1
            self._bar.update(progress=target)

    async def finish(self) -> None:
        if self._bar is None:
            return
        async with self._lock:
            self.completed_bytes = self.total_bytes
            self._bar.downloaded_mb = self.total_bytes / (1024 * 1024)
            total_target = max(1, self.total_bytes)
            self._bar.total = total_target
            self._bar.update(progress=total_target)
            self._manager.update(force=True)

    def stop_if_owned(self) -> None:
        if self._owns_live:
            self._manager.stop()
            self._owns_live = False


class MERGE:
    MAX_CONCURRENCY: int = 4
    BUFFER_SIZE: int = 4 * 1024 * 1024

    @staticmethod
    async def save_subtitle(
        track_language: str, subtitle_str: str, subtitle_path: Path
    ) -> bool:
        subtitle_path.parent.mkdirp()
        try:
            async with aiofiles.open(subtitle_path, mode="w", encoding="utf-8") as f:
                await f.write(subtitle_str)
            if paramstore.get("verbose"):
                logger.info(
                    f"{Color.fg('light_gray')}{track_language} "
                    f"{Color.fg('sienna')}save to: {Color.fg('ash_gray')}{subtitle_path}{Color.reset()}"
                )
            return True
        except Exception as e:
            logger.error(f"{track_language} failed: {str(e)}")
            return False

    @staticmethod
    async def binary_merge(
        output_file: Path,
        init_files: list[Path],
        segments: list[Path],
        track_type: str,
    ) -> bool:
        temp_dir: Path = output_file.parent / f"temp_merging_{track_type}"
        temp_dir.mkdirp()
        progress_state: MergeProgressState | None = None

        try:
            # MPD init file
            if init_files:
                await asyncio.to_thread(shutil.copyfile, init_files[0], output_file)
                logger.debug(f"{track_type} init file copied")

            # 預先收集 size 避免後續重複 stat()
            seg_info: list[tuple[Path, int]] = [(p, p.stat().st_size) for p in segments]
            total_bytes: int = sum(size for _, size in seg_info)

            # 分塊
            chunk_size: int = 50
            chunks: list[list[tuple[Path, int]]] = [
                seg_info[i : i + chunk_size] for i in range(0, len(seg_info), chunk_size)
            ]

            semaphore: asyncio.Semaphore = asyncio.Semaphore(MERGE.MAX_CONCURRENCY)
            progress_state = MergeProgressState(track_type=track_type, total_bytes=total_bytes)
            loop = asyncio.get_running_loop()

            async def process_chunk(idx: int, chunk: list[tuple[Path, int]]) -> bool:
                try:
                    async with semaphore:
                        return await MERGE.process_chunk_python(
                            chunk,
                            temp_dir / f"chunk_{idx}.tmp",
                            progress_state,
                            idx,
                            loop,
                        )
                except asyncio.CancelledError:
                    return False

            try:
                results = await asyncio.gather(
                    *[process_chunk(idx, chunk) for idx, chunk in enumerate(chunks)],
                    return_exceptions=True,
                )
            except asyncio.CancelledError:
                return False

            for idx, result in enumerate(results):
                if isinstance(result, Exception):
                    logger.error(f"{track_type} chunk {idx} failed: {result}")
                    shutil.rmtree(temp_dir, ignore_errors=True)
                    return False

            await progress_state.finish()

            # 合併所有 chunk
            with open(output_file, "ab") as outfile:
                for idx in range(len(chunks)):
                    temp_file = temp_dir / f"chunk_{idx}.tmp"
                    if not temp_file.exists():
                        continue
                    try:
                        with open(temp_file, "rb") as infile:
                            shutil.copyfileobj(infile, outfile, length=MERGE.BUFFER_SIZE)
                    except KeyboardInterrupt:
                        return False

            shutil.rmtree(temp_dir, ignore_errors=True)
            if paramstore.get("verbose"):
                logger.info(
                    f"{Color.fg('light_gray')}{track_type} "
                    f"{Color.fg('sienna')}Merger completed: {Color.fg('ash_gray')}{output_file}{Color.reset()}"
                )
            return True

        except Exception as e:
            logger.error(f"{track_type} Merger failed: {str(e)}")
            shutil.rmtree(temp_dir, ignore_errors=True)
            return False
        finally:
            if progress_state is not None:
                progress_state.stop_if_owned()

    @staticmethod
    async def process_chunk_python(
        segments: list[tuple[Path, int]],
        temp_file: Path,
        progress_state: MergeProgressState,
        chunk_idx: int,
        loop: asyncio.AbstractEventLoop | None = None,
    ) -> bool:
        target_loop = loop or asyncio.get_running_loop()
        try:

            def copy_segments() -> None:
                with open(temp_file, "wb") as outfile:
                    for seg, size in segments:
                        with open(seg, "rb") as infile:
                            shutil.copyfileobj(infile, outfile, length=MERGE.BUFFER_SIZE)
                        fut = asyncio.run_coroutine_threadsafe(progress_state.advance(size), target_loop)
                        fut.result()

            await asyncio.to_thread(copy_segments)
            return True

        except Exception as e:
            logger.error(f"Failed to process chunk {chunk_idx}: {e}")
            return False
