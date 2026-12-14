"""Windows-safe single-instance lock + localhost window-activation IPC helper."""

from __future__ import annotations

import atexit
import ctypes
import os
import socket
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

_ERROR_ALREADY_EXISTS = 183
_ASFW_ANY = 0xFFFFFFFF


def _default_lock_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    p = Path(base) / "NexLifTech" / "locks"
    p.mkdir(parents=True, exist_ok=True)
    return p


def activate_tk_window(root: Any) -> None:
    """Restore, raise, and focus an existing Tkinter / CustomTkinter window on Windows."""
    if root is None:
        return
    try:
        state = str(root.state())
    except Exception:
        state = ""
    try:
        if state in ("iconic", "withdrawn"):
            root.deiconify()
        else:
            root.deiconify()
        root.lift()
        root.attributes("-topmost", True)
        root.focus_force()

        def _drop_topmost() -> None:
            try:
                root.attributes("-topmost", False)
            except Exception:
                pass

        root.after(140, _drop_topmost)
    except Exception:
        pass


class SingleInstanceGuard:
    """Ensures only one GUI instance runs per app_id and focuses the active window on re-launch."""

    def __init__(self, app_id: str, *, lock_dir: Optional[str | Path] = None) -> None:
        clean_id = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in app_id)
        self.app_id = clean_id
        self.lock_dir = Path(lock_dir) if lock_dir is not None else _default_lock_dir()
        self.lock_dir.mkdir(parents=True, exist_ok=True)
        self.port_file = self.lock_dir / f"{clean_id}.port"

        self._mutex_handle: Any = None
        self._sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._stop_evt = threading.Event()
        self._activate_cb: Optional[Callable[[], None]] = None
        self._pending_activation = False
        self._is_primary = False

    @property
    def is_primary(self) -> bool:
        return self._is_primary

    def acquire_or_activate(self) -> bool:
        """Return True if this process owns the primary lock; False if an existing instance was signaled."""
        if os.name == "nt":
            kernel32 = ctypes.windll.kernel32
            mutex_name = f"Local\\{self.app_id}_SingleInstance"
            handle = kernel32.CreateMutexW(None, False, mutex_name)
            last_err = kernel32.GetLastError()
            if handle and last_err == _ERROR_ALREADY_EXISTS:
                kernel32.CloseHandle(handle)
                self._signal_existing_instance()
                return False
            self._mutex_handle = handle

        # Bind localhost ephemeral IPC listener to receive activation signals
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(4)
        srv.settimeout(0.4)
        port = srv.getsockname()[1]

        if os.name != "nt" and not self._try_posix_port_lock(port):
            srv.close()
            self._signal_existing_instance()
            return False

        self._sock = srv
        self._is_primary = True
        self._write_port(port)
        self._thread = threading.Thread(target=self._serve_loop, daemon=True, name=f"ipc-{self.app_id}")
        self._thread.start()
        atexit.register(self.release)
        return True

    def _try_posix_port_lock(self, port: int) -> bool:
        if not self.port_file.exists():
            return True
        try:
            old_port = int(self.port_file.read_text(encoding="utf-8").strip())
            with socket.create_connection(("127.0.0.1", old_port), timeout=0.35):
                return False
        except Exception:
            return True

    def _write_port(self, port: int) -> None:
        tmp = self.port_file.with_suffix(".tmp")
        tmp.write_text(str(port), encoding="utf-8")
        os.replace(tmp, self.port_file)

    def set_tk_window(self, root: Any) -> None:
        """Bind a Tk/CustomTkinter root window so future launches restore and focus it."""

        def _on_activate() -> None:
            try:
                root.after(0, lambda: activate_tk_window(root))
            except Exception:
                pass

        self._activate_cb = _on_activate
        if self._pending_activation:
            self._pending_activation = False
            _on_activate()

    def _signal_existing_instance(self) -> bool:
        if os.name == "nt":
            try:
                ctypes.windll.user32.AllowSetForegroundWindow(_ASFW_ANY)
            except Exception:
                pass
        deadline = time.monotonic() + 1.8
        while time.monotonic() < deadline:
            try:
                if self.port_file.is_file():
                    raw = self.port_file.read_text(encoding="utf-8").strip()
                    port = int(raw)
                    if port > 0:
                        with socket.create_connection(("127.0.0.1", port), timeout=0.6) as cli:
                            cli.sendall(b"ACTIVATE\n")
                        return True
            except Exception:
                pass
            time.sleep(0.06)
        return False

    def _serve_loop(self) -> None:
        while not self._stop_evt.is_set() and self._sock is not None:
            try:
                conn, _addr = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                data = conn.recv(64)
                if b"ACTIVATE" in data:
                    if self._activate_cb is not None:
                        self._activate_cb()
                    else:
                        self._pending_activation = True
            except Exception:
                pass
            finally:
                try:
                    conn.close()
                except Exception:
                    pass

    def release(self) -> None:
        """Stop IPC server, clean lockfile, and release Windows mutex handle."""
        self._stop_evt.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except Exception:
                pass
            self._sock = None
        if self._is_primary:
            try:
                if self.port_file.exists():
                    self.port_file.unlink()
            except Exception:
                pass
        if os.name == "nt" and self._mutex_handle:
            try:
                ctypes.windll.kernel32.CloseHandle(self._mutex_handle)
            except Exception:
                pass
            self._mutex_handle = None
        self._is_primary = False
