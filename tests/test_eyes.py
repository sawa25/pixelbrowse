"""Тесты слоя «глаза» на подделках (браузер и Jev не нужны). Живой прогон — test_eyes_live.py."""
import base64
import io
import json
import re
from types import SimpleNamespace

import pytest
from PIL import Image

import pixelbrowse_eyes as pe
from pixelbrowse_eyes import Eyes, EyesError, EyesUnavailable

SECRET_KEY = "SENTINEL-KEY-0123456789"


def png_b64(size=(800, 600), color=(255, 255, 255)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode()


class FakeResult:
    def __init__(self, answers):
        self.answers = answers
        self.latency = 0.1
        self.usage = {"input_tokens": 7}

    def noul(self, name):
        return float(self.answers[name]["noul"])

    def box(self, name):
        b = self.answers[name]["box"]
        return SimpleNamespace(left=b[0], top=b[1], right=b[2], bottom=b[3], confidence=0.9,
                               center=((b[0] + b[2]) / 2, (b[1] + b[3]) / 2))


class FakeJev:
    """scores: подстрока подписи -> оценка; по умолчанию 0.05. Запоминает всё, что ему отправили."""

    def __init__(self, scores=None, exists=0.9, box=(0.4, 0.4, 0.6, 0.5)):
        self.scores, self.exists, self.box = scores or {}, exists, box
        self.asked = []

    def ask(self, image, questions, state_text=None, retries=3):
        self.asked.append({"image": image, "questions": questions, "state_text": state_text})
        ans = {}
        for k, q in questions.items():
            if q["type"] == "box":
                ans[k] = {"box": self.box}
            elif k == "ex":
                ans[k] = {"noul": self.exists}
            else:
                text = q["instructions"]
                ans[k] = {"noul": next((v for sub, v in self.scores.items() if sub in text), 0.05)}
        return FakeResult(ans)


class FakeConn:
    def __init__(self, cands=None, mask=None, hit=None, snap=None, size=(800, 600), url="https://app.example.com/a?token=SECRET"):
        self.cands = cands if cands is not None else []
        self.mask = mask if mask is not None else {"vw": 800, "vh": 600, "rects": []}
        self.hit = hit or {"ok": True, "x": 100.4, "y": 50.6}
        self.snap = snap or {"x": 500.0, "y": 270.0, "tag": "BUTTON", "label": "Go"}
        self.size, self.url = size, url
        self.clicks, self.evals = [], []
        self.mask_error = False

    def cmd(self, method, **params):
        assert method == "Page.captureScreenshot"
        return {"result": {"data": png_b64(self.size)}}

    def eval(self, expr):
        self.evals.append(expr)
        if "createTreeWalker" in expr:
            return "JS_ERROR: boom" if self.mask_error else json.dumps(self.mask)
        if "data-pbeye" in expr and "cfg.scope" in expr:
            return json.dumps({"vw": 800, "vh": 600, "cands": self.cands})
        if "elementFromPoint" in expr and "closest" in expr:
            return json.dumps(self.snap)
        if "elementFromPoint" in expr:
            return json.dumps(self.hit)
        if expr == "location.href":
            return self.url
        if expr == "innerWidth":
            return 800
        if expr == "innerHeight":
            return 600
        if "innerText.length" in expr:
            return 100
        raise AssertionError(f"неожиданный eval: {expr[:80]}")

    def mouse_click(self, x, y, **kw):
        self.clicks.append((x, y))

    def poll(self, expr, timeout=0, interval=0):
        return 1


def cand(i, label, x=10, y=10, href=""):
    return {"id": i, "label": label, "href": href, "tag": "A", "x": x, "y": y, "w": 80, "h": 24}


def make_eyes(conn, jev, tmp_path, mask=True, **kw):
    return Eyes(conn, jev, mask=mask, run_dir=tmp_path / "run", sleep=lambda s: None, **kw)


# ---------------------------------------------------------------- маска и чистка текста

def test_patterns_are_python_and_js_compatible():
    for name, rx in pe.PATTERNS.items():
        re.compile(rx)
        assert "(?<" not in rx and "(?i)" not in rx, name        # нет конструкций, которых нет в JS


@pytest.mark.parametrize("text", ["write to ivan.petrov+x@mail.ru now", "тел +7 (999) 123-45-67",
                                  "key 87927404658245167317", "card 4276 1234 5678 9012",
                                  "tok a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6"])
def test_scrub_hides_private_text(text):
    assert "[hidden]" in pe.scrub_text(text)


@pytest.mark.parametrize("text", ["Отчёты", "Устройства и версии", "12 окт — 25 окт 2026", "2026-10-12", "Показать ещё"])
def test_scrub_keeps_ordinary_labels(text):
    assert pe.scrub_text(text) == text


def test_redact_paints_only_rects_and_scales_for_dpr():
    img = Image.new("RGB", (1600, 1200), "white")                 # dpr = 2
    info = pe.MaskInfo(800, 600, [(100, 100, 50, 20, "text:email")])
    out = pe.redact(img, info, pad=0)
    assert out.getpixel((250, 220)) == pe.MASK_COLOR              # (100..150, 100..120) * 2
    assert out.getpixel((199, 220)) == (255, 255, 255)
    assert out.getpixel((301, 220)) == (255, 255, 255)
    assert img.getpixel((250, 220)) == (255, 255, 255)            # оригинал не тронут


def test_build_mask_js_has_field_selectors_and_extra(monkeypatch):
    monkeypatch.setenv("PIXELBROWSE_MASK_SELECTORS", ".balance, #account-id")
    js = pe.build_mask_js(pe.extra_selectors())
    assert 'input[type=\\"password\\"]' in js and ".balance" in js and "#account-id" in js
    assert "__CFG__" not in js


def test_parse_mask_fail_closed():
    with pytest.raises(EyesError):
        pe.parse_mask("JS_ERROR: boom")
    with pytest.raises(EyesError):
        pe.parse_mask(None)
    with pytest.raises(EyesError):
        pe.parse_mask("{}")


def test_mask_failure_means_no_frame_sent(tmp_path):
    conn, jev = FakeConn(), FakeJev()
    conn.mask_error = True
    eyes = make_eyes(conn, jev, tmp_path)
    with pytest.raises(EyesError):
        eyes.state(["is it ok?"])
    assert jev.asked == []                                         # в Jev не ушло ничего


def test_frame_saved_and_sent_is_the_masked_one(tmp_path):
    conn = FakeConn(mask={"vw": 800, "vh": 600, "rects": [[100, 100, 50, 20, "text:email"]]})
    jev = FakeJev()
    eyes = make_eyes(conn, jev, tmp_path)
    eyes.state(["q?"])
    saved = Image.open(next((tmp_path / "run").glob("01_state.png")))
    assert saved.getpixel((125, 110)) == pe.MASK_COLOR
    sent = jev.asked[0]["image"]
    assert sent.getpixel((round(125 * sent.width / 800), round(110 * sent.height / 600))) == pe.MASK_COLOR
    assert jev.asked[0]["state_text"] == pe.GRAY_NOTE


def test_mask_off_sends_raw_frame_and_skips_dom_scan(tmp_path, capsys):
    conn, jev = FakeConn(mask={"vw": 800, "vh": 600, "rects": [[0, 0, 800, 600, "text:email"]]}), FakeJev()
    eyes = make_eyes(conn, jev, tmp_path, mask=False)
    eyes.state(["q?"])
    assert jev.asked[0]["image"].getpixel((10, 10)) != pe.MASK_COLOR
    assert not any("createTreeWalker" in e for e in conn.evals)
    assert jev.asked[0]["state_text"] is None
    assert "маска кадров выключена" in capsys.readouterr().err
    assert '"mask_disabled"' in (tmp_path / "run" / "events.jsonl").read_text()


# ---------------------------------------------------------------- затвор по ключу

@pytest.mark.parametrize("setting,valid,expected", [("auto", True, True), ("auto", False, False),
                                                    ("on", False, True), ("off", True, False)])
def test_resolve_mask(setting, valid, expected):
    assert pe.resolve_mask(setting, valid) is expected


def test_resolve_mask_rejects_garbage():
    with pytest.raises(EyesError):
        pe.resolve_mask("maybe", True)


@pytest.mark.parametrize("state", ["missing", "invalid", "unreachable"])
def test_eyes_unavailable_without_valid_key(state, tmp_path):
    st = SimpleNamespace(valid=False, state=state, detail="x")
    with pytest.raises(EyesUnavailable):
        pe.open_eyes(FakeConn(), status_fn=lambda: st, jev_factory=FakeJev, run_dir=tmp_path)


def test_open_eyes_default_mask_on_with_valid_key_and_opt_out(tmp_path):
    ok = SimpleNamespace(valid=True, state="valid", detail="")
    e = pe.open_eyes(FakeConn(), status_fn=lambda: ok, jev_factory=FakeJev, run_dir=tmp_path / "a")
    assert e.mask is True
    e2 = pe.open_eyes(FakeConn(), mask_setting="off", status_fn=lambda: ok, jev_factory=FakeJev, run_dir=tmp_path / "b")
    assert e2.mask is False


# ---------------------------------------------------------------- рейтинг и клик

def test_rank_orders_scrubs_labels_and_reports_margin(tmp_path):
    conn = FakeConn(cands=[cand(0, "Отчёты"), cand(1, "ivan@mail.ru"), cand(2, "Устройства", x=700, y=500)])
    jev = FakeJev({"Устройства": 0.9, "Отчёты": 0.3})
    r = make_eyes(conn, jev, tmp_path).rank("open the devices report")
    assert [i["label"] for i in r["items"]][:2] == ["Устройства", "Отчёты"]
    assert r["margin"] == 0.6
    texts = " ".join(q["instructions"] for q in jev.asked[0]["questions"].values())
    assert "ivan@mail.ru" not in texts and "[hidden]" in texts     # почта не ушла в вопросы
    assert "bottom right" in texts                                  # подсказка положения для одинаковых подписей


def test_rank_goal_is_scrubbed(tmp_path):
    jev = FakeJev()
    make_eyes(FakeConn(cands=[cand(0, "OK")]), jev, tmp_path).rank("write to boss@corp.com")
    assert "boss@corp.com" not in jev.asked[0]["questions"]["n0"]["instructions"]


def test_click_success_hits_dom_coordinates_and_verifies(tmp_path):
    conn = FakeConn(cands=[cand(0, "Отчёты"), cand(1, "Устройства")], hit={"ok": True, "x": 100.4, "y": 50.6})
    jev = FakeJev({"Устройства": 0.9})
    res = make_eyes(conn, jev, tmp_path).click("open devices", verify=["Is the devices report open?"])
    assert res["decision"] == "clicked" and conn.clicks == [(100, 51)]
    assert res["url"] == "https://app.example.com/a"               # query в вывод/журнал не попадает
    assert "verify" in res and "verified" in res
    assert "SECRET" not in (tmp_path / "run" / "events.jsonl").read_text()


def test_click_refuses_low_score_without_clicking(tmp_path):
    conn = FakeConn(cands=[cand(0, "Отчёты")])
    res = make_eyes(conn, FakeJev({"Отчёты": 0.2}), tmp_path).click("x")
    assert res["decision"] == "refused" and "низкая" in res["reason"] and conn.clicks == []


def test_click_refuses_ambiguous(tmp_path):
    conn = FakeConn(cands=[cand(0, "Отчёты", href="/a"), cand(1, "Отчёты ", href="/b")])
    res = make_eyes(conn, FakeJev({"Отчёты": 0.8}), tmp_path).click("x")
    assert res["decision"] == "refused" and "неоднозначно" in res["reason"] and conn.clicks == []


def test_click_refuses_destructive_label_unless_allowed(tmp_path):
    conn = FakeConn(cands=[cand(0, "Удалить приложение")])
    jev = FakeJev({"Удалить приложение": 0.95})
    res = make_eyes(conn, jev, tmp_path).click("x")
    assert res["decision"] == "refused" and conn.clicks == []
    res2 = make_eyes(conn, jev, tmp_path / "2").click("x", allow_destructive=True)
    assert res2["decision"] == "clicked"


def test_click_refuses_when_element_is_covered(tmp_path):
    conn = FakeConn(cands=[cand(0, "Отчёты")], hit={"ok": False, "covered_by": "DIV:Реклама"})
    res = make_eyes(conn, FakeJev({"Отчёты": 0.9}), tmp_path).click("x")
    assert res["decision"] == "refused" and "перекрыт" in res["reason"] and conn.clicks == []


def test_click_dry_run_never_clicks(tmp_path):
    conn = FakeConn(cands=[cand(0, "Отчёты")])
    res = make_eyes(conn, FakeJev({"Отчёты": 0.9}), tmp_path).click("x", dry_run=True)
    assert res["decision"] == "dry_run" and conn.clicks == []


def test_budget_limits_jev_calls(tmp_path):
    eyes = make_eyes(FakeConn(), FakeJev(), tmp_path, max_calls=1)
    eyes.state(["a?"])
    with pytest.raises(EyesError, match="бюджет"):
        eyes.state(["b?"])


def test_journal_never_contains_the_key(tmp_path, monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", SECRET_KEY)
    conn = FakeConn(cands=[cand(0, "Отчёты")])
    make_eyes(conn, FakeJev({"Отчёты": 0.9}), tmp_path).click("open reports")
    for f in (tmp_path / "run").glob("*"):
        if f.suffix == ".jsonl":
            assert SECRET_KEY not in f.read_text()


# ---------------------------------------------------------------- ground (Box + Noul + DOM)

def test_ground_maps_normalized_box_to_dom_and_clicks_element_center(tmp_path):
    conn = FakeConn(snap={"x": 500.0, "y": 270.0, "tag": "BUTTON", "label": "Go"})
    res = make_eyes(conn, FakeJev(exists=0.9, box=(0.4, 0.4, 0.6, 0.5)), tmp_path).ground("the Go button")
    assert res["decision"] == "clicked" and conn.clicks == [(500, 270)]
    snap_expr = [e for e in conn.evals if "elementFromPoint" in e and "closest" in e]
    assert snap_expr                                                # привязка к DOM выполнялась


def test_ground_refuses_when_object_absent_even_though_box_is_returned(tmp_path):
    conn = FakeConn()
    res = make_eyes(conn, FakeJev(exists=0.1), tmp_path).ground("the Go button")
    assert res["decision"] == "refused" and conn.clicks == []


def test_ground_refuses_without_interactive_element_and_can_only_find(tmp_path):
    conn = FakeConn(snap={"err": "no_interactive", "tag": "DIV"})
    assert make_eyes(conn, FakeJev(), tmp_path).ground("x")["decision"] == "refused"
    assert conn.clicks == []
    conn2 = FakeConn()
    assert make_eyes(conn2, FakeJev(), tmp_path / "2").ground("x", click=False)["decision"] == "found"
    assert conn2.clicks == []
