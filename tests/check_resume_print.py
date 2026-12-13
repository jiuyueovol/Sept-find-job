"""Optional integration check: python tests/check_resume_print.py [chrome|msedge].

Requires Playwright, PyMuPDF and a locally installed browser. PDFs stay in memory.
"""
from pathlib import Path
import sys
from _fixtures import _temporary_directory

import pymupdf
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.render_resume import extract_resume_data, render_resume


def check_bounds(page):
    for selector in (".sheet-stage", "#resume-sheet"):
        width = page.locator(selector).evaluate("el => el.getBoundingClientRect().width")
        assert abs(width - 210 * 96 / 25.4) < 0.1, (selector, width)
    failures = page.locator(".resume-page").evaluate_all("""pages => pages.flatMap((p, i) => {
        const errors = [];
        const footer = p.querySelector('.page-footer');
        const limit = footer ? footer.getBoundingClientRect().top : p.getBoundingClientRect().bottom;
        if (p.scrollHeight > p.clientHeight + 1)
            errors.push([i + 1, 'height', p.scrollHeight, p.clientHeight]);
        for (const el of p.querySelectorAll('.resume-body, .col-sidebar, .col-main, .resume-section')) {
            const bottom = el.getBoundingClientRect().bottom;
            if (bottom > limit) errors.push([i + 1, el.className, bottom, limit]);
        }
        return errors;
    })""")
    assert not failures, failures


def check_print(page, expected):
    page.wait_for_function("document.querySelectorAll('.resume-page').length > 0")
    count = page.locator(".resume-page").count()
    assert count == expected, page.inner_text("#page-status")
    assert page.locator(".page-header").count() == count - 1
    assert page.locator(".page-footer").count() == (count if count > 1 else 0)
    check_bounds(page)
    positions = """els => els.map(e => [e.offsetWidth, e.getBoundingClientRect().top - document.querySelector('#resume-sheet').getBoundingClientRect().top])"""
    blocks = page.locator(".entry-card,.section-head,.skill-group,.bullet-list li,.highlight-row,.page-footer,.page-header")
    screen = blocks.evaluate_all(positions)
    page.emulate_media(media="print")
    check_bounds(page)
    assert screen == blocks.evaluate_all(positions)
    page.evaluate("window.dispatchEvent(new Event('beforeprint'))")
    check_bounds(page)
    assert screen == blocks.evaluate_all(positions)
    with pymupdf.open(stream=page.pdf(prefer_css_page_size=True, print_background=True)) as pdf:
        print(page.inner_text("#page-status"), len(pdf), "PDF pages")
        assert len(pdf) == count and all(p.get_text().strip() for p in pdf)
        urls = {link.get("uri") for p in pdf for link in p.get_links()}
        assert set(page.locator("a.external-link").evaluate_all("as => as.map(a => a.href)")) <= urls
    page.emulate_media(media="screen")
    check_bounds(page)
    assert screen == blocks.evaluate_all(positions)


def check_long_columns(page, source, output):
    data = extract_resume_data(source)
    data["meta"]["resumeId"] = "print-long-columns"
    data["sections"] = [
        dict(id="skills", type="skills", title="技能", placement="sidebar",
             groups=[dict(name=f"Group {i}", items=["Python"]) for i in range(40)]),
        dict(id="custom", type="custom", title="清单", placement="main",
             bullets=[f"Row {i}" for i in range(90)]),
    ]
    render_resume(data, output, template="modern")
    page.goto(output.as_uri())
    page.wait_for_selector(".resume-page")
    count = page.locator(".resume-page").count()
    assert count > 1
    check_print(page, count)
    for column in (".col-sidebar", ".col-main"):
        assert page.locator(column + " .continuation-head").count() > 0
    assert page.locator(".col-sidebar .skill-group-name").all_text_contents() == [
        f"Group {i}" for i in range(40)]
    assert page.locator(".col-main .bullet-list li").all_text_contents() == [
        f"Row {i}" for i in range(90)]


def main():
    with sync_playwright() as runtime, _temporary_directory() as tmp:
        browser = runtime.chromium.launch(channel=sys.argv[1] if len(sys.argv) > 1 else "chrome")
        for expected, name in enumerate(("sample-1page-operations-classic", "sample-2page-backend-modern"), 1):
            source = ROOT / "examples" / (name + ".html")
            page = browser.new_page()
            errors = []
            page.on("pageerror", lambda err: errors.append(err))
            page.goto(source.as_uri())
            page.wait_for_selector(".resume-page")
            check_print(page, expected)
            page.evaluate("window.showSaveFilePicker = undefined")
            with page.expect_download() as event:
                page.click("#export-html-btn")
            output = Path(tmp) / "export.html"
            event.value.save_as(output)
            assert extract_resume_data(output) == extract_resume_data(source)
            assert '<div class="resume-page">' not in output.read_text(encoding="utf-8")
            if expected == 2:
                assert page.locator("a.external-link").count() == 2
                page.locator(".resume-name").fill("测试姓名")
                page.wait_for_function("document.querySelector('.page-header').innerText.includes('测试姓名')")
                for template in ("classic", "executive", "modern"):
                    page.select_option("#template-select", template)
                    page.click("#auto-fit-btn")
                    check_print(page, 2)
                check_long_columns(page, source, Path(tmp) / "columns.html")
            assert not errors, errors
            page.close()
        browser.close()


if __name__ == "__main__":
    main()
