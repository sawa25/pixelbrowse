"""Живой прогон слоя «глаза» на синтетической странице в Chrome :9223 (открывает и закрывает свою вкладку).

Запуск:  PIXELBROWSE_LIVE=1 python3 -m pytest tests/test_eyes_live.py -q
Проверяет настоящую маску по DOM (пиксели закрашены на реальном скриншоте) и, при валидном ключе Jev,
рейтинг/клик/привязку Box к DOM. Без PIXELBROWSE_LIVE=1 пропускается.
"""
import json
import os
import time
import urllib.request

import pytest

pytestmark = pytest.mark.skipif(os.environ.get("PIXELBROWSE_LIVE") != "1", reason="живой прогон: PIXELBROWSE_LIVE=1")

os.environ.setdefault("PIXELBROWSE_BROWSER", "chrome")
TAB = "pixelbrowse-live-test"
CDP = "http://localhost:9223"
HTML = """<body style="font:22px sans-serif;margin:24px">
<h3>Test page</h3>
<nav><a href="#reports" id="reports">Reports</a> &nbsp;|&nbsp; <a href="#settings" id="settings">Settings</a>
 &nbsp;|&nbsp; <button id="del">Delete app</button></nav>
<p><span id="email">Contact: ivan.petrov@mail.ru</span></p>
<p id="phone">Phone: +7 (999) 123-45-67</p>
<p id="key">SDK key 87927404658245167317</p>
<p id="plain">Devices and versions overview</p>
<input id="pw" type="password" value="hunter2hunter2" style="width:300px">
<input id="tok" type="text" value="87927404658245167317" style="width:300px">
<input id="name" type="text" value="plain value" style="width:300px">
<iframe id="fr" src="data:text/html,secret" style="width:200px;height:60px"></iframe>
<div class="balance" id="bal">Balance: 1 234 567</div>
</body>"""


@pytest.fixture(scope="module")
def tab():
    req = urllib.request.Request(f"{CDP}/json/new?about:blank%23{TAB}", method="PUT")
    info = json.load(urllib.request.urlopen(req))
    from cdp_spa import Conn
    conn = Conn(tab_substr=TAB, bring_front=True)
    conn.eval(f"document.open();document.write({json.dumps(HTML)});document.close();1")
    time.sleep(1.0)
    yield conn
    urllib.request.urlopen(f"{CDP}/json/close/{info['id']}")


def rect(conn, sel):
    r = json.loads(conn.eval(f"(()=>{{const r=document.querySelector('{sel}').getBoundingClientRect();"
                             f"return JSON.stringify([r.left,r.top,r.width,r.height])}})()"))
    return r


def center_pixel(img, conn, sel):
    vw = conn.eval("innerWidth")
    x, y, w, h = rect(conn, sel)
    k = img.width / vw
    return img.getpixel((round((x + w / 2) * k), round((y + h / 2) * k)))


def test_real_dom_mask_hides_private_things_and_keeps_the_rest(tab, tmp_path):
    import pixelbrowse_eyes as pe
    eyes = pe.Eyes(tab, jev=None, mask=True, run_dir=tmp_path)
    img, meta = eyes.frame("live")
    reasons = meta["mask_reasons"]
    assert any(k.startswith("text:email") for k in reasons)
    assert any(k.startswith("text:phone") for k in reasons)
    assert any(k.startswith("text:digits") for k in reasons)
    assert "iframe" in reasons and "selector" in reasons
    assert any(k.startswith("field:") for k in reasons)
    for sel in ("#pw", "#tok", "#fr"):
        assert center_pixel(img, tab, sel) == pe.MASK_COLOR, sel
    # e-mail: закрашен центр самого адреса (последние символы строки), «Contact:» остаётся видимым
    x, y, w, h = rect(tab, "#email")
    k = img.width / tab.eval("innerWidth")
    assert img.getpixel((round((x + w - 20) * k), round((y + h / 2) * k))) == pe.MASK_COLOR
    assert center_pixel(img, tab, "#reports") != pe.MASK_COLOR
    assert center_pixel(img, tab, "#name") != pe.MASK_COLOR       # обычное поле ввода не трогаем


def test_extra_selector_from_env(tab, tmp_path, monkeypatch):
    import pixelbrowse_eyes as pe
    monkeypatch.setenv("PIXELBROWSE_MASK_SELECTORS", ".balance")
    img, meta = pe.Eyes(tab, jev=None, mask=True, run_dir=tmp_path).frame("live")
    assert center_pixel(img, tab, "#bal") == pe.MASK_COLOR


@pytest.fixture(scope="module")
def eyes_live(tab, tmp_path_factory):
    import pixelbrowse_eyes as pe
    try:
        return pe.open_eyes(tab, run_dir=tmp_path_factory.mktemp("eyes"))
    except pe.EyesUnavailable as e:
        pytest.skip(f"глаза недоступны: {e}")


def test_live_rank_prefers_settings_and_never_leaks_email(eyes_live):
    r = eyes_live.rank("open the application settings")
    assert r["items"][0]["label"] == "Settings", r["items"]
    sent = " ".join(i["label"] for i in r["items"])
    assert "mail.ru" not in sent


def test_live_click_refuses_destructive_and_clicks_settings(eyes_live, tab):
    res = eyes_live.click("delete the application")
    assert res["decision"] == "refused"
    res = eyes_live.click("open the application settings", verify=["Is the word Settings visible on the page?"])
    assert res["decision"] == "clicked" and tab.eval("location.hash") == "#settings"


def test_live_ground_finds_reports_link_via_box_and_dom(eyes_live, tab):
    res = eyes_live.ground("the link labeled Reports")
    assert res["decision"] == "clicked", res
    assert tab.eval("location.hash") == "#reports"
