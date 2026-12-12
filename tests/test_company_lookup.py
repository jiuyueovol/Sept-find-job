from contextlib import ExitStack
from datetime import date, datetime, timedelta
from email.message import Message
from http.client import BadStatusLine, IncompleteRead
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

from scripts import _mcp, company_lookup as lookup
from scripts import config_manager as config
from _fixtures import temporary_directory


ROOT = Path(__file__).resolve().parents[1]
COMPANY = "北京星辰网络科技有限公司"
OTHER = "上海星辰网络科技有限公司"
CREDIT_CODE = "91320594088140947F"
OTHER_CODE = "91330200730155630J"
DAY = datetime(2026, 5, 19, 23, 58)


class Response(io.BytesIO):
    def __init__(self, content=b"", *, status=200, headers=None):
        super().__init__(content)
        self.status = status
        self.headers = Message()
        for name, value in (headers or {}).items():
            self.headers[name] = value


def rpc_response(request_id, result):
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def company_tool(name="get_company_registration_info", parameter="searchKey"):
    return {"name": name, "inputSchema": {"type": "object", "required": [parameter],
                                         "properties": {parameter: {"type": "string"}}}}


class CompanyLookupTests(unittest.TestCase):
    def setUp(self):
        self.temp = temporary_directory(self)
        self.home = Path(self.temp) / "数据"

    def lookup(self, name=COMPANY, jd="", **options):
        options.setdefault("now", DAY)
        return lookup.lookup_company(name, jd, home=self.home, **options)

    def configure(self, *providers):
        for provider in providers:
            config.set_provider(provider, api_key=f"{provider}-key", home=self.home)

    def test_short_names_require_disambiguation_without_network(self):
        self.configure("qichacha")
        fetcher = Mock()
        web_search = Mock()
        for name in ("星辰科技", "A", "A公司", "公司", "有限责任公司", "无名集团", "名字很长但没有登记主体后缀"):
            with self.subTest(name=name):
                result = self.lookup(name, fetcher=fetcher, web_search=web_search)
                self.assertTrue(result["needs_disambiguation"])
                self.assertIn("工商登记全称", result["fallback_notice"])
        fetcher.assert_not_called()
        web_search.assert_not_called()
        with self.assertRaises(ValueError):
            self.lookup("　 ")

    def test_candidate_resolution_and_skip_override(self):
        fetcher = Mock(return_value={"industry": "软件"})
        self.configure("qichacha")
        ambiguous = lookup.disambiguate_company_name("星辰", [COMPANY, OTHER, "星辰"])
        self.assertTrue(ambiguous["needs_disambiguation"])
        self.assertEqual(ambiguous["candidates"], [COMPANY, OTHER])
        resolved = self.lookup("星辰", candidates=[COMPANY, COMPANY, "无关主体有限公司"], fetcher=fetcher)
        self.assertFalse(resolved["needs_disambiguation"])
        self.assertEqual(resolved["normalized_name"], COMPANY)
        self.assertEqual(fetcher.call_args.args[1], COMPANY)
        alias = lookup.disambiguate_company_name("ＸＸ", [{"company_name": COMPANY, "alias": "XX"}])
        self.assertEqual(alias["normalized_name"], COMPANY)
        self.assertFalse(self.lookup("星辰互动", skip_disambiguation=True, fetcher=fetcher)["needs_disambiguation"])
        self.assertEqual(fetcher.call_args.args[1], "星辰互动")
        for name in ("上海星辰事务所（特殊普通合伙）", "北京星辰集团股份有限公司上海分公司",
                     "Star Systems, Inc.", "91320594088140947F"):
            with self.subTest(name=name):
                self.assertFalse(lookup.disambiguate_company_name(name)["needs_disambiguation"])

    def test_order_cache_ttl_normalization_and_jd_reassessment(self):
        self.configure("qichacha", "tianyancha", "qixin")
        fetcher = Mock(side_effect=[None, {"企业名称": COMPANY, "主营业务": "数据服务"}])
        web = Mock()
        result = self.lookup(f" {COMPANY[:2]}　{COMPANY[2:]} ", fetcher=fetcher, web_search=web)
        self.assertEqual(result["source"], "tianyancha")
        self.assertFalse(result["from_cache"])
        self.assertEqual([call.args[0] for call in fetcher.call_args_list], ["qichacha", "tianyancha"])
        web.assert_not_called()
        fetcher.reset_mock(side_effect=True)
        fetcher.return_value = {"企业名称": COMPANY, "主营业务": "新数据"}
        cached = self.lookup(COMPANY, "面试后收取培训费", fetcher=fetcher,
                             now=DAY + timedelta(days=7, seconds=-1))
        self.assertEqual((cached["source"], cached["cached_source"]), ("cache", "tianyancha"))
        self.assertTrue(cached["from_cache"])
        self.assertTrue(cached["risk_assessment"]["should_skip_outreach"])
        fetcher.assert_not_called()
        fresh = self.lookup(fetcher=fetcher, now=DAY + timedelta(days=7))
        self.assertEqual(fresh["source"], "qichacha")
        self.assertEqual(lookup.clear_cache(OTHER, home=self.home), 0)
        self.assertEqual(lookup.clear_cache(COMPANY, home=self.home), 1)
        self.assertEqual(lookup.clear_cache(home=self.home), 0)

    def test_quota_messages_http_codes_persist_and_cleared_next_day(self):
        self.configure("qichacha", "tianyancha", "qixin")
        fetcher = Mock(side_effect=[
            HTTPError("https://example.invalid", 402, "", {}, None),
            HTTPError("https://example.invalid", 429, "", {}, None),
            {"result": {"content": [{"type": "text", "text": '{"message":"今日积分已耗尽"}'}]}},
        ])
        web = Mock(return_value={"name": COMPANY, "industry": "软件服务"})
        result = self.lookup(fetcher=fetcher, web_search=web, cache_ttl_days=0)
        self.assertEqual(result["source"], "web_search")
        self.assertEqual(result["exhausted_providers"], ["qichacha", "tianyancha", "qixin"])
        for word in ("企查查", "天眼查", "启信慧眼", "用完", "因此切换为网络搜索"):
            self.assertIn(word, result["fallback_notice"])
        web.assert_called_once_with(COMPANY)
        same_day = self.lookup(OTHER, fetcher=Mock(side_effect=AssertionError("已熔断")),
                               web_search_result=None)
        self.assertEqual(same_day["source"], "jd_only")
        self.assertEqual(same_day["skipped_providers"], ["qichacha", "tianyancha", "qixin"])
        self.assertEqual(same_day["exhausted_providers"], result["exhausted_providers"])
        self.assertIn("直接基于 JD", same_day["fallback_notice"])
        recovered = self.lookup(OTHER, fetcher=Mock(return_value={"name": OTHER}), now=DAY + timedelta(minutes=2))
        self.assertEqual(recovered["source"], "qichacha")
        self.assertEqual(config.load_config(self.home)["circuit_breakers"], {})

    def test_all_quota_keywords_and_mixed_failure_reasons(self):
        self.configure("qichacha", "tianyancha", "qixin")
        for word in ("quota", "QUOTA_EXCEEDED", "积分不足", "额度不足", "用尽", "耗尽",
                     "余额额度已经全部用完", "insufficient_credits", "insufficient API quota",
                     "insufficient credits", "limit exceeded"):
            with self.subTest(word=word):
                config.reset_breaker(home=self.home)
                fetcher = Mock(side_effect=[{"message": word}, URLError("offline"), {"isError": True}])
                result = self.lookup(fetcher=fetcher, web_search_result={"industry": "服务"}, cache_ttl_days=0)
                self.assertEqual(result["source"], "web_search")
                self.assertEqual(result["exhausted_providers"], ["qichacha"])
                self.assertIn("企查查", result["fallback_notice"])
                self.assertNotIn("天眼查", result["fallback_notice"])
                self.assertEqual(result["skipped_provider_reasons"],
                                 {"tianyancha": "provider_error", "qixin": "no_result"})

    def test_empty_disabled_and_ambiguous_provider_results_fall_through(self):
        self.configure("qichacha", "tianyancha", "qixin")
        config.set_provider("qichacha", enabled=False, home=self.home)
        fetcher = Mock(side_effect=[{"_empty": True, "_summary": "无结果"},
                                    {"data": [{"name": "甲方企业有限公司"}, {"name": "乙方企业有限公司"}]}])
        result = self.lookup(fetcher=fetcher, web_search_result={"found": False, "results": []})
        self.assertEqual(result["source"], "jd_only")
        self.assertIsNone(result["company_data"])
        self.assertEqual(result["skipped_provider_reasons"],
                         {"qichacha": "disabled", "tianyancha": "no_result", "qixin": "subject_mismatch"})
        self.assertFalse((self.home / "cache" / "companies.json").exists())

    def test_invalid_cache_file_is_rebuilt_from_verified_lookup(self):
        self.configure("qichacha")
        cache = self.home / "cache" / "companies.json"
        cache.parent.mkdir()
        cache.write_text("{broken", encoding="utf-8")
        recovered = self.lookup(fetcher=Mock(return_value={"name": COMPANY}))
        self.assertEqual(recovered["source"], "qichacha")
        self.assertEqual(self.lookup(fetcher=Mock(side_effect=AssertionError("缓存应命中")))["source"], "cache")

    def test_partial_response_with_positive_business_quota_is_not_a_quota_error(self):
        self.configure("qichacha")
        for value in (
            {"registered_name": COMPANY, "经营范围": "销售配额管理"},
            {"message": "Remaining quota: 0", "data": {"name": COMPANY}},
            {"message": "今日积分剩余 42，额度未耗尽", "data": {"name": COMPANY}},
            {"content": [{"type": "text", "text": json.dumps({
                "message": "Request succeeded; remaining quota 429", "companyName": COMPANY
            })}]},
        ):
            with self.subTest(value=value):
                result = self.lookup(fetcher=Mock(return_value=value), cache_ttl_days=0)
                self.assertEqual(result["source"], "qichacha")
                self.assertFalse(config.is_circuit_open("qichacha", home=self.home, now=DAY))

    def test_precise_result_preferred_and_mismatch_is_flagged_without_caching(self):
        self.configure("qichacha")
        exact = self.lookup(fetcher=Mock(return_value={"results": [{"name": OTHER}, {"name": COMPANY}]}),
                            cache_ttl_days=0)
        self.assertEqual(exact["company_data"]["name"], COMPANY)
        mismatch = self.lookup(fetcher=Mock(return_value={"name": OTHER, "dishonest": True,
                                                         "industry": "错误公司的行业"}))
        self.assertEqual(mismatch["source"], "jd_only")
        self.assertIsNone(mismatch["company_data"])
        self.assertEqual(mismatch["mismatched_sources"], ["qichacha"])
        self.assertEqual(mismatch["skipped_provider_reasons"]["qichacha"], "subject_mismatch")
        self.assertTrue(mismatch["subject_needs_verification"])
        self.assertIn("主体待核实", mismatch["fallback_notice"])
        self.assertEqual(mismatch["risk_assessment"]["level"], "medium")
        self.assertFalse(mismatch["risk_assessment"]["should_skip_outreach"])
        self.assertFalse(mismatch["risk_assessment"]["company_verified"])
        self.assertEqual(mismatch["risk_assessment"]["highlights"], {})
        self.assertFalse((self.home / "cache" / "companies.json").exists())

    def test_mismatched_name_falls_through_to_verified_provider_without_foreign_risk(self):
        self.configure("qichacha", "tianyancha", "qixin")
        fetcher = Mock(side_effect=[
            {"name": COMPANY, "工商信息": {"企业名称": OTHER}, "registration_status": "已吊销"},
            {"wage_arrears": True},
            {"registration": {"name": COMPANY, "status": "active"}, "industry": "软件"},
        ])
        result = self.lookup(fetcher=fetcher)
        self.assertEqual(result["source"], "qixin")
        self.assertEqual(result["mismatched_sources"], ["qichacha"])
        self.assertEqual(result["skipped_provider_reasons"]["tianyancha"], "subject_unverified")
        self.assertFalse(result["subject_needs_verification"])
        self.assertTrue(result["risk_assessment"]["company_verified"])
        self.assertEqual(result["risk_assessment"]["level"], "normal")
        self.assertEqual(result["risk_assessment"]["reasons"], [])
        stored = (self.home / "cache" / "companies.json").read_text(encoding="utf-8")
        self.assertNotIn(OTHER, stored)
        self.assertNotIn("wage_arrears", stored)
        self.assertIn("软件", stored)

    def test_uscc_match_checks_legacy_cache_provider_and_web_result(self):
        self.configure("qichacha", "tianyancha")
        cache = self.home / "cache" / "companies.json"
        cache.parent.mkdir()
        cache.write_text(json.dumps({
            CREDIT_CODE.casefold(): {"source": "qixin", "cached_at": DAY.timestamp(),
                                     "company_data": {"creditCode": OTHER_CODE, "dishonest": True}},
        }), encoding="utf-8")
        fetcher = Mock(side_effect=[
            {"name": OTHER, "统一社会信用代码": OTHER_CODE, "wage_arrears": True},
            {"items": [{"creditCode": OTHER_CODE, "name": OTHER},
                       {"uscc": CREDIT_CODE.lower(), "name": COMPANY, "industry": "软件"}]},
        ])
        result = self.lookup(CREDIT_CODE.lower(), fetcher=fetcher)
        self.assertEqual(result["normalized_name"], CREDIT_CODE)
        self.assertEqual(result["source"], "tianyancha")
        self.assertEqual(result["mismatched_sources"], ["cache", "qichacha"])
        self.assertEqual(result["company_data"]["name"], COMPANY)
        self.assertEqual(result["risk_assessment"]["level"], "normal")
        self.assertTrue(result["risk_assessment"]["company_verified"])
        self.assertNotIn(OTHER_CODE, cache.read_text(encoding="utf-8"))
        self.assertEqual(self.lookup(CREDIT_CODE, fetcher=Mock())["source"], "cache")

        lookup.clear_cache(home=self.home)
        web_mismatch = self.lookup(CREDIT_CODE, fetcher=Mock(return_value=None),
                                   web_search_result={"creditCode": OTHER_CODE, "dishonest": True})
        self.assertEqual(web_mismatch["mismatched_sources"], ["web_search"])
        self.assertEqual(web_mismatch["source"], "jd_only")
        self.assertIsNone(web_mismatch["company_data"])
        self.assertIn("主体待核实", web_mismatch["fallback_notice"])
        self.assertFalse(web_mismatch["risk_assessment"]["should_skip_outreach"])
        self.assertEqual(json.loads(cache.read_text(encoding="utf-8")), {})

    def test_english_legal_name_preserves_word_spaces_upstream_and_matches_punctuation(self):
        self.configure("qichacha")
        fetcher = Mock(return_value={"registered_name": "Star Systems Inc", "status": "active"})
        result = self.lookup("  Star\tSystems,　Inc. ", fetcher=fetcher)
        self.assertEqual(fetcher.call_args.args[1], "Star Systems, Inc.")
        self.assertEqual(result["normalized_name"], "Star Systems, Inc.")
        self.assertTrue(result["risk_assessment"]["company_verified"])
        self.assertEqual(self.lookup("Star Systems Inc", fetcher=Mock())["source"], "cache")

    def test_jd_only_unverified_is_distinct_from_verified_normal_and_can_still_detect_jd_risk(self):
        empty = self.lookup()
        self.assertEqual(empty["source"], "jd_only")
        self.assertEqual(empty["risk_assessment"]["level"], "unverified")
        self.assertFalse(empty["risk_assessment"]["company_verified"])
        self.assertIn("工商信息未核验", empty["fallback_notice"])
        self.assertTrue(self.lookup(jd="入职需要培训贷")["risk_assessment"]["should_skip_outreach"])
        found = self.lookup(web_search_result={"name": COMPANY, "status": "在业"})
        self.assertEqual(found["risk_assessment"]["level"], "normal")
        self.assertTrue(found["risk_assessment"]["company_verified"])

    def test_cache_write_errors_return_success_and_warning_for_provider_and_web(self):
        self.configure("qichacha")
        for via_provider in (True, False):
            with self.subTest(via_provider=via_provider):
                payload = {"name": COMPANY, "industry": "软件"}
                with patch.object(lookup, "_save_to_cache", side_effect=PermissionError("permission denied")):
                    result = self.lookup(fetcher=Mock(return_value=payload if via_provider else None),
                                         web_search_result=None if via_provider else payload)
                self.assertEqual(result["source"], "qichacha" if via_provider else "web_search")
                self.assertEqual(result["company_data"], payload)
                self.assertTrue(result["risk_assessment"]["company_verified"])
                self.assertIn("写入本地缓存失败", result["warnings"][0])

    def test_read_only_home_ignores_expired_breaker_and_preserves_fallback_on_quota(self):
        self.configure("qichacha", "tianyancha")
        yesterday = DAY - timedelta(days=1)
        config.trip_circuit_breaker("qichacha", "昨日额度耗尽", home=self.home, now=yesterday)
        with (patch.object(config, "file_lock", side_effect=PermissionError("read-only")),
              patch.object(lookup, "file_lock", side_effect=PermissionError("read-only"))):
            # 1) Expired breaker on read-only home warns but still queries qichacha and returns data.
            payload = {"name": COMPANY, "industry": "软件"}
            result = self.lookup(fetcher=Mock(return_value=payload))
            self.assertEqual(result["source"], "qichacha")
            self.assertEqual(result["company_data"], payload)
            self.assertTrue(any("过期" in w for w in result["warnings"]))
            self.assertTrue(any("写入本地缓存失败" in w for w in result["warnings"]))
            # 2) Quota exhaustion on read-only home warns but still falls back to tianyancha.
            fallback_fetcher = Mock(side_effect=[{"message": "今日额度已用完"}, payload])
            fallback = self.lookup(fetcher=fallback_fetcher)
            self.assertEqual(fallback["source"], "tianyancha")
            self.assertEqual(fallback["exhausted_providers"], ["qichacha"])
            self.assertTrue(any("未能保存本地熔断记录" in w for w in fallback["warnings"]))
        # 3) No expired breakers on read-only home does not attempt config lock or warn on clear.
        config.reset_breaker(home=self.home)
        with (patch.object(config, "file_lock", side_effect=PermissionError("read-only")),
              patch.object(lookup, "file_lock", side_effect=PermissionError("read-only"))):
            clean = self.lookup(fetcher=Mock(return_value=payload), cache_ttl_days=0)
            self.assertEqual(clean["source"], "qichacha")
            self.assertEqual(clean["warnings"], [])

    def test_protocol_errors_in_transport_response_and_fetcher_fall_through(self):
        self.configure("qichacha", "tianyancha")
        class BrokenResponse(Response):
            def read(self, *args):
                raise IncompleteRead(b"partial")

        for transport in (Mock(side_effect=BadStatusLine("bad")), Mock(return_value=BrokenResponse())):
            with self.subTest(transport=transport):
                result = self.lookup(transport=transport, web_search_result={"name": COMPANY}, cache_ttl_days=0)
                self.assertEqual(result["source"], "web_search")
                self.assertEqual(result["skipped_provider_reasons"]["qichacha"], "provider_error")
                self.assertEqual(result["skipped_provider_reasons"]["tianyancha"], "provider_error")
                self.assertEqual(result["exhausted_providers"], [])
        fetcher = Mock(side_effect=[BadStatusLine("bad"), {"name": COMPANY}])
        self.assertEqual(self.lookup(fetcher=fetcher)["source"], "tianyancha")

    def test_cli_host_search_json_and_cache_clear(self):
        web = Path(self.temp) / "网络搜索.json"
        web.write_text(json.dumps({"name": COMPANY, "融资": "A 轮"}, ensure_ascii=False), encoding="utf-8")
        env = {**os.environ, "SEPT_FIND_JOB_HOME": str(self.home)}
        script = str(ROOT / "scripts/company_lookup.py")
        proc = subprocess.run([sys.executable, script, "lookup", "--company", COMPANY,
                               "--web-search-result", str(web)], env=env, cwd=self.temp,
                              capture_output=True, check=True, timeout=15)
        result = json.loads(proc.stdout.decode("utf-8"))
        self.assertEqual(result["source"], "web_search")
        self.assertEqual(result["risk_assessment"]["highlights"]["financing"], "A 轮")
        clear = subprocess.run([sys.executable, script, "cache-clear"], env=env, cwd=self.temp,
                               capture_output=True, check=True, timeout=15)
        self.assertEqual(json.loads(clear.stdout), {"cleared": 1})

    def test_cli_reports_missing_explicit_web_search_result(self):
        missing = Path(self.temp) / "未提供的搜索结果.json"
        process = subprocess.run(
            [sys.executable, str(ROOT / "scripts/company_lookup.py"), "lookup",
             "--company", COMPANY, "--web-search-result", str(missing)],
            env={**os.environ, "SEPT_FIND_JOB_HOME": str(self.home)}, cwd=self.temp,
            capture_output=True, timeout=15,
        )
        self.assertEqual(process.returncode, 1)
        message = json.loads(process.stdout.decode("utf-8"))["error"]
        self.assertIn("--web-search-result", message)
        self.assertIn("文件不存在", message)
        self.assertIn(missing.name, message)
        self.assertFalse(self.home.exists())

    def test_cli_jd_file_expands_home_directory(self):
        root = Path(self.temp)
        jd = root / "岗位.txt"
        jd.write_text("面试后收取培训费", encoding="utf-8-sig")
        env = {**os.environ, "SEPT_FIND_JOB_HOME": str(self.home), "HOME": str(root),
               "USERPROFILE": str(root)}
        result = subprocess.run([sys.executable, str(ROOT / "scripts/company_lookup.py"), "lookup",
                                 "--company", COMPANY, "--jd-file", f"~/{jd.name}"],
                                env=env, cwd=root, capture_output=True, check=True, timeout=15)
        self.assertTrue(json.loads(result.stdout)["risk_assessment"]["should_skip_outreach"])

    def test_cache_mutations_refuse_checkout_before_creating_lock(self):
        (Path(self.temp) / ".git").write_text("gitdir: elsewhere", encoding="utf-8")
        path = self.home / "cache" / "companies.json"
        key = lookup.company_name_key(COMPANY)
        with self.assertRaisesRegex(ValueError, "Git"):
            lookup._save_to_cache(path, key, "qixin", {"name": COMPANY}, DAY.timestamp())
        self.assertFalse(self.home.exists())
        path.parent.mkdir(parents=True)
        original = json.dumps({key: {"source": "qixin", "company_data": {"name": COMPANY}}})
        path.write_text(original, encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Git"):
            lookup.clear_cache(home=self.home)
        self.assertEqual(path.read_text(encoding="utf-8"), original)
        self.assertFalse(path.with_suffix(".json.lock").exists())

    def test_cache_timestamp_must_be_finite_and_not_boolean(self):
        path = self.home / "companies.json"
        path.parent.mkdir()
        for cached_at in (True, False, float("nan"), float("inf"), float("-inf"), 10**400, "1", 1):
            with self.subTest(cached_at=cached_at):
                entry = {"source": "qixin", "company_data": {"name": COMPANY}, "cached_at": cached_at}
                path.write_text(json.dumps({"company": entry}), encoding="utf-8")
                result = lookup._cached_company(path, "company", 2, 60)
                self.assertEqual(result, entry if type(cached_at) is int and cached_at == 1 else None)

    def test_lookup_rejects_nonfinite_or_boolean_limits(self):
        for field in ("cache_ttl_days", "timeout"):
            for value in (True, False, float("nan"), float("inf"), float("-inf"), -1, "1", 10**400):
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    self.lookup(**{field: value})
        for fields in ({"timeout": 0}, {"cache_ttl_days": 10**20}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.lookup(**fields)
        self.assertFalse(self.home.exists())

    def test_matching_payload_depth_limit_and_provider_fallback(self):
        leaf = {"name": COMPANY}
        value = leaf
        for _ in range(32):
            value = {"result": value}
        self.assertEqual(lookup._matching_payload(value, COMPANY), (leaf, False))
        self.assertEqual(lookup._matching_payload({"result": value}, COMPANY), (None, False))
        brackets = sys.getrecursionlimit() + 10
        self.assertEqual(lookup._matching_payload("[" * brackets + "]" * brackets, COMPANY), (None, False))
        cycle = []
        cycle.append(cycle)
        self.configure("qichacha", "qixin")
        fetcher = Mock(side_effect=[cycle, leaf])
        result = self.lookup(fetcher=fetcher)
        self.assertEqual(result["source"], "qixin")
        self.assertEqual(result["company_data"], leaf)

    def test_streamable_mcp_auth_schema_pagination_session_and_content(self):
        endpoint = "https://example.invalid/custom/mcp?token=url-auth"
        config.set_provider("qichacha", api_key="header-auth", endpoint=endpoint,
                            header_name="X-API-Key", extra_headers={"X-Account": "test"},
                            home=self.home)
        requests = []

        def transport(request, *, timeout):
            self.assertEqual(timeout, 3)
            self.assertEqual(request.full_url, endpoint)
            headers = {key.casefold(): value for key, value in request.header_items()}
            self.assertEqual(headers["x-api-key"], "header-auth")
            self.assertEqual(headers["x-account"], "test")
            rpc = json.loads(request.data)
            method = rpc["method"]
            requests.append(method)
            if method == "initialize":
                result = rpc_response(rpc["id"], {"protocolVersion": "2025-06-18"})
                return Response(json.dumps(result).encode(), headers={"Mcp-Session-Id": "session"})
            self.assertEqual(headers["mcp-session-id"], "session")
            self.assertEqual(headers["mcp-protocol-version"], "2025-06-18")
            if method == "notifications/initialized":
                self.assertNotIn("id", rpc)
                return Response(status=202)
            if method == "tools/list":
                if not rpc["params"]:
                    value = {"tools": [], "nextCursor": "next"}
                else:
                    self.assertEqual(rpc["params"]["cursor"], "next")
                    value = {"tools": [company_tool()]}
                return Response(json.dumps(rpc_response(rpc["id"], value)).encode())
            self.assertEqual(rpc["params"], {"name": "get_company_registration_info",
                                             "arguments": {"searchKey": COMPANY}})
            result = rpc_response(rpc["id"], {"structuredContent": {"企业名称": COMPANY, "登记状态": "在业"}})
            event = f"event: message\ndata: {json.dumps(result)}\n\n"
            return Response(event.encode(), headers={"Content-Type": "text/event-stream"})

        result = self.lookup(transport=transport, timeout=3)
        self.assertEqual(result["source"], "qichacha")
        self.assertEqual(result["company_data"]["企业名称"], COMPANY)
        self.assertEqual(requests, ["initialize", "notifications/initialized", "tools/list", "tools/list", "tools/call"])

    def test_legacy_sse_and_authenticated_url(self):
        endpoint = "https://mcp.invalid/sse?token=embedded"
        config.set_provider("qixin", endpoint=endpoint, home=self.home)
        values = [
            rpc_response(1, {"protocolVersion": "2024-11-05"}),
            rpc_response(2, {"tools": [company_tool("enterprise_info", "company_name")]}),
            rpc_response(3, {"content": [{"type": "text", "text": json.dumps({"name": COMPANY})}]}),
        ]
        events = "event: endpoint\ndata: /messages?session=one\n\n"
        events += "".join(f"data: {json.dumps(value)}\n\n" for value in values)

        def transport(request, *, timeout):
            if request.get_method() == "GET":
                self.assertEqual(request.full_url, endpoint)
                return Response(events.encode(), headers={"Content-Type": "text/event-stream"})
            self.assertEqual(request.full_url, "https://mcp.invalid/messages?session=one")
            self.assertNotIn("Authorization", request.headers)
            return Response(status=202)

        self.assertEqual(self.lookup(transport=transport)["source"], "qixin")

    def test_http_adapter_detects_quota_in_error_body(self):
        config.set_provider("tianyancha", api_key="key", home=self.home)

        def transport(request, *, timeout):
            self.assertEqual(request.full_url, "https://mcp.tianyancha.com/mcp")
            self.assertEqual(request.get_header("Authorization"), "Bearer key")
            return Response("额度耗尽".encode(), status=403)

        result = self.lookup(transport=transport)
        self.assertEqual(result["exhausted_providers"], ["tianyancha"])
        self.assertEqual(result["source"], "jd_only")

    def test_qichacha_key_only_uses_company_mcp_without_quota_on_unauthorized(self):
        self.configure("qichacha")
        transport = Mock(return_value=Response(status=401))
        result = self.lookup(transport=transport)
        request = transport.call_args.args[0]
        self.assertEqual(request.full_url, "https://agent.qcc.com/mcp/company/stream")
        self.assertEqual(request.get_header("Authorization"), "Bearer qichacha-key")
        self.assertEqual(result["exhausted_providers"], [])
        self.assertEqual(result["skipped_provider_reasons"]["qichacha"], "provider_error")

    def test_qixin_key_only_uses_default_http_endpoint(self):
        self.configure("qixin")
        transport = Mock(return_value=Response(status=429))
        result = self.lookup(transport=transport)
        request = transport.call_args.args[0]
        self.assertEqual(request.full_url, "https://mcp.qixin.com/mcp")
        self.assertEqual(request.get_header("Authorization"), "Bearer qixin-key")
        self.assertEqual(result["exhausted_providers"], ["qixin"])


class McpSafetyTests(unittest.TestCase):
    def test_rpc_validates_session_id_before_reusing_it(self):
        for session in (False, 0, 42, None, b"session", "bad\r\nheader", "nonascii-会话", "session-123"):
            with self.subTest(session=session):
                response = Response(json.dumps(rpc_response(1, {"ok": True})).encode())
                response.headers = {"Mcp-Session-Id": session}
                client = _mcp._Client("https://example.invalid/mcp", {}, Mock(return_value=response), 1)
                if session == "session-123":
                    self.assertEqual(client.rpc("tools/list"), {"ok": True})
                    self.assertEqual(client.headers["mcp-session-id"], session)
                else:
                    with self.assertRaises(_mcp.ProviderError):
                        client.rpc("tools/list")
                    self.assertNotIn("mcp-session-id", client.headers)

    def test_initialize_validates_protocol_version_before_notification(self):
        for version in (False, 0, 123, [], {}, "bad\r\nheader", "非ASCII", None, "", "2025-03-26"):
            with self.subTest(version=version), ExitStack() as stack:
                result = {"protocolVersion": version}
                response = Response(json.dumps(rpc_response(1, result)).encode())
                transport = Mock(side_effect=[response, Response()])
                client = _mcp._Client("https://example.invalid/mcp", {}, transport, 1)
                if version in (None, "", "2025-03-26"):
                    client.initialize(stack)
                    self.assertEqual(transport.call_count, 2)
                    notification = transport.call_args.args[0]
                    self.assertEqual(notification.get_header("Mcp-protocol-version"), version or _mcp.PROTOCOL)
                else:
                    with self.assertRaises(_mcp.ProviderError):
                        client.initialize(stack)
                    self.assertEqual(transport.call_count, 1)

    def test_sse_normalizes_origin_and_removes_fragment(self):
        for endpoint, target, expected in (
            ("https://example.invalid/sse", "https://EXAMPLE.invalid:443/messages?session=1#fragment",
             "https://EXAMPLE.invalid:443/messages?session=1"),
            ("http://localhost:80/sse", "http://LOCALHOST/messages#fragment", "http://LOCALHOST/messages"),
            ("https://example.invalid:9443/sse", "/messages?session=1#fragment",
             "https://example.invalid:9443/messages?session=1"),
        ):
            with self.subTest(target=target), ExitStack() as stack:
                event = f"event: endpoint\ndata: {target}\n\n".encode()
                client = _mcp._Client(endpoint, {}, Mock(return_value=Response(event)), 1)
                client.connect_sse(stack)
                self.assertEqual(client.messages_url, expected)

    def test_sse_rejects_invalid_cross_origin_or_credentialed_targets(self):
        endpoint = "https://localhost/sse"
        for target in ("https://[broken", "https://localhost:invalid/messages", "https://other.invalid/messages",
                       "https://localhost:444/messages", "http://localhost/messages", "file:///messages",
                       "https://@localhost/messages", "https://user@localhost/messages",
                       "https://:pass@localhost/messages"):
            with self.subTest(target=target), ExitStack() as stack:
                event = f"event: endpoint\ndata: {target}\n\n".encode()
                transport = Mock(return_value=Response(event))
                client = _mcp._Client(endpoint, {}, transport, 1)
                with self.assertRaises(_mcp.ProviderError):
                    client.connect_sse(stack)
                self.assertEqual(client.messages_url, endpoint)
                self.assertEqual(transport.call_count, 1)

    def test_sse_replaces_invalid_utf8_and_keeps_reading_events(self):
        response = Response(b"data: broken \xff\r\n\r\nevent: endpoint\r\ndata: /messages\r\n\r\n")
        self.assertEqual(list(_mcp._sse_events(response, 1)),
                         [("message", "broken \ufffd"), ("endpoint", "/messages")])

    def test_quota_walk_caps_depth_in_lists_dicts_and_embedded_json(self):
        value = {"error": "quota exhausted"}
        for _ in range(31):
            value = {"result": value}
        with self.assertRaises(_mcp.QuotaExhausted):
            _mcp.check_quota(value)
        _mcp.check_quota([value])
        _mcp.check_quota({"content": [{"type": "text", "text": json.dumps(value)}]})
        cycle = {"result": []}
        cycle["result"].append(cycle)
        _mcp.check_quota(cycle)
        brackets = sys.getrecursionlimit() + 10
        body = "[" * brackets + "]" * brackets
        _mcp.check_quota_body(body)
        transport = Mock(return_value=Response(body.encode()))
        client = _mcp._Client("https://example.invalid/mcp", {}, transport, 1)
        with self.assertRaises(_mcp.ProviderError):
            client.rpc("tools/list")

    def test_malformed_tool_schemas_fall_through_to_next_company_tool(self):
        valid = company_tool("company_info", "companyName")
        valid["inputSchema"]["properties"]["format"] = {"default": "summary"}
        valid["inputSchema"]["required"].append("format")
        properties = {"searchKey": {"type": "string"}}
        for schema in (None, [], {"properties": None}, {"properties": []}, {"properties": properties, "required": None},
                       {"properties": properties, "required": {}}, {"properties": properties, "required": [[]]},
                       {"properties": {"searchKey": None}, "required": ["searchKey"]},
                       {"properties": {**properties, "format": []}, "required": ["searchKey", "format"]}):
            with self.subTest(schema=schema):
                malformed = {"name": "get_company_registration_info", "inputSchema": schema}
                self.assertEqual(_mcp._select_tool([malformed, valid], COMPANY),
                                 {"name": "company_info", "arguments": {"companyName": COMPANY, "format": "summary"}})


class CompanyRiskTests(unittest.TestCase):
    def test_risk_assessment_handles_non_dict_company_and_non_string_jd(self):
        for company in (None, False, "invalid", ["company"]):
            with self.subTest(company=company):
                result = lookup.assess_company_risk(company, {"jd": "面试后收取培训费"}, expected_company=COMPANY)
                self.assertEqual(result["level"], "unverified")
                self.assertEqual(result["reasons"], [])

    def test_risk_walks_cap_depth_and_handle_cycles(self):
        data = {"name": COMPANY, "abnormal": True}
        flag = True
        for _ in range(32):
            data = {"company": data}
            flag = {"count": flag}
        self.assertTrue(lookup.company_identity_match(data, COMPANY))
        self.assertEqual(lookup.assess_company_risk(data)["level"], "high")
        self.assertEqual(lookup.assess_company_risk({"abnormal": flag})["level"], "high")
        too_deep = {"company": data}
        self.assertIsNone(lookup.company_identity_match(too_deep, COMPANY))
        deep_result = lookup.assess_company_risk(too_deep, expected_company=COMPANY)
        self.assertEqual(deep_result["level"], "medium")
        self.assertFalse(deep_result["company_verified"])
        deep_flag_result = lookup.assess_company_risk({"abnormal": {"count": flag}})
        self.assertEqual(deep_flag_result["level"], "medium")
        self.assertFalse(deep_flag_result["company_verified"])
        cycle = {"name": COMPANY}
        cycle["company"] = cycle
        cyclic_flag = {}
        cyclic_flag["count"] = cyclic_flag
        cycle["abnormal"] = cyclic_flag
        cycle_result = lookup.assess_company_risk(cycle, expected_company=COMPANY)
        self.assertEqual(cycle_result["level"], "medium")
        self.assertFalse(cycle_result["company_verified"])

    def test_negative_and_unicode_status_codes_and_nonfinite_json_constants(self):
        for bad_code in (-1, "-400", -400.0, "9" * 5000):
            with self.subTest(bad_code=str(bad_code)[:20]):
                self.assertEqual(lookup._matching_payload({"code": bad_code, "name": COMPANY, "industry": "软件"}, COMPANY),
                                 (None, False))
        unicode_code = lookup._matching_payload({"code": "²", "name": COMPANY, "industry": "软件"}, COMPANY)
        self.assertEqual(unicode_code[0]["name"], COMPANY)
        # Malformed or non-finite JSON strings must not be turned into valid summary records.
        self.assertEqual(lookup._matching_payload('{"score": 1e400}', COMPANY), (None, False))
        self.assertEqual(lookup._matching_payload('{"score": NaN}', COMPANY), (None, False))
        # Deep structuredContent truncation must not fall back to outer envelope as normal.
        nested = [COMPANY]
        for _ in range(35):
            nested = [nested]
        self.assertEqual(lookup._matching_payload({"name": COMPANY, "structuredContent": nested}, COMPANY),
                         (None, False))
        for body in (b'{"jsonrpc":"2.0","id":1,"result":{"score":NaN}}',
                     b'{"jsonrpc":"2.0","id":1,"result":{"score":1e400}}'):
            transport = Mock(return_value=Response(body))
            client = _mcp._Client("https://example.invalid/mcp", {}, transport, 1)
            with self.assertRaises(_mcp.ProviderError):
                client.rpc("tools/list")
        # Long whitespace before negation does not drop negation or trigger quadratic backtracking.
        self.assertFalse(_mcp._quota_in_message("not" + " " * 100 + "quota exhausted"))
        self.assertEqual(lookup.assess_company_risk({"registration_status": "not" + " " * 100 + "revoked"})["level"], "normal")
        self.assertEqual(lookup.assess_company_risk({}, "培训费" + " " * 4000 + "全免")["level"], "unverified")

    def test_negative_english_status_does_not_trigger_but_affirmative_status_does(self):
        for status in ("not revoked", "has not been revoked", "not cancelled",
                       "never dissolved", "non-abnormal", "not currently abnormal",
                       "isn't revoked", "not dissolved or revoked", "Revoked: no"):
            with self.subTest(status=status):
                result = lookup.assess_company_risk({"registration_status": status, "revoked": "not revoked"})
                self.assertEqual(result["level"], "normal")
                self.assertFalse(result["should_skip_outreach"])
        for status in ("revoked", "not cancelled; revoked", "abnormal", "dissolved"):
            with self.subTest(status=status):
                self.assertEqual(lookup.assess_company_risk({"registration_status": status})["level"], "high")

    def test_standalone_risk_does_not_use_wrong_subject_records(self):
        result = lookup.assess_company_risk({"name": OTHER, "dishonest": True, "main_business": "错误信息"},
                                            expected_company=COMPANY)
        self.assertEqual(result["level"], "medium")
        self.assertFalse(result["should_skip_outreach"])
        self.assertFalse(result["company_verified"])
        self.assertEqual(result["highlights"], {})

    def test_high_risk_evidence_and_precedence(self):
        cases = [
            ({"is_dishonest": True}, ""),
            ({"经营异常记录": [{"日期": "2026-04-01"}]}, ""),
            ({"登记状态": "吊销，未注销"}, ""),
            ({"status": "注销"}, ""),
            ({"labor_arbitration_count": "5件"}, ""),
            ({"欠薪记录": [{"来源": "公告"}]}, ""),
            ({}, "入职需缴纳培训费"),
            ({}, "培训费需自理"),
            ({}, "提供培训贷"),
            ({}, "工作内容为招转培"),
        ]
        for company, jd in cases:
            with self.subTest(company=company, jd=jd):
                result = lookup.assess_company_risk({**company, "参保人数": 1}, jd)
                self.assertEqual(result["level"], "high")
                self.assertTrue(result["should_skip_outreach"])
                self.assertEqual(len(result["reasons"]), 2)

    def test_medium_threshold_and_warning(self):
        for company, jd in [
            ({"参保人数": "5人"}, ""),
            ({"参保人数": 0}, ""),
            ({"成立日期": "2025年05月20日", "人员规模": "1-10人"}, ""),
            ({}, "需驻场交付"),
            ({}, "无锡驻场，不定期驻场支持"),
            ({}, "该岗位为外包"),
            ({"招聘主体": COMPANY, "企业名称": OTHER}, ""),
        ]:
            with self.subTest(company=company, jd=jd):
                result = lookup.assess_company_risk(company, jd, today=date(2026, 5, 19))
                self.assertEqual(result["level"], "medium")
                self.assertFalse(result["should_skip_outreach"])
                self.assertTrue(result["top_warning"].startswith("⚠️ 风险核实预警"))

    def test_normal_highlights_and_negated_or_out_of_threshold_evidence(self):
        result = lookup.assess_company_risk(
            {"成立日期": "2025-05-19", "参保人数": 6, "劳动仲裁": 4, "经营异常": "未发现",
             "失信记录": {"total": 0}, "欠薪记录": {"records": []}, "登记状态": "未注销", "人员规模": "1-10人",
             "主营业务": "制造", "行业": "汽车", "融资轮次": "A 轮"},
            "非外包岗位，不收取培训费。免费技能培训。", today=date(2026, 5, 19),
        )
        self.assertEqual(result["level"], "normal")
        self.assertFalse(result["should_skip_outreach"])
        self.assertEqual(result["top_warning"], "")
        self.assertEqual(result["highlights"], {"main_business": "制造", "industry": "汽车",
                                                "financing": "A 轮", "scale": "1-10人"})


if __name__ == "__main__":
    unittest.main()
