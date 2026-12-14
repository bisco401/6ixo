import { escapeHtml as esc, slugify } from './seo.mjs';

const locations = {
  ghana: 'Ghana', accra: 'Accra', jamaica: 'Jamaica', canada: 'Canada',
  kenya: 'Kenya', 'united-states': 'the United States'
};

export function rentalGuide(key, local, items) {
  if (!['car-rentals', 'short-term-rentals'].includes(key) || !Object.hasOwn(locations, local)) return null;
  const country = local === 'accra' ? 'ghana' : local;
  const matches = items.filter(item => slugify(item.country) === country
    && (local !== 'accra' || slugify(item.city) === 'accra'));
  const label = key === 'car-rentals' ? 'Car rentals' : 'Short-term rentals';
  return { label, place: locations[local], matches, key, local };
}

// Keep the guide useful during gaps in coverage and move matching ads above the advice.
export function renderRentalGuide(html, guide, inventory, worldwide) {
  const { label, place, matches, key, local } = guide;
  const car = key === 'car-rentals';
  const hasQuotes = car && ['ghana', 'accra'].includes(local);
  const title = label + ' in ' + place;
  const action = matches.length ? ['#current-inventory', 'View local listings']
    : hasQuotes ? ['#compare-quotes', 'Compare two quotes'] : ['#local-options', 'Explore the local guide'];
  const status = matches.length ? '' : '<p class="rental-status"><strong>No ' + label.toLowerCase()
    + ' in ' + place + ' are listed here right now.</strong> '
    + (worldwide ? '<a href="/listings/' + key + '/">Browse ' + label.toLowerCase() + ' worldwide</a>' : 'Check back for new listings.') + '</p>';
  const primary = '<a class="button" href="' + action[0] + '">' + action[1] + '</a>';
  html = html.replace(/<p class="rental-status">[\s\S]*?<\/p>/g, '')
    .replace(/(<div class="hero-actions">)<a class="button"[^>]*>[^<]*<\/a>/, status + '$1' + primary);
  if (inventory) html = html.replace(/(<section class="hero">[\s\S]*?<\/section>)\s*/, (_, hero) => hero + inventory + '\n        ');
  if (hasQuotes) return html;

  const localAdvice = {
    accra: 'Staying in Osu or East Legon? Ask for the nearest landmark, check the route to your daily destination and confirm who will let you in after a late flight.',
    ghana: 'For a stay in Accra, Kumasi or Cape Coast, ask whether electricity is prepaid, who pays for top-ups and what cleaning costs are included in the nightly or monthly price.',
    jamaica: car ? 'Picking up in Montego Bay and returning in Kingston? Compare the one-way drop-off fee with the cost of returning to your original pickup point.' : 'For a stay in Kingston or Montego Bay, confirm the parish and exact address. Ask whether the quoted currency is Jamaican or US dollars before comparing totals.',
    canada: car ? 'For a winter trip, ask which tires are fitted and whether they cost extra. For a one-way trip between provinces, check the return fee and kilometre allowance.' : 'For a longer stay in Toronto or Vancouver, ask about building check-in hours, parking fees and whether the monthly rate includes heating and internet.',
    kenya: car ? 'Travelling from Nairobi to a park or reserve? Confirm that the provider allows your route, and ask how mileage and overnight driver charges are calculated.' : 'For stays in Nairobi or Mombasa, ask for the building entrance, a nearby landmark and the contact for late check-in. Confirm whether water and electricity are included.',
    'united-states': car ? 'Ask how the provider bills electronic tolls and whether the service fee applies every day. Compare airport and off-airport pickup totals for the same dates.' : 'Compare the full stay price with local taxes, parking and cleaning included. For a longer stay, ask whether the host charges by calendar month or by a fixed number of nights.'
  };
  const intro = car
    ? 'Compare pickup locations, mileage limits and driver fees for your trip. Ask for the full price for your dates before you reserve a car.'
    : 'Compare furnished apartments, private rooms and holiday homes. Check the total for your dates, including cleaning, utilities and any extra guest charges.';
  const heading = key === 'short-term-rentals' && local === 'accra' ? 'Short stay apartments in Accra' : title;
  const pageTitle = heading + (car ? ' | Pickup &amp; Driver Guide' : ' | Furnished Stays') + ' | 6ixo';
  const description = car
    ? 'Plan a car rental in ' + place + '. Compare self-drive and driver options, pickup fees, daily rates, deposits and mileage limits with the 6ixo guide.'
    : 'Compare short-term rentals in ' + place + '. Check furnished apartments, house rules, guest limits and total stay costs with the 6ixo guide.';
  return html.replace(/<title>[^<]*<\/title>/, '<title>' + pageTitle + '</title>')
    .replace(/((?:name="twitter:title"|property="og:title") content=")[^"]*"/g, '$1' + pageTitle + '"')
    .replace(/((?:name="(?:twitter:)?description"|property="og:description") content=")[^"]*"/g, '$1' + esc(description) + '"')
    .replace(/"description":"[^"]*"/, '"description":' + JSON.stringify(description))
    .replace(/<h1>[^<]*<\/h1>/, '<h1>' + heading + '</h1>')
    .replace(/<p class="hero-lede">[^<]*<\/p>/, '<p class="hero-lede">' + (localAdvice[local] || intro) + '</p>')
    .replace(/<section class="final-cta">[\s\S]*?<\/section>/,
      '<section class="final-cta"><h2>' + title + '</h2><p>Check the details before agreeing to a booking.</p>' + primary + '</section>');
}
