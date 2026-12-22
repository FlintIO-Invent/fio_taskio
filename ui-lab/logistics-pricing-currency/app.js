import {escape as esc, icon, badge} from '../design-system/components.js';
import {roles, sites, currencies, services, stateChoices, quoteFixtures, refreshed} from './fixtures.js';

const params = new URLSearchParams(location.search);
const selectedScreen = params.get('screen');
const screen = Object.hasOwn(stateChoices, selectedScreen) ? selectedScreen : 'settings';
const selectedRole = params.get('role');
const role = Object.hasOwn(roles, selectedRole) ? selectedRole : 'owner';
const selectedScenario = params.get('scenario');
const scenario = Object.hasOwn(stateChoices[screen], selectedScenario) ? selectedScenario : Object.keys(stateChoices[screen])[0];
const selectedSite = params.get('site');
const siteKey = Object.hasOwn(sites, selectedSite) ? selectedSite : 'eur';
const site = sites[siteKey];
const shipment = params.get('target') === 'shipment';
const single = scenario === 'single' || params.get('mode') === 'single';
const manage = role === 'owner' || role === 'admin';
const accounting = manage || role === 'accountant';
const write = scenario !== 'read-only' && params.get('access') !== 'read-only';
let additionalCurrency = false;
let businessDefault = 'XCD';
let publishedRates;
const chargeAllowed = write && (accounting || (role === 'staff' && !shipment));
const detailAllowed = accounting || role === 'viewer' || role === 'staff';
const theme = ['light', 'dark'].includes(params.get('theme')) ? params.get('theme') : (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');

const titles = {
  settings: 'Pricing & Currencies', rates: 'Exchange rates', locations: 'Operating locations',
  catalogue: 'Service catalogue', service: scenario === 'create' ? 'New service' : 'Edit service',
  registration: 'Parcel registration', review: shipment ? 'Review shipment charge' : 'Review parcel charge',
  grouping: 'Choose charges for an invoice', invoice: 'Invoice INV-0128', payment: 'Record customer payment',
  refund: 'Cancellation & refund', dashboard: 'Financial overview',
};
if (single && screen === 'review') titles.review = 'Add charge';
document.title = titles[screen] + ' · Motionmate Logistics';
function setTheme(value) {
  document.documentElement.dataset.bsTheme = value;
  document.documentElement.dataset.theme = 'motionmate-' + value;
}
setTheme(theme);

function url(target, opts = {}) {
  const search = new URLSearchParams({screen: target, role, theme: document.documentElement.dataset.bsTheme, site: siteKey});
  if (single) search.set('mode', 'single');
  if (scenario === 'off' || params.get('setup') === '1') {
    search.set('setup','1');
    if (target === 'settings') search.set('scenario','off');
  }
  if (!write) search.set('access','read-only');
  if (shipment) search.set('target','shipment');
  for (const [key, value] of Object.entries(opts)) {
    if (value) search.set(key, value);
    else search.delete(key);
  }
  return '?' + search.toString();
}
const go = (to, text, opts = {}, type = 'secondary') =>
  '<a class="btn mm-' + type + '" href="' + esc(url(to,opts)) + '">' + esc(text) + '</a>';
const button = (action, text, variant = 'primary', extra = '') =>
  '<button type="button" class="btn mm-' + variant + '" data-action="' + esc(action) + '" ' + extra + '>' + esc(text) + '</button>';
const showNotice = (title, message, tone = '', attr = '') =>
  '<div class="notice ' + tone + '" ' + attr + '><strong>' + esc(title) + '</strong><p>' + esc(message) + '</p></div>';
const support = text => '<p class="supporting">' + esc(text) + '</p>';
const tag = (text,tone='') => badge(text,tone);
const panel = (title, content, {head = '', foot = '', id = ''} = {}) =>
  '<section class="panel" ' + (id ? 'id="' + id + '"' : '') + '><header class="panel-head"><h2>' + esc(title) + '</h2>' + head + '</header><div class="panel-body">' + content + '</div>' + (foot ? '<footer class="panel-foot">' + foot + '</footer>' : '') + '</section>';
const field = (id,label,control,help='',error='') =>
  '<div class="field"><label for="' + id + '">' + esc(label) + '</label>' + control +
  (error ? '<small class="error-text" id="' + id + '-note">' + esc(error) + '</small>' : help ? '<small id="' + id + '-note">' + esc(help) + '</small>' : '') + '</div>';
const input = (id,label,value='', {help='',error='',extra=''}={}) =>
  field(id,label,'<input id="' + id + '" name="' + id + '" value="' + esc(value) + '" ' + (error ? 'aria-invalid="true" ' : '') + (help || error ? 'aria-describedby="' + id + '-note" ' : '') + extra + '>',help,error);
const options = (choices,value) => Object.entries(choices).map(([key,label]) =>
  '<option value="' + esc(key) + '"' + (String(value) === key ? ' selected' : '') + '>' + esc(label) + '</option>').join('');
const select = (id,label,choices,value, {help='',extra=''}={}) =>
  field(id,label,'<select id="' + id + '" name="' + id + '" ' + (help ? 'aria-describedby="' + id + '-note" ' : '') + extra + '>' + options(choices,value) + '</select>',help);
const kv = pairs => '<dl class="kv">' + pairs.map(([name,value,style='']) =>
  '<div class="' + style + '"><dt>' + esc(name) + '</dt><dd>' + esc(value) + '</dd></div>').join('') + '</dl>';
const rowsTable = (headers, rows, caption) =>
  '<div class="table-wrap"><table class="data-table responsive" role="table"><caption class="sr-only">' + esc(caption) + '</caption><thead role="rowgroup"><tr role="row">' + headers.map(h => '<th scope="col" role="columnheader">' + esc(h) + '</th>').join('') + '</tr></thead><tbody role="rowgroup">' + rows.map(row => '<tr role="row">' + row.map((value,i) => '<td role="cell" data-label="' + esc(headers[i]) + '">' + value + '</td>').join('') + '</tr>').join('') + '</tbody></table></div>';
const money = text => '<span class="money">' + esc(text) + '</span>';
const readOnly = showNotice('Read-only access','Your current workspace access allows viewing this information. Changes are unavailable.','warning');
const restricted = (title = 'Financial details are restricted') => panel(title,
  support('An authorized colleague can complete the billing step. Your existing parcel and shipment permissions still apply.') +
  '<div class="row">' + go('registration','Return to registration') + go('dashboard','Open overview') + '</div>');
const settingNav = current => '<nav class="subnav" aria-label="Currency settings">' + [['settings','Overview'],['rates','Exchange rates'],['locations','Operating locations']].map(([to,label]) =>
  '<a ' + (current===to?'aria-current="page" ':'') + 'href="' + esc(url(to)) + '">' + label + '</a>').join('') + '</nav>';
const navLinks = [
  ['dashboard','Overview','grid'], ['registration','Parcel registration','briefcase'], ['review','Parcel & shipment charges','check-circle'],
  ['grouping','Invoice grouping','copy'], ['invoice','Invoices','file-text'], ['catalogue','Service catalogue','credit-card'],
  ['locations','Operating locations','compass'], ['settings','Business settings','settings'],
];
const activeNav = {rates:'settings', service:'catalogue', payment:'invoice', refund:'invoice'}[screen] || screen;
function navigation() {
  const visible = navLinks.filter(([key]) => !['settings','locations','catalogue'].includes(key) || manage)
    .filter(([key]) => !['grouping','invoice','review'].includes(key) || role !== 'restricted')
    .filter(([key]) => !['grouping','review'].includes(key) || role !== 'viewer');
  return '<nav aria-label="Workspace"><ul class="menu mm-menu">' + visible.map(([key,label,art]) =>
    '<li><a href="' + esc(url(key)) + '" ' + (key===activeNav?'aria-current="page"':'') + '>' + icon(art) + esc(label) + '</a></li>').join('') + '</ul></nav>';
}

function workspaceSettings() {
  if (!manage) return restricted('Currency settings are restricted');
  const enabled = !single && scenario !== 'off';
  if (single) {
    return panel('Operating currency',kv([['Business default','XCD · East Caribbean dollar']]) +
      support('The business default is used for new charges and invoices.') +
      (role === 'owner' && write ? '<details class="expander"><summary>Set up multi-currency</summary>' +
       support('Use additional currencies for catalogue prices and charges when your business needs them.') +
       go('settings','Prepare currencies',{scenario:'off',mode:null}) + '</details>' : ''));
  }
  const problem = scenario === 'config-error';
  const current = panel('Operating defaults',
    kv([['Business default',problem?'ANG · Outside the supported set':currencies[businessDefault]],['Rate reference','XCD · East Caribbean dollar'],['Published rate table','Version 12']]) +
    support('Facilities can set a different default for new charges. Confirmed amounts keep their saved currency and rates.'),
    {foot: (write?button('edit-default','Review business default','secondary'):'') + go('rates','Open exchange rates') + go('locations','Manage locations')});
  return settingNav('settings') + (!write ? readOnly : '') + (problem ? showNotice('Review currency configuration','The business default (ANG) is outside the active supported set. Select a supported business default or reconcile the currency set before attempting conversion.','error') : '') +
    '<div class="split"><div class="stack">' + current + panel('Supported currencies',
      rowsTable(['Currency','Availability','Use'],[
        ['<strong>XCD</strong> · East Caribbean dollar',tag('Active','success'),'Business default and reference'],
        ['<strong>USD</strong> · US dollar',tag('Active','success'),'Sint Maarten Hub'],
        ['<strong>EUR</strong> · Euro',tag('Active','success'),'Guadeloupe Branch'],
        ['<strong>ANG</strong> · Netherlands Antillean guilder',additionalCurrency?tag('Active','success'):tag('Retired'),'No active pricing dependency'],
      ],'Supported operating currencies'),
      {foot: write ? button('currency-list','Manage availability','secondary') : ''}) +
    '</div><div class="stack">' + panel('Multi-currency',
      enabled ? showNotice('Enabled','New eligible charges use the resolved transaction currency.','success') :
        showNotice('Setup in progress','Review the supported set and publish rates before enabling multi-currency.') ,
      {foot: role==='owner' && write && !problem ? button(enabled?'disable':'enable',enabled?'Review deactivation':'Review activation','secondary') : support(role==='owner'?'Activation is unavailable while setup needs review.':'Only a workspace owner can change activation.')}) +
    panel('Latest publication',kv([['Version','12'],['Published','18 Dec 2026 · 10:30 AST'],['Publisher','Morgan Reed']]) + go('rates','View version history',{},'quiet')) +
    '</div></div>';
}

function rateSettings() {
  if (!manage) return restricted('Exchange rates are restricted');
  if (single) return panel('Multi-currency setup',support('Prepare supported currencies before managing exchange rates.') + go('settings','Back to currency settings'));
  const invalid = scenario === 'invalid-rate';
  const published = scenario === 'published' || Boolean(publishedRates);
  const usd = publishedRates?.usd ?? '2.8000';
  const eur = publishedRates?.eur ?? '2.9214';
  const canWrite = write ? '' : 'readonly';
  return settingNav('rates') + (!write ? readOnly : '') + (published ? showNotice('Version 13 published','Future calculations can use the updated rates. Saved charge evidence remains available.','success') : '') +
    '<div class="split"><div class="stack">' + panel('Prepare rates',
      support('Enter units of XCD per one unit of each listed currency. The XCD reference is always 1.') +
      '<form id="rate-draft" class="stack" novalidate>' +
      input('rate-reference','Reference currency','XCD · East Caribbean dollar',{extra:'readonly',help:'A reference change after financial activity requires accounting review.'}) +
      '<div class="form-grid">' +
      input('draft-usd','XCD per USD 1','2.8000',{extra:canWrite+' inputmode="decimal"'}) +
      input('draft-eur','XCD per EUR 1',invalid?'0':'2.9214',{extra:canWrite+' inputmode="decimal"',error:invalid?'Enter a positive rate.':''}) +
      '</div>' + input('publish-reason','Publication reason','Approved December rates',{extra:canWrite}) +
      support('A blank rate can be published. Conversions that need it will be unavailable.') +
      '<div id="rate-error" aria-live="polite"></div></form>',
      {head:tag('Unpublished'),foot:write ? button('publish','Review publication') : ''}) +
    panel('Published history',rowsTable(['Version','Rates in XCD','Published','Publisher'],[
      ...(published ? [['<strong>13</strong> · Current','USD ' + esc(usd) + ' · EUR ' + esc(eur),'18 Dec · 11:10 AST','Morgan Reed']] : []),
      ['<strong>12</strong>'+(published?'':' · Current'),'USD 2.7000 · EUR 2.9214','18 Dec · 10:30 AST','Morgan Reed'],
      ['<strong>11</strong>','USD 2.7000 · EUR 2.9000','12 Dec · 09:00 AST','Sam Ellis'],
    ],'Published business exchange rates')) + '</div>' +
    panel('Currently in use',
      kv([['Reference','XCD'],['XCD per USD',published?usd:'2.7000'],['XCD per EUR',published?eur:'2.9214']]) +
      support('The active table applies to future cross-currency reviews. Each confirmed charge retains the version it used.')) +
    '</div>';
}

function locationsPage() {
  if (!manage) return restricted('Location settings are restricted');
  const create = scenario === 'create';
  const current = create ? {name:'',code:'',country:'',currency:''} : scenario === 'inherit' ? sites.inherit : site;
  const warning = scenario === 'location-error';
  return (!write ? readOnly : '') + '<div class="split"><div class="stack">' + panel('Facilities',
    rowsTable(['Facility','Type',...(single ? [] : ['Charge currency']),'Action'],
      Object.entries(sites).map(([id,item]) => ['<strong>' + esc(item.name) + '</strong><span class="supporting">' + esc(item.code) + ' · ' + esc(item.country) + '</span>',
        id === 'inherit' ? 'Pickup point' : 'Branch',...(single?[]:[item.currency || 'Inherit XCD']),
        go('locations','Edit',{site:id,scenario:id==='inherit'?'inherit':'populated'},'quiet')]),
      'Workspace operating locations'), {head:write?go('locations','New location',{scenario:'create'},'primary'):''}) + '</div>' +
    panel(create?'New facility':'Edit ' + current.code, '<form id="location-form" class="stack">' +
      input('facility-name','Canonical name',current.name,{extra:write?'':'readonly'}) +
      '<div class="form-grid">' + input('facility-code','Stable short code',current.code,{extra:create&&write?'':'readonly'}) +
      input('facility-country','Country / territory',current.country,{extra:create&&write?'':'readonly'}) +
      select('facility-type','Facility type',{branch:'Branch',pickup:'Pickup'},scenario==='inherit'?'pickup':'branch',{extra:write?'':'disabled'}) +
      select('facility-status','Status',{active:'Active',inactive:'Inactive'},'active',{extra:write?'':'disabled'}) + '</div>' +
      (single ? '' : select('facility-currency','Default operating currency',{'':'Inherit XCD',...currencies},current.currency,{extra:write?'':'disabled',help:'Inherit the business default or select a currency for new charge reviews at this location.'})) +
      (warning ? showNotice('Choose an active currency','The previous code is unavailable. Choose an active supported currency or inherit XCD.','error') : '') +
      '<p class="supporting">Worker assignments and cargo handling are managed separately.</p></form>',
      {foot:write ? button('save-location','Save location') : ''}) + '</div>';
}

function cataloguePage() {
  if (!manage) return restricted('Service catalogue management is restricted');
  const estimates = scenario === 'estimates' || scenario === 'missing-rate';
  const estimateLabels = {'sxm':'EUR 55.45','glp':'EUR 20.00','skn':'EUR 20.54','legacy':'Unavailable'};
  return (!write ? readOnly : '') + panel('Services',
    (single ? '' : '<div class="row between"><p class="supporting">' + (estimates ? 'Estimated display in EUR · Guadeloupe Branch' : 'Original amounts are retained for each service.') + '</p>' +
      go('catalogue',estimates?'Show original prices':'Show EUR estimates',{scenario: estimates?'populated':'estimates'},'quiet') + '</div>') +
    (estimates ? support('Estimates are indicative. The charge review supplies the amount to confirm.') : '') +
    rowsTable(['Service','Category',single?'Unit price':'Original unit price',...(estimates?['Estimate']:[]),'Action'],
      Object.entries(services).map(([key,s]) => ['<strong>' + esc(s.name) + '</strong><span class="supporting">' + esc(s.code) + '</span>',esc(s.category),
        single?money('XCD '+s.amount):s.original?money(s.original):tag('Currency unverified','warning'), ...(estimates ? [scenario==='missing-rate' && key==='sxm' ? 'Rate unavailable' : money(estimateLabels[key])] : []),
        go('service',write?'Edit':'View',{service:key,scenario:!single && key==='legacy'?'verify':'edit'},'quiet')]),'Catalogue services'),
    {head:write?go('service','New service',{scenario:'create'},'primary'):''});
}

function servicePage() {
  if (!manage) return restricted('Service catalogue management is restricted');
  const key = Object.hasOwn(services,params.get('service')) ? params.get('service') : scenario==='verify'?'legacy':'sxm';
  const service = services[key];
  const create = scenario === 'create';
  const verify = !single && !create && !service.original;
  const priceBlocked = !single && !create && service.currency && service.currency !== 'XCD';
  return (!write ? readOnly : '') + (verify ? showNotice('Original currency unverified','Confirm the denomination from a tariff or source record before this service can be used for currency pricing.','warning') : '') +
    (priceBlocked ? showNotice('Review this foreign-denominated price','An authorized denomination-aware price update is required to change this tariff.','warning') : '') +
    '<div class="split"><div class="stack">' + panel('Service details',
      '<form id="service-form" class="stack"><div class="form-grid">' +
      input('service-name','Service name',create?'':service.name,{extra:write?'':'readonly'}) +
      input('external-code','External code',create?'':service.code,{extra:write?'':'readonly'}) +
      select('service-category','Category',{'Parcel freight':'Parcel freight','Handling':'Handling'},service.category,{extra:write?'':'disabled'}) +
      input('service-tax','Catalogue tax rate','10.00%',{extra:write?'':'readonly'}) +
      input('original-amount',single?'Unit price (XCD)':'Original unit price',create?'':service.amount,{extra:verify||priceBlocked||!write?'readonly':'inputmode="decimal"'}) +
      (single?'':select('original-currency','Original currency',{'':'Select currency',...currencies},create?'':service.currency,{extra:write && (create || verify)?'':'disabled'})) +
      '</div>' + (verify ? input('verification-note','Verification reference','Approved synthetic tariff sheet',{extra:write?'':'readonly'}) : '') + '</form>',
      {foot: go('catalogue','Back to catalogue') + (write ? button('save-service',verify?'Verify currency':'Save service') : '')}) +
    '</div>' + panel(single?'Price':'Commercial amount',support(single?'Prices use your business currency.':'The original unit price is the commercial tariff. Transaction currency is selected when reviewing a charge.') +
      (single?'':kv([['Saved amount',service.original || 'Currency unverified'],['Charge pricing','Review when adding a charge']]))) + '</div>';
}

function registrationPage() {
  const saved = scenario === 'charge-saved';
  const intake = scenario === 'intake';
  const allowed = role !== 'restricted' && role !== 'viewer' && write;
  const steps = ['Parcel','Charges','Invoice & payment','Shipment','Summary'];
  return '<ol class="step-links" aria-label="Registration steps">' + steps.map((step,index) => '<li ' + (index===(intake?0:1)?'aria-current="step"':'') + '>' + esc(step) + '</li>').join('') + '</ol>' +
    (saved ? showNotice('Charge saved','The confirmed amount is available for invoicing.','success') : '') +
    '<div class="split"><div class="stack">' + (intake ? panel('Parcel intake',
      '<div class="form-grid">' + input('intake-client','Client','Harbour Trading') + input('declared-value','Declared value (XCD)','') +
      input('intake-origin','Origin','Sint Maarten') + input('intake-destination','Destination','Guadeloupe') + '</div>' +
      support('The charge review follows parcel intake. Declared value keeps its existing currency basis.'),
      {foot:go('registration','Continue to charges',{scenario:'charges'},'primary')}) :
      panel('Charges & invoice',
        (allowed ? support(saved?'Review the saved charge before grouping it into a draft invoice.':'Choose the service and review its charge before confirming.') :
          showNotice('Billing requires an authorized colleague','Parcel processing and custody controls retain their existing access.')) +
        (saved && allowed ? kv([['Confirmed charge','EUR 182.99'],['Quantity','3'],['Stage','Awaiting invoice']]) : ''),
        {foot:allowed?go(saved?'grouping':'review',saved?'Choose charges for invoice':(single?'Add charge':'Review a charge'),{target:null},'primary'):''})) +
    panel('Invoice & payment',support('Record customer payment after issuing the invoice. Clearance and receipt status are tracked separately.'),{foot:saved && allowed ? go('invoice','Open synthetic invoice') : ''}) +
    '</div>' + panel('Parcel saved',kv([['Tracking reference','MM-PCL-0148'],['Client','Harbour Trading'],['Work location',site.name],['Shipment','Optional']])) + '</div>';
}

const currentReview = {scenario, service: scenario==='unverified'?'legacy':'sxm', pricing:scenario==='manual'?'manual':'catalogue',
  quantity: Object.hasOwn(refreshed,scenario) || ['reviewed','confirmed','retry','confirming','failure'].includes(scenario) ? '3' : '1',
  override:'', manual:'45.00', reason:'Agreed handling rate', description:'', occurrence:'', quote:null, message:'', busy:false,
};
const pricingErrors = {
  'missing-rate': ['Exchange rate unavailable','Ask a currency manager to publish the required rate, use a supported same-currency price, or enter an authorized manual amount.'],
  'unsupported-currency': ['Currency unavailable','Select an active supported currency and review again.'],
  unverified: ['Verify original service currency','Ask an authorized manager to confirm the tariff denomination, or enter an agreed amount in the transaction currency.'],
  'unauthorized-override': ['Override unavailable','Only an authorized owner or administrator can choose a different transaction currency. Use the resolved currency or ask them to review.'],
};
function preparedQuote() {
  const state = currentReview;
  if (!state.quote) {
    const hasPreview = ['reviewed','manual','confirming','confirmed','retry','failure',...Object.keys(refreshed)].includes(state.scenario);
    if (!hasPreview) return null;
    const sampleCurrency = Object.hasOwn(refreshed,state.scenario) ? 'EUR' : site.currency || 'XCD';
    const base = quoteFixtures[(state.pricing==='manual'?'manual':state.service) + ':' + sampleCurrency + ':' + state.quantity];
    if (!base) return null;
    return {...base, currency: Object.hasOwn(refreshed,state.scenario) && refreshed[state.scenario].currency || sampleCurrency, quantity:state.quantity, ...refreshed[state.scenario]};
  }
  return state.quote;
}
function reviewPage() {
  if (!chargeAllowed) return restricted(shipment && role==='staff'?'Shipment billing is restricted':'Charge entry is restricted');
  const state = currentReview;
  if (single) return panel('Add charge',
    '<div class="form-grid">' + select('legacy-service','Existing service',{'box':'Small Box – SXM'},'box') + input('legacy-quantity','Quantity','1',{extra:'type="number" min="1"'}) +
    input('legacy-unit','Unit price (XCD)','60.00',{extra:'inputmode="decimal"'}) + '</div>' +
    support('Enter an agreed amount or leave it blank to use the saved service price.'),
    {foot:go('registration','Cancel') + button('legacy-charge','Add charge')});
  const quote = preparedQuote();
  const stale = refreshed[state.scenario];
  const saved = ['confirmed','retry'].includes(state.scenario);
  const busy = state.busy || state.scenario === 'confirming';
  const defaultCurrency = quote?.site ? quote.currency : site.currency || 'XCD';
  const previewCurrency = state.override || defaultCurrency;
  const resolvedLocation = quote?.site || site.name;
  const amountCurrency = quote?.currency || previewCurrency;
  const service = services[state.service];
  const title = shipment?'Shipment SHP-0084':'Parcel MM-PCL-0148';
  const error = pricingErrors[state.scenario];
  return '<div id="review-status" aria-live="polite">' +
    (busy ? showNotice('Confirming charge','Keep this review open until confirmation finishes.','','role="status"') : '') +
    (error ? showNotice(error[0],error[1],'error') : '') +
    (state.message ? showNotice('Review inputs changed',state.message,'warning') : '') +
    (saved ? showNotice(state.scenario==='retry'?'Existing charge returned':'Charge confirmed','Charge CHG-0412 · ' + amountCurrency + ' ' + quote.total + '.','success') : '') +
    (state.scenario==='failure' ? showNotice('Confirmation did not finish','The reviewed price is still visible. Retry this confirmation while its review stays valid.','error') : '') +
    (stale && quote && !saved ? '<div class="stack">' + showNotice('Review the updated price',stale.why,'warning') +
     '<div class="compare"><div><span class="supporting">Previously reviewed</span><b>EUR 182.99</b></div><div><span class="supporting">Refreshed total</span><b>' + esc(amountCurrency + ' ' + quote.total) + '</b></div></div><a href="#review-preview" class="inline-link jump-review">Go to refreshed price review</a></div>' : '') +
    '</div><div class="split"><div class="stack">' +
    panel('Charge details',
      '<div class="currency-context"><div class="site-context">' + icon('compass') + '<div><strong>' + esc(resolvedLocation) + '</strong><p class="supporting">Authorized work location</p></div></div><div>' + money(amountCurrency) +
       '<p class="supporting">' + (state.override?'Override requested':site.currency?'Location default':'Business default') + '</p></div></div>' +
      '<form id="charge-inputs"><fieldset class="stack charge-fields"' + (saved||busy?' disabled':'') + '><legend class="sr-only">Charge pricing inputs</legend><div class="form-grid">' +
      select('charge-mode','Pricing method',{catalogue:'Saved service price',manual:'Agreed manual price'},state.pricing) +
      select('tariff','Service',Object.fromEntries(Object.entries(services).map(([key,s])=>[key,s.name])),state.service) +
      input('charge-quantity','Quantity',stale?.quantity || state.quantity,{extra:'inputmode="numeric"'}) +
      (manage ? select('charge-currency','Transaction currency',{'':'Default (' + defaultCurrency + ')',...currencies},state.override) :
       input('charge-currency-readonly','Transaction currency',previewCurrency,{extra:'readonly'})) + '</div>' +
      (state.pricing==='manual' ? '<div class="form-grid">' + input('manual-amount','Agreed unit amount (' + previewCurrency + ')',state.manual,{extra:'inputmode="decimal"'}) +
       input('manual-reason','Manual pricing reason',state.reason) + '</div>' : '') +
      '<details class="expander"><summary>Charge reference and description</summary><div class="form-grid">' +
      input('charge-description','Description',state.description) + input('charge-occurrence','Occurrence reference',state.occurrence) + '</div></details></fieldset></form>',
      {foot:go(shipment?'dashboard':'registration',shipment?'Back to overview':'Back to registration') + (!saved ? button('review-calculation','Review amount',quote?'secondary':'primary',busy?'disabled':'') : '')}) +
    (shipment?panel('Shipment coverage',kv([['Client','Harbour Trading'],['Parcels covered','MM-PCL-0148 and MM-PCL-0149']]) + support('The confirmed charge retains this coverage.')):'') +
    '</div><div class="stack">' +
    panel('Price review',
      quote ? '<div class="review-total"><span class="supporting">Total including tax</span>' + '<strong class="hero-money money">' + esc(amountCurrency + ' ' + quote.total) + '</strong></div>' +
       kv([...(state.pricing==='manual'?[]:[['Original service price',quote.original || service.original || 'Unverified']]),
           [state.pricing==='manual'?'Agreed unit price':'Reviewed unit price',amountCurrency+' '+quote.unit],['Quantity',quote.quantity||state.quantity],
           ['Subtotal',amountCurrency+' '+quote.subtotal],['Tax ('+(quote.taxRate||'10%')+')',amountCurrency+' '+quote.tax]]) +
       (quote.rates?'<details class="expander"><summary>Exchange rate details</summary>' + kv([['Reference currency','XCD'],['Applied rates',quote.rates],['Published version',quote.version]]) + '</details>':'') +
       (state.pricing==='manual'?support('The agreed amount is used directly in the transaction currency.'):'') :
       support('Review the amount to see the transaction currency, unit price, and tax before saving.') ,
       {id:'review-preview',head: saved?tag('Confirmed','success'):quote && !stale?tag('Ready for confirmation'): '',
        foot: saved?go('grouping','Choose charges for invoice',{},'primary') + button('retry-charge','Retry exact request','secondary') :
          quote ? button('confirm-charge',busy?'Confirming charge…':stale?'Confirm refreshed charge':state.scenario==='failure'?'Retry confirmation':'Confirm charge','primary',busy?'disabled aria-busy="true"':'') : ''}) +
    (quote?'<p class="supporting">Confirming saves this charge and the reviewed tax basis for ' + esc(title) + '.</p>':'') + '</div></div>';
}

function groupingPage() {
  if (!chargeAllowed) return restricted('Invoice creation is restricted');
  const rounding = scenario==='rounding';
  const conflict = scenario==='draft-conflict';
  const created = scenario==='created';
  const createdCode = params.get('created-code') || 'EUR';
  const group = single ? 'XCD' : 'EUR';
  const groups = [
    {currency:group, records:rounding?'MM-PCL-0148 · Handling A':'MM-PCL-0148 · Small Box – SXM',subtotal:rounding?'0.05':single?'60.00':'166.35',tax:rounding?'0.01':single?'6.00':'16.64', total:rounding?'0.06':single?'66.00':'182.99'},
    {currency:rounding?'EUR':'USD', records:rounding?'MM-PCL-0149 · Handling B':'MM-PCL-0149 · Small Box – SXM', subtotal:rounding?'0.05':'60.00',tax:rounding?'0.01':'6.00',total:rounding?'0.06':'66.00'},
  ];
  const shown = groups.slice(0,single?1:2);
  if (created) {
    const selected = params.get('created-group') === '1' ? 1 : 0;
    const remaining = shown.filter((_, index) => index !== selected);
    return showNotice('One '+createdCode+' draft created','The selected charges were attached to the draft.','success') +
      panel('Remaining charges', remaining.length ? kv(remaining.map(item => [item.records,item.currency+' '+item.total])) :
        support('All charges in this selection are assigned.'), {foot:go('invoice','Open draft',
          {scenario:'draft','created-code':createdCode,'draft-kind':params.get('draft-kind'),'created-group':selected?'1':'0'},'primary')});
  }
  return (!single?showNotice(rounding?'Separate drafts preserve confirmed tax':conflict?'The selected draft is incompatible':'Two separate invoice selections',
      rounding?'Combining these EUR lines would change a confirmed tax amount by one cent. Select one charge for this draft.':
        conflict?'This draft uses USD. The selected charge uses EUR and keeps its confirmed tax basis. Choose a new draft.':
        'Charges keep their saved currency. Create one draft for the selected currency, then return for the remaining charge.','warning'):'') +
    '<div class="split"><div class="stack">' + panel('Select charges for this draft',
      '<div class="stack" role="group" aria-label="Invoice selection">' + shown.map((item,index) =>
        '<div class="record-line"><div class="row between"><label class="check-label"><input type="radio" name="invoice-group" value="' + index + '"' + (index===0?' checked':'') + '>' +
        '<strong>'+esc(item.currency)+' charges</strong></label>' + money(item.currency+' '+item.total) + '</div><p class="supporting">'+esc(item.records)+'</p>' +
        '<p class="supporting">Confirmed subtotal '+esc(item.currency+' '+item.subtotal)+' · Tax '+esc(item.currency+' '+item.tax)+'</p></div>').join('') + '</div>') +
    '</div>' + panel('Draft destination',
      select('draft-destination','Invoice',conflict?{'new':'Create a new draft','usd-conflict':'INV-0131 · USD (incompatible)'}:{new:'Create a new draft'},conflict?'usd-conflict':'new') +
      support('The server checks the selected charges, draft currency and confirmed tax at creation.') +
      '<div id="draft-alert" aria-live="polite"></div>',
      {foot:button('confirm-draft','Confirm one draft')}) + '</div>';
}

function invoicePage() {
  if (!detailAllowed) return restricted();
  const draft = scenario==='draft';
  const paid = scenario==='paid';
  const createdCode = params.get('created-code');
  const code = draft && Object.hasOwn(currencies,createdCode) ? createdCode : single?'XCD':'EUR';
  const tiny = draft && params.get('draft-kind')==='rounding';
  const grouped = draft && createdCode==='EUR' && !tiny;
  const figures = tiny ? ['1','0.05','0.05','0.01','0.06'] : grouped ? ['3','55.45','166.35','16.64','182.99'] :
    code==='EUR' ? ['1','55.45','55.45','5.55','61.00'] : ['1','60.00','60.00','6.00','66.00'];
  const [qty,unit,subtotal,tax,total] = figures;
  const parcel = draft && params.get('created-group') === '1' ? 'MM-PCL-0149' : 'MM-PCL-0148';
  const name = tiny ? params.get('created-group') === '1' ? 'Handling B' : 'Handling A' : 'Small Box – SXM';
  return '<div class="split"><div class="stack">' +
    panel('Invoice charges',rowsTable(['Charge','Quantity','Unit price','Subtotal'],[['<strong>'+name+'</strong><span class="supporting">'+parcel+'</span>',qty,money(code+' '+unit),money(code+' '+subtotal)]],'Saved invoice charges'),
      {head:tag(draft?'Draft':'Issued')}) +
    panel('Customer payments',draft?support('Issue this invoice before recording a payment.') :
      kv([['Net payments received',code+' '+(paid?total:'30.00')],['Method','Bank transfer'],['State',paid?'Paid':'Partially paid']]),
      {foot:!draft && !paid && (accounting||role==='staff') && write ? go('payment','Record customer payment',{},'primary') : ''}) +
    '</div><div class="stack">' + panel('Saved invoice amounts',kv([['Invoice currency',code],['Subtotal',code+' '+subtotal],['Tax (10%)',code+' '+tax],['Invoice total',code+' '+total,'total'],['Outstanding balance',code+' '+(draft?total:paid?'0.00':single?'36.00':'31.00')]]) +
      support('PDF amounts keep the invoice’s saved currency.'),{id:'saved-invoice',foot:button('pdf','Preview document summary','secondary')}) +
    (!draft && accounting?panel('Cancellation & refund',support('Review any outstanding cancellation and refund obligations.'),{foot:go('refund','Review cancellation')}):'') +
    '</div></div>';
}

function paymentPage() {
  if (!(accounting||role==='staff') || !write) return restricted('Payment recording is restricted');
  const code = single?'XCD':'EUR';
  const recorded = scenario==='recorded';
  const total = single?'66.00':'61.00';
  const pending = single?'36.00':'31.00';
  if (recorded) {
    return showNotice('Receipt recorded','The received amount is recorded in '+code+'.','success') +
      panel('Invoice INV-0128',kv([['Invoice total',code+' '+total],['Net payments',code+' '+total],['Outstanding',code+' 0.00','total']]),
        {foot:go('invoice','Back to invoice',{scenario:'paid'},'primary')});
  }
  return '<div class="split"><div class="stack">' + panel('Payment received',
      support('Record money already received from the customer.') +
      '<div class="form-grid">' + input('receipt-amount','Amount received ('+code+')',pending,{extra:'inputmode="decimal"'}) +
      input('receipt-currency','Invoice currency',code,{extra:'readonly'}) +
      select('receipt-method','Method',{cash:'Cash',transfer:'Bank transfer',online:'Externally verified payment'},'transfer') +
      input('receipt-reference','Receipt reference','SYNTH-RC-0138') + '</div>',
      {foot:go('invoice','Back to invoice') + button('record-payment','Record receipt')}) + '</div>' +
    panel('Invoice INV-0128',kv([['Original invoice',code+' '+total],['Net payments',code+' 30.00'],['Outstanding',code+' '+pending,'total']])) + '</div>';
}

function refundPage() {
  if (!accounting) return restricted('Cancellation and refund details are restricted');
  const blocked = scenario==='fee-review' && !single;
  const recorded = scenario==='recorded';
  const code = single?'XCD':'EUR';
  const [original,tax,receipt] = single ? ['60.00','6.00','66.00'] : ['55.45','5.55','61.00'];
  return (blocked ? showNotice('Accounting review required','The XCD 10.00 cancellation fee differs from the EUR invoice currency. Resolve the fee before posting this settlement.','warning') :
    recorded?showNotice('Refund recorded','The completed refund is recorded in '+code+'.','success'):'') +
    '<div class="split"><div class="stack">' +
    panel('Cancellation settlement',kv([['Original parcel charge',code+' '+original],['Original tax retained',code+' '+tax],['Business cancellation fee',blocked?'XCD 10.00':code+' 0.00']]) +
      support('The saved invoice and allocations determine any refund. An accounting review is required when the fee currency differs.')) +
    '</div>' + panel('Refund amount',kv([['Original receipt',code+' '+receipt],[recorded?'Completed refund':'Refund due',blocked?'Pending review':code+' '+original,'total']]) +
      support('Use the original receipt currency when recording a completed refund.'),
      {foot:go('invoice','Back to invoice') + (!blocked&&!recorded&&write?button('record-refund','Record completed refund'):'')}) + '</div>';
}

function dashboardPage() {
  if (!accounting) return panel('Financial overview',support('Financial totals are available to authorized accounting roles.') + go('registration','Open parcel registration'));
  const buckets = [
    ['<strong>XCD</strong> · East Caribbean dollar',money('XCD 1,224.50'),money('XCD 820.00'),money('XCD 404.50'),money('XCD 0.00')],
    ['<strong>EUR</strong> · Euro',money('EUR 305.99'),money('EUR 150.00'),money('EUR 155.99'),money('EUR 55.45')],
    ['<strong>USD</strong> · US dollar',money('USD 418.60'),money('USD 280.00'),money('USD 138.60'),money('USD 0.00')],
  ];
  if (single) {
    return panel('Invoice summary', '<dl class="stats"><div><dt>Invoiced this month</dt><dd>XCD 1,224.50</dd></div><div><dt>Net payments received</dt><dd>XCD 820.00</dd></div><div><dt>Outstanding balances</dt><dd>XCD 404.50</dd></div></dl>');
  }
  return panel('Balances by saved currency',rowsTable(['Currency','Invoiced this month','Net payments received','Outstanding','Refunds due'],buckets,'Financial totals separated by invoice currency'),{head:tag('December 2026')}) +
    '<div class="split even section-gap">' + panel('Refunds & accounting review',kv([['Refund due','EUR 55.45'],['Cases requiring review','1']]),{foot:go('refund','Review cancellation')}) +
    panel('Invoice activity', '<div class="record-line"><strong>INV-0128</strong><span class="supporting">EUR 61.00 · Issued · Partially paid</span></div>',{foot:go('invoice','Open invoice')}) + '</div>';
}

const pages = {
  settings:workspaceSettings, rates:rateSettings, locations:locationsPage,
  catalogue:cataloguePage, service:servicePage, registration:registrationPage, review:reviewPage,
  grouping:groupingPage, invoice:invoicePage, payment:paymentPage, refund:refundPage, dashboard:dashboardPage,
};
const subtitles = {
  settings:'Business Settings', rates:'Business Settings / Pricing & Currencies', locations:'Workspace facilities and custody locations',
  catalogue:'Logistics service pricing', service:'Logistics service pricing', registration:'MM-PCL-0148 · Harbour Trading',
  review:shipment?'SHP-0084 · Harbour Trading':'MM-PCL-0148 · Harbour Trading',
  grouping:'Harbour Trading · Confirmed charges', invoice:'Harbour Trading',
  payment:'INV-0128 · Harbour Trading', refund:'MM-PCL-0148 · INV-0128', dashboard:'December 2026 · Account balances',
};

function reviewControls() {
  return '<aside class="review-tools" aria-label="Prototype controls"><details><summary>Design preview · ' + esc(stateChoices[screen][scenario]) +
    '</summary><form id="demo-control">' +
    select('demo-screen','Screen',titles,screen) + select('demo-scenario','Scenario',stateChoices[screen],scenario) +
    select('demo-role','Role',roles,role) +
    select('demo-site','Work location',Object.fromEntries(Object.entries(sites).map(([key,item])=>[key,item.name])),siteKey) +
    select('demo-target','Charge target',{parcel:'Parcel',shipment:'Shipment'},shipment?'shipment':'parcel') +
    button('apply-preview','Apply preview','secondary') + '</form></details></aside>';
}

function chrome() {
  const dark = document.documentElement.dataset.bsTheme==='dark';
  return '<div class="logistics-preview"><a class="skip-link" href="#main-content">Skip to content</a>' +
    '<header class="navbar topbar"><div class="brand-zone"><button type="button" class="btn mm-icon-button menu-trigger" id="open-nav" aria-label="Open navigation" aria-controls="nav-drawer" aria-expanded="false">'+icon('menu')+'</button>' +
    '<a class="brand" href="' + esc(url('dashboard')) + '" aria-label="Motionmate Logistics home"><span class="brand-mark"><img src="../services-dashboard/daisyui/dist/assets/motionmate-logo.svg" width="36" height="36" alt=""></span>' +
    '<span class="brand-word">Motionmate</span><span class="vertical-label">Logistics</span></a></div>' +
    '<div class="topbar-actions"><span class="product-role">' + esc(roles[role]) + '</span>' +
    '<button type="button" class="btn mm-icon-button" data-action="theme" aria-label="Switch to '+(dark?'light':'dark')+' theme">'+icon(dark?'sun':'moon')+'</button></div></header>' +
    '<aside class="sidebar"><div class="workspace-identity"><span class="workspace-monogram" aria-hidden="true">H</span><div><strong>Harbour Freight</strong><small>Logistics workspace</small></div></div>' +
    '<p class="nav-label">Workspace</p>' + navigation() + '</aside>' + reviewControls() +
    '<main class="mm-page" id="main-content" tabindex="-1"><div class="page-content"><header class="page-header"><div><p class="supporting">' + esc(subtitles[screen]) +
    '</p><h1>' + esc(titles[screen]) + '</h1></div>' +
    (screen==='review'&&chargeAllowed ? '<div class="action-group">' + go('review',shipment?'Parcel charge':'Shipment charge',{target:shipment?null:'shipment'},'secondary') + '</div>' : '') +
    '</header><div id="view" class="stack">' + pages[screen]() + '</div><div id="app-feedback" aria-live="polite"></div>' +
    '<footer class="preview-footer">Design preview · Synthetic data</footer></div></main>' +
    '<dialog class="mm-dialog drawer-dialog" id="nav-drawer" aria-labelledby="drawer-title"><header class="dialog-header"><h2 id="drawer-title">Workspace navigation</h2><button class="btn mm-icon-button" type="button" data-close aria-label="Close navigation">' + icon('x') + '</button></header><div class="dialog-body">'+navigation()+'</div></dialog>' +
    '<dialog class="mm-dialog" id="action-dialog" aria-labelledby="action-title"><header class="dialog-header"><h2 id="action-title"></h2><button type="button" class="btn mm-icon-button" data-close aria-label="Close dialog">' + icon('x') +
    '</button></header><div class="dialog-body"><p id="dialog-copy"></p><div id="dialog-details"></div><div class="action-group"><button type="button" class="btn mm-secondary" data-close>Back</button><button type="button" class="btn mm-primary" id="dialog-confirm">Confirm</button></div></div></dialog></div>';
}

const root = document.getElementById('workspace');
root.innerHTML = chrome();
window.labReady = true;
const val = id => document.getElementById(id)?.value;
const feedback = (title, body, tone='success') => {
  document.getElementById('app-feedback').innerHTML = showNotice(title,body,tone,'tabindex="-1"');
  document.getElementById('app-feedback').firstElementChild.focus();
};
let lastTrigger;
let onConfirm;
function modal(title, copy, details, label, fn) {
  document.getElementById('action-title').textContent = title;
  document.getElementById('dialog-copy').textContent = copy;
  document.getElementById('dialog-details').innerHTML = details;
  const confirm = document.getElementById('dialog-confirm');
  confirm.hidden = !fn;
  confirm.textContent = label || 'Confirm';
  onConfirm = fn;
  lastTrigger = document.activeElement;
  document.getElementById('action-dialog').showModal();
}
for (const dialog of document.querySelectorAll('dialog')) {
  dialog.addEventListener('close', () => {
    if (dialog.id==='nav-drawer') document.getElementById('open-nav').setAttribute('aria-expanded','false');
    if (lastTrigger?.isConnected) lastTrigger.focus();
  });
}
document.getElementById('open-nav').addEventListener('click', e => {
  lastTrigger = e.currentTarget;
  lastTrigger.setAttribute('aria-expanded','true');
  document.getElementById('nav-drawer').showModal();
});
document.getElementById('dialog-confirm').addEventListener('click', () => {
  document.getElementById('action-dialog').close();
  onConfirm?.();
});
function rerender(focusId='') {
  document.getElementById('view').innerHTML = pages[screen]();
  const next = focusId && document.getElementById(focusId);
  if (next) {
    next.setAttribute('tabindex','-1');
    next.focus();
  }
}
function syncReview() {
  const review = currentReview;
  review.service = val('tariff') || review.service;
  review.pricing = val('charge-mode') || review.pricing;
  review.quantity = val('charge-quantity') ?? review.quantity;
  review.override = val('charge-currency') ?? '';
  review.manual = val('manual-amount') ?? review.manual;
  review.reason = val('manual-reason') ?? review.reason;
  review.description = val('charge-description') ?? review.description;
  review.occurrence = val('charge-occurrence') ?? review.occurrence;
}
document.getElementById('demo-screen').addEventListener('change', e => {
  document.getElementById('demo-scenario').innerHTML = options(stateChoices[e.target.value],null);
});
root.addEventListener('submit',e => {
  e.preventDefault();
  if (e.target.id === 'demo-control') document.querySelector('[data-action="apply-preview"]').click();
});
root.addEventListener('input',e => {
  if (!e.target.closest('#charge-inputs') || single) return;
  syncReview();
  const hadReview = !!preparedQuote();
  currentReview.quote = null;
  currentReview.scenario = 'initial';
  currentReview.message = hadReview ? 'Review again to confirm the new inputs.' : '';
  if (['charge-mode','charge-currency','tariff'].includes(e.target.id)) {
    const focus = e.target.id;
    rerender();
    document.getElementById(focus)?.focus({preventScroll:true});
  } else {
    const confirm = document.querySelector('[data-action="confirm-charge"]');
    if (confirm) confirm.disabled = true;
    if (hadReview) document.getElementById('review-status').innerHTML =
      showNotice('Review again','The form has changed since the last review.','warning');
  }
});
root.addEventListener('click',e => {
  const close = e.target.closest('[data-close]');
  if (close) { close.closest('dialog').close(); return; }
  const trigger = e.target.closest('[data-action]');
  if (!trigger || trigger.disabled) return;
  const review = currentReview;
  switch (trigger.dataset.action) {
    case 'theme': {
      const next = document.documentElement.dataset.bsTheme==='dark'?'light':'dark';
      setTheme(next);
      trigger.setAttribute('aria-label','Switch to ' + (next==='dark'?'light':'dark') + ' theme');
      trigger.innerHTML = icon(next==='dark'?'sun':'moon');
      const copy = new URL(location.href);
      copy.searchParams.set('theme',next);
      history.replaceState(null,'',copy);
      root.querySelectorAll('a[href^="?"]').forEach(link => {
        const newUrl = new URL(link.href);
        newUrl.searchParams.set('theme',next);
        link.href = newUrl.search;
      });
      break;
    }
    case 'apply-preview':
      location.href = url(val('demo-screen'),{
        scenario:val('demo-scenario'),role:val('demo-role'),site:val('demo-site'),
        target:val('demo-target')==='shipment'?'shipment':null,mode:null,access:null,
      });
      break;
    case 'currency-list':
      modal('Supported currency availability','The business default and reference must stay supported. Resolve active location and catalogue dependencies before retiring currencies.',
        '<label class="check-label"><input type="checkbox" checked disabled> XCD · Default and reference</label><label class="check-label"><input type="checkbox" checked disabled> USD · Used by Sint Maarten Hub</label><label class="check-label"><input type="checkbox" checked disabled> EUR · Used by Guadeloupe Branch</label><label class="check-label"><input id="additional-currency" type="checkbox" '+(additionalCurrency?'checked':'')+'> ANG · Available to activate</label>',
        'Confirm availability', () => {
          additionalCurrency = document.getElementById('additional-currency').checked;
          rerender();
          feedback('Currency availability reviewed','Cross-currency quotes still require a published rate.');
        });
      break;
    case 'edit-default':
      modal('Review business default','The default applies to future charges at inheriting locations. Confirm any cancellation-fee and declared-value dependencies first.',
        select('new-business-default','Business default currency',currencies,businessDefault),
        'Confirm default', () => {
          businessDefault = val('new-business-default');
          rerender();
          feedback('Business default reviewed','The prototype shows the new operating default in this session.');
        });
      break;
    case 'enable':
    case 'disable': {
      const activating = trigger.dataset.action==='enable';
      modal(activating?'Enable multi-currency?':'Disable multi-currency?',
        activating?'Active locations and supported currencies can be used for future charges.':'New charges return to the existing single-currency workflow. Saved foreign amounts and transactions keep their recorded currencies.',
        kv([['Business default','XCD'],['Current reference','XCD'],['Latest rate version','12']]),
        activating?'Enable multi-currency':'Disable multi-currency',
        () => location.href=url('settings',{scenario:activating?'on':'single',mode:null,setup:null}));
      break;
    }
    case 'publish': {
      const invalid = ['draft-usd','draft-eur'].map(id => document.getElementById(id)).find(
        el => el.value && (!/^\d{1,12}(?:\.\d{1,12})?$/.test(el.value) || !/[1-9]/.test(el.value)));
      if (invalid || !val('publish-reason')?.trim()) {
        const problem = invalid || document.getElementById('publish-reason');
        const error = document.getElementById('rate-error');
        error.innerHTML = showNotice('Publication needs review',invalid?'Enter a positive rate or leave the pair blank.':'Enter a publication reason.','error');
        error.setAttribute('role','status');
        problem.setAttribute('aria-invalid','true');
        problem.setAttribute('aria-describedby','rate-error');
        problem.focus();
        break;
      }
      modal('Publish exchange rates?', 'Future cross-currency reviews will use the new version. Confirmed charges keep the rate version they used.',
        kv([['Reference','XCD'],['USD',val('draft-usd')||'Unavailable'],['EUR',val('draft-eur')||'Unavailable'],['Reason',val('publish-reason')]]),
        'Publish rates', () => {
          publishedRates = {usd:val('draft-usd')||'Unavailable',eur:val('draft-eur')||'Unavailable'};
          rerender();
          feedback('Version 13 published','The simulated publication affects future reviews.');
        });
      break;
    }
    case 'save-location':
      feedback('Location reviewed','The selected preference applies to future synthetic reviews. Facility details and assignments are separate.');
      break;
    case 'save-service': {
      const currency = document.getElementById('original-currency');
      if (currency && !currency.disabled && !currency.value) {
        feedback('Select the original currency','Use the verified source denomination before saving.','error');
        currency.focus();
        break;
      }
      feedback(scenario==='verify'?'Currency verification reviewed':'Service details reviewed','The original amount and denomination stay paired.');
      break;
    }
    case 'review-calculation': {
      syncReview();
      review.message = '';
      const code = review.override || (site.currency || 'XCD');
      if (review.service === 'legacy' && review.pricing === 'catalogue') {
        review.scenario = 'unverified';
        review.quote = null;
      } else {
        const key = (review.pricing==='manual'?'manual':review.service) + ':' + code + ':' + review.quantity;
        const fixture = quoteFixtures[key];
        if (!fixture || (review.pricing==='manual' && (!['45.00','45'].includes(review.manual.trim()) || !review.reason.trim()))) {
          review.scenario = 'initial';
          review.quote = null;
          review.message = 'This prototype has fixed example responses. Try Small Box – SXM in EUR, XCD or USD, or the EUR 45 manual example.';
        } else {
          review.scenario = 'reviewed';
          review.quote = {...fixture,currency:code,quantity:review.quantity};
        }
      }
      rerender('review-status');
      if (review.quote) document.querySelector('[data-action="confirm-charge"]').focus({preventScroll:true});
      break;
    }
    case 'confirm-charge':
      review.quote = preparedQuote();
      if (!review.quote || review.busy) break;
      review.busy = true;
      rerender('review-status');
      setTimeout(() => {
        review.busy = false;
        review.scenario = 'confirmed';
        rerender('review-status');
      },650);
      break;
    case 'retry-charge':
      review.quote = preparedQuote();
      review.scenario = 'retry';
      rerender('review-status');
      break;
    case 'legacy-charge':
      feedback('Charge saved','The charge uses the existing single-currency path.');
      break;
    case 'confirm-draft': {
      if (val('draft-destination')==='usd-conflict') {
        document.getElementById('draft-alert').innerHTML =
          showNotice('Choose a compatible draft','Select Create a new draft to retain the saved currency and tax.','error');
        document.getElementById('draft-destination').focus();
        break;
      }
      const index = document.querySelector('input[name="invoice-group"]:checked')?.value;
      const chosen = index === '1' ? (scenario==='rounding'?'EUR':'USD') : (single?'XCD':'EUR');
      modal('Confirm one ' + chosen + ' draft', 'Only the selected charge group will be created. Any remaining charges stay available.',
        kv([['Drafts in this action','1'],['Saved currency',chosen]]),'Create draft',
        () => location.href=url('grouping',{scenario:'created','created-code':chosen,'draft-kind':scenario,'created-group':index}));
      break;
    }
    case 'pdf': {
      const total = document.querySelector('#saved-invoice .total dd').textContent;
      modal('Invoice document summary','The application PDF uses the saved invoice and settlement amounts.',
        kv([['Invoice','INV-0128'],['Currency',total.split(' ')[0]],['Invoice total',total]]),'',null);
      break;
    }
    case 'record-payment':
      if (val('receipt-amount') !== (single?'36.00':'31.00')) {
        feedback('Use the example receipt amount','This prototype shows the saved response for one receipt covering the outstanding balance.','warning');
        break;
      }
      modal('Record this receipt?','Confirm the received amount in the saved invoice currency.',
        kv([['Currency',single?'XCD':'EUR'],['Amount',val('receipt-amount')],['Reference',val('receipt-reference')]]),
        'Record receipt',() => location.href=url('payment',{scenario:'recorded'}));
      break;
    case 'record-refund':
      modal('Record the completed refund?', 'The ledger entry uses the saved receipt currency.',kv([['Refund',single?'XCD 60.00':'EUR 55.45']]),
        'Record refund',() => location.href=url('refund',{scenario:'recorded'}));
      break;
  }
});
