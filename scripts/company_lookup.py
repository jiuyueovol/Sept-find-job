"""Company identity checks, provider fallback, and JD-based risk assessment."""

import argparse
from datetime import timedelta
from http.client import HTTPException
import json
import math
from pathlib import Path
import re
import time
from urllib.error import HTTPError

if __package__:
    from . import config_manager
    from ._company_risk import (
        USCC, assess_company_risk, company_identity_match, company_name_key, normalize_name, registered_name,
    )
    from ._mcp import MAX_RESPONSE, ProviderError, QuotaExhausted, check_quota, check_quota_body, fetch_company
    from ._storage import data_home, file_lock, parse_json, print_json, read_object, validate_outside_git, write_json
else:
    import config_manager
    from _company_risk import (
        USCC, assess_company_risk, company_identity_match, company_name_key, normalize_name, registered_name,
    )
    from _mcp import MAX_RESPONSE, ProviderError, QuotaExhausted, check_quota, check_quota_body, fetch_company
    from _storage import data_home, file_lock, parse_json, print_json, read_object, validate_outside_git, write_json


PROVIDER_LABELS = {"qichacha": "企查查", "tianyancha": "天眼查", "qixin": "启信慧眼"}
DEFAULT_CACHE_TTL_DAYS = 7
MAX_NESTING_DEPTH = 32
LEGAL_NAME = re.compile(
    r"(?:股份有限公司|有限责任公司|有限公司|公司|集团)(?:.{2,}分公司)?$|"
    r"(?:分公司|有限合伙企业|普通合伙企业|合伙企业|"
    r"合伙企业\((?:有限|普通|特殊普通)合伙\)|个人独资企业|个体工商户|"
    r"事务所(?:\((?:有限|普通|特殊普通)合伙\))?|农民专业合作社|"
    r"(?:co\.?[,]?)?ltd\.?|limited|inc\.?|llc|llp|corp\.?)$",
    re.IGNORECASE,
)


def _legal_name(name):
    if USCC.fullmatch(name):
        return True
    match = LEGAL_NAME.search(name)
    return bool(match and match[0] != "集团" and sum(char.isalnum() for char in name[:match.start()]) >= 2)


def disambiguate_company_name(name, candidates=None):
    """Accept legal names or resolve an abbreviation against supplied candidates only."""
    if not isinstance(name, str) or not normalize_name(name):
        raise ValueError("公司名称不能为空")
    normalized = normalize_name(name)
    if USCC.fullmatch(normalized):
        normalized = normalized.upper()
    matches = {}
    is_full_name = _legal_name(normalized)
    for candidate in candidates or ():
        full_name = registered_name(candidate) if isinstance(candidate, dict) else candidate
        if not isinstance(full_name, str):
            continue
        full_name = normalize_name(full_name)
        if not _legal_name(full_name):
            continue
        alias = candidate.get("alias", candidate.get("简称")) if isinstance(candidate, dict) else None
        explicit = isinstance(alias, str) and normalize_name(alias).casefold() == normalized.casefold()
        if (company_name_key(full_name) == company_name_key(normalized) or explicit or
            (not is_full_name and len(normalized) >= 2 and normalized.casefold() in full_name.casefold())):
            matches.setdefault(company_name_key(full_name), full_name)
    resolved = is_full_name or len(matches) == 1
    if not is_full_name and len(matches) == 1:
        normalized = next(iter(matches.values()))
    return {"company_name": name, "normalized_name": normalized,
            "needs_disambiguation": not resolved, "candidates": list(matches.values())}


_ASCII_INT = re.compile(r"\s*(-?\d+)(?:\.0+)?\s*", re.ASCII)


def _ascii_int(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if math.isfinite(value) and value.is_integer() else None
    if isinstance(value, str):
        match = _ASCII_INT.fullmatch(value)
        if match is not None:
            digits = match.group(1)
            if len(digits.lstrip("-")) > 18:
                return -1
            return int(digits)
    return None


def _matching_payload(value, company, *, depth=0, truncated=None):
    """Select a usable record and report any unresolved identity conflict."""
    if truncated is None:
        truncated = [False]
    if depth > MAX_NESTING_DEPTH:
        truncated[0] = True
        return None, False
    if isinstance(value, list):
        results = []
        mismatch = False
        for item in value:
            data, conflict = _matching_payload(item, company, depth=depth + 1, truncated=truncated)
            if company_identity_match(data, company) is True:
                return data, False
            if data:
                results.append(data)
            mismatch = mismatch or conflict
        return (results[0], False) if len(results) == 1 and not mismatch else (None, mismatch)
    if isinstance(value, str) and value.strip():
        text = value.strip()
        try:
            decoded = parse_json(text)
        except ValueError:
            if text[:1] in "{[":
                return None, False
            if re.match(r"(?i)^(no (?:results?|data|records?)\b|not found\b|"
                        r"(?:未查|未找|未检索|没有找到|暂无|查无|查询失败|无数据|无结果|无记录))", text):
                return None, False
            return {"summary": text}, False
        return _matching_payload(decoded, company, depth=depth + 1, truncated=truncated)
    if not isinstance(value, dict) or not value:
        return None, False
    fields = {key.casefold().replace("_", ""): item for key, item in value.items()}
    if (fields.get("iserror") or fields.get("error") or fields.get("empty") or
        fields.get("success") is False or fields.get("found") is False):
        return None, False
    for key in ("statuscode", "errorcode", "code", "status"):
        code = _ascii_int(fields.get(key))
        if code is not None and code not in {0, 200}:
            return None, False
    identity = company_identity_match(value, company)
    if identity is False:
        return None, True
    if "structuredcontent" in fields:
        sub_truncated = [False]
        data, mismatch = _matching_payload(fields["structuredcontent"], company, depth=depth + 1, truncated=sub_truncated)
        if sub_truncated[0]:
            truncated[0] = True
            return None, False
        if data or mismatch:
            return _preserve_identity(value, data, company, identity), mismatch
    if isinstance(fields.get("content"), list):
        blocks = [block.get("text") for block in fields["content"]
                  if isinstance(block, dict) and block.get("type") == "text"]
        data, mismatch = _matching_payload(blocks, company, depth=depth + 1, truncated=truncated)
        return _preserve_identity(value, data, company, identity), mismatch
    for key in ("companydata", "data", "result", "results", "items", "companies", "records", "list"):
        if key in fields:
            data, mismatch = _matching_payload(fields[key], company, depth=depth + 1, truncated=truncated)
            return _preserve_identity(value, data, company, identity), mismatch
    metadata = {"error", "errors", "message", "msg", "code", "statuscode", "errorcode", "success", "found",
                "iserror", "empty", "structuredcontent", "warnings", "total", "page", "paging"}
    if _ascii_int(fields.get("status")) is not None:
        metadata.add("status")
    if any(key not in metadata and item not in (None, "", [], {}) for key, item in fields.items()):
        return value, False
    return None, False


def _preserve_identity(envelope, data, expected, identity):
    if data and identity is True and company_identity_match(data, expected) is None:
        # Keep the validated parent identity and the selected record only.
        identity_field = {"unified_social_credit_code": expected} if USCC.fullmatch(expected) else {
            "registered_name": registered_name(envelope)
        }
        return {**data, **identity_field}
    return data


def _cache_path(home):
    return data_home(home, resolve=False) / "cache" / "companies.json"


def _is_finite_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _cached_company(path, key, timestamp, ttl_seconds):
    entry = _read_cache(path).get(key)
    if (isinstance(entry, dict) and entry.get("company_data") and
        isinstance(entry["company_data"], dict) and isinstance(entry.get("source"), str)):
        stored_at = entry.get("cached_at")
        if _is_finite_number(stored_at) and 0 <= timestamp - stored_at < ttl_seconds:
            return entry
    return None


def _read_cache(path):
    try:
        return read_object(path)
    except (OSError, ValueError):
        return {}


def _save_to_cache(path, key, source, data, timestamp):
    validate_outside_git(path)
    with file_lock(path):
        cache = _read_cache(path)
        cache[key] = {"source": source, "cached_at": timestamp, "company_data": data}
        write_json(path, cache)


def _cache_result(path, key, source, data, timestamp, ttl):
    if data and ttl:
        try:
            _save_to_cache(path, key, source, data, timestamp)
        except (OSError, ValueError, TypeError):
            return ["企业查询结果有效，但写入本地缓存失败。"]
    return []


def clear_cache(company_name=None, *, home=None):
    """Clear cached company data and return the number of entries removed."""
    path = _cache_path(home)
    validate_outside_git(path)
    if not path.exists():
        return 0
    with file_lock(path):
        cache = _read_cache(path)
        if company_name is None:
            count = len(cache)
            cache.clear()
        else:
            count = int(cache.pop(company_name_key(company_name), None) is not None)
        if count or company_name is None:
            write_json(path, cache)
        return count


def _fallback_notice(exhausted, all_exhausted, source):
    notices = []
    if exhausted:
        providers = "、".join(PROVIDER_LABELS[name] for name in exhausted)
        notices.append(f"{providers}的当日积分或额度已用完。")
    if source == "web_search":
        if all_exhausted:
            return notices[0].rstrip("。") + "，因此切换为网络搜索。"
        notices.append("企业背调平台未返回可用结果，已切换为网络搜索。")
    elif source == "jd_only":
        notices.append("未检索到该公司公开工商信息，以下直接基于 JD 内容进行分析。")
    return "".join(notices)


def _result(identity, source, data, jd, exhausted, skipped, notice="", cached_source=None, today=None,
            mismatches=(), warnings=()):
    name = identity["normalized_name"]
    expected = name if _legal_name(name) else None
    verified = company_identity_match(data, expected) is True
    subject_mismatch = bool(mismatches) and not verified
    if mismatches:
        labels = {"cache": "本地缓存", "web_search": "网络搜索", **PROVIDER_LABELS}
        rejected = "、".join(labels[item] for item in mismatches)
        notice += f"{rejected}返回的主体与查询对象不符，已排除相关记录。"
        notice += "后续结果的主体已核对。" if verified else "工商主体待核实。"
    if source == "jd_only":
        notice += "工商信息未核验。"
    risk = assess_company_risk(
        data, jd, expected_company=expected, today=today, company_verified=verified,
        subject_mismatch=subject_mismatch,
    )
    return {
        **identity,
        "source": source,
        "from_cache": source == "cache",
        "cached_source": cached_source,
        "exhausted_providers": exhausted,
        "skipped_providers": list(skipped),
        "skipped_provider_reasons": skipped,
        "fallback_notice": notice,
        "mismatched_sources": list(mismatches),
        "subject_needs_verification": not risk["company_verified"],
        "warnings": list(warnings),
        "risk_assessment": risk,
        "company_data": data,
    }


def _query_provider(provider, name, expected, settings, fetcher, transport, timeout):
    try:
        if fetcher is None:
            result = fetch_company(provider, name, settings, transport=transport, timeout=timeout)
        else:
            result = fetcher(provider, name, settings)
    except HTTPError as error:
        with error:
            if error.code in (402, 429):
                raise QuotaExhausted() from None
            check_quota_body(error.read(MAX_RESPONSE).decode("utf-8", errors="replace"))
        raise
    check_quota(result)
    return _matching_payload(result, expected)


def lookup_company(company_name, jd_text="", *, candidates=None, skip_disambiguation=False,
                   web_search_result=None, web_search=None, fetcher=None, transport=None,
                   home=None, cache_ttl_days=DEFAULT_CACHE_TTL_DAYS, timeout=10, now=None):
    """Run the fallback chain. Fetcher takes (provider, name, settings); web_search takes name."""
    if not _is_finite_number(cache_ttl_days) or cache_ttl_days < 0:
        raise ValueError("缓存期限必须是非负有限数值")
    if not _is_finite_number(timeout) or timeout <= 0:
        raise ValueError("查询超时必须是正的有限数值")
    try:
        ttl = timedelta(days=cache_ttl_days).total_seconds()
    except OverflowError as error:
        raise ValueError("缓存期限超出支持范围") from error
    identity = disambiguate_company_name(company_name, candidates)
    if skip_disambiguation:
        identity["needs_disambiguation"] = False
    name = identity["normalized_name"]
    expected = name if _legal_name(name) else None
    today = config_manager._local_now(now).date()
    exhausted, skipped = [], {}
    if identity["needs_disambiguation"]:
        return _result(identity, "jd_only", None, jd_text, exhausted, skipped,
                       "请先确认企业工商登记全称，已暂缓查询背调平台。", today=today)

    cache_path = _cache_path(home)
    cache_key = company_name_key(name)
    timestamp = time.time() if now is None else now.timestamp()
    mismatches = []
    cached = _cached_company(cache_path, cache_key, timestamp, ttl)
    if cached:
        cached_data, mismatch = _matching_payload(cached["company_data"], expected)
        if mismatch:
            mismatches.append("cache")
        elif cached_data:
            return _result(identity, "cache", cached_data, jd_text, exhausted, skipped,
                           cached_source=cached["source"], today=today)

    loaded = config_manager.load_config(home)
    providers = loaded["providers"]
    breakers = loaded["circuit_breakers"]
    day = today.isoformat()
    warnings = []
    if any(not config_manager._active_on(record, day) for record in breakers.values()):
        try:
            config_manager.clear_expired_breakers(home=home, now=now)
        except OSError:
            warnings.append("未能清理已过期的额度熔断记录（本地配置不可写），本次查询已按当日日期自动忽略。")
    configured = []
    for provider in config_manager.PROVIDERS:
        settings = providers[provider]
        reason = config_manager.provider_skip_reason(provider, settings)
        if reason:
            skipped[provider] = reason
            continue
        configured.append(provider)
        if config_manager.is_circuit_open(provider, home=home, now=now):
            exhausted.append(provider)
            skipped[provider] = "circuit_open"
            continue
        try:
            data, mismatch = _query_provider(provider, name, expected, settings, fetcher, transport, timeout)
        except QuotaExhausted:
            try:
                config_manager.trip_circuit_breaker(provider, "当日积分或额度已用完", home=home, now=now)
            except OSError:
                warnings.append(f"{PROVIDER_LABELS[provider]}当日额度已用完，但未能保存本地熔断记录（本地配置不可写）。")
            exhausted.append(provider)
            continue
        except (OSError, HTTPException, ValueError, TypeError, AttributeError, ProviderError):
            skipped[provider] = "provider_error"
            continue
        if mismatch:
            mismatches.append(provider)
            skipped[provider] = "subject_mismatch"
            continue
        if data:
            if mismatches and company_identity_match(data, expected) is not True:
                skipped[provider] = "subject_unverified"
                continue
            all_warnings = warnings + _cache_result(cache_path, cache_key, provider, data, timestamp, ttl)
            return _result(identity, provider, data, jd_text, exhausted, skipped,
                           _fallback_notice(exhausted, False, provider), today=today,
                           mismatches=mismatches, warnings=all_warnings)
        skipped[provider] = "no_result"

    if web_search_result is None and web_search is not None:
        try:
            web_search_result = web_search(name)
        except (OSError, HTTPException, ValueError, ProviderError):
            web_search_result = None
    data, mismatch = _matching_payload(web_search_result, expected)
    if mismatch:
        mismatches.append("web_search")
    if mismatches and company_identity_match(data, expected) is not True:
        data = None
    source = "web_search" if data else "jd_only"
    all_exhausted = bool(configured) and set(configured) == set(exhausted)
    all_warnings = warnings + _cache_result(cache_path, cache_key, source, data, timestamp, ttl)
    return _result(identity, source, data, jd_text, exhausted, skipped,
                   _fallback_notice(exhausted, all_exhausted, source), today=today,
                   mismatches=mismatches, warnings=all_warnings)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    lookup = commands.add_parser("lookup")
    lookup.add_argument("--company", required=True)
    jd = lookup.add_mutually_exclusive_group()
    jd.add_argument("--jd-text", default="")
    jd.add_argument("--jd-file")
    lookup.add_argument("--candidate", action="append", dest="candidates")
    lookup.add_argument("--skip-disambiguation", action="store_true")
    lookup.add_argument("--web-search-result", metavar="JSON_FILE")
    lookup.add_argument("--cache-ttl-days", type=float, default=DEFAULT_CACHE_TTL_DAYS)
    clear = commands.add_parser("cache-clear")
    clear.add_argument("--company")
    args = parser.parse_args(argv)
    try:
        if args.command == "lookup":
            jd_text = Path(args.jd_file).expanduser().read_text(encoding="utf-8-sig") if args.jd_file else args.jd_text
            try:
                web_result = (parse_json(Path(args.web_search_result).expanduser().read_text(encoding="utf-8-sig"))
                              if args.web_search_result is not None else None)
            except FileNotFoundError:
                print_json({"error": f"--web-search-result 指定的文件不存在：{args.web_search_result}"})
                return 1
            result = lookup_company(args.company, jd_text, candidates=args.candidates,
                                    skip_disambiguation=args.skip_disambiguation,
                                    web_search_result=web_result, cache_ttl_days=args.cache_ttl_days)
        else:
            result = {"cleared": clear_cache(args.company)}
    except (OSError, ValueError, TypeError, OverflowError, RuntimeError):
        print_json({"error": "无法完成企业查询，请检查公司名称、数据文件和查询参数。"})
        return 1
    print_json(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
