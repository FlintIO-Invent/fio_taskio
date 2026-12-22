# Phase 1E FE Shipping workbook and synthetic validation

## Gate B · Customer-data blocker

Neither `Miss_Julie_Regular_Freight.xlsx` nor `motionmate_services_v1(3).csv` was available in the local workspace, user document/download locations, local attachments, or indexed file search. The reported Exchange, Missing prices, Check prices and Route prices sheets could not be inspected. The verified customer tariff count is **0**. The number of unavailable or unresolved customer entries is **unknown** until the files can be enumerated.

The four customer outputs remain pending in an authorized private location. There are no customer CSVs or configuration files to link. The synthetic examples are independent fixtures and must remain separate from customer preparation.

| Pending private output | Required source evidence |
| --- | --- |
| `FE_Shipping_services_bulk_upload_v2.csv` | Approved fixed commercial tariffs with original amounts, currencies and stable distinct external codes. |
| `FE_Shipping_pricing_review.csv` | Unresolved amounts, conflicting tariffs, provisional rates, discounts and manual price cases. |
| `FE_Shipping_tariff_reconciliation.csv` | Every relevant source worksheet entry with cell, direction, tariff identity, alternatives and disposition. |
| `FE_Shipping_currency_configuration.md` | Approved reference, supported currencies, rates, business default, facility defaults, fee and tax decisions. |

### Reconciliation procedure

Inventory the workbook version and actual worksheet names, then trace original, formula, rounded and displayed values to cell references. Keep commercial route and direction, tariff unit, quantity thresholds, minimum charge and shipment fees in the ledger. Resolve conflicts across regular, missing, checked and route entries against explicit customer evidence. Record one disposition per source entry, including excluded derived FX equivalents and linked duplicates. Preserve explicit XCD tariffs separately only when the customer confirms they are independent commercial amounts.

Unknown, conditional, discounted and special-freight values stay in the exception register until they can be handled by an authorized manual quote or separately approved pricing policy. Unavailable services remain excluded. No zero-priced placeholder substitutes for a missing tariff. Before an actual import, obtain the original workbook and template, a signed amount/currency roster, confirmed customer rates, route/direction authority, allowance reconciliation and a separately authorized production import with preview-to-readback checks.

## Gate C · Synthetic PostgreSQL scenario

The fixture uses XCD as the reference. Supported currencies are USD, EUR and XCD, with synthetic rates of XCD 2.7000 per USD and XCD 2.9214 per EUR. These are test values. The corresponding customer values and any workbook rounding differences are unverified.

| Synthetic tariff | Stored pair |
| --- | --- |
| Small Box – SXM | USD 60.00 |
| Small Box – Guadeloupe | EUR 20.00 |
| Small Box – St. Kitts | XCD 60.00 |
| Full Pallet – SXM | USD 350.00 |
| Full Pallet – Guadeloupe | EUR 150.00 |

The synthetic fixture changes authorized work locations between USD, XCD and EUR. An owner override can select EUR from the XCD work context. The same imported tariff remains authoritative across the different transaction contexts. [Financial validation tests](../../../src/apps/logistics/test_currency_import_finance.py)

### Verified results

- The authenticated preview proposed five creates and one category. Confirming wrote five exact original pairs. A parallel confirmation test wrote the batch once and returned the completed result to the retry.
- USD 60 reviewed at USD 60.00, XCD 162.00 and EUR 55.45. EUR 20 reviewed at EUR 20.00, XCD 58.43 and USD 21.64. Three converted USD 60 units totaled EUR 166.35 before tax. The manual EUR 45 unit stayed EUR 45.00.
- The existing invoice and payment routes saved EUR 55.45 subtotal, EUR 5.55 tax and EUR 61.00 total. The actual PDF reproduced those three saved amounts. The invoice HTML showed EUR 30.00 received and EUR 31.00 outstanding in the document exercise.
- The cancellation scenario with a fully paid EUR 61.00 invoice retained EUR 5.55 tax and recorded the EUR 55.45 completed refund in the receipt currency. Dashboard checks exercised EUR and USD values separately.
- A later rate publication changed a new quote to EUR 57.51 and preserved the prior charge, invoice and refund. A later confirmed import changed the original catalogue tariff to EUR 62.00 while preserving the prior USD 60.00 charge evidence, EUR 61.00 invoice and EUR 30.00 receipt.

### Proposed Phase 1F

After owner approval, validate rollback and disabled-by-default enablement using synthetic legacy records, repeat the shared vertical and financial regressions against the selected release candidate, and agree who owns rate publication, accounting-review alerts and pilot monitoring. Customer readiness needs the reconciled private workbook outputs and sign-off described above. Any release or actual customer import needs separate authorization. [Readiness roadmap](03-implementation-roadmap.md#phase-1f--regression-and-deployment-readiness)
