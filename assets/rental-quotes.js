// Compare quotes locally. A refundable hold affects cash required, not trip cost.
for (const form of document.querySelectorAll('[data-rental-quotes]')) {
    const cedi = new Intl.NumberFormat('en-GH', { style: 'currency', currency: 'GHS' });
    const inputs = [...form.querySelectorAll('input')];
    const result = form.querySelector('output');
    const cents = key => Math.round((form.elements.namedItem(key).valueAsNumber || 0) * 100);
    const display = amount => cedi.format(amount / 100);

    function update() {
        if (inputs.some(input => !input.validity.valid)) {
            result.textContent = 'Enter whole rental days and a daily rate for each quote. Use positive amounts or zero for extras and deposits.';
            return;
        }
        const days = form.elements.namedItem('days').valueAsNumber;
        const totals = ['a', 'b'].map(key => {
            const cost = days * cents(key + '-rate') + cents(key + '-extras');
            const funds = cost + cents(key + '-deposit');
            return { cost, funds };
        });
        const difference = totals[0].cost - totals[1].cost;
        const verdict = difference === 0 ? 'Both quotes cost the same.'
            : 'Quote ' + (difference < 0 ? 'A' : 'B') + ' costs ' + display(Math.abs(difference)) + ' less.';
        result.textContent = totals.map(({cost, funds}, i) =>
            'Quote ' + (i === 0 ? 'A' : 'B') + ' costs ' + display(cost) + ' (' + display(funds) + ' with deposit).'
        ).join(' ') + ' ' + verdict;
    }
    form.addEventListener('input', update);
    form.addEventListener('reset', () => queueMicrotask(update));
    form.addEventListener('submit', event => { event.preventDefault(); update(); });
    update();
}
