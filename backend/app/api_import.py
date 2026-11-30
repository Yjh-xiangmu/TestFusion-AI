from collections.abc import Iterable
from json import JSONDecoder, dumps, loads
from math import isfinite
import re
import shlex
from urllib.parse import parse_qsl, quote, urlsplit

from pydantic import ValidationError

from .api_targets import canonical_origin
from .api_testing import DEMO_URL, QueryInput, reject_nonfinite
from .api_workspace_schemas import (
    ApiKeyAuth, BasicAuth, BearerAuth, DRAFT_TARGET, DEMO_TARGET, ImportDraft, ImportInput, ImportResult,
    RequestHeader, VARIABLE, WorkspaceRequest,
    allowed_header, is_secret_key,
)


MAX_DRAFTS = 24
UNSAFE_SETTINGS = "已忽略代理、重定向或凭证选项。"
REMOVED_FIELDS = "已忽略不支持的请求头或可识别的凭证字段。"
OUTSIDE_DEMO = "请为草稿选择已授权的测试环境。"
BODY_OMITTED = "已忽略无法安全解析的请求体。"
AUTH_REFERENCE = "识别出鉴权方式。请在测试环境中配置对应的敏感变量。"
BODY_CREDENTIALS = "已将请求体中的凭证字段填为变量引用，请在「环境与变量」中配置实际值。"
METHODS = ('GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS')
BODY_METHODS = {'POST', 'PUT', 'PATCH', 'DELETE'}
BROWSER_LABELS = {
    '请求网址': 'request url', '请求 url': 'request url', '请求方法': 'request method',
    '状态代码': 'status code', '状态码': 'status code', '请求标头': 'request headers',
    '请求头': 'request headers', '响应标头': 'response headers', '响应头': 'response headers',
    '远程地址': 'remote address', '引用站点策略': 'referrer policy', '引荐来源网址政策': 'referrer policy',
    'payload': 'request payload', 'request body': 'request payload', '请求负载': 'request payload',
    '请求体': 'request payload', '负载': 'request payload',
    'response': 'response body', 'preview': 'response body', '响应': 'response body', '预览': 'response body',
}
INLINE_BROWSER_LABEL = re.compile(
    r'^(request (?:url|method|payload|body)|status code|remote address|referrer policy|payload|'
    r'请求网址|请求 url|请求方法|状态代码|状态码|远程地址|引用站点策略|引荐来源网址政策|请求负载|请求体|负载)'
    r'(?:\s*[:：]\s*|\s+)(.*)$', re.IGNORECASE,
)
MARKDOWN_URL = re.compile(r'\[[^\]\r\n]+\]\(<?(https?://[^\s)>]+)>?\)', re.IGNORECASE)
OBJECT_KEYS = re.compile(r'"(?:[^"\\\r\n]|\\.)*"|([,{]\s*)([A-Za-z_$][A-Za-z0-9_$]*)\s*(?=:)', re.DOTALL)


class ImportFormatError(ValueError):
    pass


def trimmed_json(value, warnings: list[str]):
    if value is None or value == "":
        return None
    if isinstance(value, str):
        try:
            value = loads(value, parse_constant=reject_nonfinite)
        except (ValueError, RecursionError):
            warnings.append(BODY_OMITTED)
            return None
    def replace_credentials(data, depth=0):
        if depth > 20:
            raise ValueError("JSON exceeds import depth")
        if isinstance(data, dict):
            cleaned = {}
            has_credentials = any(is_secret_key(key) for key in data)
            for key, item in data.items():
                if is_secret_key(key) or (has_credentials and key.lower() in {'username', 'email', 'account'}):
                    if isinstance(item, str) and VARIABLE.fullmatch(item):
                        cleaned[key] = item
                    else:
                        variable = re.sub(r'[^A-Za-z0-9_]', '_', key)[:32]
                        variable = variable if variable and not variable[0].isdigit() else 'request_secret'
                        cleaned[key] = '{{' + variable + '}}'
                        warnings.append(BODY_CREDENTIALS)
                else:
                    cleaned[key] = replace_credentials(item, depth + 1)
            return cleaned
        if isinstance(data, list):
            return [replace_credentials(item, depth + 1) for item in data]
        return data

    try:
        cleaned = replace_credentials(value)
        if len(dumps(cleaned, ensure_ascii=False, allow_nan=False).encode('utf-8')) > 24 * 1024:
            raise ValueError('import body is too large')
    except (ValueError, RecursionError):
        warnings.append(BODY_OMITTED)
        return None
    return cleaned


def header_pairs(value) -> list[tuple[str, str]]:
    if isinstance(value, dict):
        return [(name, item) for name, item in value.items() if isinstance(item, str)]
    if isinstance(value, list):
        pairs = []
        for item in value:
            if isinstance(item, dict) and item.get('disabled') is not True:
                label = item.get('name', item.get('key'))
                if isinstance(label, str) and isinstance(item.get('value'), str):
                    pairs.append((label, item['value']))
            elif isinstance(item, list) and len(item) == 2 and all(isinstance(part, str) for part in item):
                pairs.append((item[0], item[1]))
        return pairs
    return []


def make_draft(
    *, url: str, method: str, name: str | None = None, headers: Iterable[tuple[str, str]] = (),
    query: Iterable[tuple[str, str]] = (), body=None, expected_status: int | None = None,
    extra_warnings: Iterable[str] = (), analysis: dict | None = None, form=(), auth=None, bind_origin: bool = True,
    suggest_target: bool = True,
) -> ImportDraft:
    url = url.strip()
    parsed = urlsplit(url)
    origin = None
    if parsed.scheme or parsed.netloc:
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ImportFormatError
        port = f':{parsed.port}' if parsed.port is not None else ''
        origin = canonical_origin(f'{parsed.scheme}://{parsed.hostname}{port}')
    elif not url.startswith("/") or url.startswith("//"):
        raise ImportFormatError
    same_demo = origin == DEMO_URL
    if '\\' in url or method.upper() not in METHODS:
        raise ImportFormatError
    method = method.upper()
    warnings = list(extra_warnings)
    if suggest_target and not same_demo and (origin is None or not bind_origin):
        warnings.append(OUTSIDE_DEMO)
    if parsed.username is not None or parsed.password is not None or parsed.fragment:
        warnings.append(REMOVED_FIELDS)

    request_headers = []
    seen_headers = set()
    media_type = ''
    for key, value in headers:
        key = key.strip().lower()
        if key == 'authorization':
            kind = value.strip().partition(' ')[0].lower()
            if kind == 'bearer':
                auth = BearerAuth(kind='bearer', token='{{access_token}}')
            elif kind == 'basic':
                auth = BasicAuth(kind='basic', username='{{username}}', password='{{password}}')
        elif auth is None and key in {'x-api-key', 'api-key'}:
            auth = ApiKeyAuth(kind='api_key', name=key, value='{{api_key}}')
        if key == 'content-type':
            media_type = value.partition(';')[0].strip().lower()
        if not allowed_header(key) or is_secret_key(key) or key.startswith(':') or key in seen_headers or len(seen_headers) >= 24:
            warnings.append(REMOVED_FIELDS)
            continue
        try:
            if key != 'content-type' or media_type != 'multipart/form-data':
                request_headers.append(RequestHeader(name=key, value=value.strip()))
        except ValidationError:
            warnings.append(REMOVED_FIELDS)
        else:
            seen_headers.add(key)

    request_query = []
    candidates = parse_qsl(parsed.query, keep_blank_values=True, max_num_fields=128)
    candidates.extend(query)
    for key, value in candidates:
        if is_secret_key(key) or len(request_query) >= 24:
            warnings.append(REMOVED_FIELDS)
            continue
        try:
            request_query.append(QueryInput(name=key, value=value))
        except ValidationError:
            warnings.append(REMOVED_FIELDS)

    accepts_body = method in BODY_METHODS
    form_fields = []
    if accepts_body:
        if media_type == 'application/x-www-form-urlencoded' and isinstance(body, str) and not form:
            form = parse_qsl(body, keep_blank_values=True, max_num_fields=64)
        for key, value in form:
            if is_secret_key(key) or len(form_fields) >= 24:
                warnings.append(REMOVED_FIELDS)
                continue
            try:
                form_fields.append(QueryInput(name=key, value=value))
            except ValidationError:
                warnings.append(REMOVED_FIELDS)
    json_body = trimmed_json(body, warnings) if accepts_body and not form_fields else None
    if not accepts_body and body is not None:
        warnings.append(BODY_OMITTED)
    assertions = [{"kind": "status", "expected": expected_status}] if expected_status is not None else []
    path = parsed.path or '/'
    # Decode unreserved path characters without admitting escaped separators.
    def unreserved(match):
        char = chr(int(match[1], 16))
        return char if re.fullmatch(r'[A-Za-z0-9_.~-]', char) else match[0]
    path = re.sub(r'%([0-9a-fA-F]{2})', unreserved, path)
    if auth:
        warnings.append(AUTH_REFERENCE)
    if analysis is None:
        observed = [
            *(documented_field(item.name, 'query', None, {}) for item in request_query),
            *(documented_field(item.name, 'header', None, {'type': 'string'}) for item in request_headers),
            *(documented_field(item.name, 'form', None, {'type': 'string'}) for item in form_fields),
        ]
        if isinstance(json_body, dict):
            types = {str: 'string', bool: 'boolean', int: 'integer', float: 'number', dict: 'object', list: 'array'}
            observed.extend(documented_field(key, 'body', None, {'type': types.get(type(value))})
                            for key, value in json_body.items() if key)
        analysis = {'source': 'observed', 'status_codes': [expected_status] if expected_status is not None else [],
                    'fields': observed[:48], 'auth_declared': auth is not None}
    return ImportDraft(
        name=(name or f"{method} {path}")[:80],
        request=WorkspaceRequest(
            target_id=DEMO_TARGET if same_demo else DRAFT_TARGET, origin=origin if bind_origin else None, method=method, path=path,
            query=request_query, headers=request_headers, json_body=json_body, assertions=assertions,
            auth=auth or {'kind': 'none'},
            body_mode='multipart' if form_fields and media_type == 'multipart/form-data' else (
                'form' if form_fields else 'json' if json_body is not None else 'none'
            ),
            form_body=form_fields,
        ),
        warnings=list(dict.fromkeys(warnings)),
        analysis=analysis,
    )


def parse_curl(source: str) -> ImportDraft:
    source = re.sub(r"(?:\\|\^)\r?\n", " ", source)
    if re.match(r'^curl(?:\.exe)?\s+\^"', source, flags=re.IGNORECASE):
        source = re.sub(r"\^(.)", r"\1", source)
    parts = shlex.split(source)
    if not parts or parts.pop(0).lower() not in {"curl", "curl.exe"}:
        raise ImportFormatError

    value_options = {"-X", "--request", "-H", "--header", "--url", "-d", "--data", "--data-raw", "--data-binary", "--json",
                     "--data-urlencode", "-F", "--form", "--form-string"}
    ignored_values = {"-b", "--cookie", "-u", "--user", "--oauth2-bearer", "--proxy", "-x", "--referer", "-e"}
    ignored_flags = {"--compressed", "-L", "--location", "-k", "--insecure", "-s", "-S", "-sS", "--silent", "--show-error"}
    headers = []
    form = []
    url_form = False
    warnings = []
    url = method = body = None
    iterator = iter(parts)
    for option in iterator:
        key, separator, embedded = option.partition("=") if option.startswith("--") else (option, "", "")
        if key in ignored_flags and not separator:
            if key in {"-L", "--location", "-k", "--insecure"}:
                warnings.append(UNSAFE_SETTINGS)
            continue
        if key in {'-I', '--head'}:
            method = 'HEAD'
            continue
        if key in value_options or key in ignored_values:
            value = embedded if separator else next(iterator, None)
            if value is None:
                raise ImportFormatError
            if key in ignored_values:
                warnings.append(UNSAFE_SETTINGS)
            elif key in {"-X", "--request"}:
                method = value
            elif key in {"-H", "--header"}:
                header, colon, content = value.partition(":")
                if not colon:
                    raise ImportFormatError
                headers.append((header, content))
            elif key == "--url" and url is None:
                url = value
            elif key in {'-F', '--form', '--form-string', '--data-urlencode'}:
                label, equals, item = value.partition('=')
                if not equals or item.startswith(('@', '<')):
                    warnings.append(BODY_OMITTED)
                else:
                    url_form = url_form or key == '--data-urlencode'
                    form.append((label, item))
            elif key in {"-d", "--data", "--data-raw", "--data-binary", "--json"} and body is None:
                body = value
            else:
                raise ImportFormatError
        elif option.startswith("-") or url is not None:
            raise ImportFormatError
        else:
            url = option
    if url is None:
        raise ImportFormatError
    if form and not url_form:
        headers = [('Content-Type', 'multipart/form-data'), *headers]
    return make_draft(url=url, method=method or ('POST' if body is not None or form else 'GET'),
                      headers=headers, body=body, form=form, extra_warnings=warnings)


def exact_status(value) -> int | None:
    if isinstance(value, (int, str)) and re.fullmatch(r"[1-5][0-9]{2}", str(value)):
        return int(value)
    return None


def browser_object(data) -> list[ImportDraft]:
    if not isinstance(data, dict):
        raise ImportFormatError
    log = data.get("log")
    entries = log.get("entries") if isinstance(log, dict) else None
    if not isinstance(entries, list):
        entries = [data if isinstance(data.get("request"), dict) else {"request": data}]
    drafts = []
    for entry in entries[:100]:
        if not isinstance(entry, dict) or not isinstance(entry.get("request"), dict):
            continue
        request = entry["request"]
        url, method = request.get("url"), request.get("method", "GET")
        if not isinstance(url, str) or not isinstance(method, str) or method.upper() not in METHODS:
            continue
        post_data = request.get("postData")
        body = post_data.get("text") if isinstance(post_data, dict) else request.get("body")
        response = entry.get("response")
        expected = exact_status(response.get("status")) if isinstance(response, dict) else None
        try:
            query = header_pairs(request.get("queryString")) if not urlsplit(url).query else ()
            drafts.append(make_draft(
                url=url, method=method, headers=header_pairs(request.get("headers")), query=query,
                body=body, expected_status=expected,
                form=header_pairs(post_data.get('params')) if isinstance(post_data, dict) else (),
            ))
        except (ValueError, RecursionError):
            continue
        if len(drafts) == MAX_DRAFTS:
            break
    return drafts


def browser_clipboard_line(line: str) -> str:
    line = re.sub(r'^\d+[.)]\s+', '', line.strip())
    if line == '\\' or re.fullmatch(r'\x60{3}[A-Za-z0-9_-]*', line):
        return ''
    return re.sub(r'^\*\*([^*]+)\*\*(?=$|[:：\s])', r'\1', line)


def browser_clipboard_payload(source: str):
    decoder = JSONDecoder(parse_constant=reject_nonfinite)
    if source.startswith(('{', '[')):
        try:
            value, _ = decoder.raw_decode(source)
        except ValueError:
            quoted = OBJECT_KEYS.sub(lambda match: match[1] + dumps(match[2]) if match[2] else match[0], source)
            value, _ = decoder.raw_decode(quoted)
        return value
    fields = {}
    for line in source.splitlines():
        field = re.fullmatch(r'([A-Za-z_$][A-Za-z0-9_$]*)\s*:\s*(.+)', line)
        if field is None:
            break
        fields[field[1]] = loads(field[2].removesuffix(','), parse_constant=reject_nonfinite)
    if not fields:
        raise ValueError('expected a copied JSON payload')
    return fields


def parse_browser_clipboard(source: str, *, headers_only: bool = False) -> ImportDraft:
    lines = [clean for line in source.splitlines() if (clean := browser_clipboard_line(line))]
    labels = {"request url", "request method", "status code", "remote address", "referrer policy"}
    sections = {"request headers", "response headers", "request payload", "response body"}
    general, request_headers = {}, []
    fallback_url = ''
    section = 'request headers' if headers_only else 'general'
    payload_start: int | None = None
    payload_end: int | None = None
    payload_inline = ''
    index = 0
    while index < len(lines):
        line = lines[index]
        index += 1
        inline = INLINE_BROWSER_LABEL.fullmatch(line)
        if inline:
            key, value = inline.groups()
            separator = ' '
        else:
            key, separator, value = line.partition(":") if not line.startswith(":") else (line, "", "")
        label = key.strip().lower().rstrip('：')
        normalized = BROWSER_LABELS.get(label, label)
        if payload_start is not None and payload_end is None and (normalized in sections or normalized in labels):
            payload_end = index - 1
        if normalized in labels:
            if (not separator or not value.strip()) and index < len(lines):
                value = lines[index]
                index += 1
            general[normalized] = value.strip()
            continue
        if normalized in sections:
            section = normalized
            if normalized == 'request payload' and payload_start is None:
                payload_start, payload_inline = index, value.strip()
            continue
        if section in {'response body', 'request payload'}:
            continue
        if line.startswith(":"):
            pseudo = re.fullmatch(r"(:[A-Za-z]+)(?:(?:\s*:\s*|\s+)(.+))?", line)
            if pseudo is None:
                continue
            normalized = pseudo[1].lower()
            if normalized not in {':authority', ':method', ':scheme', ':path'}:
                continue
            section = 'request headers'
            value = pseudo[2] or (lines[index] if index < len(lines) else "")
            index += int(pseudo[2] is None and index < len(lines))
            general[normalized] = value
            continue
        if section == 'response headers':
            continue
        link = MARKDOWN_URL.fullmatch(line)
        if link or line.lower().startswith(('http://', 'https://')):
            fallback_url = fallback_url or (link[1] if link else line)
            continue
        if line.startswith(('{', '[')) and payload_start is None:
            payload_start = index - 1
            section = 'request payload'
            continue
        if section == 'request headers' and re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]*", key):
            if (not separator or not value.strip()) and index < len(lines):
                value = lines[index]
                index += 1
            request_headers.append((key, value.strip()))

    if headers_only:
        if not request_headers:
            raise ImportFormatError
        return make_draft(url='/', method='GET', headers=request_headers, suggest_target=False)
    url = general.get("request url")
    if not url and ":authority" in general and ":path" in general:
        url = f"{general.get(':scheme', 'https')}://{general[':authority']}{general[':path']}"
    url = url or fallback_url
    link = MARKDOWN_URL.fullmatch(url)
    if link:
        url = link[1]
    method = general.get("request method") or general.get(":method")
    if not url:
        raise ImportFormatError
    expected = exact_status(general.get("status code", "").split(" ", 1)[0])
    warnings = [] if method else ['复制的记录未包含请求方法，已按 GET 填入。']
    body = None
    if payload_start is not None and (method or '').upper() in BODY_METHODS:
        payload = '\n'.join([payload_inline, *lines[payload_start:payload_end]]).strip()
        try:
            body = browser_clipboard_payload(payload)
        except (ValueError, RecursionError):
            warnings.append(BODY_OMITTED)
    return make_draft(url=url, method=method or 'GET', headers=request_headers, body=body,
                      expected_status=expected, extra_warnings=warnings)


def parse_browser(source: str) -> list[ImportDraft]:
    if source.startswith("fetch("):
        decoder = JSONDecoder(parse_constant=reject_nonfinite)
        source = source[6:].lstrip()
        url, stop = decoder.raw_decode(source)
        remainder = source[stop:].lstrip()
        if not isinstance(url, str):
            raise ImportFormatError
        if remainder in {')', ');'}:
            return [make_draft(url=url, method='GET')]
        if not remainder.startswith(","):
            raise ImportFormatError
        options = remainder[1:].lstrip()
        data, stop = decoder.raw_decode(options)
        if not isinstance(data, dict) or options[stop:].strip() not in {")", ");"}:
            raise ImportFormatError
        return browser_object({**data, "url": url})
    if source.startswith("{"):
        return browser_object(loads(source, parse_constant=reject_nonfinite))
    if not any(char.isspace() for char in source) and source.startswith(('http://', 'https://', '/')):
        return [make_draft(url=source, method='GET')]
    return [parse_browser_clipboard(source)]


def parse_body_fragment(source: str) -> ImportDraft:
    content = '\n'.join(clean for line in source.splitlines() if (clean := browser_clipboard_line(line)))
    heading, _, rest = content.partition('\n')
    inline = INLINE_BROWSER_LABEL.fullmatch(heading)
    label = (inline[1] if inline else heading).strip().lower().rstrip(':：')
    if BROWSER_LABELS.get(label, label) == 'request payload':
        content = '\n'.join((inline[2] if inline else '', rest)).strip()
    draft = make_draft(url='/', method='POST', body=browser_clipboard_payload(content), suggest_target=False)
    if draft.request.body_mode != 'json':
        raise ImportFormatError
    return draft


def parse_postman(source: str) -> list[ImportDraft]:
    root = loads(source, parse_constant=reject_nonfinite)
    if not isinstance(root, dict) or not isinstance(root.get('item'), list):
        raise ImportFormatError
    drafts = []
    stack = [(entry, 0) for entry in reversed(root['item'][:100])]
    seen = 0
    while stack and len(drafts) < MAX_DRAFTS and seen < 300:
        record, depth = stack.pop()
        seen += 1
        if not isinstance(record, dict):
            continue
        if isinstance(record.get('item'), list) and depth < 6:
            stack.extend((item, depth + 1) for item in reversed(record['item'][:100]))
        request = record.get('request')
        if not isinstance(request, dict):
            continue
        url = request.get('url')
        url = url.get('raw') if isinstance(url, dict) else url
        if not isinstance(url, str):
            continue
        if re.match(r'^\{\{[A-Za-z_][A-Za-z0-9_]*\}\}/', url):
            url = url[url.index('/'):]
        body = request.get('body') if isinstance(request.get('body'), dict) else {}
        name = record.get('name')
        method = request.get('method', 'GET')
        if not isinstance(method, str):
            continue
        headers = header_pairs(request.get('header'))
        form = []
        if body.get('mode') in ('urlencoded', 'formdata'):
            fields = body.get(body['mode'])
            if isinstance(fields, list):
                form = [(part['key'], part['value']) for part in fields
                        if isinstance(part, dict) and part.get('disabled') is not True
                        and isinstance(part.get('key'), str) and isinstance(part.get('value'), str)]
            if body.get('mode') == 'formdata':
                headers.append(('Content-Type', 'multipart/form-data'))
        try:
            drafts.append(make_draft(url=url, method=method, name=name if isinstance(name, str) else None,
                                     headers=headers, form=form, body=body.get('raw')))
        except (ValueError, RecursionError):
            continue
    return drafts


def resolve_reference(root: dict, value):
    seen = set()
    while isinstance(value, dict) and isinstance(value.get("$ref"), str):
        reference = value["$ref"]
        if not reference.startswith("#/") or reference in seen or len(seen) >= 8:
            return {}
        seen.add(reference)
        value = root
        for token in reference[2:].split("/"):
            value = value.get(token.replace("~1", "/").replace("~0", "~")) if isinstance(value, dict) else None
    return value if isinstance(value, dict) else {}


def schema_sample(root: dict, schema, depth=0):
    if depth > 6:
        return None
    schema = resolve_reference(root, schema)
    for key in ("example", "default"):
        if key in schema:
            return schema[key]
    choices = schema.get("enum")
    if isinstance(choices, list) and choices:
        return choices[0]
    properties = schema.get("properties")
    if isinstance(properties, dict):
        return {
            name: schema_sample(root, item, depth + 1)
            for name, item in list(properties.items())[:16]
            if not is_secret_key(name)
        }
    kind = schema.get("type")
    if kind == "array":
        return [schema_sample(root, schema.get("items"), depth + 1)]
    if kind in ('integer', 'number'):
        floor = schema.get('minimum')
        ceil = schema.get('maximum')
        if type(floor) in (int, float):
            return floor
        if type(ceil) in (int, float):
            return min(1, ceil)
    return {"integer": 1, "number": 1, "boolean": True, "string": "example", "object": {}}.get(kind) if isinstance(kind, str) else None


def parameter_text(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value) if isinstance(value, (str, int, float)) else "1"


def documented_field(name: str, location: str, required: bool | None, schema: dict) -> dict:
    kind = schema.get('type')
    field = {'name': name[:64], 'location': location, 'required': required,
             'kind': kind if kind in ('string', 'integer', 'number', 'boolean', 'array', 'object') else 'unknown'}
    for key, output in (('minimum', 'minimum'), ('maximum', 'maximum'),
                        ('minLength', 'min_length'), ('maxLength', 'max_length')):
        value = schema.get(key)
        lower = 0 if key in ('minLength', 'maxLength') else -1e12
        if type(value) in (int, float) and lower <= value <= 1e12 and isfinite(value):
            field[output] = value
    if isinstance(schema.get('enum'), list):
        field['enum_count'] = min(len(schema['enum']), 100)
    return field


def openapi_operation(root: dict, raw_path: str, path_item: dict, method: str, operation: dict) -> Iterable[ImportDraft]:
    server_value = operation.get("servers") or path_item.get("servers") or root.get("servers") or []
    server = server_value[0].get("url") if isinstance(server_value, list) and server_value and isinstance(server_value[0], dict) else None
    if str(root.get('swagger', '')) == '2.0':
        host, base_path = root.get('host'), root.get('basePath', '')
        schemes = operation.get('schemes') or root.get('schemes') or ['https']
        scheme = schemes[0] if isinstance(schemes, list) and schemes else 'https'
        if isinstance(host, str) and isinstance(base_path, str) and scheme in ('http', 'https'):
            server = f'{scheme}://{host}{base_path}'
    path = raw_path
    parameters = {}
    for definitions in (path_item.get("parameters"), operation.get("parameters")):
        if not isinstance(definitions, list):
            continue
        for raw in definitions[:24]:
            parameter = resolve_reference(root, raw)
            name, location = parameter.get("name"), parameter.get("in")
            if isinstance(name, str) and name and location in ("path", "query", "header", "formData") and not is_secret_key(name):
                parameters[(location, name)] = parameter

    query, required_query, document_headers, document_form, fields = [], [], [], [], []
    for (location, name), parameter in parameters.items():
        schema = resolve_reference(root, parameter.get('schema')) or parameter
        sample = parameter.get("example") if "example" in parameter else schema_sample(root, schema)
        fields.append(documented_field(name, 'form' if location == 'formData' else location,
                                       parameter.get('required') is True or location == 'path', schema))
        if location == "path":
            path = path.replace("{" + name + "}", quote(parameter_text(sample), safe=""))
        elif location == "query":
            query.append((name, parameter_text(sample)))
            if parameter.get("required") is True:
                required_query.append(name)
        elif location == 'header':
            document_headers.append((name, parameter_text(sample)))
        elif schema.get('type') != 'file':
            document_form.append((name, parameter_text(sample)))

    url = f"{server.rstrip('/')}{path}" if isinstance(server, str) and server.startswith(("http://", "https://", "/")) and "{" not in server else path
    request_body = resolve_reference(root, operation.get("requestBody"))
    content = request_body.get("content")
    media = content.get("application/json") if isinstance(content, dict) else None
    for media_type in ('application/x-www-form-urlencoded', 'multipart/form-data'):
        form_media = content.get(media_type) if isinstance(content, dict) else None
        if media or not isinstance(form_media, dict):
            continue
        form_schema = resolve_reference(root, form_media.get('schema'))
        form_properties = form_schema.get('properties')
        required = form_schema.get('required')
        if isinstance(form_properties, dict):
            document_headers.append(('Content-Type', media_type))
            for name, field in list(form_properties.items())[:24]:
                if not name or is_secret_key(name):
                    continue
                schema = resolve_reference(root, field)
                fields.append(documented_field(name, 'form', isinstance(required, list) and name in required, schema))
                if schema.get('format') != 'binary':
                    document_form.append((name, parameter_text(schema_sample(root, schema))))
        break
    body_schema = resolve_reference(root, media.get("schema")) if isinstance(media, dict) else {}
    if not body_schema and str(root.get('swagger', '')) == '2.0':
        definitions = operation.get('parameters')
        if isinstance(definitions, list):
            for body_parameter in (resolve_reference(root, raw) for raw in definitions):
                if body_parameter.get('in') == 'body':
                    body_schema = resolve_reference(root, body_parameter.get('schema'))
                    request_body = body_parameter
                    break
    body = None
    if method in {'POST', 'PUT', 'PATCH', 'DELETE'}:
        body = media.get('example') if isinstance(media, dict) and 'example' in media else (
            schema_sample(root, body_schema) if body_schema else None
        )

    responses = operation.get("responses")
    codes = sorted({code for key in responses if (code := exact_status(key)) is not None}) if isinstance(responses, dict) else []
    success_code = next((code for code in codes if 200 <= code < 300), None)
    client_error = next((code for code in codes if 400 <= code < 500), None)
    label = operation.get("summary") or operation.get("operationId")
    label = label.strip() if isinstance(label, str) and label.strip() else f"{method} {raw_path}"
    required_body = body_schema.get("required")
    if isinstance(body_schema.get('properties'), dict):
        for name, schema in list(body_schema['properties'].items())[:24]:
            if name and not is_secret_key(name):
                fields.append(documented_field(name, 'body', isinstance(required_body, list) and name in required_body,
                                               resolve_reference(root, schema)))
    analysis = {'source': 'openapi', 'status_codes': codes[:24], 'fields': fields[:48],
                'auth_declared': bool(operation.get('security', root.get('security')))}
    normal = {"url": url, "method": method, "query": query, "headers": document_headers,
              "form": document_form, "body": body, "analysis": analysis, "bind_origin": False}
    yield make_draft(**normal, name=f"正常 · {label}", expected_status=success_code)

    if required_query or (isinstance(required_body, list) and isinstance(body, dict)) or (body is not None and request_body.get("required") is True):
        missing_query, missing_body = query, body
        if required_query:
            missing_query = [(name, value) for name, value in query if name != required_query[0]]
        elif isinstance(required_body, list) and isinstance(body, dict) and any(isinstance(name, str) and name in body for name in required_body):
            missing_field = next(name for name in required_body if isinstance(name, str) and name in body)
            missing_body = {name: item for name, item in body.items() if name != missing_field}
        elif request_body.get("required") is True:
            missing_body = None
        if (missing_query, missing_body) != (query, body):
            yield make_draft(
                url=url, method=method, query=missing_query, body=missing_body,
                name=f"缺少必填 · {label}", expected_status=client_error,
                headers=document_headers, form=document_form, bind_origin=False,
                extra_warnings=("由 OpenAPI 必填声明生成，请核对缺参预期。",), analysis=analysis,
            )

    for code in [code for code in codes if code != success_code][:3]:
        yield make_draft(
            **normal, name=f"响应 {code} · {label}", expected_status=code,
            extra_warnings=("按规范中的响应码生成，请调整输入以触发该响应。",),
        )


def parse_openapi(source: str) -> list[ImportDraft]:
    root = loads(source, parse_constant=reject_nonfinite)
    if not isinstance(root, dict) or not isinstance(root.get('paths'), dict) or (
        not str(root.get('openapi', '')).startswith('3.') and str(root.get('swagger', '')) != '2.0'
    ):
        raise ImportFormatError
    drafts = []
    for path, item in root["paths"].items():
        if not path.startswith("/") or path.startswith("//"):
            continue
        path_item = resolve_reference(root, item)
        for method in METHODS:
            operation = resolve_reference(root, path_item.get(method.lower()))
            if not operation:
                continue
            try:
                for draft in openapi_operation(root, path, path_item, method, operation):
                    drafts.append(draft)
                    if len(drafts) == MAX_DRAFTS:
                        return drafts
            except (ValueError, TypeError, RecursionError):
                continue
    return drafts


def parse_import(details: ImportInput) -> ImportResult:
    source = details.text.strip()
    try:
        if details.format == "curl":
            drafts = [parse_curl(source)]
        elif details.format == "browser":
            drafts = parse_browser(source)
        elif details.format == 'postman':
            drafts = parse_postman(source)
        elif details.format == 'headers':
            if source.startswith(('{', '[')):
                headers = header_pairs(loads(source, parse_constant=reject_nonfinite))
                if not headers:
                    raise ImportFormatError
                drafts = [make_draft(url='/', method='GET', headers=headers, suggest_target=False)]
            else:
                drafts = [parse_browser_clipboard(source, headers_only=True)]
        elif details.format == 'body':
            drafts = [parse_body_fragment(source)]
        else:
            drafts = parse_openapi(source)
    except (ValueError, TypeError, RecursionError):
        raise ImportFormatError from None
    if not drafts:
        raise ImportFormatError
    return ImportResult(drafts=drafts)
