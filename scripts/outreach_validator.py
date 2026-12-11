"""Validate first-contact recruiting messages against user-supplied evidence."""

import argparse
import json
from pathlib import Path
import re
import unicodedata

if __package__:
    from ._storage import parse_json, print_json
else:
    from _storage import parse_json, print_json


_DEFAULT_OPENING = re.compile(r"HR您好，我做(?:了|过)")
_FIRST_CLAUSE = re.compile(r"[，,。；;！!？?\n]")
_GENERIC_EXPERIENCE = re.compile(
    r"(?:一些|一个|几个|多个|相关|不少|很多|某个|这[些个]|那[些个]|该|一[项份])*"
    r"(?:项目|工作|事情|任务|实践|尝试|东西|经验|经历|内容|案例|事)?"
)
_PLACEHOLDER = re.compile(r"(?:[xXｘＸ]{2,}|某某|待补充|占位符|TODO)(?![a-zA-Z])", re.IGNORECASE)

# Match material names in order of specificity. For example, 作品集 PDF is one PDF.
_MATERIAL_NAMES = {
    "link": r"(?:(?:作品集|公开)?[ \t]*(?:PDF|ＰＤＦ)[ \t]*的?|"
            r"项目|作品集|作品|公开|在线|线上|演示|预览|下载|网盘|录屏|视频)?链接"
            r"|网址|(?<![a-z])URL(?![a-z])|https?://[^\s，,。；;！？、]+",
    "pdf": r"(?:(?:作品集|作品|项目介绍|项目说明|案例报告|简历|文档|报告)\s*[（(]?\s*)?"
           r"(?<![a-z0-9])(?:PDF|ＰＤＦ)(?![a-z0-9])(?:[）)]|(?:格式的?|版的?)(?:作品集|作品|简历|文档)?)?",
    "recording": r"(?:项目|操作|线上演示|现场演示|演示|屏幕|视频)?(?:录屏|录像|录影|视频)(?:文件)?",
    "online_demo": r"(?:线上|在线|远程)演示",
    "onsite_demo": r"(?:现场|当面)演示",
    "demo": r"(?:项目|产品|功能)?(?:演示|展示)|(?<![a-z0-9])demo(?![a-z0-9])",
    "portfolio": r"作品集|作品|案例集|样稿|样例",
    "resume": r"个人简历|简历",
    "source_code": r"项目源码|源代码|源码|代码仓库|代码",
    "document": r"(?:项目|技术|说明|设计|部署)?文档|项目说明|项目资料|报告",
    "slides": r"(?<![a-z0-9])PPTX?(?![a-z0-9])|幻灯片",
    "unspecified": r"附件|材料|资料",
}
_TYPE_ALIASES = {
    "链接": "link", "url": "link", "网址": "link",
    "录屏": "recording", "录像": "recording", "视频": "recording", "video": "recording",
    "线上演示": "online_demo", "在线演示": "online_demo", "远程演示": "online_demo",
    "现场演示": "onsite_demo", "当面演示": "onsite_demo", "演示": "demo",
    "作品集": "portfolio", "作品": "portfolio", "简历": "resume",
    "源码": "source_code", "源代码": "source_code", "code": "source_code",
    "文档": "document", "项目文档": "document", "doc": "document",
    "ppt": "slides", "pptx": "slides", "幻灯片": "slides",
}

_RECIPIENT = r"(?:给(?:您|你|HR|贵司)|您|你|给对方)(?:看看|看)?"
_QUANTITY = r"(?:[一两二三几]?[份个段套张条]|[一两二三几]部|[这那]份)"
_INTENT = (
    r"(?:可以|能够|能|可|方便|愿意|愿|会|将|打算|计划|后续|随后|稍后|回头|"
    r"晚点|过会儿|之后|整理(?:好|完)(?:之后|后)?|另外|一并|一起|再|就|也|还)"
)
_MODE = r"线上|在线|远程|现场|当面"
_DEMO_NOUN = r"录屏|视频|链接|文档|资料|报告|平台|功能|模块|系统|页面|流程|工具|方案|用的"
_ACTIONS = re.compile(
    rf"(?:(?:{_INTENT}|{_RECIPIENT})[ \t]*){{1,4}}(?:在面试时|面试时|当场|做(?:个|一次)?)?"
    rf"(?P<demo_mode>{_MODE})?[ \t]*(?:演示|展示)"
    rf"(?:[ \t]*(?:一下|{_RECIPIENT}))?"
    rf"|(?P<bare_demo_mode>{_MODE})[ \t]*演示(?!{_DEMO_NOUN})"
    rf"|(?:演示|展示)[ \t]*(?:一下|{_RECIPIENT})"
    rf"|(?:(?P<intent>(?:{_INTENT}[ \t]*){{1,4}})(?:直接|对外|向您|给您)?[ \t]*)?"
    rf"(?P<send>补发|附上|附给(?=您|你|HR)|附(?!近|件|和)|发送|转发|提供|分享|提交|上传|"
    rf"补(?={_RECIPIENT})|(?=给(?:您|你|HR|贵司))给|(?<![开研转重下引触发现爆颁群分批散])"
    rf"发(?!现|布|展|生|挥|表|言|起|明|掘|票))"
    rf"(?P<recipient>[ \t]*{_RECIPIENT})?(?P<quantity>[ \t]*{_QUANTITY})?",
    re.IGNORECASE,
)
_SENTENCE = re.compile(r"[^。；;！？!?\r\n]+")
_COMMA = re.compile(r"[，,]")
_NON_PROMISE = re.compile(
    rf"(?:不|无法|没法|没有办法|没有|没|尚未|未|无需|不用|不便|已经|曾经|此前|之前|曾|已)"
    rf"(?:[ \t]*(?:再|对外|直接|{_RECIPIENT}))*[ \t]*$",
    re.IGNORECASE,
)
_TARGET_LEAD = re.compile(
    rf"[ \t]*[:：]?[ \t]*(?:(?:{_RECIPIENT}|{_QUANTITY}|一下|现成的|完整的|公开的|可外发的|"
    r"我做的|我整理的|这个项目的|该项目的|项目的|配套的|对应的|供您参考的)[ \t]*){0,4}[《「『“\"（(]?[ \t]*",
    re.IGNORECASE,
)
_TARGET_CLOSE = re.compile(r"[ \t]*[》」』”\"）)]?[ \t]*")
_TARGET_SEPARATOR = re.compile(r"(?:[，,][ \t]*)?(?:以及|还有|外加|或者|和|与|及|或)|[、，,/／]")
_UNNAMED_TARGET = re.compile(r"[^，,、/／]+")
_CONVERSATION = re.compile(r"(?:与|和)?(?:您|你|贵司)(?:再|进一步|详细)?(?:聊|沟通|讨论|交流)")
_BEFORE_ACTION = re.compile(r"(?:我|这边|都|也|还|就|一并|一起|单独|[ \t])*")
_OBJECT_FIRST = re.compile(rf"(?:{_INTENT}[ \t]*){{0,4}}(?:把|将)[ \t]*$")
_REMINDER_MATERIAL = r"作品集?|案例|材料|录屏|演示|附件|链接|PDF"
_REMINDER_ADVICE = re.compile(
    rf"(?:尚未|还未|未|还没|没有|没|暂缺|暂无|缺少)[^。；\n]{{0,18}}(?:{_REMINDER_MATERIAL})"
    rf"|(?:建议|请|需要|需先|应先|记得|别忘|投递前)[^。；\n]{{0,24}}"
    rf"(?:准备|确认|补充|补齐|提供|附上|整理|核实)[^，,。；\n]{{0,18}}(?:{_REMINDER_MATERIAL})"
    rf"|(?:{_REMINDER_MATERIAL})[^，,。；\n]{{0,8}}(?:尚未|还未|未|还没|没)(?:确认|准备|提供|提交|附上)"
    rf"|(?:{_REMINDER_MATERIAL})[，,。；][ \t]*(?:请|建议|需要|需)[^，,。；\n]{{0,18}}"
    r"(?:准备|确认|补充|补齐|提供|附上|整理)(?=$|[，,。；、]|或)",
    re.IGNORECASE,
)


def _issue(level, code, message, **details):
    return {"level": level, "code": code, "message": message, **details}


def _invalid(field, expected):
    return _issue("error", "invalid_input", f"{field} 应为{expected}。", field=field)


def _result(issues):
    return {"ok": all(issue["level"] != "error" for issue in issues), "issues": issues}


def _has_valid_opening(message, custom_opening):
    if custom_opening is not None:
        return message.startswith(custom_opening)

    opening = _DEFAULT_OPENING.match(message)
    if opening is None:
        return False
    experience = _FIRST_CLAUSE.split(message[opening.end():], maxsplit=1)[0].strip()
    experience = experience.rstrip(" …。.!！?？:：、")
    if not experience or (not experience[0].isalnum() and experience[0] not in "《「『“\""):
        return False
    return (sum(character.isalnum() for character in experience) >= 2
            and _GENERIC_EXPERIENCE.fullmatch(experience) is None
            and _PLACEHOLDER.search(experience) is None)


def _read_strings(item, field, issues):
    values = item.get(field, [])
    if isinstance(values, list) and all(isinstance(value, str) for value in values):
        return values
    issues.append(_invalid(field, "字符串列表"))
    return []


def _confirmed_materials(values, issues):
    confirmed = set()
    labels = {}
    if not isinstance(values, list):
        issues.append(_invalid("confirmed_shareable_materials", "材料列表"))
        return confirmed, labels

    for index, value in enumerate(values):
        material_type = value.get("type") if isinstance(value, dict) else value
        label = value.get("label") if isinstance(value, dict) else None
        if (not isinstance(material_type, str) or not material_type.strip()
                or label is not None and not isinstance(label, str)):
            issues.append(_invalid(f"confirmed_shareable_materials[{index}]", "类型字符串或含 type 的对象"))
            continue
        key = unicodedata.normalize("NFKC", material_type).strip().casefold()
        key = _TYPE_ALIASES.get(key, key)
        confirmed.add(key)
        if key not in _MATERIAL_NAMES:
            labels[material_type.strip()] = key
        if label and label.strip():
            labels[label.strip()] = key
    return confirmed, labels


def _material_pattern(labels):
    names = dict(_MATERIAL_NAMES)
    for label, material_type in sorted(labels.items(), key=lambda entry: -len(entry[0])):
        literal = re.escape(label)
        if label[0].isascii() and label[0].isalnum():
            literal = r"(?<![a-z0-9])" + literal
        if label[-1].isascii() and label[-1].isalnum():
            literal += r"(?![a-z0-9])"
        if material_type in names:
            names[material_type] += "|" + literal
        else:
            names[material_type] = literal
    types = list(names)
    pattern = re.compile("|".join(f"(?P<m{index}>{names[key]})" for index, key in enumerate(types)), re.IGNORECASE)
    return pattern, types


def _material_list(text, start, end, pattern, types):
    found = []
    position = start
    separator = None
    while position < end:
        lead = _TARGET_LEAD.match(text, position, end)
        material = pattern.match(text, position, end) or pattern.match(text, lead.end(), end)
        if material is None:
            # A coordinated object without a recognized type needs its own confirmation.
            if separator and separator.group() not in {"，", ","}:
                unnamed = _UNNAMED_TARGET.match(text, lead.end(), end)
                if unnamed and not _CONVERSATION.match(text, lead.end(), end):
                    found.append(("unspecified", unnamed.start(), unnamed.end()))
            break
        close = _TARGET_CLOSE.match(text, material.end(), end)
        found.append((types[int(material.lastgroup[1:])], material.start(), close.end()))
        separator = _TARGET_SEPARATOR.match(text, close.end(), end)
        if separator is None:
            break
        position = separator.end()
    return found


def _materials_before(text, start, end, pattern, types):
    for comma in _COMMA.finditer(text, start, end):
        start = comma.end()
    for material in pattern.finditer(text, start, end):
        targets = _material_list(text, material.start(), end, pattern, types)
        if targets and _BEFORE_ACTION.fullmatch(text, targets[-1][2], end):
            return targets
    return []


def _demo_type(mode):
    if mode in ("线上", "在线", "远程"):
        return "online_demo"
    if mode in ("现场", "当面"):
        return "onsite_demo"
    return "demo"


def _material_promises(message, confirmed, labels):
    pattern, types = _material_pattern(labels)
    for sentence in _SENTENCE.finditer(message):
        actions = list(_ACTIONS.finditer(message, sentence.start(), sentence.end()))
        previous_end = sentence.start()
        for index, action in enumerate(actions):
            start, end = action.span()
            left = previous_end
            previous_end = end
            if _NON_PROMISE.search(message, left, start):
                continue

            verb = action["send"]
            if verb is None:
                targets = [(_demo_type(action["demo_mode"] or action["bare_demo_mode"]), start, end)]
            else:
                right = sentence.end()
                if index + 1 < len(actions):
                    right = actions[index + 1].start()
                    # A comma before the next action lets that action have its own object.
                    for comma in _COMMA.finditer(message, end, right):
                        right = comma.start()
                targets = _material_list(message, end, right, pattern, types)
                if targets:
                    previous_end = targets[-1][2]
                else:
                    targets = _materials_before(message, left, start, pattern, types)
                    if targets:
                        object_start = targets[0][1]
                        object_intro = _OBJECT_FIRST.search(message, left, object_start)
                        if object_intro:
                            object_start = object_intro.start()
                        if _NON_PROMISE.search(message, left, object_start):
                            continue
                        start = object_start
                if not targets:
                    explicit = (verb in {"补发", "附上"} or verb != "给" and action["recipient"] or action["quantity"]
                                or action["intent"] and verb in {"发", "发送", "转发"})
                    if not explicit:
                        continue

            missing = [key for key, _, _ in targets if key == "unspecified" or key not in confirmed]
            if not targets or missing:
                match_end = max(end, targets[-1][2]) if targets else end
                yield _issue(
                    "error", "unconfirmed_material_promise", "话术承诺了用户未确认可外发的材料或演示。",
                    match=message[start:match_end].rstrip(),
                    material_types=list(dict.fromkeys(missing)),
                )


def validate_outreach(item):
    """Validate one job dict and return an ``ok`` flag and ordered ``issues`` list."""
    issues = []
    if not isinstance(item, dict):
        return _result([_invalid("item", "岗位对象")])

    message = item.get("message")
    custom_opening = item.get("custom_opening")
    if "custom_opening" in item and (not isinstance(custom_opening, str) or not custom_opening.strip()):
        issues.append(_invalid("custom_opening", "非空字符串"))
        custom_opening = None
    if not isinstance(message, str) or not message.strip():
        issues.append(_invalid("message", "非空字符串"))
        message = ""
    elif not _has_valid_opening(message, custom_opening):
        issues.append(_issue("error", "invalid_opening", "请按指定开头起句，使用默认开头时紧接具体经历。"))

    sources = {fact.strip() for fact in _read_strings(item, "source_facts", issues) if fact.strip()}
    for fact in _read_strings(item, "cited_facts", issues):
        if fact.strip() not in sources:
            issues.append(_issue("error", "unverified_fact", "引用事实缺少出处。", fact=fact))

    confirmed, labels = _confirmed_materials(item.get("confirmed_shareable_materials", []), issues)
    issues.extend(_material_promises(message, confirmed, labels))

    notes = item.get("analysis_notes", [])
    if isinstance(notes, str):
        notes = [notes]
    elif not isinstance(notes, list) or not all(isinstance(note, str) for note in notes):
        issues.append(_invalid("analysis_notes", "字符串或字符串列表"))
        notes = []
    requires_portfolio = item.get("jd_requires_portfolio", False)
    if not isinstance(requires_portfolio, bool):
        issues.append(_invalid("jd_requires_portfolio", "布尔值"))
    elif requires_portfolio and not confirmed and not any(_REMINDER_ADVICE.search(note) for note in notes):
        issues.append(_issue("warning", "missing_portfolio_reminder", "岗位要求附作品，请在岗位分析中提醒用户准备或确认可外发材料。"))

    return _result(issues)


def validate_batch(items):
    """Validate a job list with zero-based ``index`` and ``duplicate_of`` positions."""
    if not isinstance(items, list):
        return {**_result([_invalid("items", "岗位列表")]), "results": []}

    results = []
    all_issues = []
    seen = {}
    for index, item in enumerate(items):
        issues = validate_outreach(item)["issues"]
        message = item.get("message") if isinstance(item, dict) else None
        if isinstance(message, str) and message.strip():
            if message in seen:
                issues.append(_issue("warning", "duplicate_message", "该岗位话术与另一岗位完全相同。",
                                     duplicate_of=seen[message]))
            else:
                seen[message] = index
        results.append({"index": index, **_result(issues)})
        all_issues.extend({"index": index, **issue} for issue in issues)
    return {**_result(all_issues), "results": results}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    validate_command = commands.add_parser("validate", help="Validate a UTF-8 JSON job object or array.")
    validate_command.add_argument("--input", type=Path, required=True)
    args = parser.parse_args(argv)

    try:
        data = parse_json(args.input.expanduser().read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RuntimeError):
        result = _result([_issue("error", "invalid_input", "无法读取输入文件或解析 UTF-8 JSON。")])
    else:
        result = validate_batch(data) if isinstance(data, list) else validate_outreach(data)
    print_json(result)
    return int(not result["ok"])


if __name__ == "__main__":
    raise SystemExit(main())
