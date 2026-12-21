# Logistics Pricing & Currencies validation

## Phase 1D Gate C · Actual Django comparison

[Open BEFORE](http://127.0.0.1:8791/businesses/settings/) · [Open AFTER](http://127.0.0.1:8792/businesses/settings/#pricing-currencies) · [Screenshots and synthetic invoice PDF](gate-c-evidence/README.md) · [Implementation results](../../../pricing-currency-engine/09-phase-1d-integration.md)

The loopback Phoenix applications use frozen source copies and independent PostgreSQL 19 clusters owned by this task. The initial fixture digest matches across both sides. Browser review writes continue independently, including the AFTER synthetic rate publication and charge confirmation. Use the review-only owner `ship@example.com` with password `testpass123` on either side. Navigate to Business Settings, Operating Locations, Service catalogue, parcels or shipments via the existing menu. [Source and fixture identities](state.json)

The standard preview launcher verifies ownership using Linux process interfaces. This host uses macOS, so the comparison uses the project Python environment with isolated Django settings, private PostgreSQL sockets, individual loopback ports and separate session/CSRF cookies. The task verified the database role, database name, actual data directory, owner process and PostgreSQL system identifier. Existing migrations were applied inside new disposable clusters. Email and Stripe were disabled in the review environments. The Services checks used the repository's guarded disposable settings against a separate owned PostgreSQL cluster.

| Evidence | Result |
| --- | --- |
| Application routes | Actual login, Django forms, CSRF, signed review, field errors and destination redirects. Chrome submitted a calculated EUR 182.99 quote by keyboard, published a new synthetic rate, saw the EUR 189.78 stale refresh and reconfirmed. |
| Responsive | 38 BEFORE and 71 AFTER loads at 1440, 768 and 390 px, with both AFTER themes and five 320 px views. The enhanced draft screen fits at 320 px. The baseline draft viewport overflowed at 390 and 320 px. |
| Accessibility | Pinned axe-core 4.11.1 ran on eight paired routes. The matched sweep recorded 46 violating node occurrences BEFORE and 39 AFTER. Remaining failures are inherited shell or control findings. The AFTER sweep had 35 incomplete node occurrences, requiring manual follow-up. Browser keyboard focus and submission were separately verified. |
| PDFs and receipts | Actual authenticated downloads on both sides show EUR 55.45 subtotal, EUR 5.55 tax and EUR 61.00 total. The invoice HTML renders EUR 30.00 received and EUR 31.00 outstanding. The settlement and completed refund route was checked with EUR fixture payments. |
| Focused PostgreSQL | 51 passed across Phase 1B, Phase 1C and Phase 1D. The verified roles, tenant boundaries, currency and review cases are listed in the integration report. |
| Guarded Services and documents | All 34 selected checks passed across the guarded suite and its separate frozen-PDF comparison. They cover the existing Settings, catalogue, bookings, document rendering and unchanged Logistics fallback outside the authorized Settings section. |

### Seven tracked regression cases

All seven reproduced on the frozen Phase 1C working tree and on the integration candidate.

| Existing case | Baseline behavior |
| --- | --- |
| `test_shipment_cargo_expected_at_authorized_site_and_existing_lifecycle` | Shipment operation denied for the fixture's role. |
| `test_creation_and_route_tampering_cannot_expand_access` | The fixture expects a location denial that the current baseline does not raise. |
| `test_issued_currency_tax_totals_and_pdf_remain_stable_after_workspace_changes` | The HTML assertion expects a currency symbol where the existing document renders the saved code. |
| `test_ambiguous_email_lists_all_candidates_and_requires_business_id` | Inventory fixture rejected by existing capacity enforcement. |
| `test_cross_business_relationship_is_a_future_purge_blocker` | Inventory fixture rejected by existing capacity enforcement. |
| `test_inventory_counts_cascade_set_null_invoice_and_indirect_records` | Inventory fixture rejected by existing capacity enforcement. |
| `test_shared_and_system_users_are_protected_without_exposing_email` | Inventory fixture rejected by existing capacity enforcement. |

### Broader regression comparison

The broader selection included 438 distinct cases. The first run had 411 passes and 27 flagged cases. Ten passed on isolated reruns, bringing the total to 421. Seventeen failed with matching behavior on the frozen source. The ten additional baseline failures cover four shipment operations denied to their fixture roles, two geographical validations, one transport mode fixture and three invoice UI tests expecting the previous “Mark as Sent” text.

Eight Services concurrency cases, the tier concurrency case and the plan-family migration test passed from clean test databases. The focused BEFORE ordering rerun reproduced the tier and plan-family errors after an existing transport migration test. Its subsequent schema/fixture teardown left the later tests with a missing column or missing plan seeds. These ordering issues are tracked separately from persistent baseline failures.

Raw comparisons are in `before/known-verified.log`, `before/expanded-baseline.log`, `before/migration-order.log`, `after/broad-final.log`, `after/final-isolated.log` and `after/plan-migration-isolated.log`. Guarded Services and frozen document comparison logs are in `services/regressions-final.log` and `services/frozen-pdf.log`.

The private review folder is `/tmp/motionmate-phase1d-integration.zDNok39a`. Browser metrics and raw axe reports are in the BEFORE and AFTER capture folders. The review launcher is `run` inside that folder. It verifies its private SQL identity before starting Django. For example, `/tmp/motionmate-phase1d-integration.zDNok39a/run before runserver 127.0.0.1:8791 --noreload` starts the frozen BEFORE app when its verified database is running. AFTER uses the same command with `after` and port `8792`. The current applications remain available for owner review.

## Phase 1D Gates A and B · Synthetic prototype

Phase 1D Gates A and B, design v1. Browser checks used Chrome 150 on the static lab at `http://127.0.0.1:8767/logistics-pricing-currency/` with a disposable profile and fixed synthetic fixtures. Loopback GET requests were permitted. The server exposes static lab files only and rejects writes. [Reproduction instructions](../../../../../ui-lab/logistics-pricing-currency/README.md) · [Screenshot gallery](../../../../../ui-lab/logistics-pricing-currency/evidence/index.html) · [Check summary](../../../../../ui-lab/logistics-pricing-currency/evidence/summary.json)

| Evidence | Result |
| --- | --- |
| Source and data contracts | Reviewed actual routes, forms, template branches, scope checks and currency/financial services. Independently verified 11 fixed quote illustrations, three changed-input arithmetic illustrations and the tax-rounding penny with decimal half-up arithmetic. |
| Responsive browser | 37 selected screen/scenario pairs at 1440, 768 and 390 px in both themes, plus seven role loads, three 320 px reflow checks and a shipment composition. The matrix checked page reflow, one main heading, visible form labels, main control heights, loaded Manrope and theme, JavaScript exceptions, failed responses and loopback GET requests. |
| Interaction and accessibility | Chromium keyboard and focus, navigation and confirmation dialogs, price refresh and exact retry, fixed manual and catalogue examples, role restrictions, rate publication, owner activation/deactivation, one-draft creation, saved currency in the document summary and the receipt-to-paid-invoice journey. The accessibility tree exposed the expected main landmark and page heading. Seven semantic text and background token pairs met the 4.5:1 check in each theme. The matrix used reduced-motion emulation. |
| Screenshot review | Retained 18 representative captures. Reviewed setup, rates, facility forms, mobile registration, parcel and shipment charge composition, stale comparison, manual amount, draft conflict, saved invoice/payment/refund presentation and the dashboard. |
| Source scope | Task changes are limited to the Phase 1D docs, workflow state, synthetic prototype/evidence and a Logistics entry in the shared lab launcher. Django application sources and existing Services lab entries were preserved. |
| Deferred to separate authorization | Real Django BEFORE/AFTER, backend and browser regressions through production routes, production PDFs, and verification against authenticated rules and disposable PostgreSQL. The lab document dialog is a saved-currency summary. |
| Local accessibility coverage | axe was unavailable in the installed toolchain. Keyboard and computed browser checks covered selected paths. Screen reader behavior and full application accessibility remain to be validated. |

Earlier development passes exposed a hidden mobile navigation icon, focus-test timing and a receipt rendering bug. The fixes were checked in the Chromium matrix and journeys. An early run lost its DevTools connection. Two overlapping Chrome launches timed out during initialization. After the successful full run, 120 focused responsive checks verified the updated facility and charge review controls. The focused run also verified the shared lab launcher and scenario handoff. A final interaction pass verified the explicit in-progress announcement and disabled confirmation control. During that pass, the harness was adjusted to tolerate an expected DevTools context change across page navigation.

Full browser metrics and initial prototype artifacts are in `/tmp/motionmate-pricing-phase1d-evidence/results.json`. Focused recheck metrics are in `/tmp/motionmate-pricing-phase1d-recheck/results.json`. The gallery retains the prototype screenshots and its summary includes coverage counts.
