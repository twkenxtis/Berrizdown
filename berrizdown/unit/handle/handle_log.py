import concurrent.futures
import gzip
import logging
import os
import re
import shutil
import sys
import threading
from logging import Formatter, Logger, LogRecord, StreamHandler
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path
from typing import Any

import yaml

from berrizdown.static.color import Color

try:
    from berrizdown.static.route import Route
except FileNotFoundError as e:
    print(f"{Color.bg('ruby')}File not found error:{Color.reset()}{Color.fg('gold')} {e}{Color.reset()}")
    sys.exit(0)


YAML_PATH: Path = Route().YAML_path


try:
    with open(YAML_PATH, encoding="utf-8") as f:
        CFG: dict[str, Any] = yaml.safe_load(f)
except FileNotFoundError:
    # 若檔案遺失，回落到最小設定
    CFG = {
        "logging": {
            "level": "INFO",
            "format": "%(asctime)s [%(levelname)s] [%(name)s] %(message)s",
        }
    }
    print(
        f"Log warning not found {YAML_PATH}. Try use default config: {CFG}",
        file=sys.stderr,
    )


LOGGING_LEVEL = CFG["logging"]["level"]
LOGGING_FORMAT = CFG["logging"]["format"]

# 共用的 httpx 檔案 handler 單例，避免多次呼叫 setup_logging() 時洩漏執行緒池與檔案句柄
_httpx_file_handler: "NonBlockingFileHandler | None" = None
_httpx_init_lock = threading.Lock()


class NonBlockingFileHandler(TimedRotatingFileHandler):
    """使用執行緒池的非阻塞輪轉檔案處理器，支援備份壓縮"""

    _executor: concurrent.futures.ThreadPoolExecutor
    _writer_lock: threading.Lock

    def __init__(self, *args: Any, compress: bool = True, **kwargs: Any) -> None:
        self.compress = compress
        super().__init__(*args, **kwargs)
        self._executor = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="log_writer")
        self._writer_lock = threading.Lock()

        if self.compress:
            self.namer = self._gzip_namer
            self.rotator = self._gzip_rotator

    @staticmethod
    def _gzip_namer(default_name: str) -> str:
        return f"{default_name}.gz"

    @staticmethod
    def _gzip_rotator(source: str, dest: str) -> None:
        try:
            with open(source, "rb") as f_in, gzip.open(dest, "wb") as f_out:
                shutil.copyfileobj(f_in, f_out)
            Path(source).unlink(missing_ok=True)
        except Exception as e:
            print(f"Log gz fail: {e}", file=sys.stderr)

    def getFilesToDelete(self) -> list[str]:
        """覆寫以支援壓縮後的 .gz 備份檔清理，讓 backupCount 正常生效"""
        dir_name, base_name = os.path.split(self.baseFilename)
        file_names = os.listdir(dir_name)
        result = []
        prefix = f"{base_name}."
        plen = len(prefix)
        for file_name in file_names:
            if not file_name.startswith(prefix):
                continue
            suffix = file_name[plen:]
            if self.compress and suffix.endswith(".gz"):
                suffix = suffix[:-3]
            if self.extMatch.match(suffix):
                result.append(os.path.join(dir_name, file_name))
        if len(result) < self.backupCount:
            return []
        result.sort()
        return result[: len(result) - self.backupCount]

    def emit(self, record: LogRecord) -> None:
        """在主執行緒中格式化並非同步提交寫入"""
        try:
            msg = self.format(record)
            self._executor.submit(self._sync_write, record, msg)
        except Exception as e:
            print(f"Log emit got error: {e}", file=sys.stderr)

    def _sync_write(self, record: LogRecord, message: str) -> None:
        """若需要則執行輪轉，然後寫入"""
        try:
            with self._writer_lock:
                if self.shouldRollover(record):
                    self.doRollover()

                if self.stream is None:
                    self.stream = self._open()

                self.stream.write(message + "\n")
                self.stream.flush()
        except Exception as e:
            print(f"Log doing write got error: {e}", file=sys.stderr)
            print("\nCheck if multiple scripts are enabled?", file=sys.stderr)

    def close(self) -> None:
        try:
            self._executor.shutdown(wait=True)
            with self._writer_lock:
                if getattr(self, "stream", None):
                    self.stream.close()
                    self.stream = None
        except Exception:
            pass
        super().close()


class ColoredConsoleFormatter(Formatter):
    """自訂格式化器，根據等級套用顏色，無內部駭客；log_color 用於模組名稱顏色"""

    def __init__(
        self,
        fmt: str | None = None,
        log_color: str | None = None,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        if fmt is None:
            fmt = LOGGING_FORMAT
        super().__init__(fmt, *args, **kwargs)
        self.log_color = log_color

    def format(self, record: LogRecord) -> str:
        level = record.levelname
        name = record.name
        message = record.getMessage()

        if level == "INFO":
            level_color = Color.fg("light_gray")
            msg_color = Color.fg("light_gray")
        elif level == "WARNING":
            level_color = Color.fg("gold")
            msg_color = Color.fg("gold")
        elif level in {"ERROR", "CRITICAL"}:
            level_color = Color.fg("dark_honey")
            msg_color = Color.bg("ruby")
        else:  # DEBUG 等
            level_color = ""
            msg_color = ""

        name_color = Color.fg(self.log_color) if self.log_color and self.log_color != "auto" else ""

        time_color = Color.fg("light_gray")
        asctime = self.formatTime(record, self.datefmt)
        time_part = f"{time_color}{asctime} " if asctime else ""

        formatted = (
            f"{time_part}{msg_color}[{level_color}{level}{Color.reset()}{msg_color}] "
            f"{name_color}[{name}]{Color.reset()} {msg_color}{message}{Color.reset()}"
        )
        return formatted


class NoColorFormatter(Formatter):
    """為檔案輸出移除 ANSI 顏色"""

    ANSI_RE = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")

    def format(self, record: LogRecord) -> str:
        message = super().format(record)
        return self.ANSI_RE.sub("", message)


def setup_logging(name: str, log_color: str | None = None) -> Logger:
    """設定日誌記錄器與處理器；log_color 用於模組名稱顏色（例如 'gold'）"""
    global _httpx_file_handler

    log_directory = "logs"
    os.makedirs(log_directory, exist_ok=True)

    logger = logging.getLogger(name)
    logger.setLevel(getattr(logging, LOGGING_LEVEL.upper(), logging.INFO))

    if logger.handlers:
        for h in logger.handlers:
            h.close()
        logger.handlers.clear()
    logger.propagate = False

    # 主控台處理器帶顏色，傳遞 log_color
    console_handler = StreamHandler()
    console_handler.setFormatter(ColoredConsoleFormatter(log_color=log_color))
    logger.addHandler(console_handler)

    # 應用程式檔案處理器，啟用壓縮
    file_format = NoColorFormatter(LOGGING_FORMAT)
    app_file_handler = NonBlockingFileHandler(
        filename=Path(log_directory) / f"{name}.log",
        when="midnight",
        interval=1,
        backupCount=30,
        encoding="utf-8",
        compress=True,
    )
    app_file_handler.setFormatter(file_format)
    logger.addHandler(app_file_handler)

    # httpx 和 httpcore 日誌處理器（單例初始化，避免重複建立與洩漏）
    with _httpx_init_lock:
        if _httpx_file_handler is None:
            _httpx_file_handler = NonBlockingFileHandler(
                filename=Path(log_directory) / "httpx_requests.log",
                when="midnight",
                interval=1,
                backupCount=30,
                encoding="utf-8",
                compress=True,
            )
            _httpx_file_handler.setFormatter(file_format)

        for logger_name in ("httpx", "httpcore"):
            lib_logger = logging.getLogger(logger_name)
            lib_logger.setLevel(logging.INFO)
            lib_logger.propagate = False

            if not lib_logger.handlers:
                httpx_console = StreamHandler()
                httpx_console.setFormatter(ColoredConsoleFormatter(log_color=log_color))
                lib_logger.addHandler(httpx_console)
                lib_logger.addHandler(_httpx_file_handler)

    return logger
