# Phase 1E service import implementation

The shared Django service importer now supports original amount and currency pairs for opted-in Logistics workspaces. It uses the existing upload, preview, confirmation and result routes. The owner accepted the Phase 1D comparison and authorized Phase 1E work and disposable verification. [Roadmap](03-implementation-roadmap.md) · [FE Shipping validation](11-phase-1e-fe-shipping-validation.md)

## Gate A audit

| Contract | Existing path and Phase 1E treatment |
| --- | --- |
| Template and ingestion | The named CSV download generates the V1 sample and the upload screen shows a copyable example. The shared parser validates headers, size, row count and normalized values. V2 reuses that parser and appends the original-currency capability. |
| Tenant, role and category | Existing owner and administrator service-management and module gates apply. Jobs bind the actor and tenant. Category matches use current-tenant label and key. Proposed categories are created once per key within the same transaction as their services. |
| Create and update | A case-insensitive external-code match identifies one service. An absent code creates a new service. Duplicate uploaded codes and ambiguous existing matches block the batch as Review rows. Unchanged currency retains the verified code. |
| Preview and execution | The trusted job payload binds schema, uploaded file digest, actor, business and expiry. Preview is read-only for catalogue data. Confirmation reloads and locks the workspace, membership, job and targets, then checks revisions and category bindings before committing as one transaction. Completed-job retries return existing counts. |
| Pricing and capacity | V2 uses the Phase 1D guarded pair writer and Logistics active-service allowance. A later row or allowance failure rolls back earlier service, category and audit writes. Services and single-currency Logistics retain the compatible V1 upload and price behavior. |
| Export | The application has template downloads and no service catalogue export route. The V2 sample was re-imported during testing. A catalogue export and round-trip of existing records remain outside this implementation. |

## Templates and denomination rules

The V1 downloadable template and field order remain available. Opted-in Logistics workspaces can download V2 from the same route with `?version=2`. Its complete header is

```csv
name,unit_price,currency,description,tax_rate,category,is_active,external_code,is_bookable_online,default_duration_minutes,booking_buffer_minutes,public_description,requires_manual_confirmation
```

[Download the generated V2 sample](phase-1e-evidence/motionmate_services_v2.csv)

- `currency` maps to `BusinessService.original_currency`. Accepted values are trimmed, case-normalized, known codes active in the workspace. Currency columns are unavailable on V1-only workspaces.
- A new tariff needs a name and explicit fixed amount. Blank currency is accepted only when the upload explicitly selects a verified currency for the new blank-code rows. A blank currency on an existing matching service keeps its verified code. An existing unverified service requires an explicit currency and amount.
- An existing pair with a different currency, including first verification, requires both values in the file, old/new monetary facts in the preview, a separate confirmation checkbox and a tariff source or reason. Accepted changes use the same locked and audited writer as the service editor.
- The enhanced parser accepts ungrouped nonnegative decimals with up to two places and rejects ambiguous separators and placeholder prices. Existing single-currency V1 imports retain their documented inactive placeholder behavior. A genuine explicitly supplied zero is allowed.
- The preview shows the resolved original price, tax, currency basis, category, external code, changes, status and row issues. Confirmation uses the stored values. A changed original price, catalogue revision, matching category or active currency configuration requires a fresh preview. Rate-only publications leave a catalogue import valid because no conversion is performed.
- Location currency never supplies a catalogue denomination. Importing a tariff affects future pricing only. The existing charge, invoice, payment, refund, fee-review and mixed-currency tax protections remain authoritative.

## Files

- [Shared CSV validation](../../../src/apps/crm/importing/services.py), [preview binding](../../../src/apps/crm/importing/service_preview.py) and [atomic execution](../../../src/apps/crm/importing/service_execution.py)
- [Upload, sample and confirmation routes](../../../src/apps/crm/views.py) and [upload form](../../../src/apps/crm/forms.py)
- [Upload template](../../../src/templates/crm/settings/business_service_import.html), [preview template](../../../src/templates/crm/importing/service_preview.html) and [scoped Manrope styles](../../../src/static/assets/css/logistics-service-currency-import.css)
- [Importer checks](../../../src/apps/crm/test_service_currency_import.py) and [synthetic financial and retry checks](../../../src/apps/logistics/test_currency_import_finance.py)

## Regression and operational limits

**106 PostgreSQL cases passed** in the functional run. This comprised 53 import and compatibility checks, two imported-tariff finance and concurrent-confirmation checks, and all 51 focused cases from Phases 1B–1D. All 14 Phase 1E tests passed again on the final source. The targeted 36-case regression selection reproduced the 17 previously tracked failures and three existing copy assertions across two tests. The copy failures concern the download label on the landing page and older save-prevention wording in Services and lead upload. Both failing tests also reproduced on the byte-matched starting source. [Tracked Phase 1D failures](../motionmate-ui-lab/workflows/logistics-pricing-currency-20261218/validation.md#broader-regression-comparison)

The UI work followed the Motionmate Quick Change scope. Actual Django BEFORE and AFTER used verified synthetic PostgreSQL fixtures. Chromium passed eight upload/preview viewport and theme combinations at 1440 and 390 px, confirmed Manrope loading and page reflow, and exercised keyboard table scroll and submission. The final axe sweep on the changed-currency preview reported the inherited mobile logo-link name finding and 14 incomplete node occurrences. The new preview-control contrast findings from the first sweep were corrected. [Responsive screenshots and template](phase-1e-evidence/README.md)

Validation used PostgreSQL 19 on a private Unix socket with an independently checked database role, data directory and system identifier. The verification logs and browser metrics remain in `/tmp/motionmate-phase1e.FJL0t3Q5`. Ruff, Django system checks, migration drift and whitespace checks passed.

No new migrations or automatic commercial pricing are part of this integration. Customer-specific workbook reconciliation requires the two original source files and documented approvals. [Synthetic scenarios and results](11-phase-1e-fe-shipping-validation.md)
