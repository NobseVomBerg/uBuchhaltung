// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 unsix IT Engineering
// Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
// Die Artikelliste (pages_masterdata.PageArticles): Suche und Filter blenden Zeilen aus.

function filterArticles() {
    const search    = document.getElementById('articleSearch').value.toLowerCase();
    const activeVal = document.getElementById('activeFilter').value;
    const taxVal    = document.getElementById('taxFilter').value;
    const minPrice  = parseFloat(document.getElementById('minPrice').value);
    const maxPrice  = parseFloat(document.getElementById('maxPrice').value);

    document.querySelectorAll('.article-row').forEach(row => {
        const rowActive = row.getAttribute('data-active');
        const rowTax    = row.getAttribute('data-tax');
        const rowPrice  = parseFloat(row.getAttribute('data-price'));
        const rowText   = row.textContent.toLowerCase();

        let show = true;
        if (search    && !rowText.includes(search))  show = false;
        if (activeVal && rowActive !== activeVal)     show = false;
        if (taxVal    && rowTax    !== taxVal)        show = false;
        if (!isNaN(minPrice) && rowPrice < minPrice) show = false;
        if (!isNaN(maxPrice) && rowPrice > maxPrice) show = false;

        row.style.display = show ? '' : 'none';
    });
}
window.addEventListener('pageshow', () => filterArticles());             // nach „Zurück“ stehen Suchtext und Auswahl noch da
