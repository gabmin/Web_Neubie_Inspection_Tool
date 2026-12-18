"""요청한 계정별 점검 횟수 제한 (CLAUDE.md 7.3)."""

import time
from collections import deque


class RateLimiter:
    """키(계정)별로 window_sec 안에 limit번까지만 허용 (슬라이딩 윈도). 메모리에만 둔다."""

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
