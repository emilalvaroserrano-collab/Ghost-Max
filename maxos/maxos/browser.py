"""Playwright browser bridge.

Playwright's sync API is bound to the thread that started it, so all browser
work runs on one worker thread fed through a queue. The browser is a
persistent, visible Chrome/Chromium profile in ~/.maxos/browser-profile.
"""

import base64
import queue
import threading

from . import config

INTERACTIVE = "a,button,input,select,textarea,[role=button],[role=link],[role=checkbox],[role=tab],[contenteditable=true]"


class BrowserError(RuntimeError):
    pass


class BrowserBridge:
    def __init__(self):
        self.jobs = queue.Queue()
        self.thread = None
        self.pw = self.ctx = self.page = None

    # -- worker -----------------------------------------------------------------

    def _worker(self):
        while True:
            fn, box, done = self.jobs.get()
            try:
                box["result"] = fn()
            except Exception as e:  # surfaced to the caller
                box["error"] = e
            done.set()

    def call(self, fn, timeout=90):
        if not self.thread or not self.thread.is_alive():
            self.thread = threading.Thread(target=self._worker, name="maxos-browser", daemon=True)
            self.thread.start()
        box, done = {}, threading.Event()
        self.jobs.put((fn, box, done))
        if not done.wait(timeout):
            raise BrowserError("browser action timed out after %ss" % timeout)
        if "error" in box:
            raise BrowserError("%s: %s" % (type(box["error"]).__name__, str(box["error"])[:400]))
        return box["result"]

    # -- lifecycle (worker thread only) ----------------------------------------

    def _ensure(self):
        if self.ctx is not None:
            if self.page is None or self.page.is_closed():
                self.page = self.ctx.pages[-1] if self.ctx.pages else self.ctx.new_page()
            return
        from playwright.sync_api import sync_playwright
        config.ensure_dirs()
        self.pw = sync_playwright().start()
        kwargs = dict(user_data_dir=str(config.BROWSER_PROFILE), headless=False,
                      viewport=None, accept_downloads=True, args=["--start-maximized"])
        try:
            self.ctx = self.pw.chromium.launch_persistent_context(channel="chrome", **kwargs)
        except Exception:
            self.ctx = self.pw.chromium.launch_persistent_context(**kwargs)
        self.ctx.set_default_timeout(15000)
        self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()

    def _locate(self, a):
        p = self.page
        if a.get("selector"):
            loc = p.locator(a["selector"])
        elif a.get("role"):
            loc = p.get_by_role(a["role"], name=a.get("name"), exact=bool(a.get("exact", False)))
        elif a.get("label"):
            loc = p.get_by_label(a["label"], exact=bool(a.get("exact", False)))
        elif a.get("placeholder"):
            loc = p.get_by_placeholder(a["placeholder"])
        elif a.get("text"):
            loc = p.get_by_text(a["text"], exact=bool(a.get("exact", False)))
        else:
            raise BrowserError("give one of selector, role(+name), label, placeholder or text")
        n = int(a.get("nth", 0))
        return loc.nth(n) if (loc.count() > 1 or n) else loc.first

    def _state(self):
        return {"url": self.page.url, "title": self.page.title()}

    # -- tools ----------------------------------------------------------------

    def open(self, a):
        def go():
            self._ensure()
            if a.get("url"):
                if a.get("new_tab"):
                    self.page = self.ctx.new_page()
                self.page.goto(a["url"], wait_until="domcontentloaded")
            self.page.bring_to_front()
            return self._state()
        return self.call(go)

    def navigate(self, a):
        def go():
            self._ensure()
            self.page.goto(a["url"], wait_until=a.get("wait_until", "domcontentloaded"))
            return self._state()
        return self.call(go)

    def back(self, a):
        return self.call(lambda: (self._ensure(), self.page.go_back(), self._state())[2])

    def forward(self, a):
        return self.call(lambda: (self._ensure(), self.page.go_forward(), self._state())[2])

    def get_dom(self, a):
        def go():
            self._ensure()
            items = self.page.eval_on_selector_all(INTERACTIVE, """els => els.slice(0, 300).map((e, i) => {
                const r = e.getBoundingClientRect();
                return {i, tag: e.tagName.toLowerCase(), type: e.type || null, role: e.getAttribute('role'),
                        name: (e.getAttribute('aria-label') || e.innerText || e.value || e.placeholder || '').trim().slice(0, 80),
                        id: e.id || null, nameAttr: e.getAttribute('name'), href: e.getAttribute('href'),
                        visible: r.width > 0 && r.height > 0, disabled: !!e.disabled};
            })""")
            html = self.page.content() if a.get("include_html") else None
            return dict(self._state(), elements=[i for i in items if i["visible"]][:200],
                        html=html[:int(a.get("max_chars", 20000))] if html else None)
        return self.call(go)

    def get_accessibility_tree(self, a):
        def go():
            self._ensure()
            snap = self.page.locator(a.get("selector", "body")).aria_snapshot()
            return dict(self._state(), tree=snap[:int(a.get("max_chars", 15000))])
        return self.call(go)

    def screenshot(self, a):
        def go():
            self._ensure()
            data = self.page.screenshot(type="jpeg", quality=60, full_page=bool(a.get("full_page", False)))
            return dict(self._state(), image_b64=base64.b64encode(data).decode())
        return self.call(go)

    def find_element(self, a):
        def go():
            self._ensure()
            loc = self._locate(dict(a, nth=0)) if not a.get("selector") else self.page.locator(a["selector"])
            base = self.page.locator(a["selector"]) if a.get("selector") else loc
            count = base.count()
            found = []
            for i in range(min(count, 10)):
                el = base.nth(i)
                box = el.bounding_box()
                found.append({"nth": i, "text": (el.inner_text(timeout=2000) or "")[:80] if box else "",
                              "visible": el.is_visible(), "box": box})
            return {"count": count, "matches": found}
        return self.call(go)

    def click(self, a):
        return self.call(lambda: (self._ensure(), self._locate(a).click(button=a.get("button", "left"),
                                                                         click_count=int(a.get("count", 1))),
                                  self.page.wait_for_load_state("domcontentloaded"), self._state())[3])

    def hover(self, a):
        return self.call(lambda: (self._ensure(), self._locate(a).hover(), self._state())[2])

    def type(self, a):
        def go():
            self._ensure()
            el = self._locate(a)
            if a.get("clear", True):
                el.fill(a["value"])
            else:
                el.press_sequentially(a["value"], delay=20)
            if a.get("submit"):
                el.press("Enter")
                self.page.wait_for_load_state("domcontentloaded")
            return self._state()
        return self.call(go)

    def scroll(self, a):
        def go():
            self._ensure()
            if any(a.get(k) for k in ("selector", "role", "text", "label")):
                self._locate(a).scroll_into_view_if_needed()
            else:
                self.page.mouse.wheel(float(a.get("dx", 0)), float(a.get("dy", 600)))
            return self.page.evaluate("({x: scrollX, y: scrollY, h: document.body.scrollHeight})")
        return self.call(go)

    def select(self, a):
        return self.call(lambda: (self._ensure(), {"selected": self._locate(a).select_option(a["option"])})[1])

    def upload_file(self, a):
        return self.call(lambda: (self._ensure(), self._locate(a).set_input_files(a["paths"]), self._state())[2])

    def download_file(self, a):
        def go():
            self._ensure()
            with self.page.expect_download(timeout=60000) as info:
                if a.get("url"):
                    self.page.evaluate("u => { const l = document.createElement('a'); l.href = u; l.download = ''; "
                                       "document.body.appendChild(l); l.click(); l.remove(); }", a["url"])
                else:
                    self._locate(a).click()
            d = info.value
            target = config.DOWNLOAD_DIR / d.suggested_filename
            d.save_as(str(target))
            return {"saved": str(target)}
        return self.call(go, timeout=120)

    def get_tabs(self, a):
        def go():
            self._ensure()
            return {"tabs": [{"index": i, "url": p.url, "title": p.title(), "active": p is self.page}
                             for i, p in enumerate(self.ctx.pages)]}
        return self.call(go)

    def switch_tab(self, a):
        def go():
            self._ensure()
            pages = self.ctx.pages
            idx = int(a["index"])
            if not 0 <= idx < len(pages):
                raise BrowserError("no tab %d (have %d)" % (idx, len(pages)))
            self.page = pages[idx]
            self.page.bring_to_front()
            return self._state()
        return self.call(go)

    def wait_for_element(self, a):
        def go():
            self._ensure()
            self._locate(a).wait_for(state=a.get("state", "visible"), timeout=int(float(a.get("timeout", 15)) * 1000))
            return dict(self._state(), found=True)
        return self.call(go, timeout=float(a.get("timeout", 15)) + 10)

    def extract_content(self, a):
        def go():
            self._ensure()
            text = self._locate(a).inner_text() if any(a.get(k) for k in ("selector", "role", "text")) \
                else self.page.locator("body").inner_text()
            return dict(self._state(), text=text[:int(a.get("max_chars", 15000))])
        return self.call(go)
