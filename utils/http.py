"""HTTP utilities."""
import logging
import time
from typing import Optional
import requests
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)


class HttpClient:
    """Shared HTTP client with polite pacing and realistic browser headers."""

    def __init__(self, delay: float = 5.0):
        self.delay = delay
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
            "Accept-Encoding": "gzip, deflate, br",
            "DNT": "1",
            "Connection": "keep-alive",
        })

    def get_raw(
        self,
        url: str,
        params=None,
        headers=None,
        timeout: int = 15,
        sleep: bool = True,
        allow_redirects: bool = True,
    ) -> requests.Response:
        """Perform GET and return Response without swallowing status or network errors."""
        h = headers or {}
        resp = self.session.get(
            url,
            params=params,
            headers=h,
            timeout=timeout,
            allow_redirects=allow_redirects,
        )
        if sleep and self.delay > 0:
            time.sleep(self.delay)
        return resp

    def get(
        self,
        url: str,
        params=None,
        headers=None,
        timeout: int = 15,
    ) -> Optional[requests.Response]:
        try:
            resp = self.get_raw(url, params=params, headers=headers, timeout=timeout)
            resp.raise_for_status()
            return resp
        except requests.RequestException as e:
            logger.warning("HTTP GET error for %s: %s", url, e)
            return None

    def post_raw(
        self,
        url: str,
        data=None,
        json_data=None,
        headers=None,
        timeout: int = 15,
        sleep: bool = True,
    ) -> requests.Response:
        h = headers or {}
        resp = self.session.post(
            url,
            data=data,
            json=json_data,
            headers=h,
            timeout=timeout,
        )
        if sleep and self.delay > 0:
            time.sleep(self.delay)
        return resp

    def post(
        self,
        url: str,
        data=None,
        json_data=None,
        headers=None,
        timeout: int = 15,
    ) -> Optional[requests.Response]:
        try:
            resp = self.post_raw(
                url, data=data, json_data=json_data, headers=headers, timeout=timeout,
            )
            resp.raise_for_status()
            return resp
        except requests.RequestException as e:
            logger.warning("HTTP POST error for %s: %s", url, e)
            return None

    def get_soup(self, url: str, params=None, headers=None, timeout: int = 15):
        resp = self.get(url, params=params, headers=headers, timeout=timeout)
        if resp:
            return BeautifulSoup(resp.text, "lxml")
        return None
