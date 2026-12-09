"""Raspberry Pi SSH + GDM Cambrionix port power controller and remote ADB device log collector."""

from contextlib import contextmanager
import errno
import os
import pty
import re
import select
import shlex
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple, Union

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None  # type: ignore[assignment]

from common import constants
from utils import logging_utils

logger = logging_utils.get_logger(__name__, "cambrionix")

DEFAULT_PI_HOST = "pi@192.168.50.78"
DEFAULT_PI_PASSWORD = "nesthome"
DEFAULT_HUB_NAME = "cambrionix-y3ee"
DEFAULT_BOOT_WAIT_SECONDS = 20.0
DEFAULT_POWER_OFF_WAIT_SECONDS = 3.0
DEFAULT_POST_DECOMMISSION_WAIT_SECONDS = 60.0
DEFAULT_SSH_TIMEOUT_SECONDS = 25.0
DEFAULT_REMOTE_LOG_DIR = "/tmp/ios_automation_device_logs"
DEFAULT_REMOTE_LOG_COMMAND = "catch_log"
DEFAULT_REMOTE_STOP_COMMAND = "pkill -f catch_log"
DEFAULT_LIVE_DURATION_SECONDS = 60.0

_REMOTE_PATH_EXPORT = (
    '[ -f "$HOME/.profile" ] && . "$HOME/.profile" >/dev/null 2>&1 || true; '
    'for _d in "$HOME/.local/bin" "$HOME/bin" "$HOME/venv/bin" "$HOME/.venv/bin" '
    '"$HOME/gdm/bin" "$HOME/gazoo/bin" "$HOME/gazoo/venv/bin" "$HOME/.pyenv/shims" '
    '"$HOME/platform-tools" "$HOME/Android/Sdk/platform-tools" /usr/local/bin /usr/sbin /sbin; do '
    '[ -d "$_d" ] && PATH="$_d:$PATH"; '
    'done; '
    'if ! command -v gdm >/dev/null 2>&1; then '
    'for _cand in "$HOME"/*/bin/gdm "$HOME"/*/*/bin/gdm "$HOME"/.*/*/bin/gdm '
    '"$HOME"/.*/bin/gdm /opt/*/bin/gdm /opt/*/*/bin/gdm; do '
    '[ -x "$_cand" ] && PATH="${_cand%/*}:$PATH" && break; '
    'done; '
    'fi; '
    'if ! command -v adb >/dev/null 2>&1; then '
    'for _cand in "$HOME"/*/platform-tools/adb "$HOME"/*/bin/adb "$HOME"/*/*/bin/adb; do '
    '[ -x "$_cand" ] && PATH="${_cand%/*}:$PATH" && break; '
    'done; '
    'fi; '
    'export PATH'
)

# Cambrionix `state` CSV lines look like:
#   "1, 0000, D O, 0000, 0, x, 0.00"
#   "2, 0485, S C A, 0012, 1, x, 5.02"
# Note: `gdm issue <hub> - shell "state"` joins all lines with spaces on ONE single line!
_CAMBRIONIX_CSV_ENTRY_RE = re.compile(
    r"(?:^|[\r\n]\s*|(?<=[^\s,])\s+)"
    r"(?:port\s+)?(\d{1,2})\s*,\s*(\w+)\s*,\s*([A-Za-z](?:\s+[A-Za-z])*)"
    r"(?=\s*(?:,|$|\r|\n|\s+\d{1,2}\s*,))",
    re.IGNORECASE,
)
_FRIENDLY_PORT_LINE_RE = re.compile(
    r"^\s*(?:port\s*)?(\d{1,2})\s*[:\-]\s*(off|on|sync|charge)\b(.*)$",
    re.IGNORECASE,
)
_MA_VALUE_RE = re.compile(r"(\d+)\s*mA\b", re.IGNORECASE)
_ANSI_ESCAPE_RE = re.compile(r"\x1B\[[0-?]*[ -/]*[@-~]")


class CambrionixUtils:
    """Controls Cambrionix USB hub ports over SSH to a Raspberry Pi (`gdm issue ...`) and tracks active logs."""

    _active_pre_poweroff_hooks: List[Callable[[], None]] = []
    _hook_lock = threading.Lock()
    _last_powered_off_iteration: Optional[int] = None
    _last_decommission_completed_at: Optional[float] = None
    _discovered_remote_bin_dirs: List[str] = []

    @classmethod
    def reset_runtime_state(cls) -> None:
        """Reset transient tracking flags (useful between iterations or in unit tests)."""
        with cls._hook_lock:
            cls._active_pre_poweroff_hooks.clear()
        cls._last_powered_off_iteration = None
        cls._last_decommission_completed_at = None
        cls._discovered_remote_bin_dirs = []

    @classmethod
    def register_pre_poweroff_hook(cls, hook: Callable[[], None]) -> None:
        with cls._hook_lock:
            if hook not in cls._active_pre_poweroff_hooks:
                cls._active_pre_poweroff_hooks.append(hook)

    @classmethod
    def unregister_pre_poweroff_hook(cls, hook: Callable[[], None]) -> None:
        with cls._hook_lock:
            if hook in cls._active_pre_poweroff_hooks:
                cls._active_pre_poweroff_hooks.remove(hook)

    @classmethod
    def notify_pre_power_off(cls) -> None:
        """Stop any active remote `catch_log` stream cleanly BEFORE cutting port power."""
        with cls._hook_lock:
            hooks = list(cls._active_pre_poweroff_hooks)
        for hook in hooks:
            try:
                hook()
            except Exception as err:
                logger.debug(f"[CAMBRIONIX] Pre-power-off hook warning: {err}")

    @classmethod
    def mark_iteration_powered_off(cls, iteration: Optional[int]) -> None:
        if iteration is not None:
            cls._last_powered_off_iteration = int(iteration)

    @classmethod
    def clear_iteration_powered_off(cls, iteration: Optional[int] = None) -> None:
        if iteration is None or cls._last_powered_off_iteration == int(iteration):
            cls._last_powered_off_iteration = None
        cls._last_decommission_completed_at = None

    @classmethod
    def was_iteration_powered_off(cls, iteration: Optional[int]) -> bool:
        return iteration is not None and cls._last_powered_off_iteration == int(iteration)

    @classmethod
    def mark_decommission_completed(cls, device_name: Optional[str] = None) -> None:
        """Record when UI Decommission/Remove completed so Cambrionix waits for factory-reset reboot before cutting power."""
        cls._last_decommission_completed_at = time.time()
        logger.debug(f"[CAMBRIONIX] Marked Decommission completed for '{device_name or 'camera'}'.")

    @staticmethod
    def get_post_decommission_wait_s() -> float:
        return max(
            0.0,
            float(
                getattr(
                    constants,
                    "CAMBRIONIX_POST_DECOMMISSION_WAIT_SECONDS",
                    DEFAULT_POST_DECOMMISSION_WAIT_SECONDS,
                )
            ),
        )

    @classmethod
    def wait_for_post_decommission_settle(
            cls,
            device_name: Optional[str] = None,
            wait_s: Optional[float] = None,
    ) -> float:
        """Sleep any remaining settle window after Decommission so the camera finishes factory reset before power_off."""
        completed_at = cls._last_decommission_completed_at
        cls._last_decommission_completed_at = None
        if completed_at is None:
            return 0.0
        target_wait = cls.get_post_decommission_wait_s() if wait_s is None else max(0.0,
                                                                                    float(wait_s))
        if target_wait <= 0.0:
            return 0.0
        elapsed = max(0.0, time.time() - completed_at)
        remaining = target_wait - elapsed
        if remaining > 0.05:
            logger.info(
                f"[CAMBRIONIX] Waiting {remaining:.1f}s after Decommission "
                f"({elapsed:.1f}s elapsed / {target_wait:.0f}s target) so '{device_name or 'camera'}' "
                "finishes factory-reset reboot before cutting power..."
            )
            time.sleep(remaining)
            return remaining
        logger.debug(
            f"[CAMBRIONIX] Post-decommission settle already satisfied ({elapsed:.1f}s >= {target_wait:.0f}s)."
        )
        return 0.0

    @staticmethod
    def _normalize_device_name(name: Optional[str]) -> str:
        return " ".join((name or "").strip().strip(",").lower().split())

    @staticmethod
    def is_cambrionix_reset_enabled() -> bool:
        """True unless legacy Smart Plug + ADB reset mode is explicitly requested via `constants.USE_CAMBRIONIX_RESET = False`."""
        return bool(getattr(constants, "USE_CAMBRIONIX_RESET", True))

    @staticmethod
    def is_remote_device_log_enabled() -> bool:
        """True when device logs should be collected via SSH on the Raspberry Pi."""
        if not CambrionixUtils.is_cambrionix_reset_enabled():
            return False
        return bool(getattr(constants, "CAMBRIONIX_DEVICE_LOG_OVER_SSH", True))

    @staticmethod
    def get_pi_host() -> str:
        return str(
            getattr(constants, "CAMBRIONIX_PI_HOST", DEFAULT_PI_HOST) or DEFAULT_PI_HOST).strip()

    @staticmethod
    def get_pi_password() -> str:
        val = getattr(constants, "CAMBRIONIX_PI_PASSWORD", DEFAULT_PI_PASSWORD)
        return "" if val is None else str(val)

    @staticmethod
    def get_hub_name() -> str:
        return str(
            getattr(constants, "CAMBRIONIX_HUB_NAME", DEFAULT_HUB_NAME) or DEFAULT_HUB_NAME).strip()

    @staticmethod
    def get_boot_wait_s() -> float:
        return max(0.0, float(
            getattr(constants, "CAMBRIONIX_BOOT_WAIT_SECONDS", DEFAULT_BOOT_WAIT_SECONDS)))

    @staticmethod
    def get_power_off_wait_s() -> float:
        return max(0.0, float(getattr(constants, "CAMBRIONIX_POWER_OFF_WAIT_SECONDS",
                                      DEFAULT_POWER_OFF_WAIT_SECONDS)))

    @staticmethod
    def get_ssh_timeout_s() -> float:
        return max(5.0, float(
            getattr(constants, "CAMBRIONIX_SSH_TIMEOUT_SECONDS", DEFAULT_SSH_TIMEOUT_SECONDS)))

    @staticmethod
    def get_remote_log_dir() -> str:
        return str(
            getattr(constants, "CAMBRIONIX_REMOTE_LOG_DIR",
                    DEFAULT_REMOTE_LOG_DIR) or DEFAULT_REMOTE_LOG_DIR
        ).strip()

    @staticmethod
    def normalize_ports(raw_value: Any) -> List[int]:
        """Parse port specifications (e.g. 2, '2', '2,3', '2+3', [2, 3]) into an ordered unique List[int]."""
        if raw_value is None or raw_value is False:
            return []
        tokens: List[str] = []
        if isinstance(raw_value, int):
            tokens = [str(raw_value)]
        elif isinstance(raw_value, (list, tuple, set)):
            for item in raw_value:
                tokens.extend(re.findall(r"\d+", str(item)))
        else:
            tokens = re.findall(r"\d+", str(raw_value))
        ports: List[int] = []
        seen = set()
        for tok in tokens:
            try:
                p = int(tok)
            except ValueError:
                continue
            if 1 <= p <= 32 and p not in seen:
                seen.add(p)
                ports.append(p)
        return ports

    @classmethod
    def parse_cli_ports_arg(
            cls,
            raw_ports: Optional[Union[str, Sequence[str]]],
            device_names: Optional[Sequence[str]] = None,
    ) -> Dict[str, List[int]]:
        """Parse CLI `--cambrionix_ports` into a mapping `{device_name_or_wildcard: [port, ...]}`.

        Supported forms:
        - Single device: `--cambrionix_ports "2"` or `--cambrionix_ports "2,3"` or `--cambrionix_ports 2+3`
        - Multi-device (1-to-1): `--cambrionix_ports "2, 4"` or `--cambrionix_ports "2+3, 4"`
        - Semicolon-separated multi-port groups: `--cambrionix_ports "2,3; 4"`
        - Explicit named mapping: `--cambrionix_ports "Cam A:2+3, Cam B:4"`
        """
        if not raw_ports:
            return {}
        if isinstance(raw_ports, (list, tuple)):
            raw_joined = ", ".join(str(x).strip() for x in raw_ports if str(x).strip())
        else:
            raw_joined = str(raw_ports).strip()
        if not raw_joined:
            return {}

        devices = [str(d).strip() for d in (device_names or []) if str(d).strip()]
        mapping: Dict[str, List[int]] = {}

        if ";" in raw_joined:
            groups = [g.strip() for g in raw_joined.split(";") if g.strip()]
        elif ":" in raw_joined:
            groups = [g.strip() for g in raw_joined.split(",") if g.strip()]
        elif len(devices) <= 1:
            # Single target device: treat "2,3" or "2+3" or "2 3" as multiple ports for that one device.
            ports = cls.normalize_ports(raw_joined)
            if ports:
                key = devices[0] if devices else "*"
                mapping[key] = ports
                mapping["*"] = list(ports)
            return mapping
        else:
            groups = [g.strip() for g in raw_joined.split(",") if g.strip()]

        if any(":" in g for g in groups):
            for entry in groups:
                if ":" in entry:
                    d_name, p_spec = entry.split(":", 1)
                    ports = cls.normalize_ports(p_spec)
                    if d_name.strip() and ports:
                        mapping[d_name.strip()] = ports
            return mapping

        if len(devices) == 1:
            all_ports = cls.normalize_ports(groups)
            if all_ports:
                mapping[devices[0]] = all_ports
                mapping["*"] = list(all_ports)
            return mapping

        if not devices:
            for idx, grp in enumerate(groups):
                ports = cls.normalize_ports(grp)
                if ports:
                    mapping[f"device_{idx + 1}"] = ports
            if len(groups) == 1:
                only = cls.normalize_ports(groups[0])
                if only:
                    mapping["*"] = only
            return mapping

        for idx, dev in enumerate(devices):
            if idx < len(groups):
                ports = cls.normalize_ports(groups[idx])
            elif len(groups) == 1:
                ports = cls.normalize_ports(groups[0])
            else:
                ports = []
            if ports:
                mapping[dev] = ports
        return mapping

    @classmethod
    def configure_ports_in_constants(cls, port_mapping: Dict[str, List[int]]) -> None:
        """Merge parsed CLI Cambrionix port mappings into `constants.CAMBRIONIX_DEVICE_PORTS`."""
        if not port_mapping:
            return
        existing = getattr(constants, "CAMBRIONIX_DEVICE_PORTS", None)
        merged: Dict[str, List[int]] = {}
        if isinstance(existing, dict):
            for k, v in existing.items():
                norm_p = cls.normalize_ports(v)
                if norm_p:
                    merged[str(k)] = norm_p
        for k, v in port_mapping.items():
            norm_p = cls.normalize_ports(v)
            if norm_p:
                merged[str(k)] = norm_p
        constants.CAMBRIONIX_DEVICE_PORTS = merged

    @classmethod
    def resolve_ports_for_device(cls, device_name: Optional[str]) -> List[int]:
        """Return configured Cambrionix port list (e.g. [2] or [2, 3]) for `device_name`."""
        mapping = getattr(constants, "CAMBRIONIX_DEVICE_PORTS", None)
        if not isinstance(mapping, dict) or not mapping:
            return []
        key = cls._normalize_device_name(device_name)
        if key:
            for name, raw_ports in mapping.items():
                if cls._normalize_device_name(name) == key:
                    return cls.normalize_ports(raw_ports)
        for wildcard in ("*", "__default__", "default"):
            if wildcard in mapping:
                return cls.normalize_ports(mapping[wildcard])
        return []

    @classmethod
    def get_all_configured_ports(cls, device_names: Optional[Sequence[str]] = None) -> List[int]:
        """Return deduplicated union of all configured Cambrionix ports across `device_names` (or config map)."""
        ports: List[int] = []
        seen = set()
        if device_names:
            for dev in device_names:
                for p in cls.resolve_ports_for_device(dev):
                    if p not in seen:
                        seen.add(p)
                        ports.append(p)
            if ports:
                return ports
        mapping = getattr(constants, "CAMBRIONIX_DEVICE_PORTS", None)
        if isinstance(mapping, dict):
            for raw_ports in mapping.values():
                for p in cls.normalize_ports(raw_ports):
                    if p not in seen:
                        seen.add(p)
                        ports.append(p)
        return ports

    @classmethod
    def has_configured_ports(cls, device_names: Optional[Sequence[str]] = None) -> bool:
        return bool(cls.get_all_configured_ports(device_names))

    @staticmethod
    @contextmanager
    def _hub_lock(hub_name: str) -> Iterator[None]:
        """Serialize `gdm issue <hub>` commands across local multi-terminal runner processes."""
        if fcntl is None:
            yield
            return
        safe_hub = re.sub(r"[^A-Za-z0-9_.-]", "_", hub_name or DEFAULT_HUB_NAME)
        lock_path = os.path.join(tempfile.gettempdir(), f"cambrionix_{safe_hub}.lock")
        lock_file = None
        try:
            lock_file = open(lock_path, "a+", encoding="utf-8")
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

    @staticmethod
    def _clean_terminal_output(raw: str, password: str = "") -> str:
        text = _ANSI_ESCAPE_RE.sub("", raw or "").replace("\r\n", "\n").replace("\r", "\n")
        if password:
            text = text.replace(password, "***")
        filtered: List[str] = []
        for line in text.splitlines():
            low = line.strip().lower()
            if not low:
                continue
            if low.endswith("password:") or low.startswith("warning: permanently added"):
                continue
            filtered.append(line)
        return "\n".join(filtered).strip()

    @classmethod
    def _run_with_pty_password(
            cls, cmd: List[str], password: str, timeout: float
    ) -> Tuple[Optional[int], str]:
        """Execute `ssh`/`scp` under a PTY so OpenSSH password prompts are answered automatically."""
        pid, master_fd = pty.fork()
        if pid == 0:
            try:
                os.execvp(cmd[0], cmd)
            except OSError as exc:
                os.write(2, f"exec failed: {exc}\n".encode("utf-8", "replace"))
                os._exit(127)

        chunks: List[bytes] = []
        sent_password = False
        sent_hostkey_yes = False
        deadline = time.time() + max(1.0, float(timeout))
        timed_out = False

        try:
            while True:
                remaining = deadline - time.time()
                if remaining <= 0:
                    timed_out = True
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except OSError:
                        pass
                    break
                rlist, _, _ = select.select([master_fd], [], [], min(0.25, remaining))
                if not rlist:
                    done_pid, status = os.waitpid(pid, os.WNOHANG)
                    if done_pid == pid:
                        rc = os.waitstatus_to_exitcode(status)
                        return rc, cls._clean_terminal_output(
                            b"".join(chunks).decode("utf-8", "replace"), password
                        )
                    continue
                try:
                    data = os.read(master_fd, 4096)
                except OSError as read_err:
                    if read_err.errno in (errno.EIO, errno.EBADF):
                        data = b""
                    else:
                        raise
                if not data:
                    break
                chunks.append(data)
                tail_text = b"".join(chunks[-4:]).decode("utf-8", "replace").lower()
                if (
                        not sent_hostkey_yes
                        and "continue connecting" in tail_text
                ):
                    os.write(master_fd, b"yes\n")
                    sent_hostkey_yes = True
                if (
                        not sent_password
                        and password
                        and "password:" in tail_text
                ):
                    os.write(master_fd, (password + "\n").encode("utf-8"))
                    sent_password = True
        finally:
            try:
                os.close(master_fd)
            except OSError:
                pass

        try:
            _, status = os.waitpid(pid, 0)
            rc: Optional[int] = None if timed_out else os.waitstatus_to_exitcode(status)
        except ChildProcessError:
            rc = None if timed_out else -1

        output = cls._clean_terminal_output(b"".join(chunks).decode("utf-8", "replace"), password)
        return rc, output

    @classmethod
    def _run_remote_process(
            cls,
            cmd: List[str],
            password: Optional[str],
            timeout: float,
    ) -> Tuple[Optional[int], str]:
        """Run an `ssh`/`scp` command using `sshpass` (if installed), stdlib PTY password, or BatchMode."""
        pw = cls.get_pi_password() if password is None else password
        sshpass_bin = shutil.which("sshpass")
        if pw and sshpass_bin:
            env = dict(os.environ)
            env["SSHPASS"] = pw
            try:
                proc = subprocess.run(
                    [sshpass_bin, "-e"] + cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    errors="replace",
                    timeout=timeout,
                    env=env,
                )
                return proc.returncode, cls._clean_terminal_output(proc.stdout or "", pw)
            except subprocess.TimeoutExpired as exc:
                partial = exc.stdout or b""
                if isinstance(partial, bytes):
                    partial = partial.decode("utf-8", "replace")
                return None, cls._clean_terminal_output(partial, pw)
            except OSError as exc:
                return -1, str(exc)

        if pw:
            return cls._run_with_pty_password(cmd, pw, timeout=timeout)

        try:
            proc = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",
                timeout=timeout,
            )
            return proc.returncode, cls._clean_terminal_output(proc.stdout or "")
        except subprocess.TimeoutExpired as exc:
            partial = exc.stdout or b""
            if isinstance(partial, bytes):
                partial = partial.decode("utf-8", "replace")
            return None, cls._clean_terminal_output(partial)
        except OSError as exc:
            return -1, str(exc)

    @classmethod
    def build_ssh_base_cmd(
            cls,
            host: Optional[str] = None,
            password: Optional[str] = None,
            interactive_tty: bool = False,
    ) -> List[str]:
        target_host = host or cls.get_pi_host()
        pw = cls.get_pi_password() if password is None else password
        cmd = [
            "ssh",
            "-o", "StrictHostKeyChecking=no",
            "-o", "UserKnownHostsFile=/dev/null",
            "-o", "LogLevel=ERROR",
            "-o", "ConnectTimeout=10",
            "-o", "ServerAliveInterval=15",
            "-o", "ServerAliveCountMax=3",
        ]
        if pw:
            cmd.extend(["-o", "NumberOfPasswordPrompts=1"])
        else:
            cmd.extend(["-o", "BatchMode=yes"])
        if interactive_tty:
            cmd.append("-tt")
        else:
            cmd.append("-T")
        cmd.append(target_host)
        return cmd

    @classmethod
    def build_remote_env_prefix(cls) -> str:
        """Build shell prefix that resolves Pi PATH (including venvs / platform-tools / cached dirs)."""
        extra_dirs: List[str] = []
        custom_gdm = str(getattr(constants, "CAMBRIONIX_GDM_BIN", "") or "").strip()
        if custom_gdm and "/" in custom_gdm:
            extra_dirs.append(os.path.dirname(custom_gdm))
        for d in cls._discovered_remote_bin_dirs:
            if d and d not in extra_dirs:
                extra_dirs.append(d)
        if not extra_dirs:
            return _REMOTE_PATH_EXPORT
        extra_path = ":".join(shlex.quote(d) for d in extra_dirs)
        return f"{_REMOTE_PATH_EXPORT}; PATH={extra_path}:$PATH; export PATH"

    @classmethod
    def _discover_remote_tool_dirs(
            cls,
            host: Optional[str] = None,
            password: Optional[str] = None,
            timeout: float = 15.0,
    ) -> List[str]:
        """Probe the Raspberry Pi for `gdm` / `adb` locations across nested virtualenvs / /opt."""
        probe_cmd = (
            'find "$HOME" /opt /usr/local -maxdepth 6 '
            '\\( -name gdm -o -name adb \\) \\( -type f -o -type l \\) '
            '2>/dev/null | head -n 10'
        )
        ssh_cmd = cls.build_ssh_base_cmd(host=host, password=password) + [probe_cmd]
        rc, out = cls._run_remote_process(ssh_cmd, password=password, timeout=timeout)
        if rc != 0 and not out:
            return []
        found_dirs: List[str] = []
        for raw_line in (out or "").splitlines():
            path = raw_line.strip()
            if path.startswith("/") and (path.endswith("/gdm") or path.endswith("/adb")):
                d = os.path.dirname(path)
                if d and d not in found_dirs:
                    found_dirs.append(d)
        for d in found_dirs:
            if d not in cls._discovered_remote_bin_dirs:
                cls._discovered_remote_bin_dirs.append(d)
        if found_dirs:
            logger.info(
                f"[CAMBRIONIX] Discovered remote Raspberry Pi tool bin dir(s): {found_dirs}")
        return found_dirs

    @classmethod
    def run_ssh_command(
            cls,
            remote_command: str,
            host: Optional[str] = None,
            password: Optional[str] = None,
            timeout: Optional[float] = None,
    ) -> Tuple[Optional[int], str]:
        """Run a shell command on the Raspberry Pi over SSH and return `(returncode, output)`."""
        cmd_timeout = timeout if timeout is not None else cls.get_ssh_timeout_s()
        wrapped = f"{cls.build_remote_env_prefix()}; {remote_command}"
        ssh_cmd = cls.build_ssh_base_cmd(host=host, password=password) + [wrapped]
        rc, out = cls._run_remote_process(ssh_cmd, password=password, timeout=cmd_timeout)
        if rc == 127 or "command not found" in (out or "").lower():
            prev_cached = list(cls._discovered_remote_bin_dirs)
            discovered = cls._discover_remote_tool_dirs(host=host, password=password)
            if discovered and set(discovered) - set(prev_cached):
                wrapped_retry = f"{cls.build_remote_env_prefix()}; {remote_command}"
                ssh_retry = cls.build_ssh_base_cmd(host=host, password=password) + [wrapped_retry]
                rc, out = cls._run_remote_process(ssh_retry, password=password, timeout=cmd_timeout)
        return rc, out

    @classmethod
    def scp_from_pi(
            cls,
            remote_path: str,
            local_path: str,
            host: Optional[str] = None,
            password: Optional[str] = None,
            timeout: float = 60.0,
    ) -> bool:
        """Copy `remote_path` from the Raspberry Pi back to `local_path` on the gMac."""
        target_host = host or cls.get_pi_host()
        pw = cls.get_pi_password() if password is None else password
        parent = os.path.dirname(os.path.abspath(local_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        cmd = [
            "scp",
            "-o", "StrictHostKeyChecking=no",
            "-o", "UserKnownHostsFile=/dev/null",
            "-o", "LogLevel=ERROR",
            "-o", "ConnectTimeout=10",
        ]
        if pw:
            cmd.extend(["-o", "NumberOfPasswordPrompts=1"])
        else:
            cmd.extend(["-o", "BatchMode=yes"])
        cmd.extend([f"{target_host}:{remote_path}", local_path])
        rc, out = cls._run_remote_process(cmd, password=pw, timeout=timeout)
        if rc == 0 and os.path.isfile(local_path):
            return True
        logger.warning(
            f"[CAMBRIONIX][SCP] Failed transferring '{remote_path}' -> '{local_path}' (rc={rc}): {out}"
        )
        return False

    @staticmethod
    def parse_state_output(output: str) -> Dict[int, Dict[str, Any]]:
        """Parse `gdm issue cambrionix-y3ee - shell "state"` output into per-port status dicts.

        Handles both multi-line CSV output and single-line space-joined output emitted by
        `gazoo_device` (`Cambrionix.shell()` joins lines using `" ".join(...)`).
        """
        states: Dict[int, Dict[str, Any]] = {}
        raw_text = output or ""

        for m in _CAMBRIONIX_CSV_ENTRY_RE.finditer(raw_text):
            port = int(m.group(1))
            raw_cur = m.group(2).strip()
            current_ma = int(raw_cur) if raw_cur.isdigit() else 0
            flags_str = " ".join(m.group(3).strip().split())
            tokens = {tok.upper() for tok in flags_str.split() if tok}
            if "O" in tokens:
                is_on = False
            elif tokens & {"S", "C", "A"} or current_ma > 0:
                is_on = True
            else:
                is_on = False
            states[port] = {
                "port": port,
                "is_on": is_on,
                "current_ma": current_ma,
                "flags": flags_str,
                "raw": m.group(0).strip(),
            }

        for raw_line in raw_text.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            m2 = _FRIENDLY_PORT_LINE_RE.match(line)
            if m2:
                port = int(m2.group(1))
                if port in states:
                    continue
                mode = m2.group(2).strip().lower()
                rest = m2.group(3) or ""
                ma_match = _MA_VALUE_RE.search(rest)
                current_ma = int(ma_match.group(1)) if ma_match else 0
                is_on = mode != "off"
                states[port] = {
                    "port": port,
                    "is_on": is_on,
                    "current_ma": current_ma,
                    "flags": mode.upper(),
                    "raw": line,
                }
        return states

    @classmethod
    def get_all_port_states(
            cls,
            hub_name: Optional[str] = None,
            timeout: Optional[float] = None,
    ) -> Dict[int, Dict[str, Any]]:
        """Run `gdm issue <hub> - shell "state"` over SSH and return parsed `{port: state_dict}`."""
        hub = hub_name or cls.get_hub_name()
        cmd = f'gdm issue {shlex.quote(hub)} - shell "state"'
        with cls._hub_lock(hub):
            rc, out = cls.run_ssh_command(cmd, timeout=timeout)
        if rc != 0:
            logger.warning(f"[CAMBRIONIX] `state` query exited rc={rc}: {out}")
        states = cls.parse_state_output(out)
        if not states and out:
            logger.debug(f"[CAMBRIONIX] Unparsed `state` output:\n{out}")
        return states

    @classmethod
    def _format_ports_summary(cls, ports: Sequence[int], states: Dict[int, Dict[str, Any]]) -> str:
        parts: List[str] = []
        for p in ports:
            st = states.get(p)
            if st is None:
                parts.append(f"port {p}=UNKNOWN")
            else:
                state_word = "ON" if st["is_on"] else "OFF"
                parts.append(f"port {p}={state_word} ({st['current_ma']}mA, flags='{st['flags']}')")
        return ", ".join(parts)

    @classmethod
    def power_off_ports(
            cls,
            ports: Sequence[int],
            hub_name: Optional[str] = None,
            verify: bool = True,
            settle_s: Optional[float] = None,
            context: str = "",
    ) -> bool:
        """Power OFF one or more Cambrionix ports via `gdm issue <hub> - switch_power - power_off <port>`."""
        clean_ports = cls.normalize_ports(ports)
        if not clean_ports:
            return True
        hub = hub_name or cls.get_hub_name()
        ctx_prefix = f"[{context}] " if context else ""
        logger.info(f"[CAMBRIONIX] {ctx_prefix}Powering OFF hub='{hub}' port(s) {clean_ports}...")

        subcmds = " && ".join(
            f"gdm issue {shlex.quote(hub)} - switch_power - power_off {p}"
            for p in clean_ports
        )
        with cls._hub_lock(hub):
            rc, out = cls.run_ssh_command(subcmds, timeout=max(cls.get_ssh_timeout_s(),
                                                               12.0 * len(clean_ports)))
        if rc != 0:
            logger.error(
                f"[CAMBRIONIX] power_off command failed for ports {clean_ports} (rc={rc}): {out}")

        wait_s = cls.get_power_off_wait_s() if settle_s is None else max(0.0, float(settle_s))
        if wait_s > 0:
            time.sleep(wait_s)

        if not verify:
            return rc == 0

        states = cls.get_all_port_states(hub_name=hub)
        if states:
            logger.info(
                f"[CAMBRIONIX] State after power_off: {cls._format_ports_summary(clean_ports, states)}")
        still_on = [p for p in clean_ports if states.get(p, {}).get("is_on", False)]
        if still_on:
            logger.warning(
                f"[CAMBRIONIX] Port(s) {still_on} still ON after power_off; retrying once...")
            retry_cmds = " && ".join(
                f"gdm issue {shlex.quote(hub)} - switch_power - power_off {p}"
                for p in still_on
            )
            with cls._hub_lock(hub):
                cls.run_ssh_command(retry_cmds,
                                    timeout=max(cls.get_ssh_timeout_s(), 12.0 * len(still_on)))
            if wait_s > 0:
                time.sleep(wait_s)
            states = cls.get_all_port_states(hub_name=hub)
            if states:
                logger.info(
                    f"[CAMBRIONIX] State after retry power_off: {cls._format_ports_summary(clean_ports, states)}"
                )
            still_on = [p for p in clean_ports if states.get(p, {}).get("is_on", False)]

        all_known_off = bool(states) and all(
            p in states and not states[p]["is_on"] for p in clean_ports)
        return (rc == 0 or not still_on) and (all_known_off or (not states and rc == 0))

    @classmethod
    def power_on_ports(
            cls,
            ports: Sequence[int],
            hub_name: Optional[str] = None,
            verify: bool = True,
            boot_wait_s: float = 0.0,
            context: str = "",
    ) -> bool:
        """Power ON one or more Cambrionix ports via `gdm issue <hub> - switch_power - power_on <port>`."""
        clean_ports = cls.normalize_ports(ports)
        if not clean_ports:
            return True
        hub = hub_name or cls.get_hub_name()
        ctx_prefix = f"[{context}] " if context else ""
        logger.info(f"[CAMBRIONIX] {ctx_prefix}Powering ON hub='{hub}' port(s) {clean_ports}...")

        subcmds = " && ".join(
            f"gdm issue {shlex.quote(hub)} - switch_power - power_on {p}"
            for p in clean_ports
        )
        with cls._hub_lock(hub):
            rc, out = cls.run_ssh_command(subcmds, timeout=max(cls.get_ssh_timeout_s(),
                                                               12.0 * len(clean_ports)))
        if rc != 0:
            logger.error(
                f"[CAMBRIONIX] power_on command failed for ports {clean_ports} (rc={rc}): {out}")

        time.sleep(1.5)
        ok = rc == 0
        if verify:
            states = cls.get_all_port_states(hub_name=hub)
            if states:
                logger.info(
                    f"[CAMBRIONIX] State after power_on: {cls._format_ports_summary(clean_ports, states)}")
            still_off = [p for p in clean_ports if p in states and not states[p]["is_on"]]
            if still_off:
                logger.warning(
                    f"[CAMBRIONIX] Port(s) {still_off} still OFF after power_on; retrying once...")
                retry_cmds = " && ".join(
                    f"gdm issue {shlex.quote(hub)} - switch_power - power_on {p}"
                    for p in still_off
                )
                with cls._hub_lock(hub):
                    rc2, _ = cls.run_ssh_command(retry_cmds, timeout=max(cls.get_ssh_timeout_s(),
                                                                         12.0 * len(still_off)))
                time.sleep(1.5)
                states = cls.get_all_port_states(hub_name=hub)
                if states:
                    logger.info(
                        f"[CAMBRIONIX] State after retry power_on: {cls._format_ports_summary(clean_ports, states)}"
                    )
                still_off = [p for p in clean_ports if p in states and not states[p]["is_on"]]
                ok = ok or (rc2 == 0)
            ok = ok and not still_off if states else ok

        if ok and boot_wait_s > 0:
            logger.info(
                f"[CAMBRIONIX] Waiting {boot_wait_s:.0f}s for device on port(s) {clean_ports} to boot...")
            time.sleep(boot_wait_s)
        return ok

    @classmethod
    def ensure_ports_off(
            cls,
            all_ports: Sequence[int],
            exclude_ports: Sequence[int] = (),
            hub_name: Optional[str] = None,
            context: str = "",
    ) -> bool:
        """Inspect `shell "state"` and ensure every port in `all_ports - exclude_ports` is OFF."""
        excluded = set(cls.normalize_ports(exclude_ports))
        targets = [p for p in cls.normalize_ports(all_ports) if p not in excluded]
        if not targets:
            return True
        hub = hub_name or cls.get_hub_name()
        ctx_prefix = f"[{context}] " if context else ""
        states = cls.get_all_port_states(hub_name=hub)
        if states:
            logger.info(
                f"[CAMBRIONIX] {ctx_prefix}Current hub state: {cls._format_ports_summary(targets, states)}")
            need_off = [p for p in targets if states.get(p, {}).get("is_on", True)]
        else:
            need_off = list(targets)
        if not need_off:
            logger.info(
                f"[CAMBRIONIX] {ctx_prefix}Verified all target port(s) {targets} are already OFF.")
            return True
        logger.info(
            f"[CAMBRIONIX] {ctx_prefix}Turning OFF port(s) {need_off} so non-active cameras remain off...")
        return cls.power_off_ports(need_off, hub_name=hub, verify=True, context=context)

    @classmethod
    def power_on_device(
            cls,
            device_name: Optional[str],
            all_test_ports: Sequence[int] = (),
            boot_wait_s: Optional[float] = None,
    ) -> Tuple[bool, List[int]]:
        """Ensure all non-target test ports are OFF, then power ON `device_name`'s port(s)."""
        ports = cls.resolve_ports_for_device(device_name)
        if not ports:
            logger.warning(
                f"[CAMBRIONIX] No Cambrionix port mapped for device '{device_name}'. "
                "Configure constants.CAMBRIONIX_DEVICE_PORTS."
            )
            return False, []
        if all_test_ports:
            cls.ensure_ports_off(all_test_ports, exclude_ports=ports,
                                 context=f"Before {device_name}")
        wait_s = 0.0 if boot_wait_s is None else max(0.0, float(boot_wait_s))
        ok = cls.power_on_ports(ports, verify=True, boot_wait_s=wait_s,
                                context=str(device_name or ""))
        return ok, ports

    @classmethod
    def power_off_device(
            cls,
            device_name: Optional[str],
            reason: str = "post-test cleanup",
            notify_log_hooks: bool = True,
    ) -> bool:
        """Wait for post-decommission factory reset, stop remote log capture, and power OFF `device_name`'s port(s)."""
        ports = cls.resolve_ports_for_device(device_name)
        if not ports:
            cls._last_decommission_completed_at = None
            if notify_log_hooks:
                cls.notify_pre_power_off()
            logger.warning(
                f"[CAMBRIONIX] No Cambrionix port mapped for '{device_name}'; skipping port power_off ({reason})."
            )
            return True
        cls.wait_for_post_decommission_settle(device_name=device_name)
        if notify_log_hooks:
            cls.notify_pre_power_off()
        return cls.power_off_ports(ports, verify=True, context=f"{device_name}:{reason}")


class RemotePiDeviceLogCollector:
    """Streams `adb shell catch_log` on the Raspberry Pi to a temp file, SCPs on FAIL, deletes on PASS."""

    def __init__(
            self,
            local_output_path: str,
            remote_log_path: str,
            adb_serial: str = "",
            shell_command: str = DEFAULT_REMOTE_LOG_COMMAND,
            stop_shell_command: str = DEFAULT_REMOTE_STOP_COMMAND,
            pi_host: Optional[str] = None,
            pi_password: Optional[str] = None,
            reconnect_timeout_s: float = 300.0,
            label: str = "RemotePiDeviceLog",
    ) -> None:
        self.local_output_path = local_output_path
        self.remote_log_path = remote_log_path
        self.remote_pid_path = f"{remote_log_path}.pid"
        self.adb_serial = str(adb_serial or "").strip()
        self.shell_command = str(shell_command or DEFAULT_REMOTE_LOG_COMMAND).strip()
        self.stop_shell_command = str(stop_shell_command or DEFAULT_REMOTE_STOP_COMMAND).strip()
        self.pi_host = pi_host or CambrionixUtils.get_pi_host()
        self.pi_password = CambrionixUtils.get_pi_password() if pi_password is None else pi_password
        self.reconnect_timeout_s = float(reconnect_timeout_s)
        self.label = label
        self._stop_event = threading.Event()
        self._stream_stopped = False
        self._finalized = False
        self._thread: Optional[threading.Thread] = None
        self._proc: Optional[subprocess.Popen] = None
        self._pty_pid: Optional[int] = None
        self._pre_poweroff_cb = self.stop_stream

    def _adb_prefix(self) -> str:
        return f"adb -s {shlex.quote(self.adb_serial)}" if self.adb_serial else "adb"

    def _build_remote_capture_script(self) -> str:
        remote_dir = os.path.dirname(self.remote_log_path) or DEFAULT_REMOTE_LOG_DIR
        adb_prefix = self._adb_prefix()
        quoted_dir = shlex.quote(remote_dir)
        quoted_log = shlex.quote(self.remote_log_path)
        quoted_pid = shlex.quote(self.remote_pid_path)
        quoted_cmd = shlex.quote(self.shell_command)
        # Write wrapper script PID so stop_stream kills only this capture loop (multi-terminal safe).
        return (
            f"{CambrionixUtils.build_remote_env_prefix()}; "
            f"mkdir -p {quoted_dir} && : > {quoted_log} && echo $$ > {quoted_pid}; "
            f"trap 'exit 0' TERM INT; "
            f"while true; do "
            f"if {adb_prefix} get-state >/dev/null 2>&1; then "
            f"{adb_prefix} shell {quoted_cmd} >> {quoted_log} 2>&1; "
            f"fi; "
            f"sleep 2; "
            f"done"
        )

    def _run_remote_stream_loop(self) -> None:
        script = self._build_remote_capture_script()
        sshpass_bin = shutil.which("sshpass")
        pw = self.pi_password
        while not self._stop_event.is_set():
            ssh_cmd = CambrionixUtils.build_ssh_base_cmd(
                host=self.pi_host, password=pw
            ) + [script]
            if pw and not sshpass_bin:
                # Stream over stdlib PTY so password auth works without blocking test thread.
                try:
                    pid, master_fd = pty.fork()
                except OSError as exc:
                    logger.warning(f"[{self.label}] PTY fork failed: {exc}")
                    return
                if pid == 0:
                    try:
                        os.execvp(ssh_cmd[0], ssh_cmd)
                    except OSError:
                        os._exit(127)
                self._pty_pid = pid
                sent_pw = False
                sent_yes = False
                tail_buf = b""
                try:
                    while not self._stop_event.is_set():
                        rlist, _, _ = select.select([master_fd], [], [], 0.5)
                        if rlist:
                            try:
                                data = os.read(master_fd, 4096)
                            except OSError:
                                break
                            if not data:
                                break
                            tail_buf = (tail_buf + data)[-512:]
                            low = tail_buf.decode("utf-8", "replace").lower()
                            if not sent_yes and "continue connecting" in low:
                                os.write(master_fd, b"yes\n")
                                sent_yes = True
                            if not sent_pw and pw and "password:" in low:
                                os.write(master_fd, (pw + "\n").encode("utf-8"))
                                sent_pw = True
                        done_pid, _ = os.waitpid(pid, os.WNOHANG)
                        if done_pid == pid:
                            break
                finally:
                    if self._stop_event.is_set():
                        try:
                            os.kill(pid, signal.SIGTERM)
                        except OSError:
                            pass
                    try:
                        os.close(master_fd)
                    except OSError:
                        pass
                    try:
                        os.waitpid(pid, 0)
                    except ChildProcessError:
                        pass
                    self._pty_pid = None
            else:
                env = dict(os.environ)
                full_cmd = [sshpass_bin, "-e"] + ssh_cmd if (pw and sshpass_bin) else ssh_cmd
                if pw and sshpass_bin:
                    env["SSHPASS"] = pw
                try:
                    self._proc = subprocess.Popen(
                        full_cmd,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        env=env,
                    )
                    while not self._stop_event.is_set() and self._proc.poll() is None:
                        time.sleep(0.5)
                except OSError as exc:
                    logger.warning(f"[{self.label}] Failed starting SSH device log stream: {exc}")
                    return
                finally:
                    if self._proc is not None and self._proc.poll() is None:
                        try:
                            self._proc.terminate()
                            self._proc.wait(timeout=3)
                        except Exception:
                            try:
                                self._proc.kill()
                            except Exception:
                                pass
                    self._proc = None
            if not self._stop_event.wait(2.0):
                continue

    def start(self) -> None:
        self._stop_event.clear()
        self._stream_stopped = False
        self._finalized = False
        CambrionixUtils.register_pre_poweroff_hook(self._pre_poweroff_cb)
        self._thread = threading.Thread(
            target=self._run_remote_stream_loop,
            name=f"{self.label}-ssh",
            daemon=True,
        )
        self._thread.start()
        logger.info(
            f"[{self.label}] Started remote Pi log capture ({self.pi_host}:{self.remote_log_path}, "
            f"adb='{self.adb_serial or '<auto>'}')"
        )

    def stop_stream(self) -> None:
        """Stop capturing logs on the Raspberry Pi while leaving the remote log file intact for SCP/cleanup."""
        if self._stream_stopped:
            return
        self._stream_stopped = True
        self._stop_event.set()
        CambrionixUtils.unregister_pre_poweroff_hook(self._pre_poweroff_cb)

        adb_prefix = self._adb_prefix()
        quoted_pid = shlex.quote(self.remote_pid_path)
        stop_parts = [
            f'if [ -f {quoted_pid} ]; then kill $(cat {quoted_pid}) 2>/dev/null || true; fi'
        ]
        if self.stop_shell_command:
            stop_parts.append(
                f'{adb_prefix} shell {shlex.quote(self.stop_shell_command)} >/dev/null 2>&1 || true')
        try:
            CambrionixUtils.run_ssh_command(
                "; ".join(stop_parts),
                host=self.pi_host,
                password=self.pi_password,
                timeout=8.0,
            )
        except Exception as err:
            logger.debug(f"[{self.label}] Remote stop warning: {err}")

        if self._pty_pid is not None:
            try:
                os.kill(self._pty_pid, signal.SIGTERM)
            except OSError:
                pass
        if self._proc is not None and self._proc.poll() is None:
            try:
                self._proc.terminate()
            except OSError:
                pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=4.0)

    def stop(self, keep_log: bool = True) -> Optional[str]:
        """Stop stream; if `keep_log` (FAIL), SCP log from Pi to gMac and delete remote copy; else delete remote copy."""
        if self._finalized:
            return self.local_output_path if (
                        keep_log and os.path.isfile(self.local_output_path)) else None
        self._finalized = True
        self.stop_stream()

        transferred_path: Optional[str] = None
        if keep_log:
            logger.info(
                f"[{self.label}] Test FAILED -> copying device log from Pi '{self.remote_log_path}' "
                f"to gMac '{self.local_output_path}'..."
            )
            if CambrionixUtils.scp_from_pi(
                    self.remote_log_path,
                    self.local_output_path,
                    host=self.pi_host,
                    password=self.pi_password,
            ):
                size_kb = os.path.getsize(self.local_output_path) / 1024.0
                logger.info(
                    f"[{self.label}] Saved Pi device log to '{self.local_output_path}' ({size_kb:.1f} KB)."
                )
                transferred_path = self.local_output_path
        else:
            logger.info(
                f"[{self.label}] Test PASSED -> removing Pi device log '{self.remote_log_path}' without transfer."
            )

        cleanup_cmd = f"rm -f {shlex.quote(self.remote_log_path)} {shlex.quote(self.remote_pid_path)}"
        try:
            CambrionixUtils.run_ssh_command(
                cleanup_cmd,
                host=self.pi_host,
                password=self.pi_password,
                timeout=10.0,
            )
        except Exception as err:
            logger.debug(f"[{self.label}] Remote log cleanup warning: {err}")
        return transferred_path


def make_remote_log_path(device: Optional[str], iteration: int, ts: str) -> str:
    safe_dev = re.sub(r"[^A-Za-z0-9_.-]", "_", str(device or "device")).strip("_") or "device"
    host_short = re.sub(r"[^A-Za-z0-9_.-]", "_", socket.gethostname().split(".")[0]) or "host"
    remote_dir = CambrionixUtils.get_remote_log_dir().rstrip("/")
    return f"{remote_dir}/camlog_{host_short}_pid{os.getpid()}_iter{iteration}_{safe_dev}_{ts}.log"
