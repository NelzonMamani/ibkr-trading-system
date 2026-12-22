from __future__ import annotations

import importlib
import json
import os
import re
import sqlite3
import tempfile
import threading
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Optional

from src.config.config_resolver import get_config
from src.config.runtime_config import get_persistence_sqlite_path


def _optional_provider_module(name: str):
    """Load only the selected source; a broken installed package is not absence."""
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as exc:
        if exc.name != name:
            raise
        return None


_CACHE_LOCKS: dict[str, threading.RLock] = {}
# Windows realpath/Path.resolve opens the leaf with share mode 0. Serialize
# canonicalization as well as file handles/publication, not just the writers.
# Order is always this process-local I/O gate, then the canonical per-path lock.
_CACHE_LOCKS_GUARD = threading.RLock()


def resolve_float_cache_path(path: str | Path) -> Path:
    with _CACHE_LOCKS_GUARD:
        return Path(path).resolve()


@contextmanager
def _cache_lock(path: Path):
    with _CACHE_LOCKS_GUARD:
        canonical = resolve_float_cache_path(path)
        lock = _CACHE_LOCKS.setdefault(os.path.normcase(str(canonical)), threading.RLock())
        with lock:
            yield canonical


def read_float_cache_text(path: Path) -> str:
    # read_text closes its handle before releasing the publication gate.
    with _cache_lock(path) as canonical:
        return canonical.read_text(encoding="utf-8")


def float_cache_mtime_ns(path: Path) -> int | None:
    with _cache_lock(path) as canonical:
        try:
            return canonical.stat().st_mtime_ns
        except FileNotFoundError:
            return None


@dataclass(frozen=True)
class FloatResult:
    value: Optional[int]
    source: str


class FloatProvider:
    """
    Canonical float discovery service.

    Sources:
    1) Yahoo Finance (primary)
    2) Finviz HTML parsing (fallback)

    Results are cached in:
        data/reference/float_cache.json

    and persisted in SQLite:
        symbol_fundamentals table
    """

    def __init__(
        self,
        cache_path: str | Path | None = None,
        ttl_days: int = 7,
        sqlite_path: str | None = None,
    ) -> None:

        self.cache_path = resolve_float_cache_path(get_config("SCANNER_FLOAT_CACHE_FILE") if cache_path is None else cache_path)
        print(f"[FLOAT][CACHE_PATH] path={self.cache_path}")
        self.ttl = timedelta(days=max(int(ttl_days), 1))

        self.sqlite_path = sqlite_path or get_persistence_sqlite_path(
            default="data/ibkr_system.db"
        )
        self.last_float_failures: list[tuple[str, str]] = []
        self.last_cache_used: bool = False
        self.last_fallback_used: bool = False

        self._cache = self._load_cache()

        self._ensure_db()

    def record_discovery(self, symbol: str, value: int, source: str) -> None:
        """Persist a discovered float to canonical JSON + sqlite."""
        self._handle_success(symbol=str(symbol or "").upper().strip(), value=int(value), source=str(source or "UNKNOWN"))

    # ======================================================
    # PUBLIC ENTRY POINT
    # ======================================================

    def get_float(self, symbol: str) -> tuple[Optional[int], str]:

        symbol = str(symbol or "").upper().strip()
        self.last_float_failures = []
        self.last_cache_used = False
        self.last_fallback_used = False

        if not symbol:
            return None, "UNKNOWN"

        # ----------------------------------
        # DB CACHE
        # ----------------------------------

        db_value = self._get_db_float(symbol, allow_stale=False)

        if db_value is not None:
            self.last_cache_used = True
            print(f"[FLOAT][CACHE_USED] symbol={symbol} source=DB")
            return db_value.value, db_value.source

        # ----------------------------------
        # JSON CACHE
        # ----------------------------------

        cache_value = self._get_json_float(symbol, allow_stale=False)
        if cache_value is not None:
            self.last_cache_used = True
            print(f"[FLOAT][CACHE_USED] symbol={symbol} source=JSON")
            self._upsert_db(symbol, cache_value.value, cache_value.source)
            return cache_value.value, cache_value.source

        # ----------------------------------
        # DISCOVERY
        # ----------------------------------

        value, reason = self.provider_yahoo(symbol)
        if value is None:
            self.last_float_failures.append(("YAHOO", reason or "UNKNOWN"))

        if value:
            self._handle_success(symbol, value, "YAHOO")
            return value, "YAHOO"

        value, reason = self.provider_finviz(symbol)
        if value is None:
            self.last_float_failures.append(("FINVIZ", reason or "UNKNOWN"))

        if value:
            self._handle_success(symbol, value, "FINVIZ")
            return value, "FINVIZ"

        # Last-known-good fallback (never return None if historical data exists).
        stale_db_value = self._get_db_float(symbol, allow_stale=True)
        if stale_db_value is not None:
            self.last_cache_used = True
            self.last_fallback_used = True
            print(f"[FLOAT][FALLBACK_USED] symbol={symbol} source=DB_LAST_KNOWN_GOOD")
            return stale_db_value.value, stale_db_value.source

        stale_json_value = self._get_json_float(symbol, allow_stale=True)
        if stale_json_value is not None:
            self.last_cache_used = True
            self.last_fallback_used = True
            print(f"[FLOAT][FALLBACK_USED] symbol={symbol} source=JSON_LAST_KNOWN_GOOD")
            self._upsert_db(symbol, stale_json_value.value, stale_json_value.source)
            return stale_json_value.value, stale_json_value.source

        return None, "UNKNOWN"

    # ======================================================
    # PROVIDERS
    # ======================================================

    def provider_yahoo(self, symbol: str) -> tuple[Optional[int], str]:

        yf = _optional_provider_module("yfinance")
        if yf is None:
            return None, "YFINANCE_UNAVAILABLE"

        try:

            ticker = yf.Ticker(symbol)

            info = ticker.info

            value = info.get("floatShares")

            if value and int(value) > 0:

                return int(value), "OK"

        except Exception:

            return None, "REQUEST_ERROR"

        return None, "FIELD_NOT_FOUND"

    def provider_finviz(self, symbol: str) -> tuple[Optional[int], str]:

        requests = _optional_provider_module("requests")
        if requests is None:
            return None, "REQUESTS_UNAVAILABLE"
        bs4 = _optional_provider_module("bs4")
        if bs4 is None:
            return None, "BEAUTIFULSOUP_UNAVAILABLE"
        BeautifulSoup = bs4.BeautifulSoup

        # Use the canonical stock route directly and never forward to another host.
        if not isinstance(symbol, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9.-]{0,15}", symbol):
            return None, "INVALID_SYMBOL"
        url = f"https://finviz.com/stock?t={symbol}"

        try:

            response = requests.get(
                url,
                headers={"User-Agent": "Mozilla/5.0"},
                timeout=8,
                allow_redirects=False,
            )

            status = getattr(response, "status_code", 200)
            if status == 429:
                return None, "RATE_LIMITED"
            if status in (401, 403):
                return None, "ACCESS_DENIED"
            if status != 200:
                return None, "HTTP_ERROR"

            soup = BeautifulSoup(response.content, "html.parser")

            table = soup.find("table", class_="snapshot-table2")

            if not table:
                return None, "TABLE_NOT_FOUND"

            # Match the two labels accepted by the IBKR scanner. Never
            # borrow a value from the next row or from a nested table.
            found = None
            for cell in table.find_all("td"):
                if cell.find_parent("table") is not table:
                    continue
                label = " ".join(cell.get_text(" ", strip=True).split())
                if label not in {"Float", "Shs Float"}:
                    continue
                sibling = cell.find_next_sibling()
                if found is not None or not sibling or sibling.name != "td" or sibling.find("table"):
                    return None, "PARSE_ERROR"
                found = self._parse_shares_value(sibling.get_text(" ", strip=True))
                if found is None:
                    return None, "PARSE_ERROR"
            if found is not None:
                return found, "OK"

        except Exception:

            return None, "REQUEST_ERROR"

        return None, "FIELD_NOT_FOUND"

    # ======================================================
    # SUCCESS HANDLING
    # ======================================================

    def _handle_success(self, symbol: str, value: int, source: str) -> None:

        print(
            "[FLOAT][DISCOVERY] "
            f"symbol={symbol} provider={source} result=SUCCESS value={value}"
        )

        self._write_cache_entry(symbol, value, source)

        self._upsert_db(symbol, value, source)

    # ======================================================
    # CACHE
    # ======================================================

    def _load_cache(self) -> dict[str, dict]:

        try:

            payload = json.loads(read_float_cache_text(self.cache_path))

            if isinstance(payload, dict):
                print(f"[FLOAT][CACHE_LOAD] path={self.cache_path} entries={len(payload)}")
                return payload

        except Exception:
            print(f"[FLOAT][CACHE_LOAD] path={self.cache_path} entries=0")
            return {}

        return {}

    def _write_cache_entry(self, symbol: str, value: int, source: str) -> None:

        # Providers and discovery workers share one file within the runtime.
        # Merge from disk under a per-path lock; publish atomically for readers.
        with _cache_lock(self.cache_path):
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            current = self._load_cache()
            current[symbol] = {
                "float": int(value),
                "source": source,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8",
                        dir=self.cache_path.parent, prefix=self.cache_path.name + ".",
                        suffix=".tmp", delete=False) as handle:
                    temporary = Path(handle.name)
                    json.dump(current, handle, indent=2, sort_keys=True)
                os.replace(temporary, self.cache_path)
                self._cache = current
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
        print(
            "[FLOAT][CACHE_WRITE] "
            f"symbol={symbol} path={self.cache_path} source={source} value={int(value)}"
        )

    # ======================================================
    # DB
    # ======================================================

    def _ensure_db(self) -> None:

        path = Path(self.sqlite_path)

        path.parent.mkdir(parents=True, exist_ok=True)

        with closing(sqlite3.connect(path)) as conn, conn:

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS symbol_fundamentals (
                    symbol TEXT PRIMARY KEY,
                    float INTEGER,
                    source TEXT,
                    last_updated TEXT
                )
                """
            )

            conn.commit()

    def _get_db_float(self, symbol: str, *, allow_stale: bool = False) -> FloatResult | None:

        with closing(sqlite3.connect(self.sqlite_path)) as conn, conn:

            row = conn.execute(
                "SELECT float, source, last_updated FROM symbol_fundamentals WHERE symbol = ?",
                (symbol,),
            ).fetchone()

        if row is None:
            return None

        value = row[0]

        source = str(row[1] or "UNKNOWN")

        last_updated = row[2]

        if value is None:
            return None

        if not allow_stale and self._is_stale(last_updated):
            return None

        return FloatResult(value=int(value), source=source)

    def _get_json_float(self, symbol: str, *, allow_stale: bool = False) -> FloatResult | None:
        cache_entry = self._cache.get(symbol)
        if not isinstance(cache_entry, dict):
            return None
        if not allow_stale and self._is_stale(cache_entry.get("timestamp")):
            return None
        value = cache_entry.get("float")
        if not isinstance(value, int) or value <= 0:
            return None
        source = str(cache_entry.get("source") or "CACHE")
        return FloatResult(value=value, source=source)

    def _upsert_db(self, symbol: str, value: int, source: str) -> None:

        with closing(sqlite3.connect(self.sqlite_path)) as conn, conn:

            conn.execute(
                """
                INSERT INTO symbol_fundamentals(symbol, float, source, last_updated)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(symbol) DO UPDATE SET
                    float=excluded.float,
                    source=excluded.source,
                    last_updated=excluded.last_updated
                """,
                (
                    symbol,
                    int(value),
                    source,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )

            conn.commit()

    # ======================================================
    # UTILITIES
    # ======================================================

    def _is_stale(self, timestamp: object) -> bool:

        if not isinstance(timestamp, str):
            return True

        try:
            parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        except ValueError:
            return True

        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)

        return datetime.now(timezone.utc) - parsed > self.ttl

    @staticmethod
    def _parse_shares_value(value: object) -> Optional[int]:

        text = str(value).strip().upper()
        if len(text) > 28:
            return None
        match = re.fullmatch(r"([0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)([.][0-9]+)?([KMB]?)", text)
        if not match:
            return None
        whole, fraction, suffix = match.groups()
        amount = Decimal(whole.replace(",", "") + (fraction or ""))
        shares = amount * {"": 1, "K": 1000, "M": 1000000, "B": 1000000000}[suffix]
        if shares <= 0 or shares > 2**63 - 1 or shares != shares.to_integral_value():
            return None
        return int(shares)
