# Authorized Logistics integration scope

The owner accepted the Phase 1D design and authorized the application integration and synthetic PostgreSQL testing. The exact production and regression file manifest, starting digests and approval are recorded in [workflow state](state.json).

| Current path | Proposed treatment |
| --- | --- |
| Business Settings view, currency forms and settings include | Use guarded default change validation, existing supported-currency and rate commands, immutable rate history and owner activation. The interface omits deactivation because the existing command lacks authoritative dependency checks. |
| `src/apps/logistics/location_forms.py`, `src/apps/logistics/location_views.py`, `src/templates/logistics/location_settings.html` | Pass supported active currencies and inheritance to the existing location service under established access checks. |
| Existing CRM catalogue view, form, model and templates | Scope paired tariff writes to enabled Logistics and verify current revision and currency confirmation under lock. Project optional estimates using the published business rate version. Keep import and legacy form behaviors. |
| `src/apps/logistics/billing_views.py`, `src/templates/logistics/billing_form.html`, `src/templates/logistics/parcel_registration.html`, `src/templates/logistics/includes/billing.html` | Integrate the review form adapter, safe old/new reconciliation, native saved-code labels and one-draft grouping. A new Logistics-only review script or include would need its exact path in the final manifest. Preserve query strings and access. |
| `src/templates/billings/invoice_detail.html`, `src/templates/billings/payment_form.html`, `src/templates/logistics/cancellation_settlement.html`, `src/templates/logistics/includes/dashboard_snapshot.html` | Review targeted Logistics code labels and server buckets. Verify shared Services consumers and saved PDF amounts. |

Configuration, pricing, settlement and custody retain their authoritative backend services. Invoice selection uses existing validations and creates or appends to one draft. The guarded Settings fallback test still compares existing rendered HTML against the frozen baseline and permits the approved Logistics section and its navigation link. [Application results](../../../pricing-currency-engine/09-phase-1d-integration.md) · [Actual review](validation.md)
