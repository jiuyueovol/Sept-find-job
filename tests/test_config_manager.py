import json
import os
from datetime import datetime
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from scripts import _storage, config_manager as config
from scripts._storage import data_home
from _fixtures import temporary_directory


ROOT = Path(__file__).resolve().parents[1]


class ConfigManagerTests(unittest.TestCase):
    def setUp(self):
        self.temp = temporary_directory(self)
        self.home = Path(self.temp) / "用户数据"
        environment = patch.dict(os.environ, {"SEPT_FIND_JOB_HOME": str(self.home)})
        environment.start()
        self.addCleanup(environment.stop)

    def cli(self, *args, code=0):
        proc = subprocess.run([sys.executable, str(ROOT / "scripts/config_manager.py"), *args],
                              cwd=self.temp, capture_output=True, timeout=15)
        self.assertEqual(proc.returncode, code, proc.stderr.decode("utf-8", errors="replace"))
        return json.loads(proc.stdout.decode("utf-8"))

    def test_home_defaults_and_environment_override(self):
        self.assertEqual(data_home(), self.home.resolve())
        with patch.dict(os.environ, {"SEPT_FIND_JOB_HOME": ""}):
            self.assertEqual(data_home(), (Path.home() / ".job-skills").resolve())
        self.assertEqual(config.load_config()["providers"]["qichacha"]["endpoint"], "https://agent.qcc.com")
        self.assertEqual(config.load_config()["providers"]["tianyancha"]["endpoint"], "https://ai.tianyancha.com")
        self.assertEqual(config.load_config()["providers"]["qixin"]["endpoint"], "https://mcp.qixin.com/mcp")
        self.assertFalse(self.home.exists())

    def test_key_only_endpoint_only_custom_headers_and_enable_toggle(self):
        config.set_provider("qichacha", api_key="first-secret")
        config.set_provider("tianyancha", endpoint="https://example.invalid/mcp?token=second-secret")
        config.set_provider("qixin", api_key="third-secret", header_name="X-API-Key",
                            extra_headers={"X-Account": "fourth-secret"})
        settings = config.load_config()["providers"]
        self.assertTrue(all(config.provider_is_configured(name, value) for name, value in settings.items()))
        self.assertEqual(settings["qixin"]["header_name"], "X-API-Key")
        self.assertEqual(settings["qixin"]["extra_headers"], {"X-Account": "fourth-secret"})
        config.set_provider("qixin", enabled=False)
        self.assertFalse(config.status()["providers"]["qixin"]["configured"])
        self.assertEqual(config.load_config()["providers"]["qixin"]["api_key"], "third-secret")
        config.set_provider("qixin", enabled=True)
        self.assertTrue(config.status()["providers"]["qixin"]["configured"])
        self.assertTrue((self.home / "config.json").is_file())

    def test_status_redacts_all_credential_locations(self):
        secrets = ("key-secret", "path-secret", "query-secret", "user-secret", "pass-secret",
                   "fragment-secret", "header-secret")
        config.set_provider("qichacha", api_key=secrets[0], extra_headers={"X-Anything": secrets[-1]},
                            endpoint=f"https://{secrets[3]}:{secrets[4]}@example.invalid/{secrets[1]}"
                                     f"?login={secrets[2]}#{secrets[5]}")
        public = json.dumps(config.status(), ensure_ascii=False)
        self.assertIn("https://example.invalid/********", public)
        for secret in secrets:
            self.assertNotIn(secret, public)
        self.assertEqual(config.mask_secret("x"), "********")
        self.assertEqual(config.mask_secret(None), "")

    def test_https_required_except_named_loopback_test_endpoints(self):
        for endpoint in ("http://example.invalid/mcp", "http://localhost.example.invalid/",
                         "http://127.0.0.2/", "http://[::1]/", "http://localhost@example.invalid/mcp",
                         "http://localhost\\@example.invalid/mcp", "ftp://localhost/mcp"):
            with self.subTest(endpoint=endpoint), self.assertRaises(ValueError):
                config.set_provider("qichacha", endpoint=endpoint)
        for endpoint in ("http://localhost:8080/mcp", "http://127.0.0.1/mcp", "https://example.invalid/mcp"):
            with self.subTest(endpoint=endpoint):
                result = config.set_provider("qichacha", endpoint=endpoint)
                self.assertTrue(result["configured"])
                self.assertEqual(config.load_config()["providers"]["qichacha"]["endpoint"], endpoint)

    def test_endpoint_origin_change_only_preserves_explicit_new_credentials(self):
        config.set_provider("qichacha", endpoint="https://example.invalid/mcp",
                            api_key="old-key", extra_headers={"X-Test-Auth": "old-header"})
        config.set_provider("qichacha", endpoint="https://EXAMPLE.invalid:443/other?login=attached")
        same_origin = config.load_config()["providers"]["qichacha"]
        self.assertEqual(same_origin["api_key"], "old-key")
        self.assertEqual(same_origin["extra_headers"], {"X-Test-Auth": "old-header"})

        config.set_provider("qichacha", endpoint="https://example.invalid:8443/new?auth=url",
                            extra_headers={"X-Test-Auth": "new-header"})
        changed_port = config.load_config()["providers"]["qichacha"]
        self.assertEqual(changed_port["api_key"], "")
        self.assertEqual(changed_port["extra_headers"], {"X-Test-Auth": "new-header"})

        config.set_provider("qichacha", endpoint="https://new.invalid/mcp", api_key="new-key")
        changed_host = config.load_config()["providers"]["qichacha"]
        self.assertEqual(changed_host["api_key"], "new-key")
        self.assertEqual(changed_host["extra_headers"], {})

        config.set_provider("qichacha", endpoint="https://localhost:8080/mcp",
                            api_key="https-key", extra_headers={"X-Account": "https-header"})
        config.set_provider("qichacha", endpoint="http://localhost:8080/mcp")
        changed_scheme = config.load_config()["providers"]["qichacha"]
        self.assertEqual(changed_scheme["api_key"], "")
        self.assertEqual(changed_scheme["extra_headers"], {})

    def test_origin_comparison_uses_actual_default_mcp_endpoint(self):
        config.set_provider("tianyancha", api_key="old-key", extra_headers={"X-Token": "old-token"})
        config.set_provider("tianyancha", endpoint="https://mcp.tianyancha.com:443/v1")
        self.assertEqual(config.load_config()["providers"]["tianyancha"]["api_key"], "old-key")
        config.set_provider("tianyancha", endpoint="https://ai.tianyancha.com/another-path")
        provider = config.load_config()["providers"]["tianyancha"]
        self.assertEqual(provider["api_key"], "")
        self.assertEqual(provider["extra_headers"], {})

    def test_load_rejects_invalid_provider_field_types_and_status_returns_json(self):
        self.home.mkdir()
        path = self.home / "config.json"
        for settings in (
            {"enabled": 1}, {"enabled": "false"}, {"enabled": None},
            {"extra_headers": []}, {"extra_headers": None}, {"extra_headers": {"X-Key": 5}},
            {"extra_headers": {"Bad\nHeader": "key"}}, {"header_name": []},
            {"api_key": 5}, {"endpoint": 42}, {"endpoint": "http://example.invalid/"},
        ):
            with self.subTest(settings=settings):
                original = json.dumps({"providers": {"qichacha": settings}})
                path.write_text(original, encoding="utf-8")
                with self.assertRaises(ValueError):
                    config.load_config()
                self.assertEqual(path.read_text(encoding="utf-8"), original)
        result = self.cli("status", code=1)
        self.assertIn("检查配置字段", result["error"])
        path.write_text('{"providers":{"qichacha":{"api_key":"key"}}}', encoding="utf-8")
        self.assertTrue(self.cli("status")["providers"]["qichacha"]["enabled"])

    def test_breaker_expires_at_local_midnight(self):
        before = datetime(2026, 5, 19, 23, 59, 59)
        after = datetime(2026, 5, 20, 0, 0)
        self.assertFalse(config.is_circuit_open("qichacha", now=before))
        record = config.trip_circuit_breaker("qichacha", "额度耗尽", now=before)
        self.assertEqual(record, {"date": "2026-05-19", "reason": "额度耗尽",
                                  "triggered_at": "2026-05-19T23:59:59"})
        self.assertTrue(config.is_circuit_open("qichacha", now=before))
        self.assertFalse(config.is_circuit_open("tianyancha", now=before))
        self.assertFalse(config.is_circuit_open("qichacha", now=after))
        config.trip_circuit_breaker("tianyancha", "积分不足", now=after)
        self.assertEqual(config.clear_expired_breakers(now=after), ["qichacha"])
        self.assertEqual(set(config.load_config()["circuit_breakers"]), {"tianyancha"})

    def test_unset_and_reset_are_idempotent(self):
        config.set_provider("qichacha", api_key="stored")
        config.trip_circuit_breaker("qichacha", "积分不足")
        config.trip_circuit_breaker("qixin", "额度耗尽")
        self.assertEqual(config.reset_breaker("qixin"), ["qixin"])
        self.assertEqual(config.reset_breaker("qixin"), [])
        self.assertFalse(config.unset_provider("qichacha")["configured"])
        self.assertFalse(config.is_circuit_open("qichacha"))
        self.assertEqual(config.load_config()["providers"]["qichacha"]["api_key"], "")
        config.trip_circuit_breaker("qichacha", "额度耗尽")
        self.assertEqual(config.reset_breaker(), ["qichacha"])

    def test_no_writes_inside_git_checkout(self):
        repo = Path(self.temp) / "repo"
        repo.mkdir()
        (repo / ".git").write_text("gitdir: elsewhere", encoding="utf-8")
        for home in (repo / "data", ROOT / ".job-skills"):
            with self.subTest(home=home), self.assertRaisesRegex(ValueError, "Git"):
                config.set_provider("qichacha", api_key="never-write", home=home)
        self.assertFalse((repo / "data").exists())

    def test_storage_rejects_resolved_checkout_ancestors_and_project_root(self):
        root = Path(self.temp)
        checkout = root / "checkout"
        checkout.mkdir()
        (checkout / ".git").mkdir()
        target = checkout / "nested" / "data.json"
        outside = root / "data.json"
        _storage.validate_outside_git(outside)
        with patch.object(Path, "resolve", return_value=target):
            with self.assertRaisesRegex(ValueError, "Git"):
                _storage.validate_outside_git(outside)
        with patch.object(_storage, "PROJECT_ROOT", root):
            with self.assertRaisesRegex(ValueError, "Git"):
                _storage.validate_outside_git(root / "nested" / "data.json")

    def test_protected_headers_are_rejected_for_updates_and_stored_config(self):
        protected = ("Host", "Content-Length", "Transfer-Encoding", "Connection", "Keep-Alive",
                     "Proxy-Connection", "TE", "Trailer", "Upgrade", "Content-Type", "Accept")
        for name in protected:
            for kwargs in ({"header_name": name}, {"extra_headers": {name: "custom"}}):
                with self.subTest(name=name, fields=kwargs), self.assertRaises(ValueError):
                    config.set_provider("qixin", **kwargs)
        self.assertFalse(self.home.exists())
        self.home.mkdir()
        path = self.home / "config.json"
        for settings in ({"header_name": "CONTENT-type"}, {"extra_headers": {"aCCept": "custom"}}):
            path.write_text(json.dumps({"providers": {"qixin": settings}}), encoding="utf-8")
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                config.load_config()
        # Legacy configs with protected headers across multiple providers can be repaired one by one.
        path.write_text(json.dumps({"providers": {
            "qichacha": {"extra_headers": {"Accept": "legacy-1"}},
            "qixin": {"header_name": "Accept", "api_key": "legacy-2"},
        }}), encoding="utf-8")
        self.assertTrue(config.set_provider("qichacha", api_key="new-key", extra_headers={})["configured"])
        self.assertFalse(config.unset_provider("qixin")["configured"])
        self.assertTrue(config.status()["providers"]["qichacha"]["configured"])
        config._validate_header("Accept", "application/json")

    def test_storage_rejects_symlink_lock_and_nonfinite_json(self):
        root = Path(self.temp)
        data_file = root / "config.json"
        lock_file = root / "config.json.lock"
        with patch.object(Path, "is_symlink", lambda p: p == lock_file):
            with self.assertRaises(ValueError):
                _storage.validate_outside_git(data_file)
            with self.assertRaises(ValueError):
                with _storage.file_lock(data_file):
                    pass
        bad_json = root / "nan.json"
        bad_json.write_text('{"x": NaN}', encoding="utf-8")
        with self.assertRaises(ValueError):
            _storage.read_json(bad_json)

    def test_invalid_inputs_and_corrupt_store_do_not_get_saved(self):
        for kwargs in ({"endpoint": "file:///etc/passwd"}, {"endpoint": "https://host.invalid:foo"},
                       {"header_name": "X-Hdr\r\n"}, {"extra_headers": {"X-Hdr": "foo\r\nbar"}},
                       {"enabled": "false"}, {"extra_headers": ["X-Test"]}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                config.set_provider("qichacha", **kwargs)
        with self.assertRaises(ValueError):
            config.set_provider("unknown", api_key="unused")
        self.assertFalse(self.home.exists())
        self.home.mkdir()
        path = self.home / "config.json"
        path.write_bytes(b"{")
        with self.assertRaises(ValueError):
            config.set_provider("qixin", api_key="unused")
        self.assertEqual(path.read_bytes(), b"{")

    def test_cli_direct_script_utf8_and_persistence(self):
        self.assertFalse(self.cli("status")["providers"]["qichacha"]["configured"])
        result = self.cli("set", "--provider", "qichacha", "--api-key", "do-not-output",
                          "--extra-headers", '{"X-Credential":"also-hidden"}')
        self.assertEqual(result["api_key"], "********")
        self.assertEqual(result["extra_headers"]["X-Credential"], "********")
        config.trip_circuit_breaker("qichacha", "额度耗尽")
        self.assertEqual(self.cli("status")["circuit_breakers"]["qichacha"]["reason"], "额度耗尽")
        self.assertEqual(self.cli("reset-breaker", "--provider", "qichacha")["reset_providers"], ["qichacha"])
        self.assertFalse(self.cli("unset", "--provider", "qichacha")["configured"])
        result = self.cli("set", "--provider", "qichacha", "--endpoint", "not-a-url", code=1)
        self.assertIn("配置", result["error"])

    def test_status_is_read_only_and_filters_expired_breakers_without_locking(self):
        before = datetime(2026, 12, 10, 18, 0)
        after = datetime(2026, 12, 12, 12, 0)
        config.set_provider("qichacha", api_key="secret-key")
        config.trip_circuit_breaker("qichacha", "额度耗尽", now=before)
        lock_file = self.home / "config.json.lock"
        lock_file.unlink(missing_ok=True)
        with patch.object(config, "file_lock", side_effect=PermissionError("read-only home")):
            current = config.status(now=after)
            same_day = config.status(now=before)
        self.assertTrue(current["providers"]["qichacha"]["configured"])
        self.assertEqual(current["circuit_breakers"], {})
        self.assertIn("qichacha", same_day["circuit_breakers"])
        self.assertFalse(lock_file.exists())


if __name__ == "__main__":
    unittest.main()
