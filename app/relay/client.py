"""apps_script/worker_api 웹 앱 호출.

모든 호출은 POST {"token", "action", ...} 하나다. 토큰이 맞을 때만 worker_api가 답한다.
Apps Script는 POST에 302로 답하고 결과는 리다이렉트된 주소(GET)에서 받는다. urllib이 따라간다.
"""

import asyncio
import json
import urllib.error
import urllib.request

from pydantic import SecretStr

TIMEOUT_SEC = 30
MAX_RESPONSE_BYTES = 1024 * 1024


class FrontError(Exception):
    pass


class FrontClient:
    def __init__(self, url: str, token: SecretStr, timeout: float = TIMEOUT_SEC):
        if not url.startswith("https://"):
            raise ValueError("FRONT_API_URL은 https:// 주소여야 합니다")
        self.url = url
        self.token = token
        self.timeout = timeout

    def _post(self, action: str, payload: dict) -> dict:
        body = json.dumps({**payload, "token": self.token.get_secret_value(), "action": action}).encode()
        req = urllib.request.Request(self.url, data=body, method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read(MAX_RESPONSE_BYTES + 1)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise FrontError(f"{action}: {type(exc).__name__}") from None
        if len(raw) > MAX_RESPONSE_BYTES:
            raise FrontError(f"{action}: response too large")
        try:
            data = json.loads(raw)
        except ValueError:
            # 토큰이 틀리거나 배포 설정이 잘못되면 구글 로그인 HTML이 온다
            raise FrontError(f"{action}: not json") from None
        if not isinstance(data, dict):
            raise FrontError(f"{action}: unexpected response")
        if data.get("error"):
            raise FrontError(f"{action}: {str(data['error'])[:100]}")
        return data

    async def call(self, action: str, **payload) -> dict:
        return await asyncio.to_thread(self._post, action, payload)
