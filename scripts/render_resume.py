"""Render and extract self-contained HTML resumes and scan material filenames."""

import argparse
from copy import deepcopy
from html import escape
from html.parser import HTMLParser
import json
import math
import os
from pathlib import Path
import re
import stat

if __package__:
    from ._storage import data_home, parse_json, print_json, write_text
    from .resume_registry import register_resume, validate_registration
else:
    from _storage import data_home, parse_json, print_json, write_text
    from resume_registry import register_resume, validate_registration


TEMPLATES = {
    "classic": "classic-single.html",
    "executive": "executive-formal.html",
    "modern": "modern-twocol.html",
}
TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "templates"
MIN_FONT_SIZE_PX = 13.0
MIN_LINE_HEIGHT = 1.45
IGNORED_DIRS = frozenset({
    "node_modules", "dist", "build", ".git", "__pycache__", ".venv", "venv", "vendor",
    "target", ".next", ".nuxt", "coverage", ".ssh", ".aws", ".gnupg", ".kube", ".docker",
    ".job-skills",
})
MAX_PHOTO_BYTES = 3 * 1024 * 1024
SENSITIVE_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".env", ".jks", ".keystore", ".kdbx",
                      ".ovpn", ".ppk", ".p8", ".pk8")
SENSITIVE_FILENAMES = frozenset({
    ".envrc", ".npmrc", ".pypirc", ".netrc", ".git-credentials", ".htpasswd", ".pgpass",
})
SENSITIVE_NAMES = ("secret", "credential", "password", "token", "apikey", "api_key", "api-key",
                   "private_key", "privatekey")
SSH_KEY_PREFIXES = ("id_rsa", "id_ed25519", "id_ecdsa", "id_dsa", "id_xmss")
SCRIPT_ESCAPES = str.maketrans({
    "<": r"\u003c", ">": r"\u003e", "&": r"\u0026",
    "\u2028": r"\u2028", "\u2029": r"\u2029",
})

_DATA_TAG = re.compile(r'(<script id="resume-data" type="application/json">).*?(</script>)', re.DOTALL)
_TITLE_TAG = re.compile(r"(<title>).*?(</title>)", re.DOTALL)
_TEMPLATE_ATTR = re.compile(r'(\bid="resume-sheet"\s+data-template=")[^"]*(")')
_PHOTO_DATA_URL = re.compile(r"data:image/(?:png|jpeg|jpg|webp|gif);base64,([A-Za-z0-9+/]+)(={0,2})",
                             re.IGNORECASE | re.ASCII)
_BOLD_SPAN = re.compile(r"\*\*(?!\s*\*\*)[^*\r\n]+?\*\*")
_DIMENSION_HEADING = re.compile(r"^\*\*(?!\s*\*\*)[^*\r\n]+?\*\*")
_METRIC_TOKEN = re.compile(
    r"(?<!\d)\d+(?:\.\d+)?(?:\s*(?:%|％|倍|个百分点|秒|ms|毫秒|分钟|小时|万|千|百|亿|次|条|道|个|家|人|元|万元|GB|MB|TB|KB|QPS|TPS)\+?|\+)",
    re.IGNORECASE,
)
_PLACEHOLDER_TOKEN = re.compile(r"\[待补充[^\[\]\r\n]*\]")
_VAGUE_RESULT = re.compile(
    r"(?:缩短|降低|减少|提升|提高|优化了?[^，。；\n]{0,10}(?:成本|效率|耗时|时延|体验|准确率|转化|留存|采纳率|压力)|"
    r"采纳率不错|部分[^，。；\n]{0,8}自动处理|减轻[^，。；\n]{0,8}压力|效果显著|明显改善)"
)


class ResumeQualityError(ValueError):
    """Raised when strict resume rendering fails quality validation."""

    def __init__(self, issues):
        self.issues = issues
        super().__init__("简历质量门禁未通过，请先按 issues 修正结构、维度小标题与量化数据。")


def _bounded_number(value, default, minimum, maximum):
    try:
        number = float(value) if not isinstance(value, bool) else default
    except (ValueError, TypeError, OverflowError):
        return default
    return round(max(minimum, min(maximum, number)), 2) if math.isfinite(number) else default


def _json_for_script(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2).translate(SCRIPT_ESCAPES)


def _replace(html, pattern, value):
    html, count = pattern.subn(lambda match: match[1] + value + match[2], html)
    if count != 1:
        raise ValueError("HTML 模板缺少唯一的简历占位位置")
    return html


def _valid_photo(photo):
    if not isinstance(photo, str):
        return False
    match = _PHOTO_DATA_URL.fullmatch(photo)
    if match is None:
        return False
    payload, padding = match.groups()
    if padding:
        if (len(payload) + len(padding)) % 4 != 0:
            return False
        decoded_bytes = (len(payload) + len(padding)) * 3 // 4 - len(padding)
    else:
        if len(payload) % 4 == 1:
            return False
        decoded_bytes = len(payload) * 3 // 4
    return 0 < decoded_bytes <= MAX_PHOTO_BYTES


def _quality_issue(level, code, message, **details):
    return {"level": level, "code": code, "message": message, **details}


# Keep this grammar in sync with normalizeSafeUrl in the standalone templates.
_EXTERNAL = re.compile(
    r"(?:https?://)?(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"[a-z]{2,63}(?::([0-9]{1,5}))?(?:[/?#].*)?", re.I | re.ASCII
)


def _safe_url(value):
    if not isinstance(value, str) or re.search(r"[\s\x00-\x1f\x7f-\x9f\ufeff\\]", value):
        return False
    match = _EXTERNAL.fullmatch(value)
    return bool(match and int(match[1] or 0) <= 65535)


def _link_issues(profile, sections):
    def check(value, path):
        if not _safe_url(value):
            yield _quality_issue("error", "invalid_link_url", f"{path} 不是安全的 HTTP(S) 外链。", path=path)

    links = profile.get("links")
    for i, link in enumerate(links if isinstance(links, list) else []):
        if not isinstance(link, dict):
            continue
        value = link.get("value")
        if "url" in link:
            yield from check(link["url"], f"profile.links[{i}].url")
        elif isinstance(value, str) and not _safe_url(value):
            # Free text is allowed, but do not silently accept disguised schemes.
            compact = re.sub(r"[\s\x00-\x1f\x7f-\x9f\ufeff]", "", value)
            if re.match(r"^(?:[a-zA-Z][a-zA-Z0-9+.-]*:|[/\\]{2})", compact):
                yield from check(value, f"profile.links[{i}].value")

    for i, section in enumerate(sections):
        if not isinstance(section, dict) or section.get("type") != "timeline":
            continue
        items = section.get("items")
        for j, item in enumerate(items if isinstance(items, list) else []):
            if not isinstance(item, dict):
                continue
            path = f"sections[{i}].items[{j}]"
            for key in ("links", "link", "url"):
                if key not in item:
                    continue
                entries = item[key] if key == "links" else [item[key]]
                if not isinstance(entries, list):
                    yield from check(None, f"{path}.{key}")
                    continue
                for k, entry in enumerate(entries):
                    value = entry.get("url") if key != "url" and isinstance(entry, dict) else entry
                    suffix = f"[{k}]" if key == "links" else ""
                    yield from check(value, f"{path}.{key}{suffix}")


def validate_resume_quality(resume_data):
    """Check structured resume JSON against module1 density, anchoring, and anti-bloat rules."""
    if isinstance(resume_data, (str, os.PathLike)):
        source = Path(resume_data).expanduser().resolve()
        resume_data = parse_json(source.read_text(encoding="utf-8-sig"))
    if not isinstance(resume_data, dict):
        raise ValueError("简历 JSON 应包含一个对象")

    issues = []
    raw_meta = resume_data.get("meta")
    if raw_meta is not None and not isinstance(raw_meta, dict):
        issues.append(_quality_issue("error", "invalid_meta", "meta 应为 JSON 对象。"))
    raw_profile = resume_data.get("profile")
    if raw_profile is not None and not isinstance(raw_profile, dict):
        issues.append(_quality_issue("error", "invalid_profile", "profile 应为 JSON 对象。"))
    raw_summary = resume_data.get("summary")
    if raw_summary is not None and not isinstance(raw_summary, list):
        issues.append(_quality_issue("error", "invalid_summary", "summary 应为 JSON 数组。"))
    profile = raw_profile if isinstance(raw_profile, dict) else {}
    summary_box = resume_data.get("summaryBox")
    if not isinstance(summary_box, str) or len("".join(summary_box.split())) < 20:
        issues.append(_quality_issue(
            "error", "missing_summary_box",
            "缺少有效的顶部定位摘要卡 summaryBox（至少 20 字），请勿退回旧版纯列表摘要。",
        ))
        summary_text = ""
    else:
        summary_text = summary_box.strip()
        if not _BOLD_SPAN.search(summary_text):
            issues.append(_quality_issue(
                "error", "missing_summary_bold",
                "summaryBox 缺少 **加粗** 关键成果或核心定位锚点。",
            ))

    sections = resume_data.get("sections")
    if not isinstance(sections, list):
        issues.append(_quality_issue("error", "invalid_sections", "sections 必须为 JSON 数组。"))
        sections = []

    timeline_sections = []
    for sec_idx, section in enumerate(sections):
        if not isinstance(section, dict):
            issues.append(_quality_issue("error", "invalid_section", f"sections[{sec_idx}] 应为 JSON 对象。"))
            continue
        sec_type = section.get("type")
        sec_title = section.get("title") or f"sections[{sec_idx}]"
        if sec_type == "timeline":
            timeline_sections.append((sec_idx, section))
        elif sec_type == "education":
            edu_items = section.get("items")
            edu_line = profile.get("eduLine")
            if isinstance(edu_items, list) and len(edu_items) == 1 and not (isinstance(edu_line, str) and edu_line.strip()):
                issues.append(_quality_issue(
                    "warning", "fragmented_education_section",
                    "单条教育背景建议融合进 profile.eduLine，避免底部出现碎片化单行模块。",
                    section=sec_title,
                ))
        elif sec_type not in ("skills", "highlights"):
            bullets = section.get("bullets")
            if isinstance(bullets, list) and len(bullets) <= 1:
                issues.append(_quality_issue(
                    "warning", "fragmented_short_section",
                    f"模块「{sec_title}」仅有 {len(bullets)} 条内容，建议合并至主力板块避免碎片化。",
                    section=sec_title,
                ))

    issues.extend(_link_issues(profile, sections))
    if len(timeline_sections) >= 2:
        for index in range(timeline_sections[0][0] + 1, timeline_sections[-1][0]):
            section = sections[index]
            if isinstance(section, dict) and section.get("type") == "skills":
                issues.append(_quality_issue(
                    "warning", "skills_splits_timeline_sections",
                    "建议将技能移到经历模块之后，保持经历连续。", section_index=index,
                ))

    total_timeline_items = 0
    total_highlights = 0
    body_has_bold_anchor = False
    body_has_metric_or_placeholder = False
    body_has_metric = False

    for sec_idx, section in timeline_sections:
        sec_title = section.get("title") or f"sections[{sec_idx}]"
        items = section.get("items")
        if not isinstance(items, list):
            issues.append(_quality_issue(
                "error", "invalid_timeline_items",
                f"「{sec_title}」的 items 应为 JSON 数组。",
                section=sec_title,
            ))
            continue
        if not items:
            continue
        dated = [isinstance(it, dict) and isinstance(it.get("period"), str)
                 and bool(it["period"].strip()) for it in items]
        has_dates = any(dated)
        for item_idx, item in enumerate(items):
            if not isinstance(item, dict):
                issues.append(_quality_issue(
                    "error", "invalid_timeline_item",
                    f"「{sec_title}」第 {item_idx + 1} 条经历应为 JSON 对象。",
                    section=sec_title, item_index=item_idx,
                ))
                continue
            if has_dates and not dated[item_idx]:
                issues.append(_quality_issue(
                    "warning", "missing_timeline_period",
                    f"「{sec_title}」第 {item_idx + 1} 条缺少时间，请核实后补充。",
                    section=sec_title, item_index=item_idx,
                ))
            total_timeline_items += 1
            org = item.get("organization") or f"第 {item_idx + 1} 条经历"
            subtitle = item.get("subtitle")
            if not isinstance(subtitle, str) or not subtitle.strip():
                issues.append(_quality_issue(
                    "error", "missing_timeline_subtitle",
                    f"「{org}」缺少第二行主题色副标 subtitle（需写明业务域与核心职责）。",
                    section=sec_title, item_index=item_idx, organization=org,
                ))
            highlights = item.get("highlights")
            if not isinstance(highlights, list):
                issues.append(_quality_issue(
                    "error", "invalid_timeline_highlights",
                    f"「{org}」的 highlights 应为字符串数组。",
                    section=sec_title, item_index=item_idx, organization=org,
                ))
                continue
            valid_count = 0
            missing_heading_indices = []
            for hl_idx, raw_text in enumerate(highlights):
                if not isinstance(raw_text, str) or not raw_text.strip():
                    issues.append(_quality_issue(
                        "error", "invalid_highlight",
                        f"「{org}」第 {hl_idx + 1} 条要点必须为非空字符串。",
                        section=sec_title, item_index=item_idx, highlight_index=hl_idx, organization=org,
                    ))
                    continue
                valid_count += 1
                total_highlights += 1
                text = raw_text.strip()
                heading = _DIMENSION_HEADING.match(text)
                if not heading:
                    missing_heading_indices.append(hl_idx)
                    rest = text
                else:
                    rest = text[heading.end():]
                if _BOLD_SPAN.search(rest):
                    body_has_bold_anchor = True
                has_metric = bool(_METRIC_TOKEN.search(rest))
                has_placeholder = bool(_PLACEHOLDER_TOKEN.search(rest))
                if has_metric:
                    body_has_metric = True
                    body_has_metric_or_placeholder = True
                elif has_placeholder:
                    body_has_metric_or_placeholder = True
                elif _VAGUE_RESULT.search(rest):
                    issues.append(_quality_issue(
                        "warning", "unquantified_vague_result",
                        f"「{org}」第 {hl_idx + 1} 条包含模糊成果词但缺少量化数字或 [待补充具体数据] 占位。",
                        section=sec_title, item_index=item_idx, highlight_index=hl_idx, organization=org,
                    ))
            if valid_count < 2:
                issues.append(_quality_issue(
                    "error", "thin_timeline_highlights",
                    f"「{org}」仅有 {valid_count} 条要点，核心经历需包含至少 2 条结构化要点。",
                    section=sec_title, item_index=item_idx, organization=org,
                ))
            if missing_heading_indices:
                issues.append(_quality_issue(
                    "error", "missing_dimension_heading",
                    f"「{org}」有 {len(missing_heading_indices)} 条要点未以 **维度小标题** 开头。",
                    section=sec_title, item_index=item_idx, organization=org,
                    highlight_indices=missing_heading_indices,
                ))

    if total_timeline_items == 0:
        issues.append(_quality_issue(
            "error", "missing_timeline_section",
            "缺少包含核心经历条目的 timeline 模块。",
        ))
    else:
        if total_highlights > 0 and not body_has_bold_anchor:
            issues.append(_quality_issue(
                "error", "missing_bold_anchors",
                "经历要点正文缺少 **核心数字/技术栈/成果** 加粗锚点（不能全篇零加粗）。",
            ))
        if summary_text and _METRIC_TOKEN.search(summary_text) and not body_has_metric:
            issues.append(_quality_issue(
                "error", "summary_metrics_dropped_from_body",
                "summaryBox 包含量化数字但经历正文缺少量化指标，严禁“把数字抽到摘要却把正文写空”。",
            ))
        elif total_highlights > 0 and not body_has_metric_or_placeholder:
            issues.append(_quality_issue(
                "error", "missing_timeline_metrics",
                "经历要点既无真实量化指标也无 [待补充具体数据] 占位，请补充原简历数据或显式占位。",
            ))

    return {"ok": all(issue["level"] != "error" for issue in issues), "issues": issues}


def render_resume(resume_data, output_path, template=None, *, register=False, track=None,
                  target_company=None, home=None, strict=False):
    """Render a JSON object or JSON file to HTML and optionally register the output."""
    output = Path(output_path).expanduser().resolve()
    if output == TEMPLATE_DIR or TEMPLATE_DIR in output.parents:
        raise ValueError("请将简历输出到内置模板目录之外")
    if isinstance(resume_data, (str, os.PathLike)):
        source = Path(resume_data).expanduser().resolve()
        if source == output:
            raise ValueError("输入 JSON 和输出 HTML 必须使用不同的路径")
        resume_data = parse_json(source.read_text(encoding="utf-8-sig"))
    if not isinstance(resume_data, dict):
        raise ValueError("简历 JSON 应包含一个对象")
    data = deepcopy(resume_data)
    meta = data.setdefault("meta", {})
    profile = data.setdefault("profile", {})
    if not isinstance(meta, dict) or not isinstance(profile, dict):
        raise ValueError("meta 和 profile 应为 JSON 对象")
    photo = profile.get("photo")
    if photo is not None and photo != "" and not _valid_photo(photo):
        raise ValueError("profile.photo 必须是有效的 Base64 图片数据 URL")
    for key in ("summary", "sections"):
        if not isinstance(data.get(key, []), list):
            raise ValueError(f"{key} 应为 JSON 数组")
    for index, section in enumerate(data.get("sections", [])):
        if not isinstance(section, dict):
            raise ValueError(f"sections[{index}] 应为 JSON 对象")
    template = template or meta.get("template") or "classic"
    if not isinstance(template, str) or template not in TEMPLATES:
        raise ValueError("未知简历模板")
    if not strict:
        invalid = next(_link_issues(profile, data.get("sections", [])), None)
        if invalid:
            raise ValueError("invalid_link_url: " + invalid["message"])
    quality = validate_resume_quality(data) if strict else None
    if strict and not quality["ok"]:
        raise ResumeQualityError(quality["issues"])
    title = meta.get("docTitle")
    if not isinstance(title, str) or not title.strip():
        name = profile.get("name")
        title = f"{name.strip()} - 简历" if isinstance(name, str) and name.strip() else "个人简历 - Sept-find-job"
    meta.update({
        "template": template,
        "docTitle": title,
        "fontSizePx": _bounded_number(meta.get("fontSizePx"), 13.5, MIN_FONT_SIZE_PX, 14.8),
        "lineHeight": _bounded_number(meta.get("lineHeight"), 1.55, MIN_LINE_HEIGHT, 1.72),
    })

    html = (TEMPLATE_DIR / TEMPLATES[template]).read_text(encoding="utf-8-sig")
    html = _replace(html, _TITLE_TAG, escape(title))
    html = _replace(html, _TEMPLATE_ATTR, template)
    html = _replace(html, _DATA_TAG, "\n" + _json_for_script(data) + "\n  ")
    if register:
        validate_registration(output, title, track, target_company, template, home=home)
    write_text(output, html)
    result = {"output_path": str(output), "template": template, "title": title,
              "limit_warning": False, "warning_message": "", "suggested_masters": []}
    if strict:
        result.update({"quality_ok": quality["ok"], "quality_issues": quality["issues"]})
    if register:
        result.update(register_resume(output, title, track, target_company, template, home=home))
    return result


class _ResumeDataParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.blocks = []
        self.current = None

    def handle_starttag(self, tag, attrs):
        if tag == "script" and dict(attrs).get("id") == "resume-data":
            self.current = []

    def handle_data(self, data):
        if self.current is not None:
            self.current.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self.current is not None:
            self.blocks.append("".join(self.current))
            self.current = None


def extract_resume_data(html_path):
    """Parse the embedded JSON object from a source or browser-exported resume."""
    parser = _ResumeDataParser()
    parser.feed(Path(html_path).expanduser().read_text(encoding="utf-8-sig"))
    parser.close()
    if len(parser.blocks) != 1 or parser.current is not None:
        raise ValueError("HTML 应包含唯一且完整的 resume-data script 标签")
    data = parse_json(parser.blocks[0])
    if not isinstance(data, dict):
        raise ValueError("resume-data 应包含一个 JSON 对象")
    return data


def _sensitive(name):
    name = name.casefold()
    return (name in SENSITIVE_FILENAMES or name.startswith((".env.", *SSH_KEY_PREFIXES)) or
            name.endswith(SENSITIVE_SUFFIXES) or any(word in name for word in SENSITIVE_NAMES))


def _excluded(name):
    return name.casefold() in IGNORED_DIRS or _sensitive(name)


def _is_safe_type(path, matches):
    try:
        info = path.lstat()
    except OSError:
        return False
    return matches(info.st_mode) and not (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _excluded_data_homes():
    homes = set()
    try:
        homes.add(data_home())
        homes.add(data_home(resolve=False))
    except (OSError, RuntimeError):
        pass
    try:
        default_home = (Path.home() / ".job-skills")
        homes.add(default_home.absolute())
        homes.add(default_home.resolve())
    except (OSError, RuntimeError):
        pass
    return homes


def _under_excluded_home(path, excluded_homes):
    if not excluded_homes:
        return False
    candidates = {path.absolute()}
    try:
        candidates.add(path.resolve())
    except OSError:
        pass
    for candidate in candidates:
        if any(candidate == home or home in candidate.parents for home in excluded_homes):
            return True
    return False


def scan_materials_dir(directory):
    """List regular material files by relative path, without reading their contents."""
    root = Path(directory).expanduser().absolute()
    if not root.is_dir():
        raise ValueError("材料目录不存在或不可读取")
    excluded_homes = _excluded_data_homes()
    files = []
    if (_is_safe_type(root, stat.S_ISDIR) and
        not _under_excluded_home(root, excluded_homes) and
        not any(_excluded(part) for part in root.parts) and
        not any(_excluded(part) for part in root.resolve().parts)):
        for directory, subdirs, filenames in os.walk(root, followlinks=False):
            current = Path(directory)
            subdirs[:] = [name for name in subdirs
                          if not _excluded(name)
                          and not _under_excluded_home(current / name, excluded_homes)
                          and _is_safe_type(current / name, stat.S_ISDIR)]
            for name in filenames:
                path = current / name
                if not _excluded(name) and _is_safe_type(path, stat.S_ISREG):
                    files.append(path.relative_to(root).as_posix())
    files.sort(key=lambda name: (name.casefold(), name))
    return {"directory": str(root), "files": files, "count": len(files)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    render = commands.add_parser("render")
    render.add_argument("--input", required=True)
    render.add_argument("--output", required=True)
    render.add_argument("--template", choices=TEMPLATES)
    render.add_argument("--register", action="store_true")
    render.add_argument("--strict", action="store_true")
    render.add_argument("--track")
    render.add_argument("--target-company")
    validate = commands.add_parser("validate")
    validate.add_argument("--input", required=True)
    extract = commands.add_parser("extract")
    extract.add_argument("html")
    scan = commands.add_parser("scan-materials")
    scan.add_argument("directory")
    args = parser.parse_args(argv)
    try:
        if args.command == "render":
            result = render_resume(args.input, args.output, args.template, register=args.register,
                                   track=args.track, target_company=args.target_company, strict=args.strict)
        elif args.command == "validate":
            result = validate_resume_quality(args.input)
            print_json(result)
            return int(not result["ok"])
        elif args.command == "extract":
            result = extract_resume_data(args.html)
        else:
            result = scan_materials_dir(args.directory)
    except ResumeQualityError as error:
        print_json({"error": str(error), "quality_ok": False, "quality_issues": error.issues})
        return 1
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
        print_json({"error": "无法处理简历或材料目录，请检查路径、数据格式和文件权限。"})
        return 1
    print_json(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
