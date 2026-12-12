"""Manage personal MCP credentials and local-date quota circuit breakers."""

import argparse
from datetime import datetime
import json
import re
from urllib.parse import urlsplit

if __package__:
    from ._storage import data_home, file_lock, print_json, read_object, validate_outside_git, write_json
else:
    from _storage import data_home, file_lock, print_json, read_object, validate_outside_git, write_json


DEFAULT_ENDPOINTS = {
    "qichacha": "https://agent.qcc.com",
    "tianyancha": "https://ai.tianyancha.com",
    "qixin": "https://mcp.qixin.com/mcp",
}
MCP_ENDPOINTS = {
    "qichacha": "https://agent.qcc.com/mcp/company/stream",
    "tianyancha": "https://mcp.tianyancha.com/mcp",
}
PROVIDERS = tuple(DEFAULT_ENDPOINTS)
HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
FORBIDDEN_CUSTOM_HEADERS = frozenset({
    "host", "content-length", "transfer-encoding", "connection", "keep-alive", "proxy-connection",
    "te", "trailer", "upgrade", "content-type", "accept",
})


def mask_secret(value):
    """Hide a secret without revealing its length or characters."""
    return "********" if value else ""


def _endpoint_parts(value):
    if not isinstance(value, str) or any(
        char.isspace() or ord(char) < 32 or char in "\\\x7f" for char in value
    ):
        raise ValueError("endpoint 应为有效的 HTTPS URL")
    try:
        parts = urlsplit(value)
        secure = parts.scheme == "https"
        local = parts.scheme == "http" and parts.hostname in {"localhost", "127.0.0.1"}
        if (secure or local) and parts.hostname:
            parts.port  # Check that an explicit port is valid.
            return parts
    except ValueError:
        pass
    raise ValueError("endpoint 应使用 HTTPS，测试时可使用 localhost 或 127.0.0.1 的 HTTP")


def _request_endpoint(provider, endpoint):
    default = DEFAULT_ENDPOINTS[provider]
    endpoint = endpoint or default
    return MCP_ENDPOINTS.get(provider, endpoint) if endpoint.rstrip("/") == default else endpoint


def _origin_from_parts(parts):
    port = parts.port if parts.port is not None else (443 if parts.scheme == "https" else 80)
    return parts.scheme, parts.hostname, port


def _endpoint_origin(provider, endpoint):
    return _origin_from_parts(_endpoint_parts(_request_endpoint(provider, endpoint)))


def _mask_endpoint(value):
    if not value:
        return ""
    parts = _endpoint_parts(value)
    host = parts.netloc.rsplit("@", 1)[-1]
    suffix = "/********" if any((parts.username, parts.password,
                                  parts.path.strip("/"), parts.query, parts.fragment)) else ""
    return f"{parts.scheme}://{host}{suffix}"


def _default_provider(provider):
    return {
        "enabled": False,
        "api_key": "",
        "endpoint": DEFAULT_ENDPOINTS[provider],
        "header_name": "Authorization",
        "extra_headers": {},
    }


def _provider_name(provider):
    if provider not in PROVIDERS:
        raise ValueError("未知背调平台")
    return provider


def _config_path(home):
    return data_home(home, resolve=False) / "config.json"


def _validate_config_location(path):
    validate_outside_git(path)


def _has_credentials(settings, provider):
    endpoint = settings.get("endpoint")
    return bool(settings.get("api_key") or settings.get("extra_headers") or
                (endpoint and endpoint.rstrip("/") != DEFAULT_ENDPOINTS[provider]))


def provider_is_configured(provider, settings):
    """Report whether a provider is both enabled and supplied with connection details."""
    return provider_skip_reason(provider, settings) is None


def provider_skip_reason(provider, settings):
    if not _has_credentials(settings, provider):
        return "not_configured"
    if not settings.get("enabled"):
        return "disabled"
    return None


def _load_config_path(path, *, skip_validation_for=None, allow_legacy_protected_others=False):
    config = read_object(path)
    stored = config.get("providers", {})
    breakers = config.get("circuit_breakers", {})
    if not isinstance(stored, dict) or not isinstance(breakers, dict):
        raise ValueError("providers 和 circuit_breakers 应为 JSON 对象")
    for provider in PROVIDERS:
        raw_settings = stored.get(provider, {})
        if not isinstance(raw_settings, dict):
            if provider == skip_validation_for:
                raw_settings = {}
            else:
                raise ValueError("平台配置应为 JSON 对象")
        settings = {**_default_provider(provider), **raw_settings}
        if provider != skip_validation_for:
            _validate_provider_settings(settings, allow_legacy_protected=allow_legacy_protected_others)
        if "enabled" not in raw_settings:
            settings["enabled"] = _has_credentials(settings, provider)
        stored[provider] = settings
    return {**config, "providers": stored, "circuit_breakers": breakers}


def load_config(home=None):
    """Load local configuration and fill defaults for missing platforms or fields."""
    return _load_config_path(_config_path(home))


def _change_config(home, change, *, write_if_unchanged=True, skip_validation_for=None,
                   allow_legacy_protected_others=False):
    path = _config_path(home)
    _validate_config_location(path)
    with file_lock(path):
        config = _load_config_path(path, skip_validation_for=skip_validation_for,
                                   allow_legacy_protected_others=allow_legacy_protected_others)
        result = change(config)
        if write_if_unchanged or result:
            write_json(path, config)
        return result


def _validate_header(name, value):
    if not isinstance(name, str) or not HEADER_NAME.fullmatch(name):
        raise ValueError("鉴权请求头名称无效")
    if not isinstance(value, str) or any(ord(char) < 32 or ord(char) > 126 for char in value):
        raise ValueError("鉴权请求头值必须是可打印 ASCII 文本")


def _validate_custom_header(name, value):
    _validate_header(name, value)
    if name.casefold() in FORBIDDEN_CUSTOM_HEADERS:
        raise ValueError(f"不能覆盖受保护的请求头 {name}")


def _validate_extra_headers(headers, *, allow_legacy_protected=False):
    if not isinstance(headers, dict):
        raise ValueError("extra_headers 应为 JSON 对象")
    validator = _validate_header if allow_legacy_protected else _validate_custom_header
    for name, value in headers.items():
        validator(name, value)


def _validate_provider_settings(settings, *, allow_legacy_protected=False):
    if not isinstance(settings["enabled"], bool):
        raise ValueError("enabled 应为布尔值")
    if settings["endpoint"] != "":
        _endpoint_parts(settings["endpoint"])
    validator = _validate_header if allow_legacy_protected else _validate_custom_header
    validator(settings["header_name"], settings["api_key"])
    _validate_extra_headers(settings["extra_headers"], allow_legacy_protected=allow_legacy_protected)


def set_provider(provider, *, api_key=None, endpoint=None, enabled=None,
                 header_name=None, extra_headers=None, home=None):
    """Update the supplied fields and return the provider's redacted settings."""
    provider = _provider_name(provider)
    if endpoint is not None and endpoint != "":
        _endpoint_parts(endpoint)
    if enabled is not None and not isinstance(enabled, bool):
        raise ValueError("enabled 应为布尔值")
    if header_name is not None:
        _validate_custom_header(header_name, "")
    if api_key is not None:
        _validate_header("Authorization", api_key)
    if extra_headers is not None:
        _validate_extra_headers(extra_headers)

    def change(config):
        settings = config["providers"][provider]
        if endpoint is not None and _endpoint_origin(provider, endpoint) != _endpoint_origin(
            provider, settings["endpoint"]
        ):
            if api_key is None:
                settings["api_key"] = ""
            if extra_headers is None:
                settings["extra_headers"] = {}
        for name, value in (("api_key", api_key), ("endpoint", endpoint),
                            ("header_name", header_name), ("extra_headers", extra_headers)):
            if value is not None:
                settings[name] = value
        if enabled is not None:
            settings["enabled"] = enabled
        elif api_key is not None or endpoint is not None or extra_headers is not None:
            settings["enabled"] = _has_credentials(settings, provider)
        _validate_provider_settings(settings)
        return _public_provider(provider, settings)

    return _change_config(home, change, skip_validation_for=provider, allow_legacy_protected_others=True)


def unset_provider(provider, *, home=None):
    provider = _provider_name(provider)
    if not _config_path(home).exists():
        return _public_provider(provider, _default_provider(provider))

    def change(config):
        config["providers"][provider] = _default_provider(provider)
        config["circuit_breakers"].pop(provider, None)
        return _public_provider(provider, config["providers"][provider])

    return _change_config(home, change, skip_validation_for=provider, allow_legacy_protected_others=True)


def _local_now(now):
    if now is None:
        return datetime.now().astimezone()
    return now.astimezone() if now.tzinfo is not None else now


def _active_on(record, day):
    return isinstance(record, dict) and record.get("date") == day


def is_circuit_open(provider, *, home=None, now=None):
    provider = _provider_name(provider)
    record = load_config(home)["circuit_breakers"].get(provider)
    return _active_on(record, _local_now(now).date().isoformat())


def trip_circuit_breaker(provider, reason, *, home=None, now=None):
    provider = _provider_name(provider)
    at = _local_now(now)
    record = {"date": at.date().isoformat(), "reason": str(reason), "triggered_at": at.isoformat()}

    def change(config):
        config["circuit_breakers"][provider] = record
        return record

    return _change_config(home, change)


def clear_expired_breakers(*, home=None, now=None):
    day = _local_now(now).date().isoformat()
    if not _config_path(home).exists():
        return []

    def change(config):
        breakers = config["circuit_breakers"]
        expired = [provider for provider, record in breakers.items() if not _active_on(record, day)]
        for provider in expired:
            del breakers[provider]
        return expired

    return _change_config(home, change, write_if_unchanged=False)


def reset_breaker(provider=None, *, home=None):
    if provider is not None:
        _provider_name(provider)
    if not _config_path(home).exists():
        return []

    def change(config):
        breakers = config["circuit_breakers"]
        removed = list(breakers) if provider is None else [provider] if provider in breakers else []
        for name in removed:
            del breakers[name]
        return removed

    return _change_config(home, change, write_if_unchanged=False)


def _public_provider(provider, settings):
    endpoint = settings["endpoint"]
    return {
        "enabled": settings["enabled"],
        "configured": provider_is_configured(provider, settings),
        "api_key": mask_secret(settings["api_key"]),
        "endpoint": endpoint if endpoint == DEFAULT_ENDPOINTS[provider] else _mask_endpoint(endpoint),
        "header_name": settings["header_name"],
        "extra_headers": {name: mask_secret(value) for name, value in settings["extra_headers"].items()},
    }


def status(*, home=None, now=None):
    """Read provider configuration and currently active local-date circuit breakers without writing."""
    day = _local_now(now).date().isoformat()
    config = load_config(home)
    active_breakers = {
        provider: record for provider, record in config["circuit_breakers"].items()
        if _active_on(record, day)
    }
    return {
        "providers": {name: _public_provider(name, config["providers"][name]) for name in PROVIDERS},
        "circuit_breakers": active_breakers,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status")
    set_command = commands.add_parser("set")
    unset_command = commands.add_parser("unset")
    reset_command = commands.add_parser("reset-breaker")
    for command in (set_command, unset_command, reset_command):
        command.add_argument("--provider", choices=PROVIDERS, required=command is not reset_command)
    set_command.add_argument("--api-key")
    set_command.add_argument("--endpoint")
    set_command.add_argument("--header-name")
    set_command.add_argument("--extra-headers", metavar="JSON")
    enabled = set_command.add_mutually_exclusive_group()
    enabled.add_argument("--enabled", dest="enabled", action="store_true", default=None)
    enabled.add_argument("--disabled", dest="enabled", action="store_false")
    args = parser.parse_args(argv)
    try:
        if args.command == "set":
            settings = set_provider(args.provider, api_key=args.api_key, endpoint=args.endpoint,
                                    enabled=args.enabled, header_name=args.header_name,
                                    extra_headers=json.loads(args.extra_headers) if args.extra_headers is not None else None)
            result = {"provider": args.provider, **settings}
        elif args.command == "unset":
            result = {"provider": args.provider, **unset_provider(args.provider)}
        elif args.command == "reset-breaker":
            result = {"reset_providers": reset_breaker(args.provider)}
        else:
            result = status()
    except (OSError, ValueError, TypeError, RuntimeError):
        print_json({"error": "无法读取或保存配置，请检查配置字段、数据目录和文件权限。"})
        return 1
    print_json(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
