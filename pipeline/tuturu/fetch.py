"""Вежливый HTTP-клиент: кэш ответов в SQLite, ограничение частоты, повторы при сбоях."""

from __future__ import annotations

import gzip
import http.client
import http.cookiejar
import sqlite3
import time
import urllib.error
import urllib.request
import zlib
from pathlib import Path
from typing import Callable

USER_AGENT = "tuturu-crawler/0.1 (personal non-commercial research)"
RETRY_STATUSES = {429, 500, 502, 503, 504}
OUTAGE_PAUSE = 60.0  # пока связи нет, пробуем раз в минуту: она возвращается короткими окнами


class FetchError(Exception):
    """Запрос не удался и повторять его бессмысленно (или кончились попытки)."""


class BlockedError(FetchError):
    """Сайт перенаправил на капчу: нас сочли ботом. Обход нужно остановить и продолжить позже."""


class _StopAtCaptcha(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if "/captcha/" in newurl:
            raise BlockedError(f"tutu показал капчу на {req.full_url}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class Fetcher:
    """Загружает страницы не чаще одного раза в `min_interval` секунд и кэширует их.

    Кэш хранит текст ответа (после `trim`, если он задан) в сжатом виде, поэтому
    повторный запуск обхода не ходит в сеть за уже полученными страницами.
    """

    def __init__(
        self,
        cache_path: str | Path,
        min_interval: float = 5.0,
        max_retries: int = 4,
        timeout: float = 30.0,
        opener: Callable | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        shared_interval: bool = False,
        patience: float = 0.0,
    ) -> None:
        self.db = sqlite3.connect(str(cache_path))
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS responses ("
            " key TEXT PRIMARY KEY, method TEXT, url TEXT,"
            " fetched_at REAL, body BLOB)"
        )
        self.db.commit()
        self.min_interval = min_interval
        self.max_retries = max_retries
        self.timeout = timeout
        # tutu иногда отвечает 307 с установкой cookie и ждёт её в повторном запросе.
        # Капчу не обходим: при переадресации на неё сразу останавливаемся.
        self.opener = opener or urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
            _StopAtCaptcha(),
        ).open
        self.sleep = sleep
        self.clock = clock
        # Интервал общий для всех процессов с этим кэшем: два обхода сразу не удваивают нагрузку на tutu.
        self.shared_interval = shared_interval
        # Сколько секунд ждать возвращения связи, когда быстрые повторы кончились (для долгих фоновых обходов).
        self.patience = patience
        self._last_request: float | None = None
        self.stats = {"network": 0, "cache": 0, "retries": 0}

    def close(self) -> None:
        self.db.close()

    def fetch(
        self,
        url: str,
        method: str = "GET",
        max_age: float | None = None,
        trim: Callable[[str], str] | None = None,
    ) -> str:
        """Вернуть текст ответа: из кэша, если он свежее `max_age` секунд, иначе из сети."""
        key = f"{method} {url}"
        row = self.db.execute(
            "SELECT fetched_at, body FROM responses WHERE key = ?", (key,)
        ).fetchone()
        if row and (max_age is None or time.time() - row[0] < max_age):
            self.stats["cache"] += 1
            return zlib.decompress(row[1]).decode("utf-8")

        text = self._fetch_network(url, method)
        if trim:
            text = trim(text)
        self.db.execute(
            "INSERT OR REPLACE INTO responses (key, method, url, fetched_at, body)"
            " VALUES (?, ?, ?, ?, ?)",
            (key, method, url, time.time(), zlib.compress(text.encode("utf-8"), 9)),
        )
        self.db.commit()
        return text

    def cached(self, url_prefix: str, method: str = "GET") -> list[str]:
        """Все ответы из кэша, чей адрес начинается с url_prefix, от новых к старым. В сеть не ходит."""
        key = f"{method} {url_prefix}"
        rows = self.db.execute("SELECT body FROM responses WHERE key >= ? AND key < ? ORDER BY fetched_at DESC",
                               (key, key + "\U0010ffff"))
        return [zlib.decompress(body).decode("utf-8") for (body,) in rows]

    def _wait_turn(self) -> None:
        wait = 0.0
        if self._last_request is not None:
            wait = self._last_request + self.min_interval - self.clock()
        if self.shared_interval:
            last = self.db.execute("SELECT MAX(fetched_at) FROM responses").fetchone()[0]
            if last is not None:
                wait = max(wait, last + self.min_interval - time.time())
        if wait > 0:
            self.sleep(min(wait, self.min_interval))
        self._last_request = self.clock()

    def _fetch_network(self, url: str, method: str) -> str:
        backoff = 5.0
        attempt = 0
        outage_started: float | None = None
        while True:
            self._wait_turn()
            request = urllib.request.Request(
                url,
                method=method,
                data=b"" if method == "POST" else None,
                headers={
                    "User-Agent": USER_AGENT,
                    "Accept-Encoding": "gzip",
                    "Accept": "application/json, text/html;q=0.9",
                },
            )
            try:
                with self.opener(request, timeout=self.timeout) as response:
                    raw = response.read()
                    if response.headers.get("Content-Encoding") == "gzip":
                        raw = gzip.decompress(raw)
                    self.stats["network"] += 1
                    return raw.decode("utf-8")
            except urllib.error.HTTPError as error:
                if error.code not in RETRY_STATUSES or attempt >= self.max_retries:
                    raise FetchError(f"HTTP {error.code}: {url}") from error
                retry_after = error.headers.get("Retry-After") if error.headers else None
                wait = float(retry_after) if retry_after and retry_after.isdigit() else backoff
            except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException) as error:
                wait = backoff
                if attempt >= self.max_retries:
                    if outage_started is None:
                        outage_started = self.clock()
                    if self.clock() + OUTAGE_PAUSE > outage_started + self.patience:
                        raise FetchError(f"{error}: {url}") from error
                    wait = OUTAGE_PAUSE
            self.stats["retries"] += 1
            self.sleep(wait)
            attempt += 1
            backoff *= 2
