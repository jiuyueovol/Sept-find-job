from copy import deepcopy
from html import escape
import json
import os
from pathlib import Path
import re
import shutil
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

    def test_missing_input_path_raises_file_not_found(self):
        output = self.root / "output.html"
        with self.assertRaises(FileNotFoundError):
            renderer.render_resume(self.root / "missing.json", output)
        self.assertFalse(output.exists())

    def test_photo_requires_a_base64_raster_image_data_url(self):
        output = self.root / "resume.html"
        for photo in (None, "", *(f"data:image/{kind};base64,aGVsbG8="
                                 for kind in ("png", "jpeg", "jpg", "webp", "gif"))):
            with self.subTest(photo=photo):
                renderer.render_resume({"profile": {"photo": photo}}, output)
                self.assertEqual(renderer.extract_resume_data(output)["profile"]["photo"], photo)
        previous = output.read_bytes()
        for photo in (False, 0, [], {}, "https://example.invalid/photo.png", "javascript:alert(1)",
                      "data:image/svg+xml;base64,PHN2Zz4=", "data:image/png;base64,",
                      "data:image/png;base64,A", "data:image/png;base64,AAAA=", "data:image/png;base64,AA%3D%3D",
                      "data:image/png;base64,AAAA\n"):
            with self.subTest(photo=photo), self.assertRaisesRegex(ValueError, "profile.photo"):
                renderer.render_resume({"profile": {"photo": photo}}, output)
        self.assertEqual(output.read_bytes(), previous)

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

    def test_scanner_excludes_credential_directories_and_files(self):
        for directory in (".ssh", ".AWS", ".gnupg", ".kube", ".docker", ".job-skills"):
            nested = self.root / directory / "nested"
            nested.mkdir(parents=True)
            (nested / "readme.txt").touch()
            self.assertEqual(renderer.scan_materials_dir(nested)["files"], [])
        for name in ("prod.ENV", "trust.jks", "app.keystore", "vault.kdbx", "client.ovpn", "putty.ppk",
                     "auth.p8", "auth.pk8", ".envrc", ".npmrc", ".pypirc", ".netrc", ".git-credentials",
                     ".htpasswd", ".pgpass", "myApiKey.txt", "my_api_key.md", "my-api-key.txt",
                     "backup_private_key.json", "backup-privatekey.txt"):
            (self.root / name).touch()
        for name in ("project.env.example", "readme.txt"):
            (self.root / name).touch()
        self.assertEqual(renderer.scan_materials_dir(self.root)["files"], ["project.env.example", "readme.txt"])
        custom_home = self.root / "custom-data-home"
        custom_home.mkdir()
        (custom_home / "config.json").write_text('{"providers":{}}', encoding="utf-8")
        with patch.dict(os.environ, {"SEPT_FIND_JOB_HOME": str(custom_home)}):
            self.assertEqual(renderer.scan_materials_dir(custom_home)["files"], [])
            self.assertEqual(renderer.scan_materials_dir(self.root)["files"], ["project.env.example", "readme.txt"])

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

    def test_print_uses_a4_width_for_stage_and_sheet(self):
        for filename in renderer.TEMPLATES.values():
            html = (renderer.TEMPLATE_DIR / filename).read_text(encoding="utf-8")
            css = html.split("@media print", 1)[1].split("</style>", 1)[0]
            for selector in (".sheet-stage", ".sheet"):
                with self.subTest(template=filename, selector=selector):
                    self.assertRegex(css, re.escape(selector) + r"\s*\{[^}]*\bwidth:\s*210mm\s*!important;")

    def test_official_examples_strict_and_links_roundtrip(self):
        for name in ("sample-1page-operations", "sample-2page-backend"):
            data = json.loads((ROOT / "examples" / (name + ".json")).read_text(encoding="utf-8"))
            self.assertEqual(renderer.validate_resume_quality(data), {"ok": True, "issues": []})
            output = self.root / (name + ".html")
            renderer.render_resume(data, output, strict=True)
            self.assertEqual(renderer.extract_resume_data(output), data)
        items = data["sections"][0]["items"]
        items[0]["link"] = "https://example.org/a?x=1&b=2"
        items[1]["link"] = {"label": "<项目>", "url": "example.org/b"}
        items[2].update(url="http://example.org/c", linkLabel="作品")
        data["profile"]["links"].extend([{"value": "example.org/demo"}, {"value": "仅限面谈"}])
        renderer.render_resume(data, output, strict=True)
        self.assertEqual(renderer.extract_resume_data(output), data)

    def test_unsafe_links_block_even_non_strict(self):
        output = self.root / "existing.html"
        output.write_text("original", encoding="utf-8")
        for url in ("javascript:alert(1)", "DATA:text/html,x", "vbscript:x", "file:///x",
                    "//evil.com", "java\nscript:x", "ht tps://evil.com", "\x00https://evil.com"):
            for field in ({"links": [{"url": url}]}, {"link": url}, {"link": {"url": url}},
                          {"url": url}, {"profile": {"links": [{"value": url}]}},
                          {"profile": {"links": [{"value": "作品", "url": url}]}}):
                with self.subTest(field=field):
                    data = field if "profile" in field else {"sections": [{"type": "timeline", "items": [field]}]}
                    issues = renderer.validate_resume_quality(data)["issues"]
                    self.assertIn(("error", "invalid_link_url"), [(i["level"], i["code"]) for i in issues])
                    with self.assertRaisesRegex(ValueError, "invalid_link_url"):
                        renderer.render_resume(data, output)
                    self.assertEqual(output.read_text(encoding="utf-8"), "original")

    def test_timeline_consistency_warnings(self):
        data = json.loads((ROOT / "examples/sample-2page-backend.json").read_text(encoding="utf-8"))
        sections = data["sections"]
        for item in sections[1]["items"]:
            item.pop("period")
        self.assertEqual(renderer.validate_resume_quality(data)["issues"], [])
        sections[0]["items"][1]["period"] = " "
        sections.insert(1, sections.pop(3))
        result = renderer.validate_resume_quality(data)
        self.assertTrue(result["ok"])
        self.assertCountEqual([(i["level"], i["code"]) for i in result["issues"]],
                              [("warning", "skills_splits_timeline_sections"),
                               ("warning", "missing_timeline_period")])
        renderer.render_resume(data, self.root / "warnings.html", strict=True)

    def test_templates_include_frontend_security_hardening(self):
        node = shutil.which("node")
        for filename in renderer.TEMPLATES.values():
            html = (renderer.TEMPLATE_DIR / filename).read_text(encoding="utf-8")
            with self.subTest(template=filename):
                self.assertIn('accept="image/png,image/jpeg,image/webp,image/gif"', html)
                for marker in (
                    "FORBIDDEN_PATH_KEYS",
                    "Object.prototype.hasOwnProperty.call",
                    "escapeJsonForScript",
                    "clampFinite",
                    "sanitizeTemplate",
                    "MAX_PHOTO_FILE_BYTES",
                    "isSafePhotoDataUrl(dataUrl)",
                    "cloneDataScript.textContent", "cloneSheet.innerHTML", "isSafeExternalUrl",
                    "normalizeSafeUrl", "continuation-head", "page-footer", "page-header",
                ):
                    self.assertIn(marker, html)
                scripts = re.findall(r"<script(?:\s[^>]*)?>(.*?)</script>", html, re.S)
                self.assertEqual(len(scripts), 2)
                app_script = scripts[1]
                if node:
                    script_file = self.root / f"{Path(filename).stem}.js"
                    script_file.write_text(app_script, encoding="utf-8")
                    check = subprocess.run([node, "--check", str(script_file)], capture_output=True, timeout=15)
                    self.assertEqual(check.returncode, 0, check.stderr.decode("utf-8", errors="replace"))
        if node:
            harness_file = self.root / "harness.js"
            harness_file.write_text(
                "const fs = require('fs');\n"
                "const vm = require('vm');\n"
                "const assert = require('assert');\n"
                "const src = fs.readFileSync(process.argv[2], 'utf8');\n"
                "const parts = [\n"
                "  'const ALLOWED_TEMPLATES = { classic: true, executive: true, modern: true };',\n"
                "  'const MAX_PHOTO_FILE_BYTES = 3 * 1024 * 1024;',\n"
                "  'const FORBIDDEN_PATH_KEYS = { __proto__: true, constructor: true, prototype: true };',\n"
                "];\n"
                "for (const name of ['sanitizeTemplate', 'clampFinite', 'escapeJsonForScript', 'isSafePhotoDataUrl', 'formatEditableHtml', 'setByPath', 'normalizeSafeUrl', 'isSafeExternalUrl', 'timelineLinks', 'externalLink', 'continuationTitle', 'pageLabel']) {\n"
                "  const m = src.match(new RegExp('function ' + name + '[\\\\s\\\\S]*?\\\\n      \\\\}'));\n"
                "  assert(m, 'missing ' + name);\n"
                "  parts.push(m[0]);\n"
                "}\n"
                "parts.push('module.exports = { sanitizeTemplate, clampFinite, escapeJsonForScript, isSafePhotoDataUrl, formatEditableHtml, setByPath, normalizeSafeUrl, isSafeExternalUrl, timelineLinks, externalLink, continuationTitle, pageLabel };');\n"
                "const ctx = { document: { createElement: tag => ({tag}) }, module: { exports: {} } };\n"
                "vm.runInNewContext(parts.join('\\n'), ctx);\n"
                "const h = ctx.module.exports;\n"
                "for (const bad of ['javascript:x','DATA:x','VbScript:x','file:///x','//evil.org','java\\tscript:x','ht tps://evil.org','https://bad.org/\\x00','https://x.org:65536']) {\n"
                "  assert(!h.isSafeExternalUrl(bad)); assert.strictEqual(h.externalLink({url:bad}), null);\n"
                "}\n"
                "assert.strictEqual(h.normalizeSafeUrl('http://host.org'), 'http://host.org');\n"
                "const a = h.externalLink(h.timelineLinks({links:[{url:'demo.org/p?q=1'}]})[0]);\n"
                "assert.deepStrictEqual([a.tag,a.href,a.target,a.rel,a.textContent,a.contentEditable],['a','https://demo.org/p?q=1','_blank','noopener noreferrer','demo.org/p ↗','false']);\n"
                "assert.strictEqual(h.externalLink(h.timelineLinks({link:'demo.org'})[0]).href,'https://demo.org');\n"
                "assert.strictEqual(h.externalLink(h.timelineLinks({url:'demo.org',linkLabel:'<b>'})[0]).textContent,'<b> ↗');\n"
                "const sec = {type:'timeline',title:'项目'};\n"
                "assert.strictEqual(h.continuationTitle(sec,0),'');\n"
                "assert.strictEqual(h.continuationTitle(sec,1),'项目（续）');\n"
                "assert.strictEqual(h.continuationTitle({type:'skills',title:'技能'},1),'技能（续）');\n"
                "assert.strictEqual(h.pageLabel(1,2),'01 / 02');\n"
                "assert.strictEqual(h.sanitizeTemplate('modern'), 'modern');\n"
                "assert.strictEqual(h.sanitizeTemplate('toString'), 'classic');\n"
                "assert.strictEqual(h.sanitizeTemplate('constructor'), 'classic');\n"
                "assert.strictEqual(h.sanitizeTemplate('evil\" onclick=x'), 'classic');\n"
                "assert.strictEqual(h.clampFinite('NaN', 13.3, 13.0, 14.8), 13.3);\n"
                "assert.strictEqual(h.clampFinite(true, 13.3, 13.0, 14.8), 13.3);\n"
                "assert.strictEqual(h.isSafePhotoDataUrl('data:image/png;base64,aGVsbG8='), true);\n"
                "assert.strictEqual(h.isSafePhotoDataUrl('data:image/png;base64,' + 'A'.repeat(4 * 1024 * 1024)), true);\n"
                "assert.strictEqual(h.isSafePhotoDataUrl('data:image/png;base64,' + 'A'.repeat(4 * 1024 * 1024) + 'AA=='), false);\n"
                "assert.strictEqual(h.isSafePhotoDataUrl('data:image/png;base64,A'), false);\n"
                "assert.strictEqual(h.isSafePhotoDataUrl('data:image/png;base64,AAAA='), false);\n"
                "assert.strictEqual(h.isSafePhotoDataUrl('data:image/svg+xml;base64,PHN2Zz4='), false);\n"
                "assert.strictEqual(h.isSafePhotoDataUrl('data:image/png;base64,AAAA\\n'), false);\n"
                "const escaped = h.escapeJsonForScript({ s: '</script>&>\\u2028\\u2029' });\n"
                "assert(!escaped.includes('<') && !escaped.includes('>') && !escaped.includes('&'));\n"
                "assert(escaped.includes('\\\\u2028') && escaped.includes('\\\\u2029'));\n"
                "const htmlOut = h.formatEditableHtml('<img src=x onerror=\"alert(1)\"> **a[待补充b**c]');\n"
                "assert(!htmlOut.includes('<img') && htmlOut.includes('&quot;'));\n"
                "assert(!htmlOut.includes('<span class=\"placeholder-token\">[待补充b</strong>'));\n"
                "const obj = { profile: { name: 'A' } };\n"
                "h.setByPath(obj, '__proto__.polluted', 'yes');\n"
                "h.setByPath(obj, 'constructor.prototype.polluted', 'yes');\n"
                "assert.strictEqual(({}).polluted, undefined);\n"
                "h.setByPath(obj, 'profile.name', 'B');\n"
                "assert.strictEqual(obj.profile.name, 'B');\n",
                encoding="utf-8",
            )
            for filename in renderer.TEMPLATES.values():
                script = self.root / f"{Path(filename).stem}.js"
                run = subprocess.run([node, str(harness_file), str(script)], capture_output=True, timeout=15)
                self.assertEqual(run.returncode, 0, run.stderr.decode("utf-8", errors="replace"))


    def test_register_prevalidation_prevents_overwriting_output_on_invalid_home(self):
        repo = self.root / "repo"
        repo.mkdir()
        (repo / ".git").mkdir()
        output = self.root / "keep.html"
        output.write_text("保留原内容", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Git"):
            renderer.render_resume({"profile": {"name": "陈林"}}, output, register=True, home=repo / "data")
        self.assertEqual(output.read_text(encoding="utf-8"), "保留原内容")
        # Output pointing to resume_registry.json or home pointing to a regular file must fail before writing.
        self.home.mkdir()
        reg_file = self.home / "resume_registry.json"
        reg_file.write_text('{"resumes":[]}', encoding="utf-8")
        with self.assertRaises(ValueError):
            renderer.render_resume({"profile": {"name": "陈林"}}, reg_file, register=True, home=self.home)
        self.assertEqual(reg_file.read_text(encoding="utf-8"), '{"resumes":[]}')
        file_home = self.root / "not-a-dir"
        file_home.write_text("file", encoding="utf-8")
        with self.assertRaises(ValueError):
            renderer.render_resume({"profile": {"name": "陈林"}}, output, register=True, home=file_home)
        self.assertEqual(output.read_text(encoding="utf-8"), "保留原内容")
        # Exact 3 MiB photo limit matches frontend.
        exact_3mib = "data:image/png;base64," + "A" * (4 * 1024 * 1024)
        over_3mib = exact_3mib + "AA=="
        renderer.render_resume({"profile": {"photo": exact_3mib}}, output)
        with self.assertRaisesRegex(ValueError, "profile.photo"):
            renderer.render_resume({"profile": {"photo": over_3mib}}, output)

    def test_quality_validator_and_strict_render_gate(self):
        sample_path = ROOT / "examples" / "sample-1page-operations.json"
        self.assertEqual(renderer.validate_resume_quality(sample_path), {"ok": True, "issues": []})
        self.assertTrue(self.cli("validate", "--input", str(sample_path))["ok"])

        # Low-density draft missing summaryBox, subtitle, dimension headings, bold anchors, and metrics.
        poor = {
            "profile": {"name": "沈知行"},
            "summary": ["4年互联网产品经验，将高频问答准确率从 68% 提升至 87%。"],
            "sections": [
                {
                    "id": "work",
                    "title": "工作经历",
                    "type": "timeline",
                    "items": [
                        {
                            "organization": "智汇云联科技有限公司",
                            "role": "AI 产品经理",
                            "period": "2024.03 - 至今",
                            "highlights": [
                                "负责搭建企业 RAG 知识库，推进问答准确率和响应时延优化。",
                                "负责模型选型，设计大小模型路由，降低 API 调用成本。",
                            ],
                        }
                    ],
                },
                {
                    "id": "edu",
                    "title": "教育背景",
                    "type": "education",
                    "items": [{"school": "南京邮电大学", "major": "软件工程", "degree": "本科"}],
                },
            ],
        }
        report = renderer.validate_resume_quality(poor)
        self.assertFalse(report["ok"])
        codes = {issue["code"] for issue in report["issues"]}
        for expected in (
            "missing_summary_box",
            "missing_timeline_subtitle",
            "missing_dimension_heading",
            "missing_bold_anchors",
            "missing_timeline_metrics",
            "fragmented_education_section",
            "unquantified_vague_result",
        ):
            self.assertIn(expected, codes)

        # Summary carries metrics while body drops all metrics -> explicitly flagged.
        summary_only_metrics = {
            **poor,
            "summaryBox": "4年产品经验，主导 RAG 检索优化将高频问答准确率从 **68% 提升至 87%**，响应耗时压至 **1.8 秒**。",
        }
        codes2 = {issue["code"] for issue in renderer.validate_resume_quality(summary_only_metrics)["issues"]}
        self.assertIn("summary_metrics_dropped_from_body", codes2)

        # Strict CLI render rejects poor input without writing HTML or registering.
        poor_file = self.root / "poor.json"
        poor_file.write_text(json.dumps(poor, ensure_ascii=False), encoding="utf-8")
        out_html = self.root / "blocked.html"
        cli_val = self.cli("validate", "--input", str(poor_file), code=1)
        self.assertFalse(cli_val["ok"])
        cli_render = self.cli("render", "--strict", "--input", str(poor_file), "--output", str(out_html),
                              "--register", code=1)
        self.assertFalse(cli_render["quality_ok"])
        self.assertTrue(cli_render["quality_issues"])
        self.assertFalse(out_html.exists())
        self.assertFalse(self.home.exists())

        # Strict render succeeds on the flagship sample.
        strict_ok = self.cli("render", "--strict", "--input", str(sample_path), "--output", str(out_html))
        self.assertTrue(strict_ok["quality_ok"])
        self.assertTrue(out_html.is_file())

        # Linear-time regexes on long digit/bracket inputs and strict type/whitespace checks.
        bad_types = {"meta": 1, "profile": 2, "summary": 3, "sections": [
            {"type": "timeline", "items": "not-a-list"},
            {"type": "timeline", "items": [{"organization": "X", "subtitle": "Y", "highlights": [123, "**   ** " + "9" * 6000 + "[待补充" * 200]}]},
        ]}
        bad_codes = {issue["code"] for issue in renderer.validate_resume_quality(bad_types)["issues"]}
        for code in ("invalid_meta", "invalid_profile", "invalid_summary", "invalid_timeline_items",
                     "invalid_highlight", "missing_dimension_heading"):
            self.assertIn(code, bad_codes)
        # Years in summary ("5年") do not trigger summary_metrics_dropped_from_body when body uses placeholders; GB metrics pass.
        gb_ok = {
            "summaryBox": "深耕基础设施 **5 年**，擅长高并发数据存储与性能调优。",
            "sections": [{
                "type": "timeline",
                "title": "工作经历",
                "items": [{
                    "organization": "星云科技",
                    "subtitle": "存储引擎研发",
                    "highlights": [
                        "**存储压缩** 优化列存压缩算法，单节点日均落盘体积下降 **120 GB**。",
                        "**成本治理** 推动冷热数据分层迁移，年度存储成本降低 [待补充具体数据]。",
                    ],
                }],
            }],
        }
        self.assertEqual(renderer.validate_resume_quality(gb_ok), {"ok": True, "issues": []})


if __name__ == "__main__":
    unittest.main()
