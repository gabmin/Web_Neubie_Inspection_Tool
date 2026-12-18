"""입력 검증 (CLAUDE.md 7.2). 작업자 입력은 시리얼 번호뿐이고(app/robot/robot_list.py), IP·기종은 사내 로봇 목록에서 온다."""

import ipaddress
import re

# IP 허용 대역은 두지 않는다 (사용자 결정, docs/OPEN_QUESTIONS.md A1). 형식만 엄격히 본다.
_OCTET = r"(25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])"
_IPV4_RE = re.compile(rf"{_OCTET}(\.{_OCTET}){{3}}")  # \d는 전각 숫자도 받으므로 [0-9]만 쓴다


class InputError(ValueError):
    """작업자에게 그대로 보여줄 수 있는 입력 오류."""


def validate_robot_ip(value: str) -> str:
    value = value.strip()
    if not _IPV4_RE.fullmatch(value):
        raise InputError("로봇 IP 형식이 올바르지 않습니다. 예: 192.168.0.10")
    ip = ipaddress.IPv4Address(value)
    if ip.is_unspecified or ip.is_loopback or ip.is_multicast or ip.is_link_local:
        raise InputError("사용할 수 없는 IP입니다. 로봇 IP를 다시 확인하세요.")
    return str(ip)


def validate_model_code(value: str, known: list[str]) -> str:
    if value not in known:
        raise InputError("기종을 선택하세요.")
    return value
