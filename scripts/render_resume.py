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


def render_resume(resume_data, output_path, template=None, *, register=False, track=None,
                  target_company=None, home=None):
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
        if not isinstance(data.setdefault(key, []), list):
            raise ValueError(f"{key} 应为 JSON 数组")
    for index, section in enumerate(data["sections"]):
        if not isinstance(section, dict):
            raise ValueError(f"sections[{index}] 应为 JSON 对象")
    template = template or meta.get("template") or "classic"
    if not isinstance(template, str) or template not in TEMPLATES:
        raise ValueError("未知简历模板")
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
    render.add_argument("--track")
    render.add_argument("--target-company")
    extract = commands.add_parser("extract")
    extract.add_argument("html")
    scan = commands.add_parser("scan-materials")
    scan.add_argument("directory")
    args = parser.parse_args(argv)
    try:
        if args.command == "render":
            result = render_resume(args.input, args.output, args.template, register=args.register,
                                   track=args.track, target_company=args.target_company)
        elif args.command == "extract":
            result = extract_resume_data(args.html)
        else:
            result = scan_materials_dir(args.directory)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
        print_json({"error": "无法处理简历或材料目录，请检查路径、数据格式和文件权限。"})
        return 1
    print_json(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
