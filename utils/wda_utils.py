"""Shared Appium/WDA connection-error classification, USB readiness wait, and in-place reconnect helper."""

from contextlib import contextmanager
import os
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any, Dict, Iterator, Optional, Tuple

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None  # type: ignore[assignment]

from common import constants

WDA_ERROR_SIGNATURES: Tuple[str, ...] = (
    "ECONNREFUSED",
    "ECONNRESET",
    "Remote host closed connection",
    "Connection aborted",
    "RemoteDisconnected",
    "Read timed out",
    "Could not proxy command to the remote server",
    "socket hang up",
    "A session is either terminated or not started",
    "invalid session id",
    "InvalidSessionIdException",
    "NoSuchDriverError",
    "Unknown device or simulator UDID",
)


class WDAConnectionLostError(RuntimeError):
    """Raised when WDA/Appium disconnects and cannot be recovered in-place."""


def is_wda_connection_error(exc: Optional[BaseException]) -> bool:
    """Return True if `exc` indicates a dropped/terminated WDA or Appium session."""
    if exc is None:
        return False
    if isinstance(exc, WDAConnectionLostError):
        return True
    msg = str(exc)
    return any(sig in msg for sig in WDA_ERROR_SIGNATURES)


def _safe_quit_driver(driver: Any, timeout_s: float = 4.0) -> None:
    """Best-effort driver.quit() bounded by `timeout_s` so a hung socket never blocks recovery."""
    if driver is None or getattr(driver, "_wda_session_dead", False):
        return
    quit_fn = getattr(driver, "quit", None)
    if not callable(quit_fn):
        return

    def _run_quit() -> None:
        try:
            quit_fn()
        except Exception:
            pass

    t = threading.Thread(target=_run_quit, name="wda-safe-quit", daemon=True)
    t.start()
    t.join(timeout=max(0.5, timeout_s))


@contextmanager
def _wda_init_lock() -> Iterator[None]:
    """Serialize WDA session initialization across processes on macOS."""
    if fcntl is None:
        yield
        return
    lock_file = None
    try:
        lock_file = open(os.path.join(tempfile.gettempdir(), "ios_automation_wda_init.lock"), "a+")
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
    except OSError:
        pass
    try:
        yield
    finally:
        if lock_file is not None:
            try:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                lock_file.close()
            except OSError:
                pass


def _probe_usb_udid_present(udid: str) -> Optional[bool]:
    """Check whether `udid` appears in `idevice_id -l` or `tidevice list`; return None if probe unavailable."""
    idevice_id = shutil.which("idevice_id")
    if idevice_id:
        try:
            proc = subprocess.run(
                [idevice_id, "-l"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                errors="replace",
                timeout=3.0,
            )
            if proc.returncode == 0:
                lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
                return udid in lines
        except Exception:
            pass

    tidevice = shutil.which("tidevice")
    if tidevice:
        try:
            proc = subprocess.run(
                [tidevice, "list"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                errors="replace",
                timeout=3.0,
            )
            if proc.returncode == 0:
                return udid in (proc.stdout or "")
        except Exception:
            pass

    return None


def wait_for_ios_device_ready(
        udid: str,
        timeout_s: float = 45.0,
        poll_interval_s: float = 2.0,
        log: Any = None,
        log_prefix: str = "[WDA Reconnect]",
) -> bool:
    """Wait up to `timeout_s` for an iOS physical device UDID to re-appear on USB after disconnect/reboot."""
    clean_udid = (udid or "").strip()
    if not clean_udid:
        return True
    first = _probe_usb_udid_present(clean_udid)
    if first is None or first is True:
        return True

    if log is not None:
        log.warning(
            f"{log_prefix} iPhone UDID '{clean_udid}' not detected on USB yet; "
            f"waiting up to {timeout_s:.0f}s for re-enumeration..."
        )
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        time.sleep(poll_interval_s)
        present = _probe_usb_udid_present(clean_udid)
        if present is None or present is True:
            if log is not None:
                log.info(f"{log_prefix} iPhone UDID '{clean_udid}' detected on USB.")
            return True
    if log is not None:
        log.warning(f"{log_prefix} Timed out waiting {timeout_s:.0f}s for USB UDID '{clean_udid}'.")
    return False


def rebuild_driver_in_place(
        driver: Any,
        appium_url: str,
        capabilities: Dict[str, Any],
        webdriver_cls: Any,
        options_cls: Any,
        log: Any = None,
        log_prefix: str = "[WDA Reconnect]",
        max_attempts: int = 4,
        retry_delay_s: float = 3.0,
        wait_for_usb_s: float = 45.0,
        extra_attrs: Optional[Dict[str, Any]] = None,
) -> bool:
    """Rebuild an Appium WebDriver session in-place with retries and USB recovery wait.

    Preserves attached metadata (`device_tech_info`, `_ghp_version_info`, screenshot state,
    `_active_app_bundle_id`) on `driver`. Marks `driver._wda_session_dead = True` if all
    attempts fail, or clears it to `False` on recovery.
    """
    if driver is None:
        return False

    if log is not None:
        log.warning(
            f"{log_prefix} Detected dead WDA connection. Rebuilding Appium WebDriver session...")

    preserved: Dict[str, Any] = {}
    for attr in (
            "device_tech_info",
            "_ghp_version_info",
            "_failure_screenshot_target",
            "_failure_screenshot_captured",
            "_failure_screenshot_locked",
            "_active_app_bundle_id",
    ):
        val = getattr(driver, attr, None)
        if val is not None:
            preserved[attr] = val

    _safe_quit_driver(driver, timeout_s=4.0)

    caps = dict(capabilities or {})
    udid = str(caps.get("appium:udid", "") or "").strip()
    remote_fn = getattr(webdriver_cls, "Remote", webdriver_cls)
    last_err: Optional[Exception] = None

    for attempt in range(1, max(1, int(max_attempts)) + 1):
        if last_err is not None and "Unknown device" in str(
                last_err) and udid and wait_for_usb_s > 0:
            wait_for_ios_device_ready(
                udid,
                timeout_s=wait_for_usb_s,
                poll_interval_s=2.0,
                log=log,
                log_prefix=log_prefix,
            )
        try:
            options = options_cls()
            options.load_capabilities(caps)
            with _wda_init_lock():
                new_driver = remote_fn(appium_url, options=options)
            new_driver.implicitly_wait(getattr(constants, "DEFAULT_IMPLICIT_WAIT_SECONDS", 10.0))
            for k, v in preserved.items():
                try:
                    setattr(new_driver, k, v)
                except Exception:
                    pass
            if extra_attrs:
                for k, v in extra_attrs.items():
                    try:
                        setattr(new_driver, k, v)
                    except Exception:
                        pass
            try:
                setattr(new_driver, "_wda_session_dead", False)
            except Exception:
                pass
            driver.__dict__.update(new_driver.__dict__)
            try:
                setattr(driver, "_wda_session_dead", False)
            except Exception:
                pass
            if log is not None:
                log.info(
                    f"{log_prefix} Re-established Appium/WDA session "
                    f"(session_id={getattr(driver, 'session_id', 'unknown')}, attempt={attempt}/{max_attempts})."
                )
            return True
        except Exception as err:
            last_err = err
            if log is not None:
                if attempt < max_attempts:
                    log.warning(
                        f"{log_prefix} Attempt {attempt}/{max_attempts} failed to rebuild session: {err}"
                    )
                else:
                    log.error(f"{log_prefix} Failed to rebuild Appium WebDriver session: {err}")
            if attempt < max_attempts:
                backoff = min(10.0, float(retry_delay_s) * attempt)
                if "Unknown device" in str(err) and udid and wait_for_usb_s > 0:
                    # wait_for_ios_device_ready on next iteration handles longer USB wait
                    time.sleep(min(2.0, backoff))
                else:
                    time.sleep(backoff)

    try:
        setattr(driver, "_wda_session_dead", True)
    except Exception:
        pass
    return False


def recover_or_raise_wda(
        ctx: Any,
        exc: Optional[BaseException],
        max_reconnects: int = 2,
        stage: str = "",
) -> None:
    """If `exc` is a WDA/Appium disconnect, try in-place reconnect once within budget or raise WDAConnectionLostError."""
    if not is_wda_connection_error(exc):
        return
    driver = getattr(ctx, "driver", None)
    detail = f" ({stage})" if stage else ""
    if driver is None or getattr(driver, "_wda_session_dead", False):
        raise WDAConnectionLostError(f"Appium/WDA session unavailable{detail}: {exc}") from exc

    count = int(getattr(driver, "_wda_inline_reconnects", 0) or 0)
    sess = getattr(ctx, "session", None) or ctx
    if count < max_reconnects and hasattr(sess, "_reconnect_wda_driver"):
        try:
            setattr(driver, "_wda_inline_reconnects", count + 1)
        except Exception:
            pass
        try:
            if sess._reconnect_wda_driver():
                return
        except Exception:
            pass
    raise WDAConnectionLostError(f"Appium/WDA session lost{detail}: {exc}") from exc
