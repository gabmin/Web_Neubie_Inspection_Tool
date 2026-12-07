"""기본 웹 보안 (CLAUDE.md 7.3, 7.4): 보안 헤더, 요청 속도 제한.

로그인이 없으므로 앞단(리버스 프록시)에 접근 제어를 붙이기 전까지 이것이 기본 방어선이다.
"""

import time
from collections import deque

from starlette.types import ASGIApp, Message, Receive, Scope, Send

# 점검 화면: 스크립트·스타일은 이 서버의 파일만. 인라인 스크립트 없음.
APP_CSP = "; ".join([
    "default-src 'self'",
    "script-src 'self'",
    "style-src 'self'",
    "img-src 'self' data:",
    "connect-src 'self'",
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'self'",
    "frame-ancestors 'none'",
])

# 뷰어(Lichtblick): 빌드 결과에 인라인 스크립트 1개, 인라인 스타일, WebAssembly, Web Worker를 쓰고,
# 메시지 해석 코드를 실행 중에 만든다(new Function) → 'unsafe-eval'이 없으면 화면이 뜨지 않는다.
# 대신 외부로 나가는 연결은 막는다 (로봇 데이터를 외부로 보내지 않는다, CLAUDE.md 5.4).
VIEWER_CSP = "; ".join([
    "default-src 'self'",
    "script-src 'self' 'unsafe-inline' 'unsafe-eval' 'wasm-unsafe-eval'",
    "worker-src 'self' blob:",
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data: blob:",
    "font-src 'self' data:",
    "media-src 'self' blob:",
    "connect-src 'self' blob: data:",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'none'",
    "frame-ancestors 'none'",
])

COMMON_HEADERS = {
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    # no-referrer로 두면 같은 사이트 POST의 Origin이 null이 되어 CSRF 검사(main._same_origin)에 걸린다
    "referrer-policy": "same-origin",
    "permissions-policy": "camera=(), microphone=(), geolocation=()",
    "cross-origin-opener-policy": "same-origin",
}
HSTS = "max-age=31536000; includeSubDomains"


class SecurityHeadersMiddleware:
    """모든 응답에 보안 헤더를 붙인다. HSTS는 HTTPS로 들어온 요청에만 붙인다."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        csp = VIEWER_CSP if path.startswith("/viewer") else APP_CSP
        https = scope.get("scheme") == "https"

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = [(k, v) for k, v in message.get("headers", [])
                           if k.decode().lower() not in COMMON_HEADERS]
                for name, value in COMMON_HEADERS.items():
                    headers.append((name.encode(), value.encode()))
                headers.append((b"content-security-policy", csp.encode()))
                if https:
                    headers.append((b"strict-transport-security", HSTS.encode()))
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_with_headers)


class RateLimiter:
    """IP별로 window_sec 안에 limit번까지만 허용 (슬라이딩 윈도). 메모리에만 둔다."""

    def __init__(self, limit: int, window_sec: float, clock=time.monotonic):
        self.limit = limit
        self.window = window_sec
        self._clock = clock
        self._hits: dict[str, deque] = {}

    def allow(self, key: str) -> bool:
        now = self._clock()
        hits = self._hits.setdefault(key, deque())
        while hits and now - hits[0] > self.window:
            hits.popleft()
        if len(hits) >= self.limit:
            return False
        hits.append(now)
        # 오래된 키는 가끔 정리해서 메모리가 늘지 않게 한다
        if len(self._hits) > 10_000:
            for k in [k for k, v in self._hits.items() if not v or now - v[-1] > self.window]:
                del self._hits[k]
        return True
