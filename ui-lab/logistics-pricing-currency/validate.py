"""Read-only synthetic preview checks using an existing Chromium and CDP."""

import argparse
import base64
import itertools
import json
import os
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from urllib.request import urlopen

from websockets.sync.client import connect

SIZES = {1440: 900, 768: 1024, 390: 844, 320: 800}
CASES = [
    ("settings", "on"), ("settings", "single"), ("rates", "history"), ("rates", "invalid-rate"),
    ("locations", "inherit"), ("locations", "create"), ("locations", "location-error"),
    ("catalogue", "populated"), ("catalogue", "missing-rate"), ("service", "verify"),
    ("service", "create"), ("service", "price-blocked"), ("registration", "charges"), ("registration", "intake"),
    ("review", "reviewed"), ("review", "stale"), ("review", "manual"), ("review", "missing-rate"),
    ("review", "initial"), ("review", "unsupported-currency"), ("review", "unverified"),
    ("review", "unauthorized-override"), ("review", "price-changed"), ("review", "rate-changed"),
    ("review", "tax-changed"), ("review", "site-changed"), ("review", "quantity-changed"),
    ("review", "confirming"), ("review", "failure"), ("review", "confirmed"), ("review", "retry"),
    ("grouping", "mixed"), ("grouping", "rounding"),
    ("invoice", "issued"), ("payment", "record"), ("refund", "fee-review"), ("dashboard", "populated"),
]
CAPTURES = {
    ("settings", "on", 1440, "light"), ("settings", "single", 390, "light"),
    ("rates", "history", 1440, "dark"), ("locations", "inherit", 768, "light"),
    ("catalogue", "populated", 1440, "light"), ("service", "verify", 768, "dark"),
    ("registration", "charges", 390, "light"), ("review", "reviewed", 1440, "light"),
    ("review", "stale", 390, "dark"), ("review", "manual", 768, "dark"),
    ("grouping", "mixed", 1440, "light"), ("grouping", "rounding", 768, "dark"),
    ("invoice", "issued", 390, "light"), ("payment", "record", 390, "dark"),
    ("refund", "fee-review", 768, "light"), ("dashboard", "populated", 1440, "dark"),
}
ROLES = [
    ("settings", "on", "admin"), ("settings", "on", "staff"),
    ("review", "reviewed", "staff"), ("review", "unauthorized-override", "accountant"),
    ("review", "reviewed", "restricted"), ("dashboard", "populated", "viewer"),
    ("invoice", "issued", "restricted"),
]


class CDPError(RuntimeError):
    pass


class Browser:
    def __init__(self, websocket):
        self.ws = websocket
        self.ids = itertools.count(1)
        self.events = []

    def call(self, method, **params):
        number = next(self.ids)
        self.ws.send(json.dumps({"id": number, "method": method, "params": params}))
        while True:
            message = json.loads(self.ws.recv(timeout=20))
            if message.get("id") == number:
                if "error" in message:
                    raise CDPError(message["error"]["message"])
                return message.get("result", {})
            self.events.append(message)

    def js(self, expression):
        output = self.call("Runtime.evaluate", expression=expression, returnByValue=True, awaitPromise=True)
        if "exceptionDetails" in output:
            raise RuntimeError(output["exceptionDetails"])
        return output["result"].get("value")

    def ready_js(self, expression):
        try:
            return self.js(expression)
        except CDPError as error:
            if str(error) in {"Execution context was destroyed.", "Cannot find context with specified id",
                              "Inspected target navigated or closed"}:
                return False
            raise

    def load(self, base, width, theme, **query):
        self.call("Emulation.setDeviceMetricsOverride", width=width, height=SIZES[width],
                  deviceScaleFactor=1, mobile=False)
        self.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-reduced-motion", "value": "reduce"}])
        self.events.clear()
        target = base + "?" + urlencode({**query, "theme": theme})
        self.call("Page.navigate", url=target)
        for _ in range(60):
            if self.ready_js(f"location.href === {json.dumps(target)} && document.readyState === 'complete' && window.labReady === true"):
                self.js("document.fonts.ready.then(() => true)")
                return
            time.sleep(0.075)
        raise RuntimeError(f"Preview did not initialize for {query}: {self.events[-8:]}")

    def click(self, selector):
        self.js(f"(() => {{ const control = document.querySelector({json.dumps(selector)}); control.focus(); control.click(); return true; }})()")

    def key(self, key):
        for kind in ("keyDown", "keyUp"):
            info = {"type":kind, "key":key, "code":key,
                    "windowsVirtualKeyCode":{"Tab":9,"Escape":27,"Enter":13}[key]}
            if key=="Enter" and kind=="keyDown":
                info["text"] = "\r"
                info["unmodifiedText"] = "\r"
            self.call("Input.dispatchKeyEvent", **info)

    def capture(self, path, *, full=False):
        options = {"format": "png", "captureBeyondViewport": full}
        if full:
            content = self.call("Page.getLayoutMetrics")["cssContentSize"]
            options["clip"] = {**content, "scale": 1}
        data = self.call("Page.captureScreenshot", **options)["data"]
        path.write_bytes(base64.b64decode(data))


def inspect(browser, base, width, theme):
    dimensions = browser.js("""({
      scroll_width:document.documentElement.scrollWidth, viewport:innerWidth,
      font:[...document.fonts].some(f=>f.family==='Manrope' && f.status==='loaded'),
      theme:document.documentElement.dataset.bsTheme,
      titles:[...document.querySelectorAll('main h1')].length,
      unlabelled:[...document.querySelectorAll('input:not([type=hidden]),select')].filter(e=>e.checkVisibility()&&!e.labels.length).map(e=>e.id),
      narrow:[...document.querySelectorAll('main button,main a,main select,main input:not([type=radio],[type=checkbox]),main summary')].filter(e=>e.checkVisibility() && e.getBoundingClientRect().height < 43.5).map(e=>e.innerText||e.id),
    })""")
    origin = urlsplit(base).netloc
    requests = [
        event["params"]["request"] for event in browser.events
        if event.get("method") == "Network.requestWillBeSent"
    ]
    bad_requests = [req["url"] for req in requests if urlsplit(req["url"]).netloc != origin or req["method"] != "GET"]
    errors = [
        event["params"] for event in browser.events if event.get("method") == "Runtime.exceptionThrown"
    ]
    bad_responses = [
        event["params"]["response"]["url"] for event in browser.events
        if event.get("method") == "Network.responseReceived" and event["params"]["response"]["status"] >= 400
    ]
    assert dimensions["scroll_width"] <= width and dimensions["titles"] == 1, dimensions
    assert dimensions["font"] and dimensions["theme"] == theme, dimensions
    assert not dimensions["unlabelled"] and not dimensions["narrow"], dimensions
    assert not (bad_requests or errors or bad_responses), (bad_requests, errors, bad_responses)
    pairs = browser.js("""(() => {
      const css=getComputedStyle(document.documentElement);
      return [['text','surface'],['secondary','surface'],['primary','canvas'],['on-primary','primary'],
        ['warning','warning-bg'],['error','error-bg'],['success','success-bg']]
        .map(pair=>pair.map(key=>css.getPropertyValue('--mm-'+key).trim()));
    })()""")

    def luminance(hexcolor):
        raw = hexcolor.removeprefix("#")
        if len(raw) == 3:
            raw = "".join(value * 2 for value in raw)
        rgb = [int(raw[i:i+2], 16) / 255 for i in (0, 2, 4)]
        linear = [value / 12.92 if value <= .04045 else ((value + .055) / 1.055) ** 2.4 for value in rgb]
        return sum(value * weight for value, weight in zip(linear, [.2126, .7152, .0722]))

    contrast = []
    for foreground, background in pairs:
        dark, bright = sorted((luminance(foreground), luminance(background)))
        contrast.append(round((bright + .05) / (dark + .05), 2))
    assert min(contrast) >= 4.5, contrast
    dimensions["min_token_text_contrast"] = min(contrast)
    return dimensions


def journeys(browser, base):
    def load(screen, scenario, **extras):
        browser.load(base, 390, "light", screen=screen, scenario=scenario, **extras)

    def has(value):
        return browser.ready_js(f"document.querySelector('main')?.innerText.includes({json.dumps(value)}) ?? false")

    def wait_for(value):
        for _ in range(60):
            if has(value):
                return
            time.sleep(0.08)
        raise AssertionError(f"Missing expected state: {value}")

    load("review", "reviewed")
    browser.js("document.body.focus(); true")
    browser.key("Tab")
    assert browser.js("document.activeElement.classList.contains('skip-link')")
    browser.js("document.getElementById('open-nav').focus(); true")
    browser.key("Enter")
    assert browser.js("document.getElementById('nav-drawer').open")
    browser.key("Escape")
    assert browser.js("document.activeElement.id==='open-nav'")

    load("review", "stale")
    assert has("EUR 182.99") and has("EUR 189.78")
    assert browser.js("""(() => {
        document.querySelector('[data-action="confirm-charge"]').click();
        return document.querySelector('[data-action="confirm-charge"]').disabled &&
            document.querySelector('#review-status [role="status"]').innerText.includes('Confirming charge');
    })()""")
    wait_for("Charge confirmed")
    assert browser.js("document.querySelector('.charge-fields').disabled")
    browser.click('[data-action="retry-charge"]')
    assert has("Existing charge returned") and has("CHG-0412")

    load("review", "manual")
    assert has("EUR 45.00") and has("EUR 49.50")
    load("review", "initial", site="xcd")
    browser.click('[data-action="review-calculation"]')
    assert has("XCD 162.00")
    load("review", "reviewed", role="staff")
    assert browser.js("!document.getElementById('charge-currency')")
    load("review", "reviewed", role="restricted")
    assert has("Charge entry is restricted") and not has("182.99")
    load("review", "reviewed", role="staff", target="shipment")
    assert has("Shipment billing is restricted")

    load("rates", "invalid-rate")
    browser.click('[data-action="publish"]')
    assert has("Publication needs review") and browser.js("document.activeElement.id==='draft-eur'")
    load("rates", "history")
    browser.click('[data-action="publish"]')
    assert browser.js("document.getElementById('action-dialog').open")
    browser.key("Escape")
    assert browser.js("document.activeElement.dataset.action==='publish'")
    browser.click('[data-action="publish"]')
    browser.click('#dialog-confirm')
    wait_for("Version 13 published")

    load("settings", "off")
    browser.click('[data-action="enable"]')
    browser.click('#dialog-confirm')
    wait_for("New eligible charges use the resolved transaction currency")
    browser.click('[data-action="disable"]')
    browser.click('#dialog-confirm')
    wait_for("The business default is used for new charges and invoices")
    assert not has("Supported currencies")

    load("grouping", "draft-conflict")
    browser.click('[data-action="confirm-draft"]')
    assert has("Choose a compatible draft")
    browser.js("document.getElementById('draft-destination').value='new'; true")
    browser.click('[data-action="confirm-draft"]')
    assert browser.js("document.getElementById('action-title').innerText.includes('one EUR draft')")
    browser.key("Escape")
    browser.click('input[name="invoice-group"][value="1"]')
    browser.click('[data-action="confirm-draft"]')
    browser.click('#dialog-confirm')
    wait_for("One USD draft created")
    browser.click('main a[href*="screen=invoice"]')
    wait_for("Saved invoice amounts")
    assert has("USD 66.00") and has("MM-PCL-0149")
    browser.click('[data-action="pdf"]')
    assert browser.js("document.getElementById('dialog-details').innerText.includes('USD 66.00')")

    load("payment", "record")
    browser.click('[data-action="record-payment"]')
    browser.click('#dialog-confirm')
    wait_for("Receipt recorded")
    assert has("EUR 0.00")
    browser.click('main a[href*="screen=invoice"]')
    wait_for("Net payments received")
    assert has("EUR 0.00") and not has("Partially paid")

    load("refund", "fee-review")
    assert has("Accounting review required") and browser.js("!document.querySelector('[data-action=\"record-refund\"]')")
    load("dashboard", "populated", role="staff")
    assert not has("1,224.50")

    return ["Keyboard skip link, navigation drawer and Escape focus", "Stale comparison, confirmation and exact retry",
            "Fixed manual and catalogue examples", "Staff and restricted permission states",
            "Rate validation, confirmation focus and publication", "Owner activation and single-currency deactivation",
            "Incompatible draft, explicit one-draft confirmation and saved USD document summary",
            "Receipt recording and connected paid invoice",
            "Refund safeguard and restricted financial totals"]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8767/logistics-pricing-currency/")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--chrome", default=os.environ.get("PWA_CHROMIUM",
                        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))
    parser.add_argument("--journeys-only", action="store_true")
    parser.add_argument("--screen", choices=sorted({screen for screen, _ in CASES}),
                        help="Run the responsive matrix for a single screen.")
    args = parser.parse_args()
    assert urlsplit(args.url).hostname == "127.0.0.1"
    args.out.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(prefix="mm-pricing-chromium-") as tmp:
        profile = Path(tmp)
        process = subprocess.Popen([args.chrome, "--headless", "--no-first-run", "--disable-background-networking",
                                    "--disable-backgrounding-occluded-windows", "--disable-dev-shm-usage",
                                    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
                                    "--remote-debugging-port=0", f"--user-data-dir={profile}", "about:blank"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(100):
                if (profile / "DevToolsActivePort").exists():
                    break
                time.sleep(0.05)
            port = (profile / "DevToolsActivePort").read_text().splitlines()[0]
            with urlopen(f"http://127.0.0.1:{port}/json/list", timeout=15) as response:
                page = next(item for item in json.load(response) if item["type"] == "page")
            with connect(page["webSocketDebuggerUrl"], max_size=24_000_000, ping_interval=None) as ws:
                browser = Browser(ws)
                for domain in ("Page", "Network", "Runtime", "Accessibility"):
                    browser.call(domain + ".enable")
                browser.call("Network.setBlockedURLs", urls=["https://*"])
                checks = journeys(browser,args.url)
                tree = browser.call("Accessibility.getFullAXTree")["nodes"]
                assert any(node.get("role",{}).get("value")=="main" for node in tree)
                assert any(node.get("name",{}).get("value")=="Financial overview" for node in tree)
                if args.journeys_only:
                    print("\n".join(checks))
                    return
                results = []
                cases = [case for case in CASES if not args.screen or case[0] == args.screen]
                for case, width, theme in itertools.product(cases, (1440, 768, 390), ("light","dark")):
                    page_name, scenario = case
                    browser.load(args.url, width, theme, screen=page_name, scenario=scenario)
                    details = inspect(browser, args.url, width, theme)
                    print(page_name, scenario, width, theme, flush=True)
                    results.append({"screen":page_name,"scenario":scenario,"width":width,"theme":theme,**details})
                    if (page_name, scenario, width, theme) in CAPTURES:
                        browser.capture(args.out / f"{page_name}-{scenario}-{width}-{theme}.png",
                                        full=page_name in {"rates", "invoice"})
                    if (page_name, scenario, width, theme) == ("review", "stale", 390, "dark"):
                        browser.capture(args.out / "review-stale-390-dark-full.png", full=True)
                for page_name, scenario, role in ROLES:
                    browser.load(args.url, 390, "dark", screen=page_name, scenario=scenario, role=role)
                    inspect(browser,args.url,390,"dark")
                for page_name, scenario in (("review","stale"),("grouping","mixed"),("catalogue","populated")):
                    browser.load(args.url, 320, "light", screen=page_name, scenario=scenario)
                    inspect(browser,args.url,320,"light")
                browser.load(args.url, 768, "light", screen="review", scenario="reviewed", target="shipment")
                inspect(browser,args.url,768,"light")
                browser.capture(args.out / "review-shipment-768-light.png", full=True)
                report = {"browser":browser.call("Browser.getVersion")["product"],"matrix":results,
                          "role_checks":len(ROLES),"narrow_checks":3,"shipment_checks":1,"journeys":checks,
                          "accessibility_scope":"CDP accessibility tree, labels, touch targets, reduced motion configuration, token contrast, keyboard and reflow. axe was unavailable."}
                (args.out / "results.json").write_text(json.dumps(report, indent=2) + "\n")
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=10)


if __name__ == "__main__":
    main()
