#!/usr/bin/env python3
"""pixelbrowse_eyes — НЕОБЯЗАТЕЛЬНЫЙ слой «глаза»: зрение Jev поверх CDP-управления браузером.

Без этого модуля и без jev-core весь pixelbrowse работает как раньше. «Глаза» нужны, когда
DOM-селекторы не дают ответа: «какой из пунктов меню ведёт к цели», «где на экране нужный элемент»,
«та ли страница открылась». Принцип: Jev даёт СУЖДЕНИЕ (оценки 0..1), действие всегда делает DOM:
координаты клика берутся из getBoundingClientRect, перед кликом идёт hit-test (не перекрыт ли
элемент), после клика — проверка эффекта.

МАСКА КАДРОВ (по умолчанию ВКЛЮЧЕНА, если ключ Jev валиден; `--mask off` — осознанный отказ):
в Jev уходит КОПИЯ скриншота, где закрашены (по DOM, не по распознаванию) пароли и поля email/tel/
карт/OTP, любой текст, похожий на email, телефон, карту, длинную цифровую/буквенную «секретную»
строку, кросс-доменные iframe, элементы `[data-pixelbrowse-mask]` и всё, что задано в
`PIXELBROWSE_MASK_SELECTORS` (CSS через запятую). Подписи кнопок, уходящие в вопросы к Jev, чистятся
теми же шаблонами. Если маску построить не удалось — кадр НЕ отправляется (fail-closed).

ЗАТВОР: «глаза» включаются только при валидном ключе (jev_core.key_status): нет ключа, 401/403 или
сервер недоступен => слой выключен, CLI завершается кодом 3. Ключ — в окружении, .env проекта или
~/.config/jev/.env; в логи и вывод не попадает.

CLI (имя браузера, не порт):
  pixelbrowse-eyes [--browser yandex|yandex9224|chrome] [--tab SUBSTR] [--mask auto|on|off] <команда>
    status                           ключ, маска, доступность (вкладка не нужна)
    frame [--out F]                  сохранить кадр ТАК, КАК он уйдёт в Jev (без запроса к Jev)
    state "вопрос" ["вопрос" ...]    оценки 0..1 «да» по кадру (Noul)
    rank "цель" [--scope CSS]        рейтинг кликабельных кандидатов по цели
    click "цель" [--scope CSS] [--dry-run] [--verify "вопрос"]...   rank -> hit-test -> клик -> проверка
    ground "что" [--verify-what X] [--no-click]   Box+Noul -> привязка к DOM -> клик
Коды выхода: 0 ок, 1 ошибка, 2 отказ затворов (низкая уверенность/неоднозначно/опасная подпись/
перекрытие), 3 «глаза» недоступны.
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

try:
    from PIL import Image, ImageDraw
except ImportError:  # pragma: no cover
    Image = ImageDraw = None  # type: ignore[assignment]

RUN_ROOT = Path(os.environ.get("PIXELBROWSE_EYES_RUNS", "/tmp/pixelbrowse_eyes"))
MASK_COLOR = (64, 64, 64)
MASK_PAD = 3
GRAY_NOTE = "Dark gray rectangles are redacted private data; ignore them."
MAX_MASK_RECTS = 400

# Шаблоны «приватного» текста. Синтаксис — общее подмножество Python re и JavaScript RegExp:
# одни и те же строки идут и в JS (маска по DOM), и в Python (чистка подписей кнопок).
PATTERNS: dict[str, str] = {
    "email": r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}",
    "phone": r"(?:\+\d|\b[78])[\d\s().\-]{9,14}\d",
    "card": r"\b\d{4}(?:[ \-]\d{4}){3}\b",
    "digits": r"\b\d{16,}\b",
    "jwt": r"eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{5,}",
    "token": r"[A-Za-z0-9_\-]{32,}",
}
FIELD_SELECTORS = [
    'input[type="password"]', 'input[type="email"]', 'input[type="tel"]',
    'input[autocomplete^="cc-"]', 'input[autocomplete="one-time-code"]',
    "[data-pixelbrowse-mask]", ".pixelbrowse-mask",
]
INTERACTIVE = ('a[href],button,[role=button],[role=link],[role=menuitem],[role=tab],[role=option],'
               'input[type=submit],input[type=button],summary')
# Подписи, по которым «глаза» не кликают без явного --allow-destructive.
DANGEROUS = re.compile(r"удал|delete|remove|архив|archiv|выйти|выход|log\s?out|sign\s?out|оплат|\bpay|"
                       r"purchase|купить|деактив|отключ|revoke|отозв|\breset|сброс", re.IGNORECASE)


def ensure_jev_core() -> None:
    """Подключить общий пакет jev-core: .pth из jev-core/install.sh, иначе $JEV_CORE_ROOT / ~/GitHub/tools/jev-core."""
    try:
        import jev_core  # noqa: F401
    except ImportError:
        sys.path.insert(0, os.environ.get("JEV_CORE_ROOT", str(Path.home() / "GitHub" / "tools" / "jev-core")))
        import jev_core  # noqa: F401  (ImportError пробросится — вызывающий превратит в «глаза недоступны»)


class EyesError(RuntimeError):
    pass


class EyesUnavailable(EyesError):
    """«Глаза» выключены: ключ Jev отсутствует/невалиден/не подтверждён."""


# ----------------------------------------------------------------------------- маска

MASK_JS = r"""(function(cfg){
  const rects=[]; const vw=innerWidth, vh=innerHeight;
  const add=(r,why)=>{ if(r.width<2||r.height<2) return;
    if(r.bottom<0||r.top>vh||r.right<0||r.left>vw) return;
    if(rects.length<cfg.max) rects.push([r.left,r.top,r.width,r.height,why]); };
  const res=Object.entries(cfg.patterns).map(([k,s])=>[k,new RegExp(s,'g')]);
  const hit=(t)=>{ for(const [k,re] of res){ re.lastIndex=0; if(re.test(t)) return k; } return null; };
  const roots=[document]; const seen=new Set();
  for(let i=0;i<roots.length;i++){            // document + открытые shadow root
    const root=roots[i];
    for(const sel of cfg.selectors){ let l; try{ l=root.querySelectorAll(sel); }catch(e){ continue; }
      for(const e of l){ const cs=getComputedStyle(e);
        if(cs.visibility==='hidden'||cs.display==='none') continue; add(e.getBoundingClientRect(),'selector'); } }
    for(const e of root.querySelectorAll('input,textarea')){ const v=e.value||'';
      if(v){ const k=hit(v); if(k) add(e.getBoundingClientRect(),'field:'+k); } }
    for(const f of root.querySelectorAll('iframe')){ let same=false; try{ same=!!f.contentDocument; }catch(e){}
      if(!same) add(f.getBoundingClientRect(),'iframe'); }
    for(const e of root.querySelectorAll('*')){ if(e.shadowRoot && !seen.has(e.shadowRoot)){ seen.add(e.shadowRoot); roots.push(e.shadowRoot); } }
    const tw=document.createTreeWalker(root===document?document.body:root,NodeFilter.SHOW_TEXT);
    let n,cnt=0;
    while((n=tw.nextNode()) && cnt++<cfg.maxNodes){
      const t=n.nodeValue; if(!t||t.length<5) continue;
      const p=n.parentElement; if(!p) continue;
      const tag=p.tagName; if(tag==='SCRIPT'||tag==='STYLE'||tag==='NOSCRIPT') continue;
      const cs=getComputedStyle(p); if(cs.visibility==='hidden'||cs.display==='none') continue;
      for(const [k,re] of res){ re.lastIndex=0; let m;
        while((m=re.exec(t))){ const r=document.createRange(); r.setStart(n,m.index); r.setEnd(n,m.index+m[0].length);
          for(const rr of r.getClientRects()) add(rr,'text:'+k); if(m[0].length===0) re.lastIndex++; } }
    }
  }
  return JSON.stringify({vw:vw,vh:vh,rects:rects});
})(__CFG__)"""

CANDS_JS = r"""(function(cfg){
  document.querySelectorAll('[data-pbeye]').forEach(e=>e.removeAttribute('data-pbeye'));
  const scopeEl=cfg.scope?document.querySelector(cfg.scope):document;
  if(!scopeEl) return JSON.stringify({err:'scope_not_found'});
  const base=[...scopeEl.querySelectorAll(cfg.interactive)];
  const ptr=[...scopeEl.querySelectorAll('div,span,li,label,td')].filter(e=>getComputedStyle(e).cursor==='pointer'
    &&!base.includes(e)&&!base.some(b=>b.contains(e)));
  const out=[]; const seen=new Set(); let id=0;
  for(const e of base.concat(ptr)){
    const r=e.getBoundingClientRect(); if(r.width<4||r.height<4) continue;
    const cs=getComputedStyle(e); if(cs.visibility==='hidden'||cs.display==='none') continue;
    if(r.bottom<0||r.top>innerHeight||r.right<0||r.left>innerWidth) continue;
    const label=(e.innerText||e.getAttribute('aria-label')||e.title||'').trim().replace(/\s+/g,' ').slice(0,80);
    if(!label) continue;
    const href=e.getAttribute('href')||'';
    const key=label+'|'+href; if(seen.has(key)) continue; seen.add(key);
    e.setAttribute('data-pbeye',String(id));
    out.push({id:id++,label:label,href:href.slice(0,160),tag:e.tagName,x:r.left,y:r.top,w:r.width,h:r.height});
    if(out.length>=cfg.max) break;
  }
  return JSON.stringify({vw:innerWidth,vh:innerHeight,cands:out});
})(__CFG__)"""

HITTEST_JS = r"""(function(id){
  const e=document.querySelector('[data-pbeye="'+id+'"]'); if(!e) return JSON.stringify({err:'gone'});
  e.scrollIntoView({block:'nearest',inline:'nearest'});
  const r=e.getBoundingClientRect(); const cx=r.left+r.width/2, cy=r.top+r.height/2;
  if(r.width<2||r.height<2||cx<0||cy<0||cx>innerWidth||cy>innerHeight) return JSON.stringify({err:'offscreen'});
  const top=document.elementFromPoint(cx,cy);
  const ok=!!top&&(top===e||e.contains(top));
  document.querySelectorAll('[data-pbeye]').forEach(x=>x.removeAttribute('data-pbeye'));
  return JSON.stringify({ok:ok,x:cx,y:cy,covered_by:ok?null:(top?top.tagName+':'+(top.innerText||'').trim().slice(0,30):'none')});
})(__ID__)"""

SNAP_JS = r"""(function(px,py,sel){
  let e=document.elementFromPoint(px,py); if(!e) return JSON.stringify({err:'no_element'});
  const a=e.closest(sel); if(!a) return JSON.stringify({err:'no_interactive',tag:e.tagName});
  const r=a.getBoundingClientRect();
  return JSON.stringify({x:r.left+r.width/2,y:r.top+r.height/2,tag:a.tagName,
    label:(a.innerText||a.getAttribute('aria-label')||'').trim().replace(/\s+/g,' ').slice(0,60)});
})(__PX__,__PY__,__SEL__)"""


def scrub_text(text: str) -> str:
    """Убрать из подписи всё, что похоже на приватные данные (те же шаблоны, что и в маске)."""
    for rx in PATTERNS.values():
        text = re.sub(rx, "[hidden]", text)
    return text


def extra_selectors() -> list[str]:
    raw = os.environ.get("PIXELBROWSE_MASK_SELECTORS", "")
    return [s.strip() for s in raw.split(",") if s.strip()]


def build_mask_js(extra: list[str] | None = None, max_nodes: int = 20000) -> str:
    cfg = {"selectors": FIELD_SELECTORS + (extra or []), "patterns": PATTERNS,
           "max": MAX_MASK_RECTS, "maxNodes": max_nodes}
    return MASK_JS.replace("__CFG__", json.dumps(cfg))


@dataclass
class MaskInfo:
    vw: float
    vh: float
    rects: list[tuple[float, float, float, float, str]] = field(default_factory=list)

    def reasons(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for *_, why in self.rects:
            out[why] = out.get(why, 0) + 1
        return out


def parse_mask(raw: Any) -> MaskInfo:
    if not isinstance(raw, str) or raw.startswith("JS_ERROR"):
        raise EyesError(f"маска не построена: {str(raw)[:120]}")
    try:
        d = json.loads(raw)
        return MaskInfo(float(d["vw"]), float(d["vh"]), [tuple(r) for r in d["rects"]])  # type: ignore[misc]
    except (ValueError, KeyError, TypeError) as e:
        raise EyesError(f"маска не построена: неверный ответ страницы ({type(e).__name__})") from e


def merge_masks(a: MaskInfo, b: MaskInfo) -> MaskInfo:
    return MaskInfo(b.vw, b.vh, a.rects + b.rects)


def redact(img: "Image.Image", info: MaskInfo, pad: int = MASK_PAD) -> "Image.Image":
    """Закрасить прямоугольники на КОПИИ кадра. Масштаб — по реальному размеру кадра (dpr учтён)."""
    out = img.convert("RGB").copy()
    if info.vw <= 0 or info.vh <= 0:
        raise EyesError("маска: нулевой размер вьюпорта")
    sx, sy = out.width / info.vw, out.height / info.vh
    d = ImageDraw.Draw(out)
    for x, y, w, h, _why in info.rects:
        d.rectangle([x * sx - pad, y * sy - pad, (x + w) * sx + pad, (y + h) * sy + pad], fill=MASK_COLOR)
    return out


# ----------------------------------------------------------------------------- глаза

@dataclass
class Cand:
    id: int
    label: str
    href: str
    x: float
    y: float
    w: float
    h: float
    vw: float = 0
    vh: float = 0

    def where(self) -> str:
        cx, cy = self.x + self.w / 2, self.y + self.h / 2
        col = "left" if cx < self.vw / 3 else "right" if cx > 2 * self.vw / 3 else "center"
        row = "top" if cy < self.vh / 3 else "bottom" if cy > 2 * self.vh / 3 else "middle"
        return f"{row} {col}"


def safe_url(url: str) -> str:
    """В журнал — только схема+хост+путь (в query бывают токены)."""
    u = urlsplit(url or "")
    return f"{u.scheme}://{u.netloc}{u.path}" if u.scheme else (url or "")[:80]


class Eyes:
    def __init__(self, conn: Any, jev: Any, mask: bool = True, run_dir: Path | None = None,
                 max_calls: int | None = None, max_cands: int = 40, sleep: Callable[[float], None] = time.sleep):
        from_env = os.environ.get("PIXELBROWSE_EYES_MAX_CALLS")
        self.conn = conn
        self.jev = jev
        self.mask = mask
        self.max_calls = max_calls if max_calls is not None else int(from_env or 60)
        self.max_cands = max_cands
        self.calls = 0
        self.step = 0
        self._sleep = sleep
        self.run_dir = Path(run_dir) if run_dir else RUN_ROOT / time.strftime("%Y%m%d-%H%M%S")
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self._log_file = self.run_dir / "events.jsonl"
        if not mask:
            print("pixelbrowse-eyes: ВНИМАНИЕ: маска кадров выключена — кадры уходят в Jev как есть",
                  file=sys.stderr)
            self.log("mask_disabled")

    # ---- журнал: подписи уже очищены, query из URL убран, ключа нет
    def log(self, event: str, **kw: Any) -> None:
        rec = {"t": round(time.time(), 2), "ev": event, **kw}
        with open(self._log_file, "a") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    # ---- кадр
    def _capture(self) -> "Image.Image":
        try:
            res = self.conn.cmd("Page.captureScreenshot", format="png")
        except Exception as e:  # noqa: BLE001 — таймаут CDP чаще всего = вкладка в фоне (brief §13.1)
            raise EyesError(f"скриншот не получен ({type(e).__name__}): вкладка в фоне? без --no-front она выводится на передний план") from e
        b64 = res.get("result", {}).get("data", "")
        if not b64:
            raise EyesError("скриншот не получен")
        return Image.open(io.BytesIO(base64.b64decode(b64))).convert("RGB")

    def _mask_info(self) -> MaskInfo:
        return parse_mask(self.conn.eval(build_mask_js(extra_selectors())))

    def frame(self, name: str = "frame") -> tuple["Image.Image", dict]:
        """Кадр в том виде, в каком он уйдёт в Jev (замаскированный). Сохраняется в run_dir."""
        meta: dict = {"mask": self.mask}
        before = self._mask_info() if self.mask else None
        img = self._capture()
        if self.mask:
            after = self._mask_info()                 # объединяем «до» и «после»: контент мог сдвинуться
            info = merge_masks(before, after)         # type: ignore[arg-type]
            img = redact(img, info)
            meta["mask_rects"] = len(info.rects)
            meta["mask_reasons"] = info.reasons()
        self.step += 1
        path = self.run_dir / f"{self.step:02d}_{name}.png"
        img.save(path)
        meta["path"] = str(path)
        return img, meta

    def _ask(self, questions: dict, name: str) -> tuple[Any, dict]:
        if self.calls >= self.max_calls:
            raise EyesError(f"бюджет запросов к Jev исчерпан ({self.max_calls}); --max-calls/PIXELBROWSE_EYES_MAX_CALLS")
        ensure_jev_core()
        from jev_core import prepare_image
        img, meta = self.frame(name)
        pim, _ = prepare_image(img)
        self.calls += 1
        res = self.jev.ask(pim, questions, state_text=GRAY_NOTE if self.mask else None)
        meta["dt"] = round(res.latency, 2)
        meta["tokens"] = res.usage.get("input_tokens")
        return res, meta

    # ---- суждения
    def state(self, questions: dict[str, str] | list[str]) -> dict[str, float]:
        qs = questions if isinstance(questions, dict) else {f"q{i}": q for i, q in enumerate(questions)}
        res, meta = self._ask({k: {"type": "noul", "instructions": scrub_text(v)} for k, v in qs.items()}, "state")
        out = {k: round(res.noul(k), 2) for k in qs}
        self.log("state", answers=out, **{k: v for k, v in meta.items() if k != "path"}, frame=meta["path"])
        return out

    def candidates(self, scope: str | None = None) -> list[Cand]:
        cfg = {"scope": scope, "interactive": INTERACTIVE, "max": 300}
        raw = self.conn.eval(CANDS_JS.replace("__CFG__", json.dumps(cfg)))
        if not isinstance(raw, str) or raw.startswith("JS_ERROR"):
            raise EyesError(f"кандидаты не получены: {str(raw)[:120]}")
        d = json.loads(raw)
        if d.get("err"):
            raise EyesError(f"scope: {d['err']} ({scope})")
        return [Cand(c["id"], scrub_text(c["label"]), c["href"], c["x"], c["y"], c["w"], c["h"], d["vw"], d["vh"])
                for c in d["cands"]]

    def rank(self, goal: str, scope: str | None = None, top: int = 5) -> dict:
        cands = self.candidates(scope)
        if not cands:
            return {"goal": goal, "items": [], "margin": 0.0, "truncated": 0}
        truncated = max(0, len(cands) - self.max_cands)
        cands = cands[: self.max_cands]
        goal_s = scrub_text(goal)
        qs = {f"n{i}": {"type": "noul", "instructions":
                        f'In `screen`, is the link or button labeled "{c.label}" (at the {c.where()} of the screen) '
                        f"the right one to click in order to {goal_s}?"} for i, c in enumerate(cands)}
        res, meta = self._ask(qs, "rank")
        scored = sorted(((round(res.noul(f"n{i}"), 2), c) for i, c in enumerate(cands)), key=lambda t: -t[0])
        margin = round(scored[0][0] - scored[1][0], 2) if len(scored) > 1 else scored[0][0]
        items = [{"score": s, "label": c.label, "href_path": urlsplit(c.href).path, "id": c.id} for s, c in scored[:top]]
        self.log("rank", goal=goal_s, top=items, margin=margin, truncated=truncated,
                 **{k: v for k, v in meta.items() if k != "path"}, frame=meta["path"])
        return {"goal": goal, "items": items, "margin": margin, "truncated": truncated, "_cands": scored}

    def click(self, goal: str, scope: str | None = None, min_score: float = 0.45, min_margin: float = 0.08,
              dry_run: bool = False, verify: list[str] | None = None, allow_destructive: bool = False,
              settle_timeout: float = 8.0) -> dict:
        r = self.rank(goal, scope)
        scored = r.pop("_cands", [])
        out: dict = {"goal": goal, "top": r["items"][:3], "margin": r["margin"]}
        if not scored:
            return {**out, "decision": "refused", "reason": "нет кандидатов"}
        s, cand = scored[0]
        out["chosen"] = {"label": cand.label, "score": s}
        if s < min_score:
            return {**out, "decision": "refused", "reason": f"низкая уверенность {s} < {min_score}"}
        if len(scored) > 1 and r["margin"] < min_margin:
            return {**out, "decision": "refused", "reason": f"неоднозначно: отрыв {r['margin']} < {min_margin}"}
        if DANGEROUS.search(cand.label) and not allow_destructive:
            return {**out, "decision": "refused", "reason": "подпись похожа на разрушительное действие (нужен --allow-destructive)"}
        if dry_run:
            return {**out, "decision": "dry_run"}
        hit = json.loads(self.conn.eval(HITTEST_JS.replace("__ID__", str(int(cand.id)))))
        if hit.get("err") or not hit.get("ok"):
            self.log("click_refused", goal=scrub_text(goal), chosen=cand.label, hit=hit)
            return {**out, "decision": "refused", "reason": f"hit-test: {hit.get('err') or 'элемент перекрыт'} {hit.get('covered_by') or ''}".strip()}
        u0 = self.conn.eval("location.href")
        l0 = self.conn.eval("document.body.innerText.length")
        self.conn.mouse_click(round(hit["x"]), round(hit["y"]))
        changed = self.conn.poll(f"(location.href!=={json.dumps(u0)}||document.body.innerText.length!=={json.dumps(l0)})?1:null",
                                 timeout=settle_timeout, interval=0.4)
        self._sleep(0.8)
        url = self.conn.eval("location.href")
        out.update({"decision": "clicked", "url": safe_url(str(url)), "url_changed": url != u0, "dom_changed": bool(changed)})
        if verify:
            ans = self.state(verify)
            out["verify"] = ans
            out["verified"] = all(v >= 0.5 for v in ans.values())
        self.log("click", goal=scrub_text(goal), chosen=cand.label, score=s, margin=r["margin"],
                 url=out["url"], url_changed=out["url_changed"], verified=out.get("verified"))
        return out

    def ground(self, what: str, verify_what: str | None = None, click: bool = True, min_exists: float = 0.5) -> dict:
        """Box по описанию + парный Noul «объект есть?» (Box всегда возвращает рамку!) -> DOM -> клик."""
        what_s = scrub_text(what)
        res, meta = self._ask({
            "bx": {"type": "box", "instructions": f"Bounding box of {what_s} in `screen`"},
            "ex": {"type": "noul", "instructions": f"Is {scrub_text(verify_what or what)} visible in `screen`?"}}, "ground")
        b, ex = res.box("bx"), round(res.noul("ex"), 2)
        vw = self.conn.eval("innerWidth")
        vh = self.conn.eval("innerHeight")
        px, py = b.center[0] * float(vw), b.center[1] * float(vh)   # Box — нормализованные 0..1
        out: dict = {"what": what, "exists": ex, "box": [round(v, 3) for v in (b.left, b.top, b.right, b.bottom)],
                     "box_confidence": b.confidence}
        if ex < min_exists:
            out.update(decision="refused", reason=f"объект не найден: exists {ex} < {min_exists}")
        else:
            snap = json.loads(self.conn.eval(SNAP_JS.replace("__PX__", repr(px)).replace("__PY__", repr(py))
                                             .replace("__SEL__", json.dumps(INTERACTIVE))))
            out["snap"] = {k: (scrub_text(v) if k == "label" else v) for k, v in snap.items()}
            if snap.get("err"):
                out.update(decision="refused", reason=f"нет кликабельного элемента под рамкой ({snap['err']})")
            elif not click:
                out["decision"] = "found"
            elif DANGEROUS.search(snap.get("label", "")):
                out.update(decision="refused", reason="подпись похожа на разрушительное действие")
            else:
                self.conn.mouse_click(round(snap["x"]), round(snap["y"]))
                out["decision"] = "clicked"
        self.log("ground", what=what_s, exists=ex, decision=out["decision"], snap=out.get("snap"),
                 **{k: v for k, v in meta.items() if k != "path"}, frame=meta["path"])
        return out


# ----------------------------------------------------------------------------- вход / CLI

def resolve_mask(setting: str, key_valid: bool) -> bool:
    setting = (setting or "auto").lower()
    if setting not in ("auto", "on", "off"):
        raise EyesError(f"--mask: auto|on|off, получено {setting!r}")
    return key_valid if setting == "auto" else setting == "on"


def open_eyes(conn: Any, mask_setting: str = "auto", run_dir: Path | None = None, max_calls: int | None = None,
              status_fn: Callable[[], Any] | None = None, jev_factory: Callable[[], Any] | None = None) -> Eyes:
    """Затвор: «глаза» появляются только при валидном ключе. Иначе EyesUnavailable."""
    try:
        ensure_jev_core()
        from jev_core import Jev, key_status
    except ImportError as e:
        raise EyesUnavailable("пакет jev-core не найден (tools/jev-core/install.sh)") from e
    st = (status_fn or key_status)()
    if not st.valid:
        raise EyesUnavailable(f"ключ Jev: {st.state} — {st.detail}")
    return Eyes(conn, jev_factory() if jev_factory else Jev(), mask=resolve_mask(mask_setting, True),
                run_dir=run_dir, max_calls=max_calls)


def _json(obj: Any) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="pixelbrowse-eyes", description=__doc__.split("\n\n")[0])
    ap.add_argument("--browser", default=os.environ.get("PIXELBROWSE_BROWSER", "chrome"), help="yandex|yandex9224|chrome")
    ap.add_argument("--tab", default="", help="подстрока URL вкладки")
    ap.add_argument("--mask", default=os.environ.get("PIXELBROWSE_MASK", "auto"), help="auto (по умолчанию)|on|off")
    ap.add_argument("--run-dir", type=Path, default=None)
    ap.add_argument("--max-calls", type=int, default=None)
    ap.add_argument("--no-front", action="store_true", help="не выводить вкладку на передний план (фоновая вкладка может не отдавать кадры)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    p = sub.add_parser("frame"); p.add_argument("--out", type=Path)
    p = sub.add_parser("state"); p.add_argument("questions", nargs="+")
    p = sub.add_parser("rank"); p.add_argument("goal"); p.add_argument("--scope"); p.add_argument("--top", type=int, default=5)
    p = sub.add_parser("click"); p.add_argument("goal"); p.add_argument("--scope")
    p.add_argument("--min-score", type=float, default=0.45); p.add_argument("--min-margin", type=float, default=0.08)
    p.add_argument("--dry-run", action="store_true"); p.add_argument("--verify", action="append")
    p.add_argument("--allow-destructive", action="store_true")
    p = sub.add_parser("ground"); p.add_argument("what"); p.add_argument("--verify-what"); p.add_argument("--no-click", action="store_true")
    a = ap.parse_args(argv)

    os.environ["PIXELBROWSE_BROWSER"] = a.browser          # до импорта cdp_spa
    if a.cmd == "status":
        try:
            ensure_jev_core()
            from jev_core import key_status
            st = key_status()
            _json({"jev_key": st.state, "detail": st.detail, "eyes_available": st.valid,
                   "mask_setting": a.mask, "mask_effective": resolve_mask(a.mask, st.valid)})
            return 0 if st.valid else 3
        except ImportError:
            _json({"jev_key": "no_jev_core", "eyes_available": False})
            return 3
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from cdp_spa import Conn
    conn = Conn(tab_substr=a.tab, bring_front=not a.no_front)
    try:
        if a.cmd == "frame":                               # без Jev: показать, что уйдёт
            eyes = Eyes(conn, jev=None, mask=a.mask != "off", run_dir=a.run_dir)
            _, meta = eyes.frame("frame")
            if a.out:
                Image.open(meta["path"]).save(a.out)
                meta["path"] = str(a.out)
            _json(meta)
            return 0
        eyes = open_eyes(conn, a.mask, a.run_dir, a.max_calls)
        if a.cmd == "state":
            _json(eyes.state(a.questions))
        elif a.cmd == "rank":
            r = eyes.rank(a.goal, a.scope, a.top)
            r.pop("_cands", None)
            _json(r)
        elif a.cmd == "click":
            r = eyes.click(a.goal, a.scope, a.min_score, a.min_margin, a.dry_run, a.verify, a.allow_destructive)
            _json(r)
            return 2 if r["decision"] == "refused" else 0
        elif a.cmd == "ground":
            r = eyes.ground(a.what, a.verify_what, click=not a.no_click)
            _json(r)
            return 2 if r["decision"] == "refused" else 0
        print(f"журнал и кадры: {eyes.run_dir}", file=sys.stderr)
        return 0
    except EyesUnavailable as e:
        print(f"pixelbrowse-eyes: глаза выключены: {e}", file=sys.stderr)
        return 3
    except EyesError as e:
        print(f"pixelbrowse-eyes: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
