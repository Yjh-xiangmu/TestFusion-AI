from dataclasses import dataclass
from functools import lru_cache
from ipaddress import IPv4Address, AddressValueError
import re
from typing import Annotated, Literal
from urllib.parse import urlsplit

from dns.exception import DNSException, Timeout as DnsTimeout
from dns.resolver import resolve
from pydantic import Field, StringConstraints, TypeAdapter, ValidationError, field_validator, model_validator

from .api_testing import DEMO_TARGET_ID, DEMO_TARGET_NAME, DEMO_URL
from .config import get_settings
from .schemas import InputSchema


HttpMethod = Literal['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS']
TargetId = Annotated[str, StringConstraints(pattern=r'^[a-z][a-z0-9-]{0,39}$')]
PROTECTED_PORTS = {3306, 3307, 5173, 5174, 8000, 8001}
SEGMENT = re.compile(r'[A-Za-z0-9_.~-]{1,128}', re.ASCII)
ROUTE_SLOT = re.compile(r'\{[A-Za-z_][A-Za-z0-9_]{0,31}\}', re.ASCII)


class TargetPolicyError(Exception):
    pass


def canonical_origin(value: str) -> str:
    if not re.fullmatch(r'https?://[A-Za-z0-9.-]+(?::[0-9]{1,5})?', value, re.ASCII | re.IGNORECASE):
        raise ValueError('origin must consist of scheme, host and optional port')
    parsed = urlsplit(value)
    port = parsed.port
    if port == 0:
        raise ValueError('invalid port')
    default_port = 443 if parsed.scheme == 'https' else 80
    suffix = f':{port}' if port is not None and port != default_port else ''
    return f'{parsed.scheme}://{parsed.hostname}{suffix}'


def path_segments(path: str, *, pattern: bool = False) -> list[str]:
    if not path.startswith('/') or len(path) > 512:
        raise ValueError('expected an absolute path within the target origin')
    if path == '/':
        return []
    parts = path[1:].split('/')
    for part in parts[:-1] if parts[-1] == '' else parts:
        if part in {'.', '..'} or not (SEGMENT.fullmatch(part) or (pattern and ROUTE_SLOT.fullmatch(part))):
            raise ValueError('path contains a forbidden segment')
    return parts


class RouteGrant(InputSchema):
    method: HttpMethod
    path: str

    @field_validator('path')
    @classmethod
    def validate_path(cls, value: str) -> str:
        path_segments(value, pattern=True)
        return value


class TargetGrant(InputSchema):
    id: TargetId
    name: str = Field(min_length=1, max_length=80)
    origin: str = Field(max_length=240)
    address: IPv4Address
    allow_public_http: bool = Field(default=False, strict=True)
    user_ids: set[Annotated[int, Field(strict=True, ge=1)]] = Field(min_length=1, max_length=100)
    routes: list[RouteGrant] = Field(min_length=1, max_length=100)

    @model_validator(mode='after')
    def validate_origin(self):
        self.origin = canonical_origin(self.origin)
        parsed = urlsplit(self.origin)
        host = parsed.hostname
        port = parsed.port if parsed.port is not None else (443 if parsed.scheme == 'https' else 80)
        if self.id in {DEMO_TARGET_ID, 'unconfigured'}:
            raise ValueError('reserved target ID')
        if self.address.is_link_local or self.address.is_unspecified or self.address.is_multicast or self.address.is_reserved:
            raise ValueError('target address is not permitted')
        try:
            address = IPv4Address(host)
        except AddressValueError:
            address = None
        if address is not None and address != self.address:
            raise ValueError('IP origin must match its pinned address')
        if parsed.scheme == 'http':
            if address is None:
                raise ValueError('HTTP requires the pinned IPv4 as its origin host')
            if not (self.address.is_private or (self.allow_public_http and self.address.is_global)):
                raise ValueError('public HTTP requires allow_public_http for this target')
        if self.address.is_loopback and port in PROTECTED_PORTS:
            raise ValueError('platform ports are reserved')
        return self


@dataclass(frozen=True)
class ExecutionTarget:
    id: str
    name: str
    origin: str
    connect_origin: str
    host_header: str
    sni_hostname: str | None
    grants: tuple[RouteGrant, ...]
    demo: bool = False
    public_read: bool = False
    local_send: bool = False

    def permits(self, method: str, path: str) -> bool:
        parts = path_segments(path)
        if self.local_send:
            return True
        for route in self.grants:
            if method != route.method:
                continue
            pattern = path_segments(route.path, pattern=True)
            if len(parts) == len(pattern) and all(
                actual == wanted or (ROUTE_SLOT.fullmatch(wanted) and bool(actual))
                for actual, wanted in zip(parts, pattern)
            ):
                return True
        return False


@lru_cache(maxsize=4)
def parse_target_grants(raw: str) -> tuple[TargetGrant, ...]:
    if len(raw) > 128 * 1024:
        raise TargetPolicyError('服务端目标配置超出大小限制。')
    try:
        records = TypeAdapter(Annotated[list[TargetGrant], Field(max_length=40)]).validate_json(raw)
    except ValidationError:
        raise TargetPolicyError('服务端目标授权配置无效，请核对 API_TEST_TARGETS_JSON。') from None
    if len({record.id for record in records}) != len(records):
        raise TargetPolicyError('服务端目标配置存在重名 ID。')
    return tuple(records)


DEMO_TARGET = ExecutionTarget(
    DEMO_TARGET_ID, DEMO_TARGET_NAME, DEMO_URL, DEMO_URL, '127.0.0.1:8001', None,
    (RouteGrant(method='GET', path='/items/{id}'), RouteGrant(method='POST', path='/items')), True,
)


def allowed_targets(owner_id: int) -> dict[str, ExecutionTarget]:
    settings = get_settings()
    targets = {DEMO_TARGET_ID: DEMO_TARGET} if settings.api_test_demo_available else {}
    if not settings.api_test_targets_enabled:
        return targets
    for grant in parse_target_grants(settings.api_test_targets_json):
        if owner_id not in grant.user_ids:
            continue
        parsed = urlsplit(grant.origin)
        port = f':{parsed.port}' if parsed.port is not None else ''
        targets[grant.id] = ExecutionTarget(
            grant.id, grant.name, grant.origin, f'{parsed.scheme}://{grant.address}{port}',
            parsed.netloc, parsed.hostname if parsed.scheme == 'https' else None, tuple(grant.routes),
        )
    return targets


def resolve_public_address(host: str, timeout: float) -> IPv4Address:
    try:
        addresses = [IPv4Address(host)]
    except AddressValueError:
        if '.' not in host.rstrip('.') or host.rstrip('.').endswith(('.localhost', '.local')):
            raise TargetPolicyError('请输入公开域名或公网 IPv4。') from None
        try:
            addresses = [IPv4Address(record.address) for record in resolve(host.rstrip('.') + '.', 'A', lifetime=timeout, search=False)]
        except DnsTimeout:
            raise TimeoutError('公开地址的 DNS 查询超时。') from None
        except DNSException:
            raise TargetPolicyError('无法解析该公开地址的 IPv4。') from None
    if not addresses or any(not item.is_global or item.is_reserved or item.is_multicast for item in addresses):
        raise TargetPolicyError('这个地址指向本机或内网。请使用已授权的内网测试服务。')
    return addresses[0]


def resolve_public_read(origin: str, method: HttpMethod, path: str, timeout: float) -> ExecutionTarget:
    parsed = urlsplit(origin)
    host = parsed.hostname
    if parsed.scheme not in {'http', 'https'} or not host or parsed.port is not None or method not in {'GET', 'HEAD'}:
        raise TargetPolicyError('公开只读请求支持 HTTP 或 HTTPS 的 GET、HEAD 和默认端口。')
    path_segments(path)
    address = resolve_public_address(host, timeout)
    return ExecutionTarget(
        'unconfigured', '公开 URL', origin, f'{parsed.scheme}://{address}', parsed.netloc,
        host if parsed.scheme == 'https' else None, (RouteGrant(method=method, path=path),), public_read=True,
    )


def resolve_local_send(origin: str, timeout: float = 5.0) -> ExecutionTarget:
    try:
        origin = canonical_origin(origin)
    except ValueError:
        raise TargetPolicyError('请输入有效的 HTTP 或 HTTPS 地址。') from None
    parsed = urlsplit(origin)
    host = (parsed.hostname or '').lower()
    port = parsed.port if parsed.port is not None else (443 if parsed.scheme == 'https' else 80)

    is_loopback = host == 'localhost' or host.endswith('.localhost')
    if not is_loopback:
        try:
            is_loopback = IPv4Address(host).is_loopback
        except AddressValueError:
            is_loopback = False
    if is_loopback and port in PROTECTED_PORTS:
        raise TargetPolicyError('不能直接请求 TestFusion 平台自身端口（3306/3307/5173/5174/8000/8001）。')

    if get_settings().api_test_allow_private_direct:
        return ExecutionTarget(
            'unconfigured', '直接请求', origin, origin, parsed.netloc,
            host if parsed.scheme == 'https' else None, (), local_send=True,
        )

    if parsed.port is not None and parsed.port < 1024:
        raise TargetPolicyError('该端口需要使用已授权的测试服务。')
    address = resolve_public_address(host, timeout)
    suffix = f':{parsed.port}' if parsed.port is not None else ''
    return ExecutionTarget(
        'unconfigured', '手动请求', origin, f'{parsed.scheme}://{address}{suffix}', parsed.netloc,
        host if parsed.scheme == 'https' else None, (), local_send=True,
    )