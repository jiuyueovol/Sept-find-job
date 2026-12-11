"""Persist resume records and suggest reusable versions by job track."""

import argparse
from datetime import datetime, timezone
import os
from pathlib import Path
from uuid import uuid4

if __package__:
    from ._storage import data_home, file_lock, print_json, read_object, validate_outside_git, write_json
else:
    from _storage import data_home, file_lock, print_json, read_object, validate_outside_git, write_json


RESUME_LIMIT = 3
OPTIONAL_TEXT_FIELDS = ("title", "track", "target_company", "template", "created_at", "updated_at")
LIMIT_MESSAGE = "主流招聘平台最多可同时上传三份简历，数量越多后期越不好找，且需要频繁删除和上传"


def _path(home):
    return data_home(home, resolve=False) / "resume_registry.json"


def _read(path):
    records = read_object(path).get("resumes", [])
    if not isinstance(records, list) or any(not isinstance(record, dict) for record in records):
        raise ValueError("简历台账的 resumes 应为对象列表")
    for record in records:
        for field in ("id", "file_path"):
            if not isinstance(record.get(field), str):
                raise ValueError(f"简历台账记录必须包含文本字段 {field}")
        for field in OPTIONAL_TEXT_FIELDS:
            if field in record and not isinstance(record[field], str):
                raise ValueError(f"简历台账记录的 {field} 必须为文本")
    return records


def _sorted(records):
    return sorted(records, key=lambda record: record.get("updated_at", ""), reverse=True)


def _track_key(track):
    return " ".join(track.split()).casefold()


def _masters(records, track, limit):
    wanted = _track_key(track)
    by_track = {}
    for record in _sorted(records):
        track_key = _track_key(record.get("track", ""))
        by_track.setdefault(track_key, record)
    matching_first = sorted(by_track, key=lambda key: (key != wanted, not key))
    return [by_track[key] for key in matching_first[:limit]]


def _summary(records, track=""):
    total = len(records)
    warning = total > RESUME_LIMIT
    return {
        "total": total,
        "limit_warning": warning,
        "warning_message": (
            f"温馨提示：你目前已累计生成了 {total} 份简历。{LIMIT_MESSAGE}。"
            "建议按岗位赛道保留 1~3 份母版简历，后续投递同类岗位时直接基于母版微调即可。"
            if warning else ""
        ),
        "suggested_masters": _masters(records, track, RESUME_LIMIT) if warning else [],
    }


def _file_path(file_path):
    if not os.fspath(file_path).strip():
        raise ValueError("简历文件路径不能为空")
    return str(Path(file_path).expanduser().resolve())


def _same_path(left, right):
    return os.path.normcase(left) == os.path.normcase(right)


def _timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _metadata(**fields):
    metadata = {}
    for field, value in fields.items():
        if value is not None:
            if not isinstance(value, str):
                raise ValueError(f"{field} 必须为文本")
            metadata[field] = value.strip()
    return metadata


def validate_registration(file_path, title=None, track=None, target_company=None, template=None, *, home=None):
    """Validate registry location, parameters, and existing store before writing a resume."""
    path = _path(home)
    _metadata(title=title, track=track, target_company=target_company, template=template)
    resolved_output = _file_path(file_path)
    validate_outside_git(path)
    lock_path = path.with_name(path.name + ".lock")
    for reserved in (path, lock_path, path.parent):
        if _same_path(str(reserved.resolve()), resolved_output):
            raise ValueError("简历输出路径不能覆盖台账数据文件或目录")
    for ancestor in (path.parent, *path.parent.parents):
        if ancestor.exists():
            if not ancestor.is_dir():
                raise ValueError("简历台账目录不可用")
            break
    if path.exists():
        _read(path)


def register_resume(file_path, title=None, track=None, target_company=None, template=None, *, home=None):
    """Register an output path; re-registering that path refreshes the existing record."""
    path = _path(home)
    metadata = _metadata(title=title, track=track, target_company=target_company, template=template)
    file_path = _file_path(file_path)
    validate_outside_git(path)
    with file_lock(path):
        records = _read(path)
        record = next((item for item in records if _same_path(item["file_path"], file_path)), None)
        timestamp = _timestamp()
        if record is None:
            record = {"id": uuid4().hex, "file_path": file_path, "created_at": timestamp,
                      "title": Path(file_path).stem, "track": "", "target_company": "", "template": ""}
            records.append(record)
        record.update(metadata)
        record["updated_at"] = timestamp
        write_json(path, {"resumes": records})
        return {"resume": record, **_summary(records, record.get("track", ""))}


def list_resumes(*, home=None):
    records = _sorted(_read(_path(home)))
    return {"resumes": records, **_summary(records)}


def update_resume(resume_id, *, file_path=None, title=None, track=None,
                  target_company=None, template=None, home=None):
    if not isinstance(resume_id, str):
        raise ValueError("resume_id 必须为文本")
    path = _path(home)
    metadata = _metadata(title=title, track=track, target_company=target_company, template=template)
    validate_outside_git(path)
    with file_lock(path):
        records = _read(path)
        record = next((item for item in records if item["id"] == resume_id), None)
        if record is None:
            raise KeyError("未找到该简历记录")
        if file_path is not None:
            file_path = _file_path(file_path)
            if any(item is not record and _same_path(item["file_path"], file_path) for item in records):
                raise ValueError("该文件路径已有简历记录")
            record["file_path"] = file_path
        record.update(metadata)
        record["updated_at"] = _timestamp()
        write_json(path, {"resumes": records})
        return {"resume": record, **_summary(records, record.get("track", ""))}


def delete_resume(resume_id, *, home=None):
    """Remove a registry entry by ID."""
    path = _path(home)
    validate_outside_git(path)
    if not path.exists():
        return {"deleted": False, **_summary([])}
    with file_lock(path):
        records = _read(path)
        remaining = [record for record in records if record["id"] != resume_id]
        deleted = len(records) != len(remaining)
        if deleted:
            write_json(path, {"resumes": remaining})
        return {"deleted": deleted, **_summary(remaining)}


def suggest_masters(track="", *, limit=RESUME_LIMIT, home=None):
    """Return up to limit recent resumes, one per track, requested track first."""
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
        raise ValueError("推荐数量应为非负整数")
    return _masters(_read(_path(home)), track, limit)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list")
    register = commands.add_parser("register")
    register.add_argument("path", nargs="?")
    register.add_argument("--file", "--file-path", dest="file_path")
    register.add_argument("--title")
    register.add_argument("--track")
    register.add_argument("--target-company")
    register.add_argument("--template")
    delete = commands.add_parser("delete")
    delete.add_argument("resume_id", nargs="?")
    delete.add_argument("--id")
    suggest = commands.add_parser("suggest")
    suggest.add_argument("--track", default="")
    suggest.add_argument("--limit", type=int, default=RESUME_LIMIT)
    args = parser.parse_args(argv)
    try:
        if args.command == "register":
            file_path = args.file_path or args.path
            if not file_path:
                raise ValueError("请提供简历文件路径")
            result = register_resume(file_path, args.title, args.track, args.target_company, args.template)
        elif args.command == "delete":
            resume_id = args.id or args.resume_id
            if not resume_id:
                raise ValueError("请提供简历记录 ID")
            result = delete_resume(resume_id)
        elif args.command == "suggest":
            result = {"suggested_masters": suggest_masters(args.track, limit=args.limit)}
        else:
            result = list_resumes()
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError):
        print_json({"error": "无法操作简历台账，请检查参数与台账文件。"})
        return 1
    print_json(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
