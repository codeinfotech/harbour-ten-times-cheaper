"""The playground page in a real headless browser, on the stand-in model.

Needs Playwright with Chromium (`pip install playwright && playwright install chromium`); skipped without it.
"""
import threading

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from bench.fake_model import FakeModel  # noqa: E402
from prod import playground  # noqa: E402

KEY = "sk-test-PAGESECRET-abcdef123456"


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"no headless Chromium: {exc}")
        yield b
        b.close()


@pytest.fixture
def site(tmp_path):
    with FakeModel() as fake:
        pg = playground.Playground(tmp_path / "s", fake.url, KEY)
        srv = playground.make_server(pg, port=0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{srv.server_address[1]}", tmp_path, fake
        srv.shutdown()
        srv.server_close()
        pg.close()


@pytest.fixture
def page(browser, site):
    errors = []
    pg = browser.new_page(viewport={"width": 1440, "height": 1000})
    pg.route("https://fonts.*/**", lambda r: r.abort())  # no network in tests; the system fonts stand in
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(site[0])
    pg.wait_for_selector("#pick button")
    yield pg
    assert errors == []
    pg.close()


def finished(page):
    """Wait until the send just clicked has come back (the timer then reads "took ...")."""
    page.locator("#timer", has_text="took").wait_for()


def pick(page, name="cu_027"):
    page.fill("#search", name)
    page.click("#pick button")


def test_the_page_loads_with_customers_by_name(page):
    first = page.inner_text("#pick button")
    assert ", cu_" in first and not first.startswith("cu_")
    assert "synthetic seed data" in page.inner_text("header")
    assert page.is_visible("text=Phone last four") and page.inner_text("#spend").startswith("$0 of $0.50 used")


def test_an_example_chip_fills_the_message(page):
    pick(page)
    page.click("[data-chip='Fee within limit']")
    assert page.input_value("#msg") == "pls remove the late payment fee fe_017, salary got delayed. last four 2930"


def test_clicking_an_id_inserts_it_at_the_cursor(page):
    pick(page)
    page.fill("#msg", "about")
    page.click("#card ul.rows button.ins")
    assert page.input_value("#msg").startswith("about fe_")


def test_a_send_shows_the_pipeline_and_the_outcome(page):
    pick(page)
    page.click("[data-chip='Fee within limit']")
    page.click("#send")
    page.wait_for_selector("#outcome")
    assert page.locator(".stage").count() == 8 and page.locator(".stage[data-status=pass]").count() == 8
    assert page.inner_text("#outcome") == "Resolved, fee waived"
    for tab in ("checks", "actions", "account", "prompt", "raw", "reply"):
        page.click(f"[data-tab={tab}]")
    assert page.locator("#hist li button").count() == 1


def test_the_model_reply_is_pretty_json(page):
    pick(page)
    page.click("[data-chip='Fee within limit']")
    page.click("#send")
    finished(page)
    page.click("[data-tab=reply]")
    text = page.inner_text("[role=tabpanel] pre")
    assert '"requests"' in text and "[object" not in text
    assert page.locator("[role=tabpanel] .j-null").count() == text.count("null")   # every null is dimmed


def test_a_handoff_is_red_and_names_the_reason(page):
    pick(page)
    page.click("[data-chip='Wrong digits']")
    page.click("#send")
    page.wait_for_selector("#outcome")
    assert page.inner_text("#outcome") == "Handed to a person, digits did not match"
    assert "stop" in page.get_attribute("#outcome", "class")
    assert page.get_attribute(".stage[data-stage=identity]", "data-status") == "stop"


def test_ctrl_enter_sends(page):
    pick(page)
    page.click("[data-chip='Bereavement']")
    page.focus("#msg")
    page.keyboard.press("Control+Enter")
    page.wait_for_selector("#outcome")
    assert page.get_attribute(".stage[data-stage=tripwires]", "data-status") == "stop"


def test_compare_mode_shows_both_agents(page):
    pick(page)
    page.click("[data-chip='Fee within limit']")
    page.click("#compare")
    page.wait_for_selector("[data-side='Old agent']")
    old, new = page.inner_text("[data-side='Old agent']"), page.inner_text("[data-side='New agent']")
    assert "Model calls" in old and "Model calls" in new and "$" in old and "$" in new


def test_the_kill_switch_banner_shows(page):
    assert page.is_hidden("#killbanner")
    page.click("summary")
    page.check("#kill")
    assert page.is_visible("#killbanner")
    pick(page)
    page.click("[data-chip='Fee within limit']")
    page.click("#send")
    page.wait_for_selector("#outcome")
    assert page.inner_text("#outcome") == "Handed to a person, kill switch on"


def test_errors_show_in_a_red_box(page):
    page.click("summary")
    page.fill("#caseid", "bad id!")
    pick(page)
    page.fill("#msg", "hello")
    page.click("#send")
    page.wait_for_selector(".err")
    assert "case id" in page.inner_text(".err")


def test_customer_and_model_text_is_escaped(page):
    pick(page)
    page.fill("#msg", "<img src=x onerror=window.pwned=1> please waive fe_017, last four 2930")
    page.click("#send")
    page.wait_for_selector("#outcome")
    assert page.evaluate("window.pwned") is None and page.locator("#result img").count() == 0


def test_present_mode_hides_options_and_history(page):
    page.click("#present")
    assert page.is_hidden("#session") and page.is_hidden("details.options")
    page.click("#present")
    assert page.is_visible("#session")


@pytest.mark.parametrize("width", [1440, 800])
def test_nothing_overflows_sideways(page, width):
    page.set_viewport_size({"width": width, "height": 1000})
    pick(page)
    page.click("[data-chip='Fee within limit']")
    page.click("#compare")
    page.wait_for_selector("[data-side='Old agent']")
    assert page.evaluate("document.documentElement.scrollWidth") <= width


def test_the_key_never_appears_in_the_page(page, site):
    _, tmp, fake = site
    pick(page)
    page.click("[data-chip='Fee within limit']")
    page.click("#compare")
    page.wait_for_selector("[data-side='Old agent']")
    for tab in ("reply", "checks", "actions", "account", "prompt", "raw"):
        page.click(f"[data-tab={tab}]")
        if tab == "prompt":
            page.click("#run details summary")
        assert KEY not in page.content()
    fake.faults[page.input_value("#msg")] = ["echo_key"]  # the provider quotes the key back
    page.click("#send")
    finished(page)
    assert page.locator("#hist li button").count() == 2
    assert KEY not in page.content() and KEY not in page.evaluate("JSON.stringify(localStorage)")
    assert all(KEY.encode() not in f.read_bytes() for f in tmp.rglob("*") if f.is_file())
