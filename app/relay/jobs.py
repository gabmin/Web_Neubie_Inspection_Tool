"""앞단에서 온 점검 요청 검사.

앞단(apps_script/front)은 요청을 만들 때 아래 문자열에 HMAC-SHA256 서명을 붙인다. 키는 앞단 스크립트 속성
JOB_SIGNING_KEY와 이 서버 .env의 JOB_SIGNING_KEY에만 있다. 작업 목록 시트를 볼 수 있는 사람도 키는 모른다.

    v1|<id>|<serial>|<email>|<role>|<created_at>

시트에 줄을 직접 끼워 넣거나, 시리얼·계정을 고치거나, 끝난 요청을 다시 대기로 돌려도 여기서 거절한다.
"""

import hashlib
import hmac
import json
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from pydantic import SecretStr

from app.core.validation import InputError
from app.robot.robot_list import normalize_serial

SIGN_VERSION = "v1"
ROLES = ("staff", "vd")
CLOCK_SKEW = timedelta(seconds=60)
_ID_RE = re.compile(r"[A-Za-z0-9_-]{16,64}")
_EMAIL_RE = re.compile(r"[a-z0-9._%+-]{1,64}@([a-z0-9-]+(\.[a-z0-9-]+)+)")
_SIG_RE = re.compile(r"[0-9a-f]{64}")


class JobRejected(Exception):
    """요청을 실행하지 않는다. message는 앞단 화면에 보여줄 문장, reason은 서버 로그용."""

    def __init__(self, message: str, reason: str):
        super().__init__(reason)
        self.message = message
        self.reason = reason


BAD_REQUEST = "요청을 확인할 수 없습니다. 화면을 새로고침한 뒤 다시 요청하세요."


@dataclass(frozen=True)
class RemoteJob:
    id: str
    serial: str
    email: str
    role: str
    created_at: datetime


def canonical(job_id: str, serial: str, email: str, role: str, created_at: str) -> bytes:
    return "|".join([SIGN_VERSION, job_id, serial, email, role, created_at]).encode("utf-8")


def sign(key: SecretStr, job_id: str, serial: str, email: str, role: str, created_at: str) -> str:
    """앞단과 같은 방식의 서명 (테스트·점검용)."""
    msg = canonical(job_id, serial, email, role, created_at)
    return hmac.new(key.get_secret_value().encode("utf-8"), msg, hashlib.sha256).hexdigest()


def _parse_time(value: str) -> datetime:
    # Apps Script의 toISOString()은 2026-12-18T01:02:03.456Z 형식이다
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timezone required")
    return parsed


class SeenJobs:
    """이미 받은 요청 id. 같은 요청을 두 번 실행하지 않게 파일에 남긴다(서버를 다시 켜도 유지)."""

    def __init__(self, path: Path, keep_sec: float):
        self.path = path
        self.keep_sec = keep_sec
        self._seen: dict[str, float] = {}
        try:
            self._seen = {str(k): float(v) for k, v in json.loads(path.read_text(encoding="utf-8")).items()}
        except (OSError, ValueError, AttributeError):
            self._seen = {}

    def __contains__(self, job_id: str) -> bool:
        return job_id in self._seen

    def add(self, job_id: str) -> None:
        now = time.time()
        self._seen = {k: v for k, v in self._seen.items() if now - v < self.keep_sec}
        self._seen[job_id] = now
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._seen), encoding="utf-8")
        tmp.replace(self.path)


def verify_job(raw: dict, key: SecretStr, allowed_domain: str, max_age_sec: int, seen: SeenJobs,
               now: datetime | None = None) -> RemoteJob:
    """앞단 요청을 검사해 RemoteJob을 돌려준다. 하나라도 틀리면 JobRejected. 통과하면 seen에 남긴다."""
    if not isinstance(raw, dict):
        raise JobRejected(BAD_REQUEST, "not an object")
    fields = {}
    for name in ("id", "serial", "email", "role", "created_at", "sig"):
        value = raw.get(name)
        if not isinstance(value, str) or not value or len(value) > 200:
            raise JobRejected(BAD_REQUEST, f"missing or bad field: {name}")
        fields[name] = value

    if not _ID_RE.fullmatch(fields["id"]):
        raise JobRejected(BAD_REQUEST, "bad id")
    # 서명은 형식 검사보다 먼저 확인해서, 서명 없는 요청의 내용은 더 보지 않는다
    expected = sign(key, fields["id"], fields["serial"], fields["email"], fields["role"], fields["created_at"])
    if not _SIG_RE.fullmatch(fields["sig"]) or not hmac.compare_digest(expected, fields["sig"]):
        raise JobRejected(BAD_REQUEST, "bad signature")

    if fields["id"] in seen:
        raise JobRejected(BAD_REQUEST, "replayed job id")
    try:
        created = _parse_time(fields["created_at"])
    except ValueError:
        raise JobRejected(BAD_REQUEST, "bad created_at") from None
    now = now or datetime.now().astimezone()
    if created - now > CLOCK_SKEW:
        raise JobRejected(BAD_REQUEST, "created_at in the future")
    if now - created > timedelta(seconds=max_age_sec):
        raise JobRejected("요청한 지 너무 오래되어 취소했습니다. 다시 요청하세요.", "expired")

    email = fields["email"]
    match = _EMAIL_RE.fullmatch(email)
    if not match or match.group(1) != allowed_domain:
        raise JobRejected(BAD_REQUEST, "email domain not allowed")
    if fields["role"] not in ROLES:
        raise JobRejected(BAD_REQUEST, "unknown role")
    try:
        serial = normalize_serial(fields["serial"])
    except InputError as exc:
        raise JobRejected(str(exc), "bad serial") from None
    if serial != fields["serial"]:
        raise JobRejected(BAD_REQUEST, "serial not normalized")

    seen.add(fields["id"])
    return RemoteJob(fields["id"], serial, email, fields["role"], created)
