import asyncio
import ctypes
import subprocess
from typing import Any
from pathlib import Path

from rich.console import Console
from rich.progress import SpinnerColumn, TextColumn, Progress

from berrizdown.lib.__init__ import container
from berrizdown.lib.load_yaml_config import CFG, ConfigLoader
from berrizdown.lib.pydecrypt import parse_keys, decrypt_mp4_file
from berrizdown.static.color import Color
from berrizdown.static.parameter import paramstore
from berrizdown.static.route import Route
from berrizdown.unit.handle.handle_log import setup_logging


logger = setup_logging("mux", "lavender")


def get_short_path_name(long_path: Path) -> str:
    """將 Windows 長路徑轉換為短路徑（8.3 格式），避免中文路徑問題"""
    if not isinstance(long_path, (str, Path)):
        raise TypeError("long_path must be a Path object or a string")

    long_path_str = str(Path(long_path).resolve())
    
    # 取得短路徑所需的緩衝區大小
    buffer_size = ctypes.windll.kernel32.GetShortPathNameW(long_path_str, None, 0)
    
    if buffer_size == 0:
        # 如果失敗，回傳原路徑
        return long_path_str
    
    # 建立緩衝區並取得短路徑
    buffer = ctypes.create_unicode_buffer(buffer_size)
    ctypes.windll.kernel32.GetShortPathNameW(long_path_str, buffer, buffer_size)
    
    return buffer.value


class FFmpegMuxer:
    base_dir: Path
    decryption_key: list[Any] | None

    def __init__(
        self,
        path: Path,
        isdrm: bool,
        dl_obj,
        decryption_key: list[str] | None = None,
        ):
        self.dl_obj :object = dl_obj
        self.base_dir: Path = path.parent
        self.decryption_key: list[str] | None = decryption_key
        self.key: str = None
        self.input_path: Path = None
        self.output_path: Path = path
        self.final_output_path: Path = path
        self.isdrm: bool = isdrm
        self.subs: dict[str, Path] = self.dl_obj.__dict__.get("subtitle") or {}
        self.short_input_output_path_dict: dict[str, str] = {}
        self.decrypted_files: list[Path] = []

    def cleanup_decrypted_files(self) -> None:
        for f in self.decrypted_files:
            try:
                Path(f).unlink(missing_ok=True)
            except Exception as e:
                logger.warning(f"Failed to remove decrypted file {f}: {e}")
        self.decrypted_files.clear()

    async def mux_main(self) -> bool:

        if paramstore.get("nodl") is True:
            logger.info(f"{Color.fg('light_gray')}Skip downloading{Color.reset()}")
            return True
        elif paramstore.get("skip_merge") is True:
            logger.info(f"{Color.fg('light_gray')}Skip muxing{Color.reset()}")
            return False
        elif paramstore.get("subs_only") is True:
            return False
        
        console: Console = Console()
        
        progress: Progress = Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            console=console,
        )
        loop: asyncio.AbstractEventLoop = asyncio.get_running_loop()
        
        try:
            if paramstore.get("noaudio") is True:
                track_tuple_type: tuple[str] = ("video",)
            elif paramstore.get("novideo") is True:
                track_tuple_type: tuple[str] = ("audio",)
            else:
                track_tuple_type: tuple[str, str] = ("video", "audio")

            for track_type in track_tuple_type:
                self.input_path: Path | None = getattr(self.dl_obj, track_type, None)
                if self.input_path is None:
                    continue

                if not self.input_path.exists():
                    return False

                if self.isdrm and self.decryption_key is not None:
                    await self.decryption_track(track_type, progress, loop)
        except Exception:
            logger.warning("Mux cancelled got cancelled signal")
            return False

        if self.decryption_key is None and self.isdrm is True:
            paramstore._store["no_key_drm"] = True
            logger.error("this is DRM Content but without decryption key, auto skip mux.")
            return False
        if paramstore.get("skip_mux") is True:
            return False
        elif paramstore.get("slice_path_fail") is True:
            logger.warning("No slice download skip mux.")
            return False
        elif paramstore.get("video_dl_cancelled") is True:
            return True
        elif paramstore.get("skip_mux") is True or paramstore.get("nodl") is True:
            return True
        else:
            video_short: str = get_short_path_name(self.dl_obj.video)
            audio_short: str = get_short_path_name(self.dl_obj.audio)
            output_short: str = get_short_path_name(self.final_output_path)
            self.short_input_output_path_dict: dict[str, str] = {
                "video": video_short,
                "audio": audio_short,
                "output": output_short,
            }
            return await self.choese_mux_tool(progress, loop)

    async def choese_mux_tool(self, progress: Progress, loop: asyncio.AbstractEventLoop):
        try:
            mux_tool: str = CFG["Container"]["mux"]
            mux_tool: str = mux_tool.upper()
        except AttributeError:
            ConfigLoader.print_warning("MUX", mux_tool, "PyAV")
            mux_tool = "PYAV"

        match mux_tool:
            case "FFMPEG":
                
                FFMPEG_path: Path = Route().ffmpeg
                if not FFMPEG_path.exists():
                    if paramstore.get("ffmpeg_path_ok") is True:
                        FFMPEG_path_str: str = "ffmpeg"
                    else:
                        logger.error(f"ffmpeg.exe not found at: {FFMPEG_path}")
                        return False
                else:
                    FFMPEG_path_str: str = get_short_path_name(FFMPEG_path)
                    
                cmd: list[str] = await self.build_ffmpeg_command(FFMPEG_path_str)

                try:
                    with progress:
                        task_id = progress.add_task(description="[cyan]Using FFmpeg mux...[/cyan]", total=None)
                        
                        result: subprocess.CompletedProcess = await loop.run_in_executor(
                            None,
                            lambda: subprocess.run(
                                cmd,
                                capture_output=True,
                                text=True,
                                encoding="utf-8",
                                errors="replace",
                            )
                        )
                        progress.update(task_id, description="[green]FFmpeg mux complete！[/green]")

                        if result.returncode != 0:
                            logger.error(f"FFmpeg multiplexing failed:\n{result.stderr}")
                            return False
                        self.cleanup_decrypted_files()
                        return True
                except Exception as e:
                    logger.error(f"FFmpeg mixing error: {str(e)}")
                    return False
                
            case "MKVTOOLNIX":
                
                MKVTOOLNIX_path: Path = Route().mkvmerge_path
                if not MKVTOOLNIX_path.exists():
                    if paramstore.get("mkvmerge_path_ok") is True:
                        MKVTOOLNIX_path_str: str = "mkvmerge"
                    else:
                        logger.error(f"mkvmerge.exe not found at: {MKVTOOLNIX_path}")
                        return False
                else:
                    MKVTOOLNIX_path_str: str = get_short_path_name(MKVTOOLNIX_path)
                
                if paramstore.get("novideo"):
                    cmd: list[str] = [
                        MKVTOOLNIX_path_str,
                        "-o",
                        self.short_input_output_path_dict.get("output"),
                        self.short_input_output_path_dict.get("audio"),
                    ]
                elif paramstore.get("noaudio"):
                    cmd: list[str] = [
                        MKVTOOLNIX_path_str,
                        "-o",
                        self.short_input_output_path_dict.get("output"),
                        self.short_input_output_path_dict.get("video"),
                    ]
                else:
                    cmd: list[str] = [
                        MKVTOOLNIX_path_str,
                        "-o",
                        self.short_input_output_path_dict.get("output"),
                        self.short_input_output_path_dict.get("video"),
                        self.short_input_output_path_dict.get("audio"),
                    ]

                # 如果有字幕，加入字幕混流參數
                if len(self.subs) != 0:
                    for lang in self.subs:
                        subtitle_short: str = get_short_path_name(self.subs.get(lang))
                        cmd.extend([
                            "--language", f"0:{lang}",
                            subtitle_short
                        ])
                        
                try:
                    with progress:
                        task_id = progress.add_task(description="[cyan]Using mkvmerge mux...[/cyan]", total=None)
                        
                        result: subprocess.CompletedProcess = await loop.run_in_executor(
                            None,
                            lambda: subprocess.run(
                                cmd,
                                capture_output=True,
                                text=True,
                                encoding="utf-8",
                                errors="replace",
                            )
                        )
                        progress.update(task_id, description="[green]mkvmerge mux complete！[/green]")

                    if result.returncode != 0:
                        logger.error(f"mkvmerge multiplexing failed:\n{result}")
                        return False
                    if paramstore.get("verbose"):
                        logger.info(f"{Color.fg('gray')}Mixed flow completed: {self.output_path}{Color.reset()}")
                    self.cleanup_decrypted_files()
                    return True
                except Exception as e:
                    logger.error(f"mkvmerge mixing error: {str(e)}")
                    return False

            case "PYAV":
                try:
                    with progress:
                        task_id = progress.add_task(description="[cyan]Using PyAV mux...[/cyan]", total=None)

                        result: bool = await loop.run_in_executor(
                            None,
                            lambda: self._mux_with_pyav(),
                        )

                        if result:
                            progress.update(task_id, description="[green]PyAV mux complete！[/green]")
                        else:
                            progress.update(task_id, description="[red]PyAV mux failed！[/red]")

                    if not result:
                        logger.error("PyAV multiplexing failed.")
                        return False
                    if paramstore.get("verbose"):
                        logger.info(f"{Color.fg('gray')}Mixed flow completed: {self.final_output_path}{Color.reset()}")
                    self.cleanup_decrypted_files()
                    return True
                except Exception as e:
                    logger.error(f"PyAV mixing error: {str(e)}")
                    return False
            case _:
                logger.error(f"Unsupported mux tool: {mux_tool}")
                return False

    async def decryption_track(self, track_type: str, progress: Progress, loop: asyncio.AbstractEventLoop) -> Path | None:
        """Handle decryption if needed and return final file path"""
        decryption_key: str = await self.process_decryption_key()
        decrypted_file: Path = self.input_path.parent / f"{track_type}_decrypted.{container}"

        self.key: str | None = decryption_key
        self.output_path: Path = Path(get_short_path_name(decrypted_file))
        
        if await self.decrypt(track_type, progress, loop):
            # 更新新的解密路徑到dataclass物件   
            self.dl_obj.audio = decrypted_file if track_type == "audio" else self.dl_obj.audio
            self.dl_obj.video = decrypted_file if track_type == "video" else self.dl_obj.video
            self.decrypted_files.append(decrypted_file)
            return decrypted_file
        return None

    async def process_decryption_key(self) -> str:
        if type(self.decryption_key) is list:
            key: str = " ".join([str(sublist).replace("[", "").replace("]", "") for sublist in self.decryption_key])
            return key
        elif type(self.decryption_key) is str:
            return self.decryption_key
        return ""

    async def decrypt(self, track_type: str, progress: Progress, loop: asyncio.AbstractEventLoop) -> bool:
        try:
            decryptionengine: str = CFG["Container"]["decryption-engine"]
            decryptionengine: str = decryptionengine.upper()
        except AttributeError:
            ConfigLoader.print_warning("decryption-engine", decryptionengine, "pydecrypt")
            # decryptionengine = "MP4DECRYPT"
            decryptionengine = "PYDECRYPT"
            
        input_short: str = get_short_path_name(self.input_path)
        
        match decryptionengine:
            case "MP4DECRYPT":
                return await self._decrypt_file_mp4decrypt(input_short, progress, track_type, loop)
            case "SHAKA_PACKAGER":
                return await self._decrypt_file_packager(input_short, progress, track_type, loop)
            case "PYDECRYPT":
                return await self._decrypt_file_pydecrypt(input_short, progress, track_type, loop)
            case _:
                ConfigLoader.print_warning("decryption-engine", decryptionengine, "pydecrypt")
                return await self._decrypt_file_packager(input_short, progress, track_type, loop)

    async def _decrypt_file_mp4decrypt(
        self, input_short: str, progress: Progress, track_type: str, loop: asyncio.AbstractEventLoop) -> bool:
        mp4decrypt_path: Path = Route().mp4decrypt_path
        if not mp4decrypt_path.exists():
            logger.error(f"mp4decrypt.exe not found at: {mp4decrypt_path}")
            return False

        try:
            mp4decrypt_short: str = get_short_path_name(mp4decrypt_path)
            
            # 分割 key 字串並為每個 key 添加 --key 參數
            key_parts: list[str] = self.key.split()
            key_args: list[str] = []
            for k in key_parts:
                key_args.extend(["--key", k])

            # 使用已存在的父資料夾 8.3 短路徑 + 純英文暫存檔名，避開 mp4decrypt 無法開啟韓文/emoji 路徑 (-6)
            parent_short: str = get_short_path_name(self.input_path.parent)
            temp_dec_path: Path = Path(parent_short) / f"temp_mp4dec_{track_type}.mp4"
            final_dec_path: Path = self.input_path.parent / f"{track_type}_decrypted.{container}"

            # 建立完整的命令
            command: list[str] = [mp4decrypt_short] + key_args + [input_short, str(temp_dec_path)]
            
            with progress:
                task_id = progress.add_task(
                        description=f"[cyan] mp4decrypt in progress: [/cyan][blue]{track_type}[/blue]", 
                    total=None
                )
                
                await loop.run_in_executor(
                    None, 
                    lambda: subprocess.run(
                        command,
                        check=True,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                    )
                )
                progress.update(task_id, description=f"")
                progress.remove_task(task_id)

            temp_dec_path.replace(final_dec_path)
            return True

        except subprocess.CalledProcessError as e:
            logger.error(f"Decryption failed: {e.stderr}")
            return False
        except Exception as e:
            logger.error(f"Unexpected error: {str(e)}")
            return False

    async def _decrypt_file_packager(
        self, input_short: str, progress: Progress, track_type: str, loop: asyncio.AbstractEventLoop) -> bool:
            packager_path: Path = Route().packager_path
            temp_ext = ".m4a" if track_type == "audio" else ".mp4"
            parent_short: str = get_short_path_name(self.input_path.parent)
            packager_output_path: Path = Path(parent_short) / f"temp_dec_{track_type}{temp_ext}"

            # 檢查路徑邏輯
            if not packager_path.exists():
                if paramstore.get("packager_path_ok") is True:
                    packager_path_str = "packager"
                else:
                    logger.error(f"shaka-packager.exe not found at: {packager_path}")
                    return False
            else:
                packager_path_str: str = get_short_path_name(packager_path)

            # 處理 Key 的邏輯
            key_lines: list[str] = self.key.strip().splitlines()
            key_args: list[str] = []
            for k in key_lines:
                try:
                    kid, value = k.strip().split(":")
                    key_args.extend(["--keys", f"key_id={kid}:key={value}"])
                except ValueError:
                    logger.error(f"Invalid key format: {k}")
                    return False

            # 建立完整的命令
            command: list[str] = [
                packager_path_str,
                f"input={input_short},stream_selector=0,output={packager_output_path}",
                "--enable_raw_key_decryption",
            ] + key_args

            try:
                logger.debug(f"Packager command: {' '.join(command)}")
                
                with progress:
                    task_id = progress.add_task(
                        description=f"[cyan]　shaca-packager in progress: [/cyan][blue]{track_type}[/blue]", 
                        total=None
                    )
                    
                    await loop.run_in_executor(
                        None,
                        lambda: subprocess.run(
                            command,
                            check=True,
                            capture_output=True,
                            text=True,
                            encoding="utf-8",
                            errors="replace",
                        )
                    )
                    
                    progress.update(task_id, description=f"")
                    progress.remove_task(task_id)

            except subprocess.CalledProcessError as e:
                logger.error(f"Packager failed (code={e.returncode}):\nSTDERR: {e.stderr}\nSTDOUT: {e.stdout}")
                return False
            except Exception as e:
                logger.exception(f"Unexpected error running packager: {e}")
                return False
            
            # 成功後.m4v 改回指定副檔名
            final_output_path: Path = self.input_path.parent / f"{track_type}_decrypted.{container}"
            try:
                packager_output_path.replace(final_output_path)
            except Exception as e:
                logger.error(f"Failed to rename {packager_output_path} to {final_output_path}: {e}")
                return False
                
            return True

    async def _decrypt_file_pydecrypt(
        self, input_short: str, progress: Progress, track_type: str,
        loop: asyncio.AbstractEventLoop
    ) -> bool:
        try:
            keys = [k.strip() for k in self.key.strip().splitlines()]
            keys_by_track, keys_by_kid = parse_keys(keys)

            with progress:
                task_id = progress.add_task(
                    f"[cyan]　pydecrypt in progress: [/cyan][blue]{track_type}[/blue]",
                    total=None,
                )

                await loop.run_in_executor(
                    None,
                    lambda: decrypt_mp4_file(
                        input_path=input_short,
                        output_path=str(self.output_path),
                        keys_by_track=keys_by_track,
                        keys_by_kid=keys_by_kid,
                    ),
                )

                progress.update(task_id)
                progress.remove_task(task_id)

            return True

        except Exception as e:
            logger.exception(f"pydecrypt failed: {e}")
            return False
    
    async def build_ffmpeg_command(self, FFMPEG_path: str) -> list[str]:
        lang_map = {
            "en": "eng",
            "ko": "kor",
            "zh": "zho",
            "ja": "jpn",
        }

        command: list[str] = [FFMPEG_path]

        # 記錄輸入檔案順序
        input_index = 0
        has_video = False
        has_audio = False

        # 加入 video
        if self.short_input_output_path_dict.get("video") and not paramstore.get("novideo"):
            command.extend(["-i", self.short_input_output_path_dict["video"]])
            has_video = True
            input_index += 1

        # 加入 audio
        if self.short_input_output_path_dict.get("audio") and not paramstore.get("noaudio"):
            command.extend(["-i", self.short_input_output_path_dict["audio"]])
            has_audio = True
            input_index += 1

        # 字幕起始 index
        subtitle_start_index = input_index

        # 加入字幕
        if len(self.subs) != 0 and container in ("mkv", "mp4", "m4v", "mov"):
            map_commands: list[str] = []
            is_mp4 = container != "mkv"

            for idx, (lang, subtitle_path) in enumerate(self.subs.items()):
                if not subtitle_path:
                    continue

                subtitle_short = get_short_path_name(subtitle_path)
                command.extend(["-i", subtitle_short])

                lang_short = (lang or "").strip().lower()[:2]
                lang_code = lang_map.get(lang_short, "und")

                map_commands.extend(["-map", f"{subtitle_start_index + idx}:s"])

                if is_mp4:
                    map_commands.extend([f"-c:s:{idx}", "mov_text"])
                else:
                    map_commands.extend(["-c:s", "copy"])

                map_commands.extend([f"-metadata:s:s:{idx}", f"language={lang_code}"])

            command.extend(map_commands)

        # 動態 map video/audio
        if has_video:
            command.extend(["-map", "0:v", "-c:v", "copy"])

        if has_audio:
            # 如果 video 存在，audio index 是 1；否則是 0
            audio_index = 1 if has_video else 0
            command.extend(["-map", f"{audio_index}:a", "-c:a", "copy"])

        # 通用參數
        command.extend([
            "-buffer_size", "32M",
            "-y",
            self.short_input_output_path_dict["output"],
        ])

        return command

    def _mux_with_pyav(self) -> bool:
        try:
            import heapq
            import io
            import os
            import re
            import struct
            import uuid
            from fractions import Fraction
            import av
        except ImportError:
            logger.error("PyAV is not installed.")
            return False

        output_path = self.short_input_output_path_dict.get("output")
        video_path = self.short_input_output_path_dict.get("video")
        audio_path = self.short_input_output_path_dict.get("audio")

        final_output_path = Path(self.final_output_path)
        temp_output_path = final_output_path.parent / f"temp_mux_{uuid.uuid4().hex[:8]}{final_output_path.suffix}"

        novideo = bool(paramstore.get("novideo"))
        noaudio = bool(paramstore.get("noaudio"))
        ext = final_output_path.suffix.lower().lstrip(".")

        # 固定容器分類
        is_mp4_family = ext in {"mp4", "mov", "m4v"}
        is_mkv = ext == "mkv"
        is_ts = ext == "ts"

        # ISO-639-2 (三字母，供 MP4 mdhd / MKV Language 元素使用)
        _LANG_TO_ISO639_2 = {
            "en": "eng",
            "ko": "kor",
            "zh-hans": "zho",
            "zh-hant": "zho",
            "ja": "jpn",
        }
        # IETF BCP-47 (供 Matroska LanguageIETF 使用，避免 zh-hans 被截断)
        _LANG_TO_IETF = {
            "en": "en",
            "ko": "ko",
            "zh-hans": "zhs",
            "zh-hant": "zht",
            "ja": "ja",
        }

        def _normalize_lang_2(lang: str) -> str:
            raw = str(lang or "").strip().lower().replace("_", "-")
            alias = {
                "zh": "zh-hans",
                "zh-cn": "zh-hans",
                "zh-hans-cn": "zh-hans",
                "zh-Hant": "zh-hant",
                "zh-sg": "zh-hans",
                "zho": "zh-hans",
                "chi": "zh-hans",
                "en-us": "en",
                "en-gb": "en",
                "eng": "en",
                "ko-kr": "ko",
                "kor": "ko",
                "ja-jp": "ja",
                "jpn": "ja",
            }
            raw = alias.get(raw, raw)
            if raw in {"en", "ko", "zh-hans", "ja"}:
                return raw
            logger.warning(f"PyAV mux: unknown language '{lang}', fallback to 'en'")
            return "en"

        def _set_stream_language(out_stream, lang2: str, is_mkv_stream: bool) -> None:
            iso2 = _LANG_TO_ISO639_2.get(lang2, "eng")
            ietf = _LANG_TO_IETF.get(lang2, "en")

            # 1) codecpar 語言（MP4 mdhd / MKV Language 元素的真正來源）
            try:
                out_stream.codecpar.language = iso2
            except Exception:
                pass
            try:
                out_stream.language = iso2
            except Exception:
                pass

            # 2) metadata 字典
            try:
                out_stream.metadata["language"] = lang2
            except Exception:
                pass
            try:
                out_stream.metadata["LANGUAGE"] = ietf
            except Exception:
                pass

            if is_mkv_stream:
                # Matroska 寫 IETF 標籤，避免 zh-hans 被截斷為三字母
                try:
                    out_stream.metadata["LanguageIETF"] = ietf
                except Exception:
                    pass

        def _build_minimal_tx3g_mp4() -> bytes:
            """在記憶體建立最小合法 MP4，僅包含空的 tx3g (mov_text) 軌道供 add_stream_from_template 使用"""
            def box(box_type: bytes, payload: bytes) -> bytes:
                return struct.pack(">I4s", 8 + len(payload), box_type) + payload

            tx3g_extradata = bytes.fromhex(
                "00000000"
                "01"
                "ff"
                "00000000"
                "0000000000000000"
                "00000000"
                "0001"
                "00"
                "12"
                "ffffffff"
                "00000012"
                "66746162"
                "0001"
                "0001"
                "05"
                "5365726966"
            )
            tx3g_entry = (
                struct.pack(">I4s", 8 + 8 + len(tx3g_extradata), b"tx3g")
                + b"\x00" * 6
                + struct.pack(">H", 1)
                + tx3g_extradata
            )

            ftyp = box(b"ftyp", b"isom" + struct.pack(">I", 512) + b"isomiso2mp41")
            mvhd = box(
                b"mvhd",
                struct.pack(">I", 0)
                + struct.pack(">II", 0, 0)
                + struct.pack(">II", 1000, 0)
                + struct.pack(">IH", 0x00010000, 0x0100)
                + b"\x00" * 10
                + struct.pack(">9I", 0x00010000, 0, 0, 0, 0x00010000, 0, 0, 0, 0x40000000)
                + b"\x00" * 24
                + struct.pack(">I", 2),
            )
            tkhd = box(
                b"tkhd",
                struct.pack(">I", 3)
                + struct.pack(">II", 0, 0)
                + struct.pack(">I", 1)
                + struct.pack(">I", 0)
                + struct.pack(">I", 0)
                + b"\x00" * 8
                + struct.pack(">HHH", 0, 0, 0)
                + struct.pack(">H", 0)
                + struct.pack(">9I", 0x00010000, 0, 0, 0, 0x00010000, 0, 0, 0, 0x40000000)
                + struct.pack(">II", 0, 0),
            )
            mdhd = box(
                b"mdhd",
                struct.pack(">I", 0)
                + struct.pack(">II", 0, 0)
                + struct.pack(">II", 1000, 0)
                + struct.pack(">HH", 0x55C4, 0),
            )
            hdlr = box(
                b"hdlr",
                struct.pack(">I", 0)
                + struct.pack(">I", 0)
                + b"sbtl"
                + b"\x00" * 12
                + b"SubtitleHandler\x00",
            )
            nmhd = box(b"nmhd", struct.pack(">I", 0))
            url_box = box(b"url ", struct.pack(">I", 1))
            dref = box(b"dref", struct.pack(">II", 0, 1) + url_box)
            dinf = box(b"dinf", dref)
            stsd = box(b"stsd", struct.pack(">II", 0, 1) + tx3g_entry)
            stts = box(b"stts", struct.pack(">II", 0, 0))
            stsc = box(b"stsc", struct.pack(">II", 0, 0))
            stsz = box(b"stsz", struct.pack(">III", 0, 0, 0))
            stco = box(b"stco", struct.pack(">II", 0, 0))
            stbl = box(b"stbl", stsd + stts + stsc + stsz + stco)
            minf = box(b"minf", nmhd + dinf + stbl)
            mdia = box(b"mdia", mdhd + hdlr + minf)
            trak = box(b"trak", tkhd + mdia)
            moov = box(b"moov", mvhd + trak)
            return ftyp + moov

        input_av = None
        input_aa = None
        in_v_file = None
        in_a_file = None
        sub_containers: list[tuple[str, av.container.InputContainer]] = []
        template_containers: list[av.container.InputContainer] = []
        output_container = None

        try:
            if not novideo and video_path:
                in_v_file = open(self.dl_obj.video, "rb")
                input_av = av.open(in_v_file)
            if not noaudio and audio_path:
                in_a_file = open(self.dl_obj.audio, "rb")
                input_aa = av.open(in_a_file)

            # 僅 MKV 需要開啟字幕容器透傳；TS / AVI 跳過內嵌字幕
            if is_mkv and self.subs:
                for lang, sub_path in self.subs.items():
                    lang2 = _normalize_lang_2(lang)  # 先歸一，保證後續寫入合法
                    try:
                        sc = av.open(str(sub_path))
                        if sc.streams.subtitles:
                            sub_containers.append((lang2, sc))
                        else:
                            sc.close()
                            logger.warning(f"PyAV mux: no subtitle stream in '{lang2}'")
                    except Exception as e:
                        logger.warning(f"PyAV mux: failed to open subtitle '{lang2}': {e}")
            elif is_ts and self.subs:
                logger.warning(
                    f"PyAV mux: container '.{ext}' does not support embedded SRT subtitles, skipping {len(self.subs)} subtitle(s)."
                )

            # 針對固定容器給予最佳 muxer options
            out_options: dict[str, str] = {}
            if ext in {"mp4", "m4v"}:
                out_options["movflags"] = "+faststart"

            output_container = av.open(str(temp_output_path), mode="w", options=out_options)

            def _make_gen(container, in_stream, out_stream, is_sub: bool = False):
                last_dts = None
                tb = float(in_stream.time_base)
                for pkt in container.demux(in_stream):
                    if pkt.dts is None:
                        continue
                    # 確保 pts 不會小於 dts
                    if pkt.pts is not None and pkt.pts < pkt.dts:
                        pkt.pts = pkt.dts
                    # 確保 dts 嚴格遞增（避免重複或倒退導致 returned 22）
                    if last_dts is not None and pkt.dts <= last_dts:
                        if is_sub:
                            continue
                        pkt.dts = last_dts + 1
                        if pkt.pts is not None and pkt.pts < pkt.dts:
                            pkt.pts = pkt.dts
                    last_dts = pkt.dts
                    t_sec = (pkt.dts if pkt.pts is None else min(pkt.dts, pkt.pts)) * tb
                    yield t_sec, pkt, out_stream

            def _parse_srt_to_mov_text_packets(sub_path: str, out_stream):
                raw_text = Path(sub_path).read_text(encoding="utf-8-sig", errors="replace")
                raw_text = raw_text.replace("\r\n", "\n").replace("\r", "\n")

                time_re = re.compile(
                    r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})"
                )

                def _to_ms(h, m, s, ms) -> int:
                    return ((int(h) * 3600 + int(m) * 60 + int(s)) * 1000) + int(ms)

                tb = Fraction(1, 1000)
                last_end_ms = 0
                cues = []

                for block in re.split(r"\n{2,}", raw_text.strip()):
                    lines = [ln.strip() for ln in block.split("\n") if ln.strip()]
                    if not lines:
                        continue
                    match = None
                    text_start_idx = 0
                    for idx, line in enumerate(lines):
                        m = time_re.search(line)
                        if m:
                            match = m
                            text_start_idx = idx + 1
                            break
                    if not match:
                        continue
                    start_ms = _to_ms(*match.groups()[:4])
                    end_ms = _to_ms(*match.groups()[4:])
                    if end_ms <= start_ms:
                        continue
                    text = "\n".join(lines[text_start_idx:])
                    text = re.sub(r"<[^>]+>", "", text).strip()
                    if not text:
                        continue
                    cues.append((start_ms, end_ms, text))

                cues.sort(key=lambda x: x[0])

                for start_ms, end_ms, text in cues:
                    if start_ms < last_end_ms:
                        start_ms = last_end_ms
                    if end_ms <= start_ms:
                        continue
                    duration_ms = end_ms - start_ms

                    payload = text.encode("utf-8")
                    if len(payload) > 0xFFFF:
                        payload = payload[:0xFFFF]
                    pkt_data = struct.pack(">H", len(payload)) + payload

                    pkt = av.Packet(pkt_data)
                    pkt.pts = start_ms
                    pkt.dts = start_ms
                    pkt.duration = duration_ms
                    pkt.time_base = tb
                    last_end_ms = end_ms
                    yield start_ms / 1000.0, pkt, out_stream

            generators = []

            # 視訊流：模板繼承 codecpar
            if input_av is not None and input_av.streams.video:
                in_v_stream = input_av.streams.video[0]
                out_v_stream = output_container.add_stream_from_template(in_v_stream)
                generators.append(_make_gen(input_av, in_v_stream, out_v_stream, is_sub=False))

            # 音訊流：模板繼承 codecpar
            if input_aa is not None and input_aa.streams.audio:
                in_a_stream = input_aa.streams.audio[0]
                out_a_stream = output_container.add_stream_from_template(in_a_stream)
                generators.append(_make_gen(input_aa, in_a_stream, out_a_stream, is_sub=False))

            # 字幕流 依容器類型分別處理，lang 強制歸一為四種規範值
            if is_mp4_family and self.subs:
                minimal_mp4 = _build_minimal_tx3g_mp4()
                for lang, sub_path in self.subs.items():
                    if not sub_path or not Path(str(sub_path)).exists():
                        continue
                    lang2 = _normalize_lang_2(lang)  # 強制歸一
                    tpl_c = av.open(io.BytesIO(minimal_mp4), format="mp4")
                    template_containers.append(tpl_c)
                    tpl_s = tpl_c.streams.subtitles[0]
                    out_s = output_container.add_stream_from_template(tpl_s)
                    _set_stream_language(out_s, lang2, is_mkv_stream=False)
                    generators.append(_parse_srt_to_mov_text_packets(str(sub_path), out_s))
            elif is_mkv:
                for lang2, sc in sub_containers:
                    in_s = sc.streams.subtitles[0]
                    out_s = output_container.add_stream_from_template(in_s)
                    _set_stream_language(out_s, lang2, is_mkv_stream=True)
                    generators.append(_make_gen(sc, in_s, out_s, is_sub=True))

            # 用 min-heap 依真實秒數交錯 mux
            heap = []
            seq = 0
            for gen in generators:
                item = next(gen, None)
                if item is not None:
                    t_sec, pkt, out_s = item
                    heapq.heappush(heap, (t_sec, seq, pkt, out_s, gen))
                    seq += 1

            while heap:
                _, _, pkt, out_s, gen = heapq.heappop(heap)
                pkt.stream = out_s
                output_container.mux(pkt)

                nxt = next(gen, None)
                if nxt is not None:
                    nt_sec, npkt, nout_s = nxt
                    heapq.heappush(heap, (nt_sec, seq, npkt, nout_s, gen))
                    seq += 1

            output_container.close()
            output_container = None

            if input_av is not None:
                input_av.close()
                input_av = None
            if in_v_file is not None:
                in_v_file.close()
                in_v_file = None
            if input_aa is not None:
                input_aa.close()
                input_aa = None
            if in_a_file is not None:
                in_a_file.close()
                in_a_file = None
            for _, sc in sub_containers:
                sc.close()
            sub_containers.clear()

            os.replace(temp_output_path, final_output_path)
            return True

        except Exception as e:
            logger.error(f"PyAV mux error: {e}")
            temp_output_path.unlink(missing_ok=True)
            return False

        finally:
            if output_container is not None:
                try:
                    output_container.close()
                except Exception:
                    pass
            if input_av is not None:
                try:
                    input_av.close()
                except Exception:
                    pass
            if in_v_file is not None:
                try:
                    in_v_file.close()
                except Exception:
                    pass
            if input_aa is not None:
                try:
                    input_aa.close()
                except Exception:
                    pass
            if in_a_file is not None:
                try:
                    in_a_file.close()
                except Exception:
                    pass
            for _, sc in sub_containers:
                try:
                    sc.close()
                except Exception:
                    pass
            for tpl_c in template_containers:
                try:
                    tpl_c.close()
                except Exception:
                    pass