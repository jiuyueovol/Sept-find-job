"""Read-only company lookup over remote MCP (Streamable HTTP and legacy SSE)."""

from base64 import b64encode
from contextlib import ExitStack, closing
from http.client import HTTPException
import json
import re
import time
from urllib.error import HTTPError
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

if __package__:
    from ._storage import parse_json
    from .config_manager import _endpoint_parts, _origin_from_parts, _request_endpoint, _validate_header
else:
    from _storage import parse_json
    from config_manager import _endpoint_parts, _origin_from_parts, _request_endpoint, _validate_header


TOOL_NAMES = (
    "get_company_registration_info", "registration_info", "get_registration_info",
    "company_registration_info", "company_profile", "get_company_profile",
    "company_details", "get_company_info", "company_info", "get_enterprise_info",
    "get_base_info", "get_basic_info", "enterprise_basic_info", "company_basic_info",
    "enterprise_info", "get_business_license", "company_lookup", "lookup_company",
    "get_company_by_query", "search_company", "companies",
)
COMPANY_PARAMETERS = ("companyname", "enterprisename", "entname", "searchkey", "keyword",
                      "company", "name", "query", "key", "企业名称", "公司名称")
PROTOCOL = "2025-06-18"
MAX_RESPONSE = 2 * 1024 * 1024
MAX_NESTING_DEPTH = 32
QUOTA_EXHAUSTION = re.compile(
    r"(?<![a-z])(?:quota|credits?|points?)(?:[\s_-]+(?:has|have|been|is|are|already|was|were|fully))*"
    r"[\s_-]+(?:exhausted|depleted|exceeded|reached|used[\s_-]+up)(?![a-z])|"
    r"(?<![a-z])(?:insufficient|no|exhausted|exceeded|out[\s_-]+of)"
    r"(?:[\s_-]+(?:api|remaining|available|daily))*[\s_-]+(?:quota|credits?|points?)(?![a-z])|"
    r"(?<![a-z])limit[\s_-]+(?:exceeded|reached)(?![a-z])|"
    r"(?:积分|额度|配额)(?:已经|已|全部|被|余额)*(?:不足|不够|用[尽完]|耗[尽完]|超限)|"
    r"(?:超出|超过|用[尽完]|耗[尽完])(?:当日|每日|今日|剩余)?(?:积分|额度|配额)",
    re.IGNORECASE,
)
BARE_QUOTA_ERRORS = {"quota", "insufficient", "积分", "额度", "配额", "用尽", "耗尽", "用完", "耗完"}
STATUS_FIELDS = {"code", "statuscode", "httpstatus", "status", "errorcode"}
MESSAGE_FIELDS = {"message", "msg", "detail", "errormessage", "reason", "errormsg",
                  "提示", "错误", "错误信息", "text"}


class ProviderError(Exception):
    """A provider could not return a usable company result."""


class QuotaExhausted(ProviderError):
    """A provider has exhausted its available quota."""


class _HTTPStatus(ProviderError):
    def __init__(self, status):
        self.status = status


class _RPCError(ProviderError):
    def __init__(self, error):
        self.code = error.get("code") if isinstance(error, dict) else None


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # A configured URL, path and any custom headers may all contain credentials.
        return None


def _open(request, *, timeout):
    if urlsplit(request.full_url).scheme == "http":
        # Plain HTTP is allowed only for local tests; bypass environment proxies there.
        return build_opener(ProxyHandler({}), _NoRedirect()).open(request, timeout=timeout)
    return build_opener(_NoRedirect()).open(request, timeout=timeout)


def _key(value):
    return re.sub(r"[\W_]+", "", value.casefold())


def _quota_in_message(value):
    if not isinstance(value, str):
        return False
    if value.strip().strip(".!。！").casefold() in BARE_QUOTA_ERRORS:
        return True
    collapsed = re.sub(r"[ \t]+", " ", value)
    for match in QUOTA_EXHAUSTION.finditer(collapsed):
        prefix = collapsed[max(0, match.start() - 16):match.start()]
        if not re.search(r"(?:\bnot\s+|未|未曾|没有|尚未)$", prefix, re.IGNORECASE):
            return True
    return False


def check_quota(value, *, depth=0):
    """Raise on quota errors in provider envelopes without scanning business fields."""
    if depth > MAX_NESTING_DEPTH:
        return
    if isinstance(value, str) and _quota_in_message(value):
        raise QuotaExhausted()
    if isinstance(value, list):
        for item in value:
            check_quota(item, depth=depth + 1)
        return
    if not isinstance(value, dict):
        return
    for field, item in value.items():
        field = _key(field)
        if field in STATUS_FIELDS:
            if ((isinstance(item, int) and item in (402, 429)) or
                (isinstance(item, str) and item in {"402", "429"}) or _quota_in_message(item)):
                raise QuotaExhausted()
        elif field in MESSAGE_FIELDS or field in {"error", "errors"}:
            check_quota(item, depth=depth + 1)
        elif field == "content" and isinstance(item, list):
            for block in item:
                if isinstance(block, dict) and block.get("type") == "text":
                    text = block.get("text", "")
                    if isinstance(text, str):
                        check_quota_body(text, depth=depth + 1)
        elif field in {"result", "data", "structuredcontent", "response"}:
            check_quota(item, depth=depth + 1)


def check_quota_body(body, *, depth=0):
    if depth > MAX_NESTING_DEPTH:
        return
    try:
        value = parse_json(body)
    except ValueError:
        value = body
    check_quota(value, depth=depth)


def _http_error(status, response):
    if status in (402, 429):
        raise QuotaExhausted()
    body = response.read(MAX_RESPONSE + 1).decode("utf-8", errors="replace")
    check_quota_body(body)
    raise _HTTPStatus(status)


def _connection(provider, settings):
    endpoint = _request_endpoint(provider, settings.get("endpoint"))
    parts = _endpoint_parts(endpoint)
    headers = {name.casefold(): value for name, value in settings.get("extra_headers", {}).items()}
    headers.update({"content-type": "application/json", "accept": "application/json, text/event-stream"})
    if parts.username is not None:
        credentials = f"{unquote(parts.username)}:{unquote(parts.password or '')}"
        headers.setdefault("authorization", "Basic " + b64encode(credentials.encode()).decode())
    api_key = settings.get("api_key")
    if api_key:
        name = (settings.get("header_name") or "Authorization").casefold()
        if name == "authorization" and not re.match(r"(?i)^(bearer|basic)\s", api_key):
            api_key = "Bearer " + api_key
        headers[name] = api_key
    for name, value in headers.items():
        _validate_header(name, value)
    endpoint = urlunsplit(parts._replace(netloc=parts.netloc.rsplit("@", 1)[-1], fragment=""))
    return endpoint, headers


def _sse_events(response, timeout):
    event = "message"
    data = []
    total = 0
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        line = response.readline(MAX_RESPONSE + 1)
        if not line:
            break
        total += len(line)
        if total > MAX_RESPONSE:
            raise ProviderError("MCP 响应过大")
        line = line.decode("utf-8", errors="replace").rstrip("\r\n")
        if not line:
            if data:
                yield event, "\n".join(data)
            event, data = "message", []
        elif line.startswith("event:"):
            event = line[6:].lstrip()
        elif line.startswith("data:"):
            field = line[5:]
            data.append(field[1:] if field.startswith(" ") else field)


def _sse_response(events, request_id):
    for event, data in events:
        if event != "endpoint":
            try:
                value = parse_json(data)
            except ValueError:
                check_quota(data)
                continue
            if isinstance(value, dict) and value.get("id") == request_id:
                return value
            if isinstance(value, dict) and "error" in value and value.get("id") is None:
                check_quota(value)
    raise ProviderError("MCP stream 未返回匹配的响应")


class _Client:
    def __init__(self, endpoint, headers, transport, timeout):
        self.endpoint = endpoint
        self.headers = headers
        self.transport = transport
        self.timeout = timeout
        self.request_id = 0
        self.stream = None
        self.messages_url = endpoint

    def open(self, url, method, payload=None, headers=None):
        request = Request(url, data=payload, method=method, headers=headers or self.headers)
        try:
            response = self.transport(request, timeout=self.timeout)
        except HTTPError as error:
            with closing(error):
                _http_error(error.code, error)
        status = getattr(response, "status", 200)
        if not 200 <= status < 300:
            with closing(response):
                _http_error(status, response)
        return response

    def connect_sse(self, stack):
        headers = {**self.headers, "accept": "text/event-stream"}
        response = stack.enter_context(closing(self.open(self.endpoint, "GET", headers=headers)))
        self.stream = _sse_events(response, self.timeout)
        for event, data in self.stream:
            if event == "endpoint":
                try:
                    target = _endpoint_parts(urljoin(self.endpoint, data))
                except ValueError as error:
                    raise ProviderError("MCP SSE 消息地址无效") from error
                if target.username is not None or target.password is not None:
                    raise ProviderError("MCP SSE 消息地址不能包含用户凭据")
                if _origin_from_parts(urlsplit(self.endpoint)) != _origin_from_parts(target):
                    raise ProviderError("MCP SSE 消息地址与配置的端点不同源")
                self.messages_url = urlunsplit(target._replace(fragment=""))
                return
            check_quota(data)
        raise ProviderError("MCP SSE 未提供消息地址")

    def rpc(self, method, params=None, *, notification=False):
        payload = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        if not notification:
            self.request_id += 1
            payload["id"] = self.request_id
        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        with closing(self.open(self.messages_url, "POST", encoded)) as response:
            session = response.headers.get("Mcp-Session-Id", "")
            if not isinstance(session, str):
                raise ProviderError("MCP 会话 ID 响应头无效")
            try:
                _validate_header("Mcp-Session-Id", session)
            except ValueError as error:
                raise ProviderError("MCP 会话 ID 响应头无效") from error
            if session:
                self.headers["mcp-session-id"] = session
            if notification:
                return None
            if self.stream is not None:
                value = _sse_response(self.stream, self.request_id)
            elif response.headers.get("Content-Type", "").lower().startswith("text/event-stream"):
                value = _sse_response(_sse_events(response, self.timeout), self.request_id)
            else:
                body = response.read(MAX_RESPONSE + 1)
                if len(body) > MAX_RESPONSE:
                    raise ProviderError("MCP 响应过大")
                try:
                    value = parse_json(body.decode("utf-8"))
                except ValueError:
                    check_quota(body.decode("utf-8", errors="replace"))
                    raise ProviderError("MCP 响应不是有效 JSON") from None
        check_quota(value)
        if not isinstance(value, dict) or value.get("id") != self.request_id:
            raise ProviderError("MCP 响应 ID 不匹配")
        if value.get("error") is not None:
            raise _RPCError(value["error"])
        if "result" not in value:
            raise ProviderError("MCP 响应未包含结果")
        return value["result"]

    def initialize(self, stack):
        params = {"protocolVersion": PROTOCOL, "capabilities": {},
                  "clientInfo": {"name": "Sept-find-job", "version": "1.0"}}
        if urlsplit(self.endpoint).path.rstrip("/").endswith("/sse"):
            self.connect_sse(stack)
        try:
            result = self.rpc("initialize", params)
        except _HTTPStatus as error:
            if self.stream is not None or error.status not in {400, 404, 405, 406, 415}:
                raise
            self.connect_sse(stack)
            result = self.rpc("initialize", params)
        except _RPCError as error:
            if error.code == -32601 and self.stream is None:
                return  # Stateless MCP endpoints may not expose the lifecycle RPCs.
            raise
        if not isinstance(result, dict):
            raise ProviderError("MCP 初始化响应无效")
        version = result.get("protocolVersion")
        if version is None or version == "":
            version = PROTOCOL
        if not isinstance(version, str):
            raise ProviderError("MCP 协议版本无效")
        try:
            _validate_header("MCP-Protocol-Version", version)
        except ValueError as error:
            raise ProviderError("MCP 协议版本无效") from error
        self.headers["mcp-protocol-version"] = version
        self.rpc("notifications/initialized", notification=True)


def _tool_arguments(tool, company_name):
    schema = tool.get("inputSchema", {})
    if not isinstance(schema, dict):
        return None
    properties = schema.get("properties", {})
    required = schema.get("required", [])
    if not isinstance(properties, dict) or not isinstance(required, list):
        return None
    if any(not isinstance(name, str) for name in properties):
        return None
    keys = {_key(name): name for name in properties}
    company_key = next((keys[key] for key in COMPANY_PARAMETERS if key in keys), None)
    if company_key is None or not isinstance(properties[company_key], dict):
        return None
    arguments = {company_key: company_name}
    for name in required:
        if not isinstance(name, str) or not isinstance(properties.get(name), dict):
            return None
        if name not in arguments:
            default = properties[name].get("default")
            if default is None:
                return None
            arguments[name] = default
    return arguments


def _select_tool(tools, company_name):
    tools_by_name = {_key(tool["name"]): tool for tool in tools
                     if isinstance(tool, dict) and isinstance(tool.get("name"), str)}
    for candidate in TOOL_NAMES:
        tool = tools_by_name.get(_key(candidate))
        if tool:
            arguments = _tool_arguments(tool, company_name)
            if arguments is not None:
                return {"name": tool["name"], "arguments": arguments}
    raise ProviderError("MCP 端点未提供可用的企业查询工具")


def fetch_company(provider, company_name, settings, *, transport=None, timeout=10):
    """Call one advertised company tool; transport takes (Request, timeout=...)."""
    endpoint, headers = _connection(provider, settings)
    client = _Client(endpoint, headers, transport or _open, timeout)
    try:
        return _fetch_company(client, company_name)
    except HTTPException as error:
        raise ProviderError("MCP HTTP 协议响应无效") from error


def _fetch_company(client, company_name):
    with ExitStack() as stack:
        client.initialize(stack)
        tools = []
        cursors = set()
        cursor = None
        while True:
            page = client.rpc("tools/list", {"cursor": cursor} if cursor else {})
            if not isinstance(page, dict) or not isinstance(page.get("tools"), list):
                raise ProviderError("MCP 工具列表无效")
            tools.extend(page["tools"])
            cursor = page.get("nextCursor")
            if not isinstance(cursor, str) or not cursor:
                break
            if cursor in cursors or len(cursors) >= 20:
                raise ProviderError("MCP 工具列表分页无效")
            cursors.add(cursor)
        return client.rpc("tools/call", _select_tool(tools, company_name))
