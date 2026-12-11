"""Interpret evidence returned by company providers and the current JD."""

from datetime import date, datetime, timezone
import re
import unicodedata


MAX_NESTING_DEPTH = 32
USCC = re.compile(r"[0-9A-HJ-NP-RTUWXY]{18}", re.IGNORECASE)
IDENTITY_SECTIONS = {
    "basic", "basicinfo", "company", "companyinfo", "companybasicinfo", "enterprise", "enterpriseinfo",
    "registration", "registrationinfo", "registrationdetails", "companyregistrationinfo", "businesslicense",
    "工商信息", "基本信息", "工商登记", "工商登记信息", "工商照面", "企业基本信息", "企业工商信息", "企业信息",
}
NAME_FIELDS = ("registered_name", "legal_name", "registered_company_name", "company_full_name",
               "企业名称", "公司名称", "company_name", "enterprise_name", "entName", "name", "company")
CREDIT_CODE_FIELDS = ("unified_social_credit_code", "unified_credit_code", "social_credit_code",
                      "credit_code", "credit_no", "uscc", "统一社会信用代码", "统一信用代码",
                      "社会信用代码", "信用代码")
MISMATCH_FIELDS = {"namemismatch", "subjectmismatch", "主体名不符", "主体不符"}
ENGLISH_NEGATION = re.compile(
    r"\b(?:not|never|no|neither|non[- ]|(?:is|was|were|are|has|have|had)n['’]t)"
    r"(?:\s+(?:been|currently|officially|longer|ever|in|listed|as|considered))*"
    r"(?:\s+(?:revoked|cancell?ed|dissolved|abnormal)\s+(?:or|nor))*[\s-]*$",
    re.IGNORECASE,
)


def normalize_name(value):
    value = " ".join(unicodedata.normalize("NFKC", value).split())
    return re.sub(r"(?<=[\u3400-\u9fff]) +| +(?=[\u3400-\u9fff])", "", value)


def company_name_key(value):
    return re.sub(r"[.,](?= |$)", "", normalize_name(value)).casefold()


def _field_key(value):
    return re.sub(r"[\W_]+", "", value.casefold())


def _fields(data, *, depth=0, truncated=None):
    if depth > MAX_NESTING_DEPTH:
        if truncated is not None:
            truncated[0] = True
        return {}
    fields = {}
    for name, value in data.items():
        fields.setdefault(_field_key(name), value)
    for value in data.values():
        if isinstance(value, dict):
            for name, nested in _fields(value, depth=depth + 1, truncated=truncated).items():
                fields.setdefault(name, nested)
    return fields


def _first(fields, *aliases):
    for alias in aliases:
        value = fields.get(_field_key(alias))
        if value is not None and value != "" and value != [] and value != {}:
            return value
    return None


def _identity_sections(data, *, depth=0, truncated=None):
    if depth > MAX_NESTING_DEPTH:
        if truncated is not None:
            truncated[0] = True
        return
    yield {_field_key(name): value for name, value in data.items() if isinstance(value, str) and value.strip()}
    for name, value in data.items():
        if isinstance(value, dict) and _field_key(name) in IDENTITY_SECTIONS:
            yield from _identity_sections(value, depth=depth + 1, truncated=truncated)


def registered_name(data):
    for fields in _identity_sections(data):
        value = _first(fields, *NAME_FIELDS)
        if value:
            return value
    return None


def company_identity_match(data, expected):
    """Return True for a match, False for a conflicting subject, or None without evidence."""
    if not data or not expected:
        return None
    if any(_field_key(name) in MISMATCH_FIELDS and _positive(value) for name, value in data.items()):
        return False
    by_code = bool(USCC.fullmatch(expected))
    identifiers = set()
    for fields in _identity_sections(data):
        actual = _first(fields, *(CREDIT_CODE_FIELDS if by_code else NAME_FIELDS))
        if not actual:
            continue
        if by_code:
            code = "".join(unicodedata.normalize("NFKC", actual).split())
            if USCC.fullmatch(code):
                identifiers.add(code.upper())
        elif actual.strip().casefold() not in {"-", "—", "未知", "未公开", "unknown", "n/a", "none"}:
            identifiers.add(company_name_key(actual))
    if not identifiers:
        return None
    key = expected.upper() if by_code else company_name_key(expected)
    return identifiers == {key}


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    match = re.fullmatch(r"\s*(\d[\d,]*)(?:\.0+)?\s*(?:人|条|件|起)?\s*", str(value))
    return int(match[1].replace(",", "")) if match else None


def _positive(value, *, depth=0, truncated=None):
    if depth > MAX_NESTING_DEPTH:
        if truncated is not None:
            truncated[0] = True
        return False
    if isinstance(value, dict):
        fields = {_field_key(name): item for name, item in value.items()}
        for name in ("count", "total", "records", "items", "list", "数量"):
            if name in fields:
                return _positive(fields[name], depth=depth + 1, truncated=truncated)
        return bool(value)
    if isinstance(value, (list, bool)):
        return bool(value)
    number = _number(value)
    if number is not None:
        return number > 0
    if isinstance(value, str):
        text = value.strip().casefold()
        return bool(text and text not in {"否", "无", "正常", "false", "no", "none", "null", "-", "—"}
                    and not re.match(r"^(?:无|未|没有|暂无|查无|已移出|已解除|"
                                     r"(?:(?:has|have|had|is|are|was|were) )?(?:not|never|no)\b|non[- ])", text))
    return False


def _any_flag(fields, *names, truncated=None):
    return any(_positive(fields.get(_field_key(name)), truncated=truncated) for name in names)


def _date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        parts = re.match(r"^(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})(?!\d)", value.strip())
        if parts:
            try:
                return date(*(int(part) for part in parts.groups()))
            except ValueError:
                return None
    if not isinstance(value, (str, int)):
        return None
    digits = str(value)
    if digits.isdecimal() and len(digits) in (10, 13):
        try:
            seconds = int(digits) / (1000 if len(digits) == 13 else 1)
            return datetime.fromtimestamp(seconds, tz=timezone.utc).date()
        except (ValueError, OverflowError, OSError):
            return None
    return None


def _under_one_year(established, today):
    if established is None:
        return False
    try:
        anniversary = established.replace(year=established.year + 1)
    except ValueError:
        if established.year == date.max.year:
            return established <= today
        anniversary = established.replace(year=established.year + 1, day=28)
    return established <= today < anniversary


def _very_small(size):
    if isinstance(size, str):
        match = re.fullmatch(r"\s*(?:(?:\d+\s*[-~至—–]\s*)?)(\d+)\s*(?:人?以下|人?以内|人)?\s*",
                             unicodedata.normalize("NFKC", size))
        if match:
            return int(match[1]) <= 10
        return bool(re.search(r"极小微|小微企业|微型企业|微型|micro", size, re.IGNORECASE))
    count = _number(size)
    return count is not None and count <= 10


def _affirmed(pattern, text):
    """Find evidence without treating nearby negation or free training as a match."""
    collapsed = re.sub(r"[ \t]+", " ", text)
    for match in re.finditer(pattern, collapsed, re.IGNORECASE):
        window = collapsed[max(0, match.start() - 96):match.start()]
        prefix = re.split(r"[，。；、：,;:\n]", window)[-1]
        suffix = collapsed[match.end():match.end() + 24]
        if re.match(r"\s*(?::|=|\()\s*(?:no|false|0)\b", suffix, re.IGNORECASE):
            continue
        if not ENGLISH_NEGATION.search(prefix) and not re.search(
            r"(?:非|无|未|没有|暂无|未发现|未见|并非|不是|不涉及|不安排|不属于|无需|不需要|"
            r"不|拒绝|杜绝|免)(?:被列入|被列为|列入|涉及|要求|需|收费|提供)?\s*$", prefix
        ):
            return True
    return False


def assess_company_risk(company_data, jd_text="", *, expected_company=None, today=None,
                        company_verified=None, subject_mismatch=False):
    """Return risk tier, evidence, outreach decision, warning, and business highlights."""
    company_data = company_data if isinstance(company_data, dict) else {}
    jd_text = jd_text if isinstance(jd_text, str) else ""
    truncated = [False]
    fields = _fields(company_data, truncated=truncated)
    today = today or date.today()
    high = []
    medium = []
    expected = expected_company or _first(fields, "recruiting_company", "jd_company",
                                          "recruiting_entity", "招聘主体", "招聘企业")
    match = company_identity_match(company_data, expected) if isinstance(expected, str) else None
    subject_mismatch = subject_mismatch or match is False or _any_flag(
        fields, "name_mismatch", "subject_mismatch", "主体名不符", "主体不符", truncated=truncated
    )
    if subject_mismatch:
        fields = {}
        company_verified = False
        medium.append("返回的工商主体与查询对象不一致，主体待核实")
    elif company_verified is None:
        company_verified = bool(company_data) and (match is True or expected is None)
    status = _first(fields, "registration_status", "register_status", "regStatus",
                    "company_status", "operating_status", "登记状态", "经营状态", "企业状态", "status")
    status = status if isinstance(status, str) else ""
    if _any_flag(fields, "dishonest", "is_dishonest", "dishonest_debtor",
                 "is_dishonest_debtor", "dishonest_records", "dishonest_count", "失信被执行人",
                 "失信被执行人记录", "失信被执行人数量", "失信记录", truncated=truncated) or _affirmed(r"失信被执行人", status):
        high.append("存在失信被执行人记录")
    if _any_flag(fields, "abnormal", "is_abnormal", "business_abnormal",
                 "abnormal_operation", "operating_abnormal", "abnormal_records",
                 "经营异常", "经营异常名录", "经营异常记录", "经营异常数量", "严重违法", truncated=truncated) or _affirmed(
        r"经营异常|严重违法|\babnormal\b", status
    ):
        high.append("存在经营异常或严重违法记录")
    if _any_flag(fields, "revoked", "cancelled", "注销", "吊销", truncated=truncated) or _affirmed(
        r"吊销|注销|\brevoked\b|\bcancell?ed\b|\bdissolved\b", status
    ):
        high.append("登记状态为吊销或注销")
    arbitration = _first(fields, "labor_arbitration_count", "arbitration_count", "labor_arbitrations",
                         "劳动仲裁数量", "劳动仲裁数", "劳动仲裁记录", "劳动仲裁")
    count = len(arbitration) if isinstance(arbitration, list) else _number(arbitration)
    if (count is not None and count >= 5) or (
        isinstance(arbitration, str) and _affirmed(r"大量|多起|频发", arbitration)
    ) or _any_flag(fields, "many_labor_arbitrations", "大量劳动仲裁", truncated=truncated):
        high.append("存在大量劳动仲裁记录")
    if _any_flag(fields, "wage_arrears", "unpaid_wages", "wage_arrears_count",
                 "wage_arrears_records", "欠薪", "拖欠工资", "欠薪记录", truncated=truncated):
        high.append("存在欠薪记录")
    training = (r"招转培|培训贷|收费培训|付费培训|培训收费|自费培训|"
                r"培训费(?:(?:\s*[：:]\s*|\s*)\d|\s*(?:需)?自理)|"
                r"(?:缴纳|交纳|支付|收取)[^，。；,;\n]{0,8}(?:培训费|学费)|先培训.{0,8}再(?:交费|付费)")
    if _any_flag(fields, "paid_training", "training_scam", "招聘转培训", "招转培", "收费培训", truncated=truncated) or _affirmed(
        training, jd_text
    ):
        high.append("招聘内容存在招转培或收费培训迹象")

    insured = _number(_first(fields, "insured_count", "insured_people", "insured_personnel",
                             "insured_employee_count", "social_insurance_count", "social_staff_num",
                             "参保人数", "社保人数"))
    size = _first(fields, "company_size", "employee_count", "staff_count", "staff_num_range",
                  "employees", "size", "scale", "人员规模", "企业规模", "公司规模", "员工人数")
    established = _date(_first(fields, "established_date", "establishment_date", "founded_date",
                               "establishment_time", "estiblishTime", "startDate", "founded", "founded_at",
                               "成立日期", "成立时间", "注册日期"))
    micro = _first(fields, "is_micro_enterprise", "micro_enterprise", "小微企业", "微型企业")
    if insured is not None and insured <= 5:
        medium.append(f"参保人数仅 {insured} 人")
    if _under_one_year(established, today) and (
        _positive(micro, truncated=truncated) or _very_small(size) or (insured is not None and insured <= 5)
    ):
        medium.append("公司成立不足一年，人员规模很小")
    outsourcing = (r"驻场|派驻客户|客户现场办公|劳务派遣|外包(?:岗位|项目|派驻|驻场|合同)|"
                   r"(?:人力|疑似|属于|岗位为|岗位是)外包")
    if _any_flag(fields, "outsourcing", "is_outsourcing", "onsite_contracting", "疑似外包", "外包驻场", truncated=truncated) or _affirmed(
        outsourcing, jd_text
    ):
        medium.append("岗位可能涉及外包、驻场或劳务派遣")
    if truncated[0]:
        company_verified = False
        medium.append("工商数据结构嵌套过深，未能完整核查，请人工核实")
    highlights = {}
    for label, aliases in (
        ("main_business", ("main_business", "business", "main_products", "主营业务", "主营产品", "business_scope", "经营范围")),
        ("industry", ("industry", "industry_name", "行业", "所属行业", "国标行业")),
        ("financing", ("financing", "funding", "funding_stage", "financing_stage", "融资", "融资轮次", "融资规模")),
        ("scale", ("company_size", "size", "scale", "人员规模", "企业规模", "公司规模", "employee_count", "员工人数")),
    ):
        value = _first(fields, *aliases)
        if value is not None:
            highlights[label] = value
    level = "high" if high else "medium" if medium else "normal" if company_verified else "unverified"
    warning = ""
    if high:
        warning = "⚠️ 高风险，建议跳过首次沟通。 " + "；".join(high)
    elif medium:
        warning = "⚠️ 风险核实预警，请在沟通或面试前核实。 " + "；".join(medium)
    elif not company_verified:
        warning = "工商信息未核验。"
    return {"level": level, "should_skip_outreach": bool(high), "top_warning": warning,
            "reasons": high + medium, "highlights": highlights, "company_verified": company_verified}
