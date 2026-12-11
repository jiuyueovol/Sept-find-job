import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

from scripts.outreach_validator import validate_batch, validate_outreach
from _fixtures import temporary_directory


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "scripts" / "outreach_validator.py"
LOCAL_PROJECT_FACT = "用 Python 开发仓库盘点工具，可在本地运行"
PROJECT_DOCUMENT_FACT = "编写了本地部署文档"
LOCAL_PROJECT_MESSAGE = "HR您好，我做过一个仓库盘点工具，用 Python 核对库存差异。项目能在本地运行，也编写了部署文档。"
DESIGN_FACT = "为社区活动设计了报名页面和移动端原型"
DESIGN_MESSAGE = "HR您好，我做了社区活动报名页的交互原型，梳理了移动端报名流程。"
PORTFOLIO_REMINDER = "提醒：该岗位要求附作品集，目前尚未提供可外发材料，建议投递前准备或确认。"


def local_project(**changes):
    return {
        "message": LOCAL_PROJECT_MESSAGE,
        "source_facts": [LOCAL_PROJECT_FACT, PROJECT_DOCUMENT_FACT],
        "cited_facts": [LOCAL_PROJECT_FACT, PROJECT_DOCUMENT_FACT],
        **changes,
    }


def design_job(**changes):
    return {
        "message": DESIGN_MESSAGE,
        "source_facts": [DESIGN_FACT],
        "cited_facts": [DESIGN_FACT],
        "jd_requires_portfolio": True,
        **changes,
    }


class OutreachRegressionTests(unittest.TestCase):
    def assert_unconfirmed(self, item, phrase):
        result = validate_outreach(item)
        self.assertFalse(result["ok"])
        matches = [issue["match"] for issue in result["issues"]
                   if issue["code"] == "unconfirmed_material_promise" and issue["level"] == "error"]
        self.assertTrue(any(phrase in match for match in matches), matches)
        for match in matches:
            self.assertIn(match, item["message"])

    def test_local_project_and_documentation_do_not_authorize_sharing(self):
        self.assertEqual(validate_outreach(local_project()), {"ok": True, "issues": []})
        for sentence in ("目前不能发录屏，也不方便演示。", "项目能本地运行，但没有录屏可以发。"):
            self.assertTrue(validate_outreach(local_project(message=LOCAL_PROJECT_MESSAGE + sentence))["ok"])

        for phrase in (
            "可以发", "可发", "发您", "发给您", "发一份", "发个", "附上", "附给您",
            "方便演示", "可以演示", "给您演示", "线上演示", "现场演示", "发录屏", "录屏发您",
            "后续补给您", "稍后补发", "回头补发", "整理好发您", "稍后发您", "回头发您", "晚点发您",
            "可以提供作品", "可以提供演示", "可以提供录屏", "可以提供PDF", "可以提供链接",
            "可以把部署文档发给您", "给您做个演示", "可以在面试时演示", "可以给您录屏",
        ):
            with self.subTest(phrase=phrase):
                self.assert_unconfirmed(local_project(message=LOCAL_PROJECT_MESSAGE + phrase + "。"), phrase)

    def test_jd_requires_portfolio_reminder_and_never_authorizes_a_promise(self):
        for notes in ("", "岗位要求附作品集。", "岗位要求附作品集，建议准备面试。",
                      ["岗位要求附作品集", "岗位需要沟通能力"]):
            with self.subTest(notes=notes):
                result = validate_outreach(design_job(analysis_notes=notes))
                self.assertTrue(result["ok"])
                self.assertEqual([(issue["level"], issue["code"]) for issue in result["issues"]],
                                 [("warning", "missing_portfolio_reminder")])

        for notes in (PORTFOLIO_REMINDER, ["岗位要求附作品集。", "请在投递前准备可外发材料。"]):
            with self.subTest(notes=notes):
                self.assertEqual(validate_outreach(design_job(analysis_notes=notes)), {"ok": True, "issues": []})
                self.assert_unconfirmed(
                    design_job(analysis_notes=notes, message=DESIGN_MESSAGE + "我可以发一份作品集。"),
                    "可以发一份作品集",
                )

    def test_confirmed_pdf_does_not_authorize_other_materials_or_unbound_promises(self):
        for confirmed in (["PDF"], [{"type": "pdf", "label": "作品集PDF"}]):
            with self.subTest(confirmed=confirmed):
                approved = design_job(confirmed_shareable_materials=confirmed)
                for phrase in ("我可以发一份作品集PDF。", "作品集 PDF 我可以发给您。", "稍后补发这份 PDF。"):
                    self.assertEqual(validate_outreach({**approved, "message": DESIGN_MESSAGE + phrase}),
                                     {"ok": True, "issues": []})

                for addition, match in (
                    ("并发个录屏", "发个录屏"),
                    ("，也方便演示", "方便演示"),
                    ("，后续补给您", "后续补给您"),
                    ("并稍后发您", "稍后发您"),
                    ("，录屏发您", "录屏发您"),
                    ("和录屏", "可以发一份作品集PDF和录屏"),
                    ("、项目文档和链接", "可以发一份作品集PDF、项目文档和链接"),
                    ("，录屏", "可以发一份作品集PDF，录屏"),
                    ("，还有一份配套的录屏", "还有一份配套的录屏"),
                    ("和安装包", "可以发一份作品集PDF和安装包"),
                    ("链接", "可以发一份作品集PDF链接"),
                ):
                    with self.subTest(addition=addition):
                        item = {**approved, "message": DESIGN_MESSAGE + "我可以发一份作品集PDF" + addition + "。"}
                        self.assert_unconfirmed(item, match)

        for confirmation, phrase in (
            (["PDF", "录屏"], "可以发作品集PDF和录屏。"),
            (["PDF", "video"], "可以发作品集PDF，录屏发您。"),
            (["link"], "我可以提供公开链接。"),
            ([{"type": "pdf", "label": "设计案例手册"}], "我可以发一份设计案例手册。"),
        ):
            with self.subTest(phrase=phrase):
                item = design_job(confirmed_shareable_materials=confirmation, message=DESIGN_MESSAGE + phrase)
                self.assertTrue(validate_outreach(item)["ok"])

    def test_multiple_jobs_validate_each_opening_fact_and_promise(self):
        custom = design_job(
            custom_opening="招聘负责人您好！",
            message="招聘负责人您好！我为社区活动做了报名页原型，优化了移动端报名流程。",
            analysis_notes=PORTFOLIO_REMINDER,
        )
        analyst = {
            "message": "HR您好，我做了两年的订单分析，用 SQL 核对月度退款率。",
            "source_facts": ["两年订单分析", "用 SQL 核对退款率"],
            "cited_facts": ["两年订单分析", "用 SQL 核对退款率"],
        }
        result = validate_batch([local_project(), custom, analyst])
        self.assertTrue(result["ok"])
        self.assertEqual(result["issues"], [])
        self.assertEqual([row["index"] for row in result["results"]], [0, 1, 2])

        default_invalid = local_project(message="您好，我做过仓库盘点工具。")
        custom_invalid = {**custom, "message": DESIGN_MESSAGE, "cited_facts": [DESIGN_FACT, LOCAL_PROJECT_FACT]}
        analyst_invalid = {
            **analyst,
            "message": analyst["message"] + "晚点发您录屏。",
            "cited_facts": ["五年订单分析", "用 SQL 核对退款率", "将退款率降低 30%"],
        }
        result = validate_batch([default_invalid, custom_invalid, analyst_invalid])
        self.assertFalse(result["ok"])
        self.assertEqual([(issue["index"], issue["code"]) for issue in result["issues"]], [
            (0, "invalid_opening"),
            (1, "invalid_opening"), (1, "unverified_fact"),
            (2, "unverified_fact"), (2, "unverified_fact"), (2, "unconfirmed_material_promise"),
        ])
        self.assertEqual([issue["fact"] for issue in result["issues"] if issue["code"] == "unverified_fact"],
                         [LOCAL_PROJECT_FACT, "五年订单分析", "将退款率降低 30%"])
        self.assertEqual(result["results"][2]["issues"][-1]["match"], "晚点发您录屏")

        duplicate = validate_batch([local_project(), custom, local_project()])
        self.assertTrue(duplicate["ok"])
        self.assertEqual([(issue["level"], issue["code"], issue["index"], issue["duplicate_of"])
                          for issue in duplicate["issues"]], [("warning", "duplicate_message", 2, 0)])

    def test_default_opening_requires_immediate_experience(self):
        for message in (
            "HR您好，我做了", "HR您好，我做过……", "HR您好，我做过，一个仓库盘点工具。",
            "HR您好，我做过一个项目。", "HR您好，我做了XXX项目。", "前缀 HR您好，我做过仓库盘点工具。",
        ):
            with self.subTest(message=message):
                result = validate_outreach({"message": message})
                self.assertFalse(result["ok"])
                self.assertEqual([issue["code"] for issue in result["issues"]], ["invalid_opening"])


class OutreachCLITests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(temporary_directory(self))

    def run_cli(self, data, *, raw=False, use_home_path=False):
        input_file = self.directory / "岗位输入.json"
        input_file.write_text(data if raw else json.dumps(data, ensure_ascii=False), encoding="utf-8")
        input_arg = f"~/{input_file.name}" if use_home_path else str(input_file)
        env = {**os.environ, "PYTHONIOENCODING": "ascii", "HOME": str(self.directory),
               "USERPROFILE": str(self.directory)}
        process = subprocess.run(
            [sys.executable, str(CLI), "validate", "--input", input_arg],
            cwd=self.directory, env=env, capture_output=True, check=False,
            timeout=15,
        )
        stderr_lines = [
            line for line in process.stderr.decode("utf-8", errors="replace").splitlines()
            if not line.startswith("Failed to find real location of ")
        ]
        self.assertEqual(stderr_lines, [])
        return process.returncode, json.loads(process.stdout.decode("utf-8")), process.stdout

    def test_single_and_warning_only_batch_exit_zero_with_utf8_json(self):
        code, result, _ = self.run_cli(local_project())
        self.assertEqual(code, 0)
        self.assertEqual(result, {"ok": True, "issues": []})

        code, result, stdout = self.run_cli([local_project(), design_job()])
        self.assertEqual(code, 0)
        self.assertTrue(result["ok"])
        self.assertEqual(result["issues"][0]["level"], "warning")
        self.assertIn("岗位要求附作品".encode("utf-8"), stdout)

    def test_batch_with_one_error_exits_one_and_reports_exact_job_and_phrase(self):
        invalid = design_job(message=DESIGN_MESSAGE + "我可以附上作品集。", analysis_notes=PORTFOLIO_REMINDER)
        code, result, stdout = self.run_cli([local_project(), invalid])
        self.assertEqual(code, 1)
        self.assertFalse(result["ok"])
        self.assertTrue(result["results"][0]["ok"])
        self.assertFalse(result["results"][1]["ok"])
        self.assertEqual([(issue["index"], issue["code"], issue["match"]) for issue in result["issues"]],
                         [(1, "unconfirmed_material_promise", "可以附上作品集")])
        self.assertIn("可以附上作品集".encode("utf-8"), stdout)

    def test_malformed_json_exits_one_with_json_error(self):
        code, result, _ = self.run_cli("{", raw=True)
        self.assertEqual(code, 1)
        self.assertEqual(result["issues"][0]["code"], "invalid_input")

    def test_input_path_expands_home_directory(self):
        code, result, _ = self.run_cli(local_project(), use_home_path=True)
        self.assertEqual(code, 0)
        self.assertEqual(result, {"ok": True, "issues": []})


if __name__ == "__main__":
    unittest.main()
