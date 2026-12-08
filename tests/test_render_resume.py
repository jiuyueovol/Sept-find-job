from copy import deepcopy
from html import escape
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts import render_resume as renderer
from scripts import resume_registry as registry
from _fixtures import temporary_directory


ROOT = Path(__file__).resolve().parents[1]


class RenderResumeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(temporary_directory(self))
        self.home = self.root / "用户数据"

    def cli(self, *args, code=0):
        env = {**os.environ, "SEPT_FIND_JOB_HOME": str(self.home)}
        result = subprocess.run([sys.executable, str(ROOT / "scripts/render_resume.py"), *args],
                                env=env, cwd=self.root, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, code, result.stderr.decode("utf-8", errors="replace"))
        return json.loads(result.stdout.decode("utf-8"))

    def test_all_templates_sync_title_and_sheet_and_leave_input_intact(self):
        data = {"meta": {"docTitle": "陈林 & 项目经理", "template": "classic", "fontSizePx": 12,
                         "lineHeight": 1.0}, "profile": {"name": "陈林"}, "sections": []}
        original = deepcopy(data)
        for template in ("classic", "executive", "modern"):
            with self.subTest(template=template):
                output = self.root / f"{template}.html"
                result = renderer.render_resume(data, output, template=template)
                html = output.read_text(encoding="utf-8")
                extracted = renderer.extract_resume_data(output)
                self.assertEqual(result["template"], template)
                self.assertIn(f'<article class="sheet" id="resume-sheet" data-template="{template}">', html)
                self.assertIn(f"<title>{escape(data['meta']['docTitle'])}</title>", html)
                self.assertEqual(extracted["meta"]["template"], template)
                self.assertEqual(extracted["meta"]["docTitle"], data["meta"]["docTitle"])
                self.assertEqual(extracted["meta"]["fontSizePx"], 13.0)
                self.assertEqual(extracted["meta"]["lineHeight"], 1.45)
        self.assertEqual(data, original)
        self.assertFalse(self.home.exists())

    def test_safe_json_and_title_with_html_metacharacters(self):
        payload = '</ScRiPt><img src=x onerror="alert(1)"><script><!--&\u2028\u2029'
        title = '</title><script>alert(2)</script>&"'
        data = {"meta": {"docTitle": title}, "profile": {"name": payload},
                "summary": [payload, "1 < 2", r"\u003c"], "<field>": "<value>"}
        output = self.root / "安全注入.html"
        renderer.render_resume(data, output)
        html = output.read_text(encoding="utf-8")
        self.assertNotIn(payload, html)
        self.assertNotIn("<script>alert(2)", html)
        self.assertIn(f"<title>{escape(title)}</title>", html)
        embedded = re.search(r'<script id="resume-data"[^>]*>(.*?)</script>', html, re.S)[1]
        self.assertNotIn("<", embedded)
        self.assertIn(r"\u003c/ScRiPt\u003e", embedded)
        self.assertIn(r"\u2028\u2029", embedded)
        self.assertIn(r"\u003cfield\u003e", embedded)
        extracted = renderer.extract_resume_data(output)
        self.assertEqual(extracted["summary"], [payload, "1 < 2", r"\u003c"])
        self.assertEqual(extracted["<field>"], "<value>")

    def test_default_and_invalid_layout_values(self):
        output = self.root / "默认简历.html"
        data = {"meta": {"lineHeight": "Infinity", "fontSizePx": "nan", "template": "executive"},
                "profile": {"name": " 陈林 "}}
        renderer.render_resume(data, output)
        self.assertEqual(renderer.extract_resume_data(output)["meta"],
                         {"lineHeight": 1.55, "fontSizePx": 13.5, "template": "executive",
                          "docTitle": "陈林 - 简历"})
        renderer.render_resume({"meta": {"fontSizePx": "400", "lineHeight": 2.5}}, output)
        defaults = renderer.extract_resume_data(output)["meta"]
        self.assertEqual((defaults["fontSizePx"], defaults["lineHeight"]), (14.8, 1.72))

    def test_input_shape_invalid_template_and_source_overwrite(self):
        output = self.root / "output.html"
        for data in ([], {"meta": []}, {"profile": []}, {"sections": {}}, {"summary": "简介"}):
            with self.subTest(data=data), self.assertRaises(ValueError):
                renderer.render_resume(data, output)
        with self.assertRaises(ValueError):
            renderer.render_resume({}, output, template="other")
        with self.assertRaises(ValueError):
            renderer.render_resume({}, ROOT / "templates" / "classic-single.html")
        with self.assertRaises(ValueError):
            renderer.render_resume(output, output)
        self.assertFalse(output.exists())

    def test_rejects_non_object_sections_without_overwriting_or_registering(self):
        output = self.root / "resume.html"
        output.write_text("已有简历", encoding="utf-8")
        for item in (None, [], "section", 1, False):
            with self.subTest(item=item), self.assertRaisesRegex(ValueError, r"sections\[1\]"):
                renderer.render_resume({"sections": [{"type": "timeline"}, item]}, output,
                                       register=True, home=self.home)
        self.assertEqual(output.read_text(encoding="utf-8"), "已有简历")
        self.assertFalse(self.home.exists())

    def test_extracts_browser_export_variations_and_rejects_bad_blocks(self):
        output = self.root / "浏览器导出.html"
        text = """<!doctype html><script>const comment = 'id="resume-data"';</script>
                  <SCRIPT TYPE="application/json" ID='resume-data'>{"profile":{"name":"陈林 &amp;"}}</SCRIPT>"""
        output.write_text(text, encoding="utf-8-sig")
        self.assertEqual(renderer.extract_resume_data(output)["profile"]["name"], "陈林 &amp;")
        for text in (
            "<!-- <script id='resume-data'>{}</script> -->",
            "<script id='resume-data'>[]</script>",
            "<script id='resume-data'>{</script>",
            "<script id='resume-data'>{}",
            "<script id='resume-data'>{}</script><script id='resume-data'>{}</script>",
        ):
            output.write_text(text, encoding="utf-8")
            with self.subTest(text=text), self.assertRaises(ValueError):
                renderer.extract_resume_data(output)

    def test_registry_warning_through_render_and_explicit_registration(self):
        for index in range(4):
            result = renderer.render_resume({}, self.root / f"{index}.html", register=True,
                                            track="研发", target_company="星辰科技", home=self.home)
        self.assertTrue(result["limit_warning"])
        self.assertIn(registry.LIMIT_MESSAGE, result["warning_message"])
        self.assertEqual(len(result["suggested_masters"]), 1)
        self.assertEqual(result["resume"]["target_company"], "星辰科技")
        self.assertTrue(Path(result["output_path"]).is_file())
        renderer.render_resume({}, result["output_path"], register=True, home=self.home)
        self.assertEqual(registry.list_resumes(home=self.home)["total"], 4)

    def test_scanner_prunes_all_ignored_directories_and_sensitive_names(self):
        cases = (
            "node_modules", "dist", "build", ".git", "__pycache__", ".venv", "venv", "vendor",
            "target", ".next", ".nuxt", "coverage",
        )
        for directory in (*cases, "DIST-NEST/vendor", "secret"):
            path = self.root / directory
            path.mkdir(parents=True)
            (path / "inside.txt").write_text("内容", encoding="utf-8")
        for name in (".env", ".env.local.example", "TLS.PEM", "SSH.Key", "cert.p12", "cert.PFX",
                     "id_rsa.pub", "id_ed25519", "ID_ED25519_SK.pub", "id_ecdsa",
                     "id_ecdsa_sk", "id_dsa.backup", "id_xmss", "ClientSecret.txt", "credentials.json",
                     "passwords.csv", "api-token.txt"):
            (self.root / name).touch()
        useful_files = ["notes.md", "材料/作品.pdf", "材料/案例.txt"]
        for name in useful_files:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        (self.root / "材料" / ".git").touch()
        result = renderer.scan_materials_dir(self.root)
        self.assertEqual(result["files"], sorted(useful_files, key=str.casefold))
        self.assertEqual(result["count"], 3)
        self.assertEqual(renderer.scan_materials_dir(self.root / "node_modules")["files"], [])
        with self.assertRaises(ValueError):
            renderer.scan_materials_dir(self.root / "missing")

    def test_scanner_rejects_roots_under_excluded_ancestors(self):
        for directory in ("DIST", "project/.git/objects", "materials/secrets", ".VENV"):
            path = self.root / directory / "requested"
            path.mkdir(parents=True)
            (path / "normal.txt").touch()
            with self.subTest(directory=directory):
                self.assertEqual(renderer.scan_materials_dir(path)["files"], [])
                self.assertEqual(renderer.scan_materials_dir(path)["count"], 0)

    def test_scanner_ignores_symlink_file_and_directory(self):
        materials = self.root / "materials"
        outside = self.root / "outside"
        materials.mkdir()
        outside.mkdir()
        target = outside / "visible.txt"
        target.touch()
        linked_file = materials / "linked.txt"
        linked_folder = materials / "linked-folder"
        try:
            linked_file.symlink_to(target)
            linked_folder.symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            # Exercise the scanner's link and reparse-point decisions on restricted Windows hosts.
            if linked_file.is_symlink():
                linked_file.unlink()
            linked_file.touch()
            linked_folder.mkdir()
            (linked_folder / "masked.txt").touch()
            lstat = Path.lstat

            def link_metadata(path):
                if path == linked_file:
                    return SimpleNamespace(st_mode=stat.S_IFLNK)
                if path == linked_folder:
                    return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
                return lstat(path)

            with patch.object(Path, "lstat", link_metadata):
                self.assertEqual(renderer.scan_materials_dir(materials)["files"], [])
                self.assertEqual(renderer.scan_materials_dir(linked_folder)["files"], [])
            return
        self.assertEqual(renderer.scan_materials_dir(materials)["files"], [])
        self.assertEqual(renderer.scan_materials_dir(linked_folder)["files"], [])

    def test_cli_render_extract_scan_and_errors(self):
        source = self.root / "简历.json"
        output = self.root / "个人简历.html"
        source.write_text('{"profile": {"name": "陈林"}}', encoding="utf-8-sig")
        result = self.cli("render", "--input", str(source), "--output", str(output),
                          "--template", "modern", "--register", "--track", "产品",
                          "--target-company", "星辰科技")
        self.assertEqual(result["resume"]["track"], "产品")
        self.assertEqual(self.cli("extract", str(output))["profile"]["name"], "陈林")
        materials = self.root / "材料"
        materials.mkdir()
        (materials / ".env").touch()
        (materials / "案例.md").touch()
        self.assertEqual(self.cli("scan-materials", str(materials))["files"], ["案例.md"])
        self.assertIn("无法处理", self.cli("extract", str(source), code=1)["error"])


if __name__ == "__main__":
    unittest.main()
