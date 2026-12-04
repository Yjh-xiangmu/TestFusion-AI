import asyncio
from base64 import b64decode, b64encode
from dataclasses import dataclass, field
from ipaddress import AddressValueError, IPv4Address
from json import dumps, loads
import re
from threading import BoundedSemaphore
from time import monotonic, perf_counter
from typing import Any
from urllib.parse import quote, quote_plus, urlencode, urlsplit

import httpx
from pydantic import JsonValue, ValidationError

from .api import ApiError
from .api_headers import PoolHeaderDefinition, active_inherited_headers
from .api_lab_store import EnvironmentContext, ScopedValue, allowed_workbench_targets, target_for_request
from .api_sandbox import SandboxError, sandbox_call
from .api_scope import PoolDefinition, ScopeKey, WorkbenchLocation, resolve_pool, script_inputs, variable_allowed
from .api_targets import ExecutionTarget, TargetPolicyError, resolve_local_send, resolve_public_read
from .api_testing import (
    EvidencePair, MISSING, RequestEvidence, TestRunResult, VariableUse, evaluate_assertions, get_json_field, reject_nonfinite,
)
from .api_workspace_schemas import (
    ApiKeyAuth, BasicAuth, BearerAuth, Extraction, VARIABLE, WorkspaceRequest, is_secret_key,
)
from .config import DEMO_ACTOR_HEADER, DEMO_RESPONSE_HEADER, DEMO_RESPONSE_MARKER, DEMO_TOKEN_HEADER, get_settings


MASK = '••••'
MAX_BODY_BYTES = 32 * 1024
MAX_EVIDENCE_BYTES = 24 * 1024
CAPACITY = BoundedSemaphore(4)
SECRET_HEADER_LINE = re.compile(r'(?im)^(\s*(?:authorization|proxy-authorization|set-cookie|cookie)\s*:\s*)[^\r\n]+')
SECRET_TEXT = re.compile(
    r'''(?i)(["']?(?:authorization|proxy-authorization|set-cookie|cookie|[a-z0-9_.-]*(?:password|passwd|token|secret|api[_-]?key|private[_-]?key|session[_-]?id))["']?\s*[:=]\s*)(?:"[^"\r\n]*"?|'[^'\r\n]*'?|(?:bearer|basic)\s+[^,\r\n;&\s]+|[^,\r\n;&\s]+)'''
)


class RequestPreparationError(ValueError):
    pass


@dataclass
class PreparedRequest:
    target: ExecutionTarget
    path: str
    query: list[tuple[str, str]] = field(repr=False)
    headers: dict[str, str] = field(repr=False)
    body_arguments: dict[str, Any] = field(repr=False)
    evidence: RequestEvidence


@dataclass(frozen=True)
class ResponseData:
    status_code: int
    headers: list[tuple[str, str]]
    content_type: str | None
    body: bytes = field(repr=False)
    truncated: bool
    declared_size: int | None
    request_headers: list[tuple[str, str]] | None = field(default=None, repr=False)
    body_note: str | None = None


@dataclass
class ExecutionScope:
    pools: dict[ScopeKey, list[PoolDefinition]]
    location: WorkbenchLocation
    upstream: dict[str, ScopedValue] = field(default_factory=dict, repr=False)
    overrides: dict[str, ScopedValue] = field(default_factory=dict, repr=False)
    propagate_private: bool = False
    headers: dict[ScopeKey, list[PoolHeaderDefinition]] = field(default_factory=dict)


def is_loopback_origin(origin: str) -> bool:
    host = (urlsplit(origin).hostname or '').lower()
    if host == 'localhost' or host.endswith('.localhost'):
        return True
    try:
        return IPv4Address(host).is_loopback
    except AddressValueError:
        return False


def scalar_text(value: Any) -> str:
    if value is None:
        return 'null'
    if isinstance(value, bool):
        return 'true' if value else 'false'
    return str(value)


def json_for_display(value: JsonValue) -> str:
    return dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'))


def clip_text(value: str, limit: int = MAX_EVIDENCE_BYTES) -> str:
    return value.encode('utf-8', errors='replace')[:limit].decode('utf-8', errors='ignore')


class RequestVariables:
    def __init__(self, values: dict[str, ScopedValue], target: ExecutionTarget, environment: EnvironmentContext):
        self.values = values
        self.target = target
        self.environment = environment
        self.secrets: set[str] = set()
        self.used: dict[str, VariableUse] = {}

    def protect(self, value: JsonValue) -> None:
        if isinstance(value, dict):
            for item in value.values():
                self.protect(item)
        elif isinstance(value, list):
            for item in value:
                self.protect(item)
        elif isinstance(value, (str, int, float)) and not isinstance(value, bool):
            text = scalar_text(value)
            if text:
                self.secrets.update((text, quote(text, safe=''), quote_plus(text)))

    def protect_json_credentials(self, value: JsonValue) -> None:
        if isinstance(value, dict):
            has_credentials = any(is_secret_key(key) for key in value)
            for key, item in value.items():
                if is_secret_key(key) or (has_credentials and key.lower() in {'username', 'email', 'account'}):
                    self.protect(item)
                else:
                    self.protect_json_credentials(item)
        elif isinstance(value, list):
            for item in value:
                self.protect_json_credentials(item)

    def protect_headers(self, headers: dict[str, str]) -> None:
        for name, value in headers.items():
            if is_secret_key(name):
                self.protect(value)
            if name == 'authorization':
                self.protect(value.partition(' ')[2].strip())
            elif name == 'cookie':
                for cookie in value.split(';'):
                    self.protect(cookie.partition('=')[2].strip().strip('"'))

    def read(self, name: str, *, allow_secret: bool, credential: bool = False) -> Any:
        variable = self.values.get(name)
        if variable is None:
            raise RequestPreparationError(f'变量 {name} 未设置。')
        if credential and not self.target.local_send and (not variable.secret or variable.value is None):
            raise RequestPreparationError(f'鉴权变量 {name} 需使用已配置的敏感值。')
        if variable.secret:
            permitted = variable_allowed(variable, self.target.id, manual=self.target.local_send)
            if not allow_secret or not permitted:
                raise RequestPreparationError(f'敏感变量 {name} 超出当前目标的使用范围。')
            secret = scalar_text(variable.value)
            if secret:
                self.secrets.add(secret)
        self.used[name] = VariableUse(name=name, source=variable.source, secret=variable.secret, value=None if variable.secret else variable.value)
        return variable.value

    def text(self, template: str, *, allow_secret: bool = True) -> str:
        return VARIABLE.sub(lambda match: scalar_text(self.read(match[1], allow_secret=allow_secret)), template)

    def credential(self, template: str) -> str:
        raw = template.strip()
        reference = VARIABLE.fullmatch(raw)
        if reference is not None:
            value = scalar_text(self.read(reference[1], allow_secret=True, credential=not self.target.local_send))
        elif VARIABLE.search(raw):
            value = self.text(raw, allow_secret=True)
        else:
            value = raw
        if not value or not value.isascii() or any(ord(char) < 33 or ord(char) > 126 for char in value):
            raise RequestPreparationError('鉴权值需为非空 ASCII 字符串，且不能含空格或换行。')
        self.protect(value)
        return value

    def json(self, value: JsonValue) -> JsonValue:
        if isinstance(value, dict):
            return {key: self.json(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self.json(item) for item in value]
        if isinstance(value, str):
            complete = VARIABLE.fullmatch(value)
            return self.read(complete[1], allow_secret=True) if complete else self.text(value)
        return value

    def redact_stored_secrets(self, text: str) -> str:
        for value in sorted(self.secrets, key=len, reverse=True):
            text = text.replace(value, MASK)
        return text

    def redact(self, text: str) -> str:
        text = self.redact_stored_secrets(text)
        return SECRET_TEXT.sub(lambda match: match[1] + MASK, SECRET_HEADER_LINE.sub(lambda match: match[1] + MASK, text))

    def redact_json(self, data: JsonValue, depth: int = 0) -> JsonValue:
        if depth >= 32:
            return '…'
        if isinstance(data, dict):
            return {self.redact(key): MASK if is_secret_key(key) else self.redact_json(value, depth + 1) for key, value in data.items()}
        if isinstance(data, list):
            return [self.redact_json(item, depth + 1) for item in data]
        if isinstance(data, str):
            return self.redact(data)
        if data is not None and scalar_text(data) in self.secrets:
            return MASK
        return data


def resolve_payload(details: WorkspaceRequest, variables: RequestVariables, headers: dict[str, str]):
    if details.body_mode == 'json' and details.json_body is not None:
        document = variables.json(details.json_body)
        body = json_for_display(document)
        if len(body.encode('utf-8')) > MAX_BODY_BYTES:
            raise RequestPreparationError('替换变量后的 JSON 请求体超过大小上限。')
        headers.setdefault('content-type', 'application/json')
        variables.protect_json_credentials(document)
        return {'content': body.encode('utf-8')}, document
    if details.body_mode == 'raw':
        body = variables.text(details.raw_body)
        if len(body.encode('utf-8')) > MAX_BODY_BYTES:
            raise RequestPreparationError('替换变量后的原文请求体超过大小上限。')
        headers.setdefault('content-type', details.raw_content_type)
        for match in SECRET_TEXT.finditer(body):
            variables.protect(match[0][len(match[1]):].strip('"\''))
        return {'content': body.encode('utf-8')}, body
    if details.body_mode in {'multipart', 'form'}:
        parts = [(item.name, variables.text(item.value)) for item in details.form_body if item.enabled]
        encoded = urlencode(parts)
        if len(encoded.encode('ascii')) > MAX_BODY_BYTES:
            raise RequestPreparationError('替换变量后的表单超过大小上限。')
        for name, value in parts:
            if is_secret_key(name):
                variables.protect(value)
        excerpt = '\n'.join(f'{name}={value}' for name, value in parts)
        if details.body_mode == 'form':
            headers['content-type'] = 'application/x-www-form-urlencoded'
            return {'content': encoded.encode('ascii')}, excerpt
        files = [(name, (None, value)) for name, value in parts]
        files.extend((part.name, (part.filename, b64decode(part.content_base64), 'application/octet-stream')) for part in details.files)
        if not files:
            raise RequestPreparationError('multipart 表单需要至少一个字段或文件。')
        headers.pop('content-type', None)
        filenames = '\n'.join(f'{part.name}=[文件 {variables.redact(part.filename)}]' for part in details.files)
        return {'files': files}, '\n'.join(part for part in (excerpt, filenames) if part)
    return {}, ''


def prepare_request(
    details: WorkspaceRequest, owner_id: int, environment: EnvironmentContext, values: dict[str, ScopedValue],
    *, target: ExecutionTarget | None = None,
    inherited_headers: list[PoolHeaderDefinition] | tuple[PoolHeaderDefinition, ...] = (),
) -> tuple[PreparedRequest, RequestVariables]:
    if target is None:
        target = target_for_request(allowed_workbench_targets(owner_id), details, environment.target_id)
    variables = RequestVariables(values, target, environment)
    path = variables.text(details.path, allow_secret=False)
    if not target.permits(details.method, path):
        raise RequestPreparationError('该方法或路径不在此目标授权范围内。')
    if target.demo and (
        details.method not in {'GET', 'POST'} or details.body_mode not in {'none', 'json'}
        or details.cookies or details.auth.kind != 'none'
        or any(not name.isdecimal() or not 1 <= int(name) <= 9_999_999_999 for name in [path[7:]] if details.method == 'GET')
    ):
        raise RequestPreparationError('本地演示支持 GET /items/{编号} 和 POST /items 的 JSON 请求。')

    headers = {item.name_lower: variables.text(item.value) for item in inherited_headers}
    headers.update({item.name.lower(): variables.text(item.value) for item in details.headers if item.enabled})
    auth = details.auth
    if isinstance(auth, BearerAuth):
        raw_token = auth.token.strip()
        if raw_token.lower().startswith('bearer '):
            raw_token = raw_token[7:].strip()
        headers['authorization'] = 'Bearer ' + variables.credential(raw_token)
    elif isinstance(auth, BasicAuth):
        username_ref = VARIABLE.fullmatch(auth.username.strip())
        username = (
            scalar_text(variables.read(username_ref[1], allow_secret=True))
            if username_ref is not None else variables.text(auth.username, allow_secret=True)
        )
        if not username or ':' in username:
            raise RequestPreparationError('Basic Auth 用户名为空或包含冒号。')
        password = variables.credential(auth.password)
        encoded = b64encode(f'{username}:{password}'.encode('utf-8')).decode('ascii')
        variables.secrets.add(encoded)
        headers['authorization'] = 'Basic ' + encoded
    elif isinstance(auth, ApiKeyAuth):
        headers[auth.name.lower()] = variables.credential(auth.value)
    if details.cookies:
        values_for_cookies = [(cookie.name, variables.credential(cookie.value)) for cookie in details.cookies]
        if any(any(char in ';,\\\"' for char in value) for _, value in values_for_cookies):
            raise RequestPreparationError('Cookie 值包含不允许的分隔字符。')
        headers['cookie'] = '; '.join(f'{name}={value}' for name, value in values_for_cookies)
    if any(not value or len(value) > 2048 or not value.isascii() or value != value.strip()
           or any(ord(char) < 32 or ord(char) > 126 for char in value) for value in headers.values()):
        raise RequestPreparationError('替换变量后的请求头含不可发送的字符或超出长度限制。')
    variables.protect_headers(headers)
    if not target.local_send or target.connect_origin != target.origin:
        headers['host'] = target.host_header
        headers['accept-encoding'] = 'identity'
    if target.demo:
        token = get_settings().api_test_demo_token
        variables.secrets.add(token)
        headers[DEMO_ACTOR_HEADER.lower()] = str(owner_id)
        headers[DEMO_TOKEN_HEADER.lower()] = token

    query = [(item.name, variables.text(item.value)) for item in details.query if item.enabled]
    if any(len(value) > 1024 for _, value in query):
        raise RequestPreparationError('替换变量后的查询参数超出长度限制。')
    for name, value in query:
        if is_secret_key(name):
            variables.protect(value)
    arguments, payload = resolve_payload(details, variables, headers)
    evidence_body = (
        json_for_display(variables.redact_json(payload)) if details.body_mode == 'json' and details.json_body is not None
        else variables.redact(str(payload))
    )
    evidence_query = urlencode([(name, MASK if is_secret_key(name) else variables.redact(value)) for name, value in query])
    evidence = RequestEvidence(
        method=details.method, url=target.origin + path + (f'?{evidence_query}' if evidence_query else ''),
        headers=redacted_headers(list(headers.items()), details, variables),
        body=clip_text(evidence_body),
    )
    return PreparedRequest(target, path, query, headers, arguments, evidence), variables


def redacted_headers(headers: list[tuple[str, str]], details: WorkspaceRequest, variables: RequestVariables) -> list[EvidencePair]:
    auth = details.auth
    return [EvidencePair(name=name, value=MASK if is_secret_key(name) or (
        isinstance(auth, ApiKeyAuth) and name == auth.name.lower()) else clip_text(variables.redact(value), 1024))
            for name, value in headers[:48] if not name.startswith('x-testfusion-')]


async def transport(method: str, request: PreparedRequest, timeout: float) -> ResponseData:
    target = request.target
    direct = target.local_send and target.connect_origin == target.origin
    extensions = {'sni_hostname': target.sni_hostname} if target.sni_hostname and not direct else None
    trust_env = direct and not is_loopback_origin(target.origin)
    async with httpx.AsyncClient(trust_env=trust_env, follow_redirects=False, timeout=timeout) as client:
        async with client.stream(
            method, target.connect_origin + request.path, params=request.query, headers=request.headers,
            extensions=extensions, **request.body_arguments,
        ) as response:
            if target.demo and response.headers.get(DEMO_RESPONSE_HEADER) != DEMO_RESPONSE_MARKER:
                raise RequestPreparationError('本地演示服务身份校验失败。')
            declared = response.headers.get('Content-Length', '')
            size = int(declared) if declared.isdecimal() and len(declared) <= 12 else None
            response_headers = response.headers.multi_items()
            request_headers = response.request.headers.multi_items()
            content_type = response.headers.get('Content-Type')
            if not direct and method != 'HEAD' and response.headers.get('Content-Encoding', 'identity').lower() not in {'', 'identity'}:
                if target.public_read or target.local_send:
                    return ResponseData(response.status_code, response_headers, content_type, b'', False, size, request_headers,
                                        '目标返回压缩正文。这里保留实际状态码和响应头。')
                raise RequestPreparationError('目标返回了压缩响应，请将测试环境配置为允许返回原始响应。')
            data = bytearray()
            chunks = response.aiter_bytes() if direct else response.aiter_raw()
            async for chunk in chunks:
                data.extend(chunk[:MAX_EVIDENCE_BYTES + 1 - len(data)])
                if len(data) > MAX_EVIDENCE_BYTES:
                    break
            return ResponseData(response.status_code, response_headers, content_type,
                                bytes(data[:MAX_EVIDENCE_BYTES]), len(data) > MAX_EVIDENCE_BYTES, size,
                                request_headers)


async def bounded_transport(method: str, request: PreparedRequest, timeout: float) -> ResponseData:
    return await asyncio.wait_for(transport(method, request, timeout), timeout=timeout)


def extract_values(
    rules: list[Extraction], response: ResponseData, document: JsonValue | object, variables: RequestVariables,
    deadline: float,
) -> dict[str, ScopedValue]:
    captured = {}
    for rule in rules:
        if rule.source == 'json':
            value = get_json_field(document, rule.field) if document is not MISSING else MISSING
        elif rule.source == 'header':
            values = [value for name, value in response.headers if name.lower() == rule.field.lower()]
            value = values[0] if len(values) == 1 else MISSING
        else:
            try:
                value = sandbox_call('regex', pattern=rule.field, group=rule.group,
                                     body=response.body.decode('utf-8', errors='replace'),
                                     timeout=deadline - monotonic()).get('result')
            except SandboxError as exc:
                raise RequestPreparationError(f'正则提取 {rule.name} 失败。{exc}') from None
            if value is None:
                value = MISSING
        if value is MISSING or isinstance(value, (list, dict)) or isinstance(value, str) and len(value) > 1024:
            raise RequestPreparationError(f'响应中缺少可提取的单值字段，无法设置变量 {rule.name}。')
        secret = rule.secret or (
            not rule.visible and (is_secret_key(rule.name) or any(is_secret_key(part) for part in rule.field.split('.')))
        )
        captured[rule.name] = ScopedValue(
            value, secret, '临时提取', variables.target.id, visible=rule.visible, origin=variables.target.origin,
        )
        if secret and value is not None:
            variables.secrets.add(scalar_text(value))
    return captured


def result_for_response(
    details: WorkspaceRequest, prepared: PreparedRequest, response: ResponseData,
    variables: RequestVariables, rules: list[Extraction], elapsed: int, deadline: float | None = None,
) -> tuple[TestRunResult, dict[str, ScopedValue]]:
    body = response.body.decode('utf-8', errors='replace')
    media_type = (response.content_type or '').partition(';')[0].strip().lower()
    json_response = media_type == 'application/json' or media_type.endswith('+json')
    document = MISSING
    if json_response and not response.truncated:
        try:
            document = loads(body, parse_constant=reject_nonfinite)
        except (ValueError, RecursionError):
            pass
    checks = evaluate_assertions(details.assertions, response.status_code, response.content_type, body, response.truncated, elapsed)
    status = 'failed' if any(not check.passed for check in checks) else 'passed' if checks else (
        'failed' if response.status_code >= 400 else 'completed'
    )
    captured = {}
    error = None
    deadline = deadline if deadline is not None else monotonic() + 3
    if status != 'failed':
        try:
            captured = extract_values(rules, response, document, variables, deadline)
        except RequestPreparationError as exc:
            error, status = str(exc), 'error'
    protected_rules = [rule for rule in rules if rule.name not in captured and (
        rule.secret or (not rule.visible and (is_secret_key(rule.name) or any(is_secret_key(part) for part in rule.field.split('.'))))
    )]
    if protected_rules:
        for rule in protected_rules:
            try:
                extract_values([rule], response, document, variables, deadline)
            except RequestPreparationError:
                continue
    if response.body_note:
        visible = response.body_note
    elif document is not MISSING:
        visible = json_for_display(variables.redact_json(document))
    elif json_response:
        visible = '响应 JSON 不完整或格式无效，已保留元数据和断言结果。'
    elif media_type.startswith('text/') or media_type in {'application/xml', ''}:
        visible = variables.redact(body)
    else:
        visible = '二进制响应，仅展示响应元数据。' if body else ''
    headers = prepared.evidence.headers if response.request_headers is None else redacted_headers(response.request_headers, details, variables)
    evidence = prepared.evidence.model_copy(update={'headers': headers})
    return TestRunResult(
        status=status, status_code=response.status_code, duration_ms=elapsed,
        content_type=variables.redact_stored_secrets(response.content_type or '') or None, body=clip_text(visible),
        body_truncated=response.truncated or len(visible.encode('utf-8', errors='replace')) > MAX_EVIDENCE_BYTES,
        response_bytes=response.declared_size if response.truncated or response.body_note else len(response.body),
        response_headers=[EvidencePair(
            name=name,
            value=MASK if is_secret_key(name) else clip_text(variables.redact(value), 1024),
        ) for name, value in response.headers[:48] if not name.startswith('x-testfusion-')],
        assertions=[
            check.model_copy(update={
                'actual': variables.redact_json(check.actual), 'expected': variables.redact_json(check.expected),
            }) for check in checks
        ],
        actual_request=evidence, error=error,
        extracted={
            name: MASK if item.secret or not item.visible else item.value
            for name, item in captured.items()
        },
        variables_used=[item.model_copy(update={'value': variables.redact_json(item.value)}) for item in variables.used.values()],
    ), captured


def execute_request(
    details: WorkspaceRequest, owner_id: int, environment: EnvironmentContext,
    values: dict[str, ScopedValue], *, extractions: tuple[Extraction, ...] = (),
    remaining_seconds: float | None = None, public_read: bool = False, local_send: bool = False,
    scope: ExecutionScope | None = None,
) -> tuple[TestRunResult, dict[str, ScopedValue]]:
    started = perf_counter()
    prepared = None
    if not CAPACITY.acquire(blocking=False):
        return TestRunResult(status='error', duration_ms=0, error='接口执行繁忙，请稍后重试。'), {}
    request_budget = details.timeout_ms / 1000
    if remaining_seconds is not None:
        request_budget = min(request_budget, remaining_seconds)
    try:
        timeout = request_budget
        if timeout <= 0:
            raise asyncio.TimeoutError
        deadline = monotonic() + timeout
        target = None
        if local_send:
            targets = allowed_workbench_targets(owner_id)
            requested = targets.get(details.target_id)
            candidates = [item for item in targets.values() if item.origin == details.origin]
            if details.origin is None and requested is not None:
                target = requested
            elif VARIABLE.search(details.path):
                if requested in candidates:
                    target = requested
                elif len(candidates) == 1:
                    target = candidates[0]
            else:
                target = next((item for item in candidates if item.permits(details.method, details.path)), None)
            if target is None:
                target = resolve_local_send(details.origin or '', timeout)
        elif public_read:
            target = resolve_public_read(details.origin or '', details.method, details.path, timeout)
        else:
            target = target_for_request(allowed_workbench_targets(owner_id), details, environment.target_id)
        private = {}
        if scope is not None and not public_read:
            values, _ = resolve_pool(
                owner_id, scope.pools, scope.location, values, scope.upstream, scope.overrides, target.id, deadline,
                manual=target.local_send,
            )
            if scope.propagate_private:
                private = {name: item for name, item in values.items() if item.source == '接口私有变量池'}
        if details.pre_script and not public_read:
            inputs, uses_secrets = script_inputs(values, target.id, manual=target.local_send)
            outputs = sandbox_call('script', script=details.pre_script, values=inputs, timeout=deadline - monotonic())
            overrides = scope.overrides if scope else {}
            values = {**values, **{
                name: ScopedValue(value, uses_secrets or is_secret_key(name), '前置脚本', target.id)
                for name, value in outputs.get('writes', {}).items() if name not in overrides
            }}
        inherited = active_inherited_headers(
            scope.headers, scope.location, details.disabled_inherited_headers, details.headers,
        ) if scope is not None and not public_read else ()
        prepared, variables = prepare_request(details, owner_id, environment, values, target=target, inherited_headers=inherited)
        timeout -= perf_counter() - started
        if timeout <= 0:
            raise asyncio.TimeoutError
        response = asyncio.run(bounded_transport(details.method, prepared, timeout))
        elapsed = round((perf_counter() - started) * 1000)
        rules = {rule.name: rule for rule in (*details.extract, *extractions)}
        result, captured = result_for_response(details, prepared, response, variables, list(rules.values()), elapsed, deadline)
        return result, {**private, **captured} if result.status not in {'failed', 'error'} else captured
    except ApiError as exc:
        error = exc.message
    except (RequestPreparationError, TargetPolicyError, SandboxError) as exc:
        error = str(exc)
    except (TimeoutError, asyncio.TimeoutError, httpx.TimeoutException):
        error = f'接口请求超时（本次时限 {max(0, request_budget):.3g} 秒）。'
    except httpx.HTTPError as exc:
        error = f'无法连接目标（{type(exc).__name__}），请检查服务是否已启动、地址端口或网络代理。'
    except (ValueError, ValidationError, RecursionError):
        error = '请求路径、变量或编码不符合接口执行要求。'
    finally:
        CAPACITY.release()
    return TestRunResult(status='error', duration_ms=round((perf_counter() - started) * 1000),
                         actual_request=prepared.evidence if prepared else None, error=error), {}
