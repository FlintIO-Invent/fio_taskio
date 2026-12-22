# Phase 1D actual Django review evidence

The captures are from authenticated Phoenix application routes using separate verified synthetic PostgreSQL fixtures. The original application currency screens share the same scoped records. The AFTER review exercised an independent synthetic rate publication and reconfirmation.

| Workflow | BEFORE | AFTER |
| --- | --- | --- |
| Business Settings and published rates, desktop light | [Existing workspace settings](before-settings-1440-light.png) | [Pricing & Currencies](after-pricing-settings-1440-light.png) · [Rate history](after-rate-history-1440-light.png) |
| Facility editor, tablet dark | [Existing facility](before-location-768-dark.png) | [Operating currency selector](after-location-768-dark.png) |
| Catalogue, desktop light | | [Original tariff and EUR estimate](after-catalogue-estimate-1440-light.png) |
| Parcel pricing, mobile light and 320 px dark | [Existing charge form](before-parcel-charge-390-light.png) | [Price review form](after-parcel-charge-390-light.png) · [320 px](after-parcel-charge-320-dark.png) · [Stale EUR review](after-stale-refresh-390-dark.png) |
| Shipment pricing, tablet dark | | [Shared charge form](after-shipment-charge-768-dark.png) |
| Draft invoice selection, mobile light | [Existing invoice form](before-grouping-390-light.png) | [One-draft guidance](after-grouping-390-light.png) |
| Saved financial amounts | | [Mobile invoice](after-invoice-390-light.png) · [Mobile payment form](after-payment-390-dark.png) · [Desktop financial overview](after-dashboard-1440-dark.png) · [Synthetic EUR invoice PDF](synthetic-invoice-eur.pdf) |

[Open BEFORE](http://127.0.0.1:8791/businesses/settings/) · [Open AFTER](http://127.0.0.1:8792/businesses/settings/#pricing-currencies) · [Local review instructions](../validation.md)
