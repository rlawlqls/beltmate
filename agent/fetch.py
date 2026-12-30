"""학교 공지의 첨부와 포스터만 내려받는다."""

from __future__ import annotations

from urllib.parse import urljoin, urlsplit

import httpx

from .readers import MAX_BYTES

ALLOWED = "jbnu.ac.kr"


class FetchError(RuntimeError):
    pass


def allowed(url: str) -> bool:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    return parts.scheme == "https" and (host == ALLOWED or host.endswith("." + ALLOWED)) and parts.port in (None, 443)


def load(url: str, client: httpx.Client | None = None) -> bytes:
    """주소를 옮겨 갈 때마다 학교 주소인지 다시 확인한다."""
    own = client is None
    client = client or httpx.Client(timeout=20)
    try:
        for _ in range(4):
            if not allowed(url):
                raise FetchError("학교 공지 주소가 아니어서 열지 않았습니다.")
            with client.stream("GET", url, follow_redirects=False) as response:
                if response.is_redirect:
                    url = urljoin(url, response.headers["location"])
                    continue
                response.raise_for_status()
                data = bytearray()
                for chunk in response.iter_bytes():
                    data += chunk
                    if len(data) > MAX_BYTES:
                        raise FetchError("20MB가 넘어 열지 않았습니다.")
                return bytes(data)
        raise FetchError("주소가 너무 여러 번 바뀌어 열지 않았습니다.")
    except httpx.HTTPError as error:
        raise FetchError(f"파일을 받지 못했습니다({type(error).__name__}).") from error
    finally:
        if own:
            client.close()
