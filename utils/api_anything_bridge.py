"""Bridge to `api-anything` (https://github.com/goodnight000/api-anything).

Turns marketplaces without official APIs (FunPay, GGsel, Playerok, Plati) into
structured, self-healing operations managed by `api-anything serve`:
- Syncs bundled site specs from `api_anything_sites/*.json` into
  `API_ANYTHING_HOME/sites` (without overwriting user-learned/healed specs).
- Reuses an already-running `api-anything serve` if reachable, or starts a
  managed local server automatically and shuts down the full process tree on
  exit (including on Windows where `npx` spawns child `node.exe` processes).
- Follows `result.more` automatically when a large list (e.g. FunPay's 450+
  KZT rows) is split across local result pages, with zero extra site requests.
- Translates `api-anything` error classes (`auth`, `blocked`, `drift`, `rate`)
  into clear Russian diagnostics with exact next-step commands.
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

PROJECT_SITES_DIR = Path(__file__).resolve().parent.parent / "api_anything_sites"


class ApiAnythingBridgeError(RuntimeError):
    """Raised when an `api-anything` call fails or the backend is unavailable."""


def api_anything_home() -> Path:
    return Path(os.environ.get("API_ANYTHING_HOME") or (Path.home() / ".api-anything"))


def sync_site_specs(
    source_dir: Optional[Path] = None,
    target_home: Optional[Path] = None,
    force: bool = False,
) -> List[str]:
    """Copy bundled `<site>.json` specs into `<API_ANYTHING_HOME>/sites/`.

    By default (`force=False`) existing files are preserved so operations
    learned or healed by the user (`api-anything learn` / `heal`) are kept.
    """
    src = Path(source_dir) if source_dir else PROJECT_SITES_DIR
    if not src.exists():
        return []
    dst_dir = (Path(target_home) if target_home else api_anything_home()) / "sites"
    dst_dir.mkdir(parents=True, exist_ok=True)

    synced: List[str] = []
    for spec_file in sorted(src.glob("*.json")):
        target = dst_dir / spec_file.name
        if force or not target.exists():
            shutil.copy2(spec_file, target)
            synced.append(spec_file.stem)
            logger.info("api-anything: synced site spec %s -> %s", spec_file.name, target)
    return synced


def format_call_error(site: str, op: str, result: Mapping[str, Any]) -> str:
    klass = str(result.get("class") or "error")
    reason = str(result.get("reason") or result.get("error") or klass)
    next_hint = str(result.get("next") or "").strip()

    hints = {
        "auth": f"требуется вход — выполни `npx api-anything login {site}`",
        "blocked": f"защита/ограничение площадки — проверь регион или войди через `npx api-anything login {site}`",
        "drift": f"вёрстка/API площадки изменились — выполни `npx api-anything heal {site} {op}`",
        "rate": "превышен лимит запросов — увеличь REQUEST_DELAY",
    }
    advice = next_hint or hints.get(klass, "")
    base = f"api-anything [{site}.{op}] ({klass}): {reason}"
    return f"{base} ({advice})" if advice else base


class ApiAnythingBridge:
    """Shared `api-anything` client lifecycle for all marketplace sources."""

    def __init__(
        self,
        *,
        base_url: Optional[str] = None,
        token: Optional[str] = None,
        timeout: float = 60.0,
        startup_timeout: float = 120.0,
        auto_start: bool = True,
        max_chars: int = 120_000,
        max_tier: Optional[int] = None,
        sync_specs: bool = True,
        force_sync_specs: bool = False,
        client: Any = None,
    ) -> None:
        self.base_url = base_url or os.environ.get("API_ANYTHING_URL") or None
        self.token = token or os.environ.get("API_ANYTHING_TOKEN") or None
        self.timeout = timeout
        self.startup_timeout = startup_timeout
        self.auto_start = auto_start
        self.max_chars = max_chars
        self.max_tier = max_tier
        self.sync_specs = sync_specs
        self.force_sync_specs = force_sync_specs
        self._client = client
        self._owned_server = None

    def ensure_started(self) -> Any:
        if self._client is not None:
            return self._client

        try:
            from api_anything import Client, Server
            from api_anything.errors import ApiAnythingError
        except ImportError as exc:
            raise ApiAnythingBridgeError(
                "Пакет `api-anything` не установлен. Установи: pip install api-anything"
            ) from exc

        if self.sync_specs:
            sync_site_specs(force=self.force_sync_specs)

        # 1. Reuse an already-running local/remote `api-anything serve` if reachable.
        probe = Client(base_url=self.base_url, token=self.token, timeout=min(self.timeout, 10.0))
        try:
            health = probe.health()
            if isinstance(health, dict) and health.get("ok"):
                self._client = Client(base_url=probe.base_url, token=self.token, timeout=self.timeout)
                logger.info(
                    "api-anything: connected to running server at %s (v%s)",
                    probe.base_url, health.get("version", "?"),
                )
                return self._client
        except ApiAnythingError:
            pass

        if not self.auto_start:
            raise ApiAnythingBridgeError(
                f"Сервер api-anything недоступен по адресу {probe.base_url}. "
                "Запусти `npx api-anything serve` или включи auto_start."
            )

        # 2. Start a managed local server automatically.
        try:
            server = Server(startup_timeout=self.startup_timeout).start()
            self._owned_server = server
            self._client = server.client(timeout=self.timeout)
            logger.info(
                "api-anything: started managed server at %s (v%s)",
                server.url, server.version or "?",
            )
            return self._client
        except Exception as exc:
            raise ApiAnythingBridgeError(f"Не удалось запустить api-anything serve: {exc}") from exc

    def call(
        self,
        site: str,
        op: str,
        args: Optional[Mapping[str, Any]] = None,
        *,
        max_chars: Optional[int] = None,
        max_tier: Optional[int] = None,
        follow_more: bool = True,
    ) -> Any:
        """Call a read operation and return its `data` payload (collecting all
        local continuation pages when `follow_more=True`)."""
        client = self.ensure_started()
        cap = max_chars if max_chars is not None else self.max_chars
        tier = max_tier if max_tier is not None else self.max_tier

        try:
            result = client.call(
                site,
                op,
                args=dict(args) if args else None,
                max_chars=cap,
                max_tier=tier,
            )
        except Exception as exc:
            raise ApiAnythingBridgeError(f"api-anything [{site}.{op}] сбой запроса: {exc}") from exc

        if not result.ok:
            raise ApiAnythingBridgeError(format_call_error(site, op, result))

        data = result.data
        if follow_more and isinstance(data, list):
            collected = list(data)
            more = result.more
            guard = 0
            while isinstance(more, dict) and more.get("resultId") and guard < 100:
                guard += 1
                page = client.result(
                    more["resultId"],
                    offset=more.get("offset"),
                    max_chars=cap,
                )
                if not page.ok:
                    break
                chunk = page.data
                if not isinstance(chunk, list) or not chunk:
                    break
                collected.extend(chunk)
                more = page.more
            return collected

        return data

    def batch(
        self,
        calls: Iterable[Tuple[str, str, Optional[Mapping[str, Any]]]],
        *,
        concurrency: int = 4,
        chunk_size: int = 20,
    ) -> List[Dict[str, Any]]:
        """Execute multiple read calls concurrently via `api-anything` batch endpoint.

        Automatically chunks into slices of at most `chunk_size` (api-anything's
        `/v1/batch` limit is 20 items per request).
        """
        client = self.ensure_started()
        call_list = list(calls)
        if not call_list:
            return []

        step = max(1, min(chunk_size, 20))
        out: List[Dict[str, Any]] = []
        for i in range(0, len(call_list), step):
            chunk = call_list[i:i + step]
            try:
                batch_res = client.batch(chunk, concurrency=concurrency)
            except Exception as exc:
                raise ApiAnythingBridgeError(f"api-anything batch сбой: {exc}") from exc

            for res in batch_res.results:
                out.append({
                    "ok": bool(res.ok),
                    "data": res.data if res.ok else None,
                    "class": res.klass,
                    "reason": res.reason,
                })
        return out

    def close(self) -> None:
        server, self._owned_server = self._owned_server, None
        self._client = None
        if server is None:
            return
        proc = getattr(server, "process", None)
        if os.name == "nt" and proc is not None and proc.poll() is None:
            # On Windows `npx` launches a child `node.exe` process; terminating
            # only the wrapper leaves `node.exe` holding pipes open. Kill the
            # whole child process tree cleanly.
            try:
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                    check=False,
                )
            except Exception:
                pass
        try:
            server.stop(timeout=3)
        except Exception:
            pass

    def __enter__(self) -> "ApiAnythingBridge":
        self.ensure_started()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()
