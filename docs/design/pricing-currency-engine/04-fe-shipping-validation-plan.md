# FE Shipping validation plan

Phase 1A uses synthetic tariff records to exercise general Logistics pricing. Workbook tariffs, exchange rates, negotiated amounts and commercial authority still require reconciliation before any customer import. Keep the workbook, customer identifiers and approval ledger in authorized private storage. Use fictional customer and operating records in repository fixtures and review artifacts. [Foundation](02-target-architecture.md) · [Roadmap](03-implementation-roadmap.md)

## Proposed validation configuration

| Setting | Synthetic input |
| --- | --- |
| Workspace | Isolated Logistics test workspace with existing invoicing, parcel, shipment and service access for the roles under test. Configure matching active facility groups and approved work assignments. |
| Currency | Explicit multi-currency activation. Use XCD as both reference and operating default for these fixtures, with USD, EUR and XCD supported. An additional test should use a different default and reference to prove independence. |
| Published rates | Reference XCD is exactly 1. USD is 2.7000 XCD per USD. EUR is provisionally 2.9214 XCD per EUR. Rate source is the fixture’s business configuration. The currency default describes where the transaction is quoted. Tariff choice supplies the commercial amount independently. |
| Facilities | Dominica XCD, Sint Maarten USD, Guadeloupe EUR, St. Kitts XCD and Anguilla XCD. Configure one additional active facility with no currency to exercise inheritance. These are illustrative operating choices. Facility country imposes no currency constraint. |
| Roles | Exercise owner/admin currency management, an authorized accountant, assigned and unassigned staff, and viewer. Give one staff user multiple grants with exactly one current approved work site. Cover a write-restricted subscription. |
| Accounting | Use zero tax and zero cancellation fee for core conversion scenarios. Add separate fixtures for tax rounding, partial payments, refund allocation and the nonzero foreign-currency cancellation-fee mismatch. Confirm production tax and fee settings separately. |

## Workbook-to-catalogue transformation

1. Build a reconciliation sheet in the authorized private workspace. For every source tariff capture workbook version, tab/row/cell, item and unit, commercial route/direction where stated, original amount and currency, each derived or explicitly rounded amount, exchange inputs, external code, disposition and reviewer. Resolve which values are commercial prices before creating an upload. Currency or tariff source that is uncertain goes to review.
2. Export one catalogue row per uniquely identified, approved commercial service in this phase. Use stable external codes with one agreed meaning per tenant and a clear description, including explicit route/direction where it forms part of the existing named service. The operator chooses the catalogue item. Facilities never auto-select a route tariff. Keep the approved original decimal amount, original currency, source unit and description intact. Provide category and tax fields only where the existing contract and reconciled intent apply. Logistics tax follows its invoice policy.
3. Separate calculated workbook columns from independently approved regional prices in the reconciliation sheet. Keep a calculated display/rounded amount as evidence and calculate the actual transaction amount from the published rate at review. If a rounded workbook amount is a binding regional commercial price, use a distinctly identified, independently approved catalogue tariff or an authorized manual quote in its agreed currency. An unresolved classification or price difference stays out of the upload. A future rules import can represent conditional tariffs with explicit precedence and effective dates.
4. Report duplicate external codes case-insensitively, existing ambiguous matches, and duplicate commercial keys even if supplied codes differ. For an exact duplicate, approve one canonical row and retain both source references. For conflicting amounts, currencies or units, require a documented winner or separate tariff identities. A conflict unresolved at preview blocks confirmation of the batch. Ensure fresh jobs recheck current catalogue targets and quota.
5. Route missing amounts, special/negotiated freight and unresolved pallet or shipment exceptions through the existing manual charge workflow. The operator records the agreed unit and currency, quantity and reason under their existing charge permissions. Omit those rows from the active tariff file. Reserve explicit zero for genuinely free services. Minimum charges and quantity discounts can be reflected in the manual agreed amount while rule-based application stays deferred.

### CSV compatibility and proposed normalized contract

Keep existing CSV header and field semantics for Services and legacy single-currency Logistics. Extend the opted-in Logistics schema with optional `currency`, accepting trimmed, normalized supported codes and preserving original amounts. A new priced row with a blank or omitted code inherits the business operating default **at preview** and shows that assignment. An existing external-code match with blank or omitted code retains its existing effective currency. A code change on an existing price requires an explicit replacement amount and an amount/currency before-and-after preview, even if the numeric amount is intentionally repeated.

Reject currency-only new rows, unsupported or retired codes, ambiguous decimal separators and amounts with invalid precision in the enhanced import. Preserve the legacy inactive-placeholder behavior for compatibly parsed legacy rows where existing policy applies. For the pilot, exclude incomplete rows and require explicit approved currency and price on every tariff. Keep file-level schema compatibility with previously issued templates. A stale or incompatible *stored confirmation payload* can require a fresh preview. Completed job retries return their current result and do not reapply writes. Preserve server authoritative Upload → Validate → Preview → Confirm → Result, row-level amount/currency errors, service limits, tenant categories and duplicate review states.

The repository currently offers a service sample download and copyable template. If catalogue export is approved, export only authorized tenant rows with explicit original amount/currency and external code so a round trip preserves both. Use unambiguous CSV decimals and distinguish any currently unresolved legacy rows. The future rule import should be versioned separately and validate rule conflicts, effective dates and currency independently of the catalogue upload. [Current import contract](../../service_pricing_and_imports.md) · [Import execution](../../../src/apps/crm/importing/service_execution.py)

Synthetic example for the proposed enhanced schema. The service labels and external codes below are illustrative.

```csv
name,unit_price,currency,external_code
Small Box – SXM,60.00,USD,DEMO-SBX-SXM
Small Box – Guadeloupe,20.00,EUR,DEMO-SBX-GLP
Small Box – St. Kitts,60.00,XCD,DEMO-SBX-SKB
Full Pallet – SXM,350.00,USD,DEMO-PLT-SXM
Full Pallet – Guadeloupe,150.00,EUR,DEMO-PLT-GLP
```

## Expected conversion and transactional scenarios

Two-decimal unit prices before tax. The arithmetic uses the illustrative rates above with half-up rounding. At the same currency, price resolution does not consult the rate for that currency.

| Selected tariff | Source | USD transaction | EUR transaction | XCD transaction |
| --- | ---: | ---: | ---: | ---: |
| Small Box – SXM | USD 60.00 | 60.00 | 55.45 | 162.00 |
| Small Box – Guadeloupe | EUR 20.00 | 21.64 | 20.00 | 58.43 |
| Small Box – St. Kitts | XCD 60.00 | 22.22 | 20.54 | 60.00 |
| Full Pallet – SXM | USD 350.00 | 350.00 | 323.48 | 945.00 |
| Full Pallet – Guadeloupe | EUR 150.00 | 162.30 | 150.00 | 438.21 |

| Case | Expected outcome |
| --- | --- |
| Work site changes between new operations | Select Small Box – SXM at each facility. Dominica, St. Kitts and Anguilla produce XCD 162.00, Sint Maarten produces USD 60.00, Guadeloupe produces EUR 55.45. Original tariff remains USD 60.00 throughout. |
| Explicit override and inherited location | At Dominica an authorized actor selects EUR and sees EUR 55.45. A staff user without override authority receives a denial for a posted EUR override but preserves normal pricing and manual amount in XCD. An allowed active site with no code uses XCD. Disabling a current required site forces a new valid selection. |
| Missing rate and direct manual amount | Remove EUR's rate in a synthetic rate version. EUR 20.00 to EUR still returns EUR 20.00. USD to EUR fails with a missing-rate error. With the configured EUR transaction currency, an authorized manual override of EUR 57.00 persists exactly EUR 57.00 per unit and records the manual reason and available source tariff evidence. |
| Quantity, tax and refund | Three EUR 55.45 units total EUR 166.35 before tax. Separately, one unit at 10% invoice tax produces EUR 5.55 tax and EUR 61.00 total. With EUR 61.00 received, zero cancellation fee and proven allocation, retain EUR 5.55 tax and show EUR 55.45 refund due under the current cancellation policy. Only a completed-refund record changes the refund ledger. |
| Rate updates, stale review and successful replay | Review USD 60.00 in XCD at 2.7000. A new publication at 2.8000 before confirmation requires review at XCD 168.00. A charge already confirmed at XCD 162.00, plus related invoice/PDF/receipts, keeps its saved amounts. Retrying its exact authorized confirmation returns the same charge. Different submitted inputs with the same key fail. Test stale service edits and concurrent work-site change too. |
| Shipment and mixed invoice scenarios | Produce a same-client shipment charge with explicit parcel coverage. Verify that a mixed-client shipment cannot receive shipment freight, and duplicate parcel/shipment coverage obeys existing logical charge rules. Same-client EUR and USD charges can exist independently. A single invoice cannot combine them. A conflicting draft is rejected and separate compatible drafts issue in their saved currencies. |
| Retirement and cancellation fee | Currency retirement blocks new selections after active dependencies are resolved. Existing same-code documents and settlements remain available. A foreign-currency invoice with a nonzero business-currency cancellation fee reaches the approved accounting-review path. No implicit FX or cross-code payment is recorded. |
| Dashboard and PDF | Invoice, payment, refund and outstanding values carry saved codes across views and PDF. Management totals stay in separate currency buckets. Clearance-only users see only authorized financial signals and unrelated tenants cannot retrieve prices or documents. |

## Reconciliation, staging and readiness

- Before confirmation, reconcile every input row to its source and approved outcome. Compare workspace, stable code, name, category, unit, original amount, original currency, status and applicable tax metadata. Record expected create/update/unchanged counts and excluded/manual/conflict reasons, and check remaining plan allowance. Confirm that the preview and approved file are the same version and that intentional repricing is distinguished from a denomination correction.
- In an explicitly authorized disposable staging-equivalent environment, run versioned preview and import against synthetic existing services, including v1 files, wrong-tenant uploads, duplicate codes and a rate/configuration or catalogue edit between preview and confirmation. Verify atomic failure, current quota and authorization, repeat-job idempotency and catalogue readback by code. Compare actual counts and original amounts/currencies with the approved preview. Validate the transaction scenarios through actual Django routes, settlement and rendered documents. For actual staging, agree access and any write boundaries in advance, use only approved synthetic data, and record the exact runtime/build/settings and evidence. Phase 1A performed no staging run.
- Production readiness requires an approved source workbook and reconciliation, signed-off rates and facility/default configuration, approved tax and cancellation policy, cleared conflicting rows, tested quotas and tenant/role access, and accepted shared regressions. Keep unresolved tariffs available for authorized manual review and keep the agreed custodian for monitoring accounting-review cases. Verify deployment safety and retain migration/rollout evidence before tenant activation. A separately authorized production import must reconcile the final preview and post-import readback against the signed-off manifest. Confirm the pilot separately from provider or subscription operations.
