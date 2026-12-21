# Logistics Pricing & Currencies prototype

Phase 1D design reference. Uses the shared Motionmate tokens/component stylesheet, pinned precompiled Tailwind 4 and DaisyUI 5 lab base, Manrope and the existing Motionmate mark. All records and responses are synthetic. The review displays fixed response strings. The browser performs no monetary calculation, communicates with no application endpoint, and starts no Django or database runtime. Template and server integration remain a later approval.

## Open the prototype

From the repository root:

```sh
.venv/bin/python -B ui-lab/services-dashboard/tools/serve.py --root ui-lab --port 8767
```

Use [the prototype](http://127.0.0.1:8767/logistics-pricing-currency/) or [the evidence gallery](http://127.0.0.1:8767/logistics-pricing-currency/evidence/). The prototype is also listed in the [Motionmate design lab launcher](http://127.0.0.1:8767/). The lab serves precompiled shared styles read-only and this screen's unbundled browser modules. It needs no Node build. If 8767 is occupied, choose a free port and adjust the URLs. Use HTTP for JavaScript modules.

| Journey | Hot link |
| --- | --- |
| Owner setup and single currency | [Multi-currency](http://127.0.0.1:8767/logistics-pricing-currency/?screen=settings&scenario=on) · [Single currency](http://127.0.0.1:8767/logistics-pricing-currency/?screen=settings&scenario=single) |
| Rates and facilities | [Draft/history](http://127.0.0.1:8767/logistics-pricing-currency/?screen=rates) · [Inherited facility](http://127.0.0.1:8767/logistics-pricing-currency/?screen=locations&scenario=inherit) |
| Catalogue and editing | [Catalogue](http://127.0.0.1:8767/logistics-pricing-currency/?screen=catalogue) · [Verify legacy denomination](http://127.0.0.1:8767/logistics-pricing-currency/?screen=service&scenario=verify) |
| Parcel and shipment | [Registration](http://127.0.0.1:8767/logistics-pricing-currency/?screen=registration) · [Shipment review](http://127.0.0.1:8767/logistics-pricing-currency/?screen=review&target=shipment&scenario=reviewed) |
| Signed review workflow | [Reviewed](http://127.0.0.1:8767/logistics-pricing-currency/?screen=review&scenario=reviewed) · [Stale](http://127.0.0.1:8767/logistics-pricing-currency/?screen=review&scenario=stale&theme=dark) · [Manual](http://127.0.0.1:8767/logistics-pricing-currency/?screen=review&scenario=manual) |
| Group invoice | [Separate currencies](http://127.0.0.1:8767/logistics-pricing-currency/?screen=grouping&scenario=mixed) · [Confirmed tax rounding](http://127.0.0.1:8767/logistics-pricing-currency/?screen=grouping&scenario=rounding) |
| Saved amounts | [Invoice](http://127.0.0.1:8767/logistics-pricing-currency/?screen=invoice) · [Receipt](http://127.0.0.1:8767/logistics-pricing-currency/?screen=payment) · [Refund and fee check](http://127.0.0.1:8767/logistics-pricing-currency/?screen=refund) |
| Dashboard | [Accounting visibility](http://127.0.0.1:8767/logistics-pricing-currency/?screen=dashboard&role=accountant) · [Restricted visibility](http://127.0.0.1:8767/logistics-pricing-currency/?screen=dashboard&role=restricted) |

The Design preview disclosure selects a screen, scenario, role, site or charge target. Locally edited inputs support the current demonstration. Screen navigation can reset them to their named fixture. For free input, the demo can show which fixed charge examples are available. The document dialog previews an expected saved-currency summary. Real PDF rendering is a later integration check.

## Capture and reproduce

```sh
.venv/bin/python -B ui-lab/logistics-pricing-currency/validate.py --out /tmp/motionmate-pricing-new-review
```

Use a new output directory. Add `--screen review` for a focused responsive pass. The script uses an existing Chromium with a disposable profile, the existing local server and Python `websockets`. Set `PWA_CHROMIUM` if Chromium is installed in a different location. The representative screenshots and concise check summary are in [the evidence gallery](evidence/index.html). The external run directory contains the full metrics. All monetary examples are strings in `fixtures.js`. See the [audit](../../docs/design/pricing-currency-engine/07-phase-1d-ui-audit.md) and [design brief](../../docs/design/pricing-currency-engine/08-phase-1d-design-brief.md) for backend dependencies and the real review plan.
