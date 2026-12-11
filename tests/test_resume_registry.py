import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

from scripts import resume_registry as registry
from _fixtures import temporary_directory


ROOT = Path(__file__).resolve().parents[1]
WARNING = "主流招聘平台最多可同时上传三份简历，数量越多后期越不好找，且需要频繁删除和上传"


class ResumeRegistryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(temporary_directory(self))
        self.home = self.root / "用户数据"
        self.env = {**os.environ, "SEPT_FIND_JOB_HOME": str(self.home)}

    def cli(self, *args):
        process = subprocess.run([sys.executable, str(ROOT / "scripts/resume_registry.py"), *args],
                                 cwd=self.root, env=self.env, capture_output=True, check=True, timeout=15)
        return json.loads(process.stdout.decode("utf-8"))

    def test_empty_registry_has_no_warning_and_does_not_write(self):
        result = registry.list_resumes(home=self.home)
        self.assertEqual(result, {"resumes": [], "total": 0, "limit_warning": False,
                                  "warning_message": "", "suggested_masters": []})
        self.assertEqual(registry.suggest_masters(home=self.home), [])
        self.assertFalse(registry.delete_resume("missing", home=self.home)["deleted"])
        self.assertFalse(self.home.exists())

    def test_registry_mutations_refuse_checkout_before_creating_lock(self):
        (self.root / ".git").mkdir()
        source = self.root / "resume.html"
        with self.assertRaisesRegex(ValueError, "Git"):
            registry.register_resume(source, home=self.home)
        self.assertFalse(self.home.exists())
        self.home.mkdir()
        path = self.home / "resume_registry.json"
        original = json.dumps({"resumes": [{"id": "one", "file_path": str(source)}]})
        path.write_text(original, encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Git"):
            registry.update_resume("one", title="新标题", home=self.home)
        with self.assertRaisesRegex(ValueError, "Git"):
            registry.delete_resume("one", home=self.home)
        self.assertEqual(path.read_text(encoding="utf-8"), original)
        self.assertFalse(path.with_suffix(".json.lock").exists())

    def test_registry_rejects_invalid_stored_text_fields_and_accepts_legacy_records(self):
        self.home.mkdir()
        path = self.home / "resume_registry.json"
        source = self.root / "resume.html"
        record = {"id": "one", "file_path": str(source)}
        malformed = ({"id": "one"}, {"file_path": str(source)}, {**record, "id": 1},
                     {**record, "file_path": False}, {**record, "title": []}, {**record, "track": None},
                     {**record, "target_company": {}}, {**record, "template": 5},
                     {**record, "created_at": True}, {**record, "updated_at": 123})
        for entry in malformed:
            with self.subTest(entry=entry):
                path.write_text(json.dumps({"resumes": [entry]}), encoding="utf-8")
                with self.assertRaises(ValueError):
                    registry.list_resumes(home=self.home)
        path.write_text(json.dumps({"resumes": [record]}), encoding="utf-8")
        self.assertEqual(registry.list_resumes(home=self.home)["resumes"], [record])
        self.assertEqual(registry.register_resume(source, home=self.home)["resume"]["id"], "one")
        self.assertEqual(registry.update_resume("one", title=" 标题 ", home=self.home)["resume"]["title"], "标题")

    def test_registry_rejects_non_text_updates_and_bool_limits(self):
        source = self.root / "resume.html"
        for fields in ({"title": 42}, {"track": False}, {"target_company": []}, {"template": {}}):
            with self.subTest(fields=fields):
                with self.assertRaises(ValueError):
                    registry.register_resume(source, home=self.home, **fields)
                with self.assertRaises(ValueError):
                    registry.update_resume("one", home=self.home, **fields)
        for limit in (True, False):
            with self.subTest(limit=limit), self.assertRaises(ValueError):
                registry.suggest_masters(limit=limit, home=self.home)
        self.assertFalse(self.home.exists())

    def test_fourth_and_later_records_are_saved_and_masters_are_grouped(self):
        tracks = ["研发", "运营", "研发", "设计", "研发"]
        outputs = []
        for index, track in enumerate(tracks, 1):
            outputs.append(registry.register_resume(self.root / f"简历 {index}.html",
                                                    track=track, home=self.home))
            self.assertEqual(outputs[-1]["total"], index)
            self.assertEqual(outputs[-1]["limit_warning"], index > 3)
        result = outputs[-1]
        self.assertIn(WARNING, result["warning_message"])
        self.assertIn("母版", result["warning_message"])
        self.assertEqual(result["suggested_masters"][0], result["resume"])
        self.assertEqual({entry["track"] for entry in result["suggested_masters"]}, {"研发", "运营", "设计"})
        self.assertEqual(registry.list_resumes(home=self.home)["total"], 5)
        self.assertEqual(registry.suggest_masters("运营", limit=1, home=self.home)[0]["track"], "运营")
        self.assertEqual(registry.suggest_masters(limit=0, home=self.home), [])
        with self.assertRaises(ValueError):
            registry.suggest_masters(limit=-1, home=self.home)

    def test_update_registration_retry_conflict_and_delete_is_registry_only(self):
        first = self.root / "第一份.html"
        first.write_text("简历", encoding="utf-8")
        other = self.root / "第二份.html"
        initial = registry.register_resume(first, "个人简历", "数据", "甲企业", "classic", home=self.home)["resume"]
        retried = registry.register_resume(first, track="数据", home=self.home)
        self.assertEqual(retried["resume"]["id"], initial["id"])
        self.assertEqual(retried["resume"]["created_at"], initial["created_at"])
        self.assertEqual(retried["resume"]["target_company"], "甲企业")
        self.assertEqual(retried["total"], 1)
        updated = registry.update_resume(initial["id"], title=" 新版 ", track="研发", target_company="",
                                         template="modern", home=self.home)["resume"]
        self.assertEqual(updated["title"], "新版")
        self.assertEqual(updated["track"], "研发")
        self.assertEqual(updated["target_company"], "")
        self.assertEqual(updated["template"], "modern")
        self.assertEqual(updated["file_path"], str(first.resolve()))
        registry.register_resume(other, home=self.home)
        with self.assertRaises(ValueError):
            registry.update_resume(initial["id"], file_path=other, home=self.home)
        with self.assertRaises(KeyError):
            registry.update_resume("missing", title="无", home=self.home)
        self.assertTrue(registry.delete_resume(initial["id"], home=self.home)["deleted"])
        self.assertEqual(first.read_text(encoding="utf-8"), "简历")
        self.assertFalse(registry.delete_resume(initial["id"], home=self.home)["deleted"])

    def test_delete_record_at_limit_clears_warning(self):
        for index in range(4):
            result = registry.register_resume(self.root / f"{index}.html", home=self.home)
        self.assertTrue(result["limit_warning"])
        deleted = registry.delete_resume(result["resume"]["id"], home=self.home)
        self.assertEqual(deleted["total"], 3)
        self.assertFalse(deleted["limit_warning"])
        self.assertEqual(deleted["warning_message"], "")

    def test_cli_across_sessions(self):
        self.assertEqual(self.cli("list")["total"], 0)
        result = self.cli("register", "--file", str(self.root / "个人简历.html"),
                          "--track", "运营", "--target-company", "星辰科技")
        record = result["resume"]
        self.assertTrue((self.home / "resume_registry.json").is_file())
        self.assertEqual(self.cli("list")["resumes"], [record])
        self.assertEqual(self.cli("suggest", "--track", "运营")["suggested_masters"], [record])
        self.assertTrue(self.cli("delete", "--id", record["id"])["deleted"])
        self.assertEqual(self.cli("list")["resumes"], [])

    def test_concurrent_cli_registrations_keep_every_record(self):
        script = str(ROOT / "scripts/resume_registry.py")
        processes = [
            subprocess.Popen([sys.executable, script, "register", str(self.root / f"{index}.html")],
                             cwd=self.root, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            for index in range(6)
        ]
        try:
            for process in processes:
                stdout, stderr = process.communicate(timeout=20)
                self.assertEqual(process.returncode, 0, (stdout, stderr))
        finally:
            for process in processes:
                if process.poll() is None:
                    process.kill()
                    process.communicate()
        records = registry.list_resumes(home=self.home)["resumes"]
        self.assertEqual({record["title"] for record in records}, set(map(str, range(6))))


if __name__ == "__main__":
    unittest.main()
