"""Logging utilities routing console output into one consolidated file in Additional log."""

import base64
from datetime import datetime
import io
import logging
import os
import sys
import threading
from typing import Dict, List, Optional, Tuple
import zipfile

from common import constants

MAIN_LOG_TAGS = ("env_info", "syslog", "console", "container")

_lock = threading.RLock()
# Keep file paths unset until `set_current_test_dirs()` runs so importing modules before
# `MultiProjectTestRunner` resolves the final session directory never leaves duplicate folders behind.
_current_main_log_dir: Optional[str] = None
_current_additional_log_dir: Optional[str] = None
_last_main_log_dir: Optional[str] = None
_last_additional_log_dir: Optional[str] = None
_registered_loggers: Dict[str, Tuple[logging.Logger, str, logging.Formatter]] = {}
_shared_additional_handler: Optional[logging.FileHandler] = None
_shared_additional_path: Optional[str] = None
_startup_buffer: List[str] = []
_STARTUP_BUFFER_MAX = 1000


class _StartupBufferHandler(logging.Handler):
    """Captures pre-test terminal log lines in memory until the first testcase folder is active."""

    def emit(self, record: logging.LogRecord) -> None:
        with _lock:
            if _shared_additional_handler is not None:
                return
            if len(_startup_buffer) >= _STARTUP_BUFFER_MAX:
                _startup_buffer.pop(0)
            _startup_buffer.append(self.format(record))


_startup_handler: Optional[_StartupBufferHandler] = None


def _get_startup_handler(formatter: logging.Formatter) -> _StartupBufferHandler:
    global _startup_handler
    if _startup_handler is None:
        _startup_handler = _StartupBufferHandler(level=logging.DEBUG)
        _startup_handler.setFormatter(formatter)
    return _startup_handler


def _resolve_timestamp(ts: Optional[str] = None) -> str:
    val = str(ts or getattr(constants, "TIMESTAMP", "") or "").strip()
    if val:
        return val
    generated = datetime.now().strftime("%Y%m%d_%H%M%S")
    try:
        constants.TIMESTAMP = generated
    except Exception:
        pass
    return generated


def _close_shared_additional_handler() -> None:
    global _shared_additional_handler, _shared_additional_path
    old_handler = _shared_additional_handler
    for logger, tag, _fmt in _registered_loggers.values():
        if old_handler is not None and old_handler in logger.handlers:
            logger.removeHandler(old_handler)
        for h in list(logger.handlers):
            if isinstance(h,
                          logging.FileHandler) and h is not old_handler and tag not in MAIN_LOG_TAGS:
                try:
                    h.close()
                except Exception:
                    pass
                logger.removeHandler(h)
    if old_handler is not None:
        try:
            old_handler.close()
        except Exception:
            pass
    _shared_additional_handler = None
    _shared_additional_path = None


def _get_or_create_shared_additional_handler(
        additional_dir: str, formatter: logging.Formatter, ts: Optional[str] = None
) -> logging.FileHandler:
    global _shared_additional_handler, _shared_additional_path
    os.makedirs(additional_dir, exist_ok=True)
    target_path = os.path.join(additional_dir, f"LOG_{_resolve_timestamp(ts)}_terminal.log")
    if _shared_additional_handler is not None and _shared_additional_path == target_path:
        return _shared_additional_handler
    _close_shared_additional_handler()
    if _startup_buffer:
        try:
            with open(target_path, "a", encoding="utf-8") as f:
                for line in _startup_buffer:
                    f.write(line + "\n")
            _startup_buffer.clear()
        except OSError:
            pass
    handler = logging.FileHandler(target_path, encoding="utf-8")
    handler.setLevel(logging.DEBUG)
    handler.setFormatter(formatter)
    _shared_additional_handler = handler
    _shared_additional_path = target_path
    return handler


def _build_formatter() -> logging.Formatter:
    return logging.Formatter(
        "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def begin_pending_iteration_buffer() -> None:
    """Close previous iteration file handlers and buffer pre-test logs until `set_current_test_dirs()`."""
    global _current_main_log_dir, _current_additional_log_dir
    with _lock:
        _current_main_log_dir = None
        _current_additional_log_dir = None
        _close_shared_additional_handler()
        for logger, tag, formatter in _registered_loggers.values():
            if tag in MAIN_LOG_TAGS:
                for h in list(logger.handlers):
                    if isinstance(h, logging.FileHandler):
                        try:
                            h.close()
                        except Exception:
                            pass
                        logger.removeHandler(h)
            else:
                buf_h = _get_startup_handler(formatter)
                if buf_h not in logger.handlers:
                    logger.addHandler(buf_h)


def flush_pending_buffer_to_last_dir() -> None:
    """Flush any buffered inter-iteration logs to the most recent iteration dirs on early abort."""
    with _lock:
        if _shared_additional_handler is not None:
            return
        if _last_main_log_dir and _last_additional_log_dir:
            set_current_test_dirs(_last_main_log_dir, _last_additional_log_dir)


def set_current_test_dirs(main_dir: str, additional_dir: str, ts: Optional[str] = None) -> None:
    """Route all registered loggers into `main_dir` (env/syslog/console/container) and ONE consolidated file in `additional_dir`."""
    global _current_main_log_dir, _current_additional_log_dir, _last_main_log_dir, _last_additional_log_dir
    with _lock:
        _current_main_log_dir = main_dir
        _current_additional_log_dir = additional_dir
        _last_main_log_dir = main_dir
        _last_additional_log_dir = additional_dir
        constants.MAIN_LOG_DIR = main_dir
        constants.ADDITIONAL_LOG_DIR = additional_dir
        os.makedirs(main_dir, exist_ok=True)
        os.makedirs(additional_dir, exist_ok=True)

        resolved_ts = _resolve_timestamp(ts)
        _close_shared_additional_handler()
        shared_handler = _get_or_create_shared_additional_handler(
            additional_dir, _build_formatter(), ts=resolved_ts
        )

        for _logger_name, (logger, tag, formatter) in _registered_loggers.items():
            for h in list(logger.handlers):
                if isinstance(h, _StartupBufferHandler):
                    logger.removeHandler(h)
                elif isinstance(h, logging.FileHandler):
                    if h is not shared_handler:
                        try:
                            h.close()
                        except Exception:
                            pass
                        logger.removeHandler(h)

            if tag in MAIN_LOG_TAGS:
                log_file = os.path.join(main_dir, f"LOG_{resolved_ts}_{tag}.log")
                new_file_handler = logging.FileHandler(log_file, encoding="utf-8")
                new_file_handler.setLevel(logging.DEBUG)
                new_file_handler.setFormatter(formatter)
                logger.addHandler(new_file_handler)
            else:
                if shared_handler not in logger.handlers:
                    logger.addHandler(shared_handler)


def get_logger(name: str, tag: str = "general") -> logging.Logger:
    """Create and return a logger routed to Main log (per tag) or Additional log (single consolidated file)."""
    logger_name = f"{name}.{tag}" if tag else name
    with _lock:
        if logger_name in _registered_loggers:
            return _registered_loggers[logger_name][0]

        logger = logging.getLogger(logger_name)
        logger.setLevel(logging.DEBUG)
        logger.propagate = False
        formatter = _build_formatter()

        if not any(
                isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler) for
                h in logger.handlers):
            console_handler = logging.StreamHandler(sys.stdout)
            console_handler.setLevel(logging.INFO)
            console_handler.setFormatter(formatter)
            logger.addHandler(console_handler)

        if tag in MAIN_LOG_TAGS:
            if _current_main_log_dir:
                os.makedirs(_current_main_log_dir, exist_ok=True)
                log_file = os.path.join(_current_main_log_dir,
                                        f"LOG_{_resolve_timestamp()}_{tag}.log")
                if not any(isinstance(h, logging.FileHandler) and getattr(h, "baseFilename",
                                                                          None) == os.path.abspath(
                        log_file) for h in logger.handlers):
                    file_handler = logging.FileHandler(log_file, encoding="utf-8")
                    file_handler.setLevel(logging.DEBUG)
                    file_handler.setFormatter(formatter)
                    logger.addHandler(file_handler)
        else:
            if _current_additional_log_dir:
                shared_handler = _get_or_create_shared_additional_handler(
                    _current_additional_log_dir, formatter)
                if shared_handler not in logger.handlers:
                    logger.addHandler(shared_handler)
            else:
                buf_h = _get_startup_handler(formatter)
                if buf_h not in logger.handlers:
                    logger.addHandler(buf_h)

        _registered_loggers[logger_name] = (logger, tag, formatter)
        return logger


def pull_ios_app_container(driver, bundle_id: str, dest_dir: Optional[str] = None) -> None:
    """Pull sandbox folders from iOS device and package them into .xcappdata inside Main log."""
    target_dir = dest_dir or _current_main_log_dir or getattr(constants, "MAIN_LOG_DIR", None)
    if not target_dir:
        return
    container_logger = get_logger(__name__, "container")
    container_logger.info(
        f"Starting to pull sandbox container folders for '{bundle_id}' into {target_dir}..."
    )

    xcappdata_dir = os.path.join(target_dir, f"{bundle_id}.xcappdata")
    app_data_dir = os.path.join(xcappdata_dir, "AppData")
    plist_content = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
\t<key>Version</key>
\t<integer>1</integer>
</dict>
</plist>
"""
    try:
        os.makedirs(app_data_dir, exist_ok=True)
        plist_path = os.path.join(xcappdata_dir, "AppDataInfo.plist")
        with open(plist_path, "w", encoding="utf-8") as f:
            f.write(plist_content)
        container_logger.info("Created AppDataInfo.plist successfully in Main log.")
    except Exception as e:
        container_logger.warning(f"Failed to create AppDataInfo.plist: {e}")

    target_folders = ["Documents", "Library", "tmp"]
    for folder in target_folders:
        container_path = f"@{bundle_id}/{folder}"
        local_extract_path = os.path.join(app_data_dir, folder)
        container_logger.info(f"Pulling {container_path} from device...")
        try:
            zip_b64 = driver.pull_folder(container_path)
            if not zip_b64:
                container_logger.warning(f"Folder '{folder}' returned empty data.")
                continue
            zip_bytes = base64.b64decode(zip_b64)
            os.makedirs(local_extract_path, exist_ok=True)
            with zipfile.ZipFile(io.BytesIO(zip_bytes)) as z:
                z.extractall(local_extract_path)
            container_logger.info(f"Successfully saved '{folder}' into Main log xcappdata.")
        except Exception as e:
            container_logger.error(f"Failed to pull folder '{folder}': {e}")
