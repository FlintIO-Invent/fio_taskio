// Fixed synthetic response fixtures. Amounts are stored strings.
export const roles = {
  owner: 'Owner', admin: 'Administrator', staff: 'Staff', accountant: 'Accountant',
  restricted: 'Restricted staff', viewer: 'Viewer',
};

export const sites = {
  xcd: {name: 'Dominica Hub', code: 'DOM', currency: 'XCD', country: 'Dominica'},
  eur: {name: 'Guadeloupe Branch', code: 'GLP', currency: 'EUR', country: 'Guadeloupe'},
  usd: {name: 'Sint Maarten Hub', code: 'SXM', currency: 'USD', country: 'Sint Maarten'},
  inherit: {name: 'Anguilla Pickup', code: 'AXA', currency: '', country: 'Anguilla'},
};

export const currencies = {XCD: 'XCD · East Caribbean dollar', USD: 'USD · US dollar', EUR: 'EUR · Euro'};

export const services = {
  sxm: {code: 'BOX-SXM', name: 'Small Box – SXM', original: 'USD 60.00', amount: '60.00', currency: 'USD', category: 'Parcel freight'},
  glp: {code: 'BOX-GLP', name: 'Small Box – Guadeloupe', original: 'EUR 20.00', amount: '20.00', currency: 'EUR', category: 'Parcel freight'},
  skn: {code: 'BOX-SKB', name: 'Small Box – St. Kitts', original: 'XCD 60.00', amount: '60.00', currency: 'XCD', category: 'Parcel freight'},
  legacy: {code: 'HANDLING-L', name: 'Special handling', original: null, amount: '25.00', currency: '', category: 'Handling'},
};

export const stateChoices = {
  settings: {on: 'Multi-currency enabled', single: 'Single currency', off: 'Setup in progress', 'config-error': 'Configuration error', 'read-only': 'Read-only plan'},
  rates: {history: 'Draft + history', 'invalid-rate': 'Invalid rate', 'published': 'Published', single: 'Single currency', 'read-only': 'Read-only plan'},
  locations: {populated: 'Facility list', create: 'New operating location', inherit: 'Inherited currency', 'location-error': 'Inactive currency', single: 'Single currency'},
  catalogue: {populated: 'Original prices', estimates: 'Estimates', 'missing-rate': 'Missing FX', single: 'Single currency'},
  service: {edit: 'Service editor', create: 'New service', verify: 'Verify legacy', 'price-blocked': 'Foreign price edit blocked', single: 'Single currency'},
  registration: {charges: 'Charges step', intake: 'Intake', 'charge-saved': 'Charge saved', single: 'Single currency'},
  review: {initial: 'Initial review', reviewed: 'Price reviewed', stale: 'Stale review', 'rate-changed': 'Rate changed', 'price-changed': 'Service price changed', 'tax-changed': 'Tax changed', 'site-changed': 'Work location changed', 'quantity-changed': 'Quantity changed', 'missing-rate': 'Missing exchange rate', 'unsupported-currency': 'Unsupported currency', unverified: 'Unverified service', 'unauthorized-override': 'Override denied', manual: 'Manual EUR quote', confirming: 'Confirmation in progress', failure: 'Confirmation failed', confirmed: 'Charge saved', retry: 'Exact retry', single: 'Single currency'},
  grouping: {mixed: 'Separate currencies', rounding: 'Tax rounding conflict', 'draft-conflict': 'Incompatible draft', created: 'Draft created', single: 'Single currency'},
  invoice: {issued: 'Issued with partial payment', paid: 'Verified payment recorded', draft: 'Draft invoice', single: 'Single currency'},
  payment: {record: 'Record payment', recorded: 'Payment recorded', single: 'Single currency'},
  refund: {'fee-review': 'Foreign fee review', refund: 'Refund due', recorded: 'Refund recorded', single: 'Single currency'},
  dashboard: {populated: 'Currency-separated balances', single: 'Single currency', 'read-only': 'Read-only plan'},
};

export const quoteFixtures = {
  'sxm:EUR:3': {unit: '55.45', subtotal: '166.35', tax: '16.64', total: '182.99', rates: 'USD 2.7000 · EUR 2.9214', version: '12'},
  'sxm:EUR:1': {unit: '55.45', subtotal: '55.45', tax: '5.55', total: '61.00', rates: 'USD 2.7000 · EUR 2.9214', version: '12'},
  'sxm:XCD:1': {unit: '162.00', subtotal: '162.00', tax: '16.20', total: '178.20', rates: 'USD 2.7000', version: '12'},
  'sxm:USD:1': {unit: '60.00', subtotal: '60.00', tax: '6.00', total: '66.00'},
  'sxm:USD:3': {unit: '60.00', subtotal: '180.00', tax: '18.00', total: '198.00'},
  'sxm:XCD:3': {unit: '162.00', subtotal: '486.00', tax: '48.60', total: '534.60', rates: 'USD 2.7000', version: '12'},
  'glp:XCD:1': {unit: '58.43', subtotal: '58.43', tax: '5.84', total: '64.27', rates: 'EUR 2.9214', version: '12'},
  'glp:EUR:1': {unit: '20.00', subtotal: '20.00', tax: '2.00', total: '22.00'},
  'glp:USD:1': {unit: '21.64', subtotal: '21.64', tax: '2.16', total: '23.80', rates: 'EUR 2.9214 · USD 2.7000', version: '12'},
  'skn:XCD:1': {unit: '60.00', subtotal: '60.00', tax: '6.00', total: '66.00'},
  'manual:EUR:1': {unit: '45.00', subtotal: '45.00', tax: '4.50', total: '49.50'},
};

export const refreshed = {
  stale: {why: 'Price inputs have changed since the previous review.', unit: '57.51', subtotal: '172.53', tax: '17.25', total: '189.78', rates: 'USD 2.8000 · EUR 2.9214', version: '13'},
  'rate-changed': {why: 'The refreshed review uses published exchange rates from version 13.', unit: '57.51', subtotal: '172.53', tax: '17.25', total: '189.78', rates: 'USD 2.8000 · EUR 2.9214', version: '13'},
  'price-changed': {why: 'The catalogue price changed from USD 60.00 to USD 65.00.', original: 'USD 65.00', unit: '60.07', subtotal: '180.21', tax: '18.02', total: '198.23', rates: 'USD 2.7000 · EUR 2.9214', version: '12'},
  'tax-changed': {why: 'The tax rate changed from 10% to 12%.', unit: '55.45', subtotal: '166.35', tax: '19.96', total: '186.31', taxRate: '12%', rates: 'USD 2.7000 · EUR 2.9214', version: '12'},
  'site-changed': {why: 'The work location changed to Dominica Hub.', currency: 'XCD', site: 'Dominica Hub', unit: '162.00', subtotal: '486.00', tax: '48.60', total: '534.60', rates: 'USD 2.7000', version: '12'},
  'quantity-changed': {why: 'Quantity changed from 3 to 1.', quantity: '1', ...quoteFixtures['sxm:EUR:1']},
};
