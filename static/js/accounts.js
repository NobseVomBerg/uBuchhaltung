// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 unsix IT Engineering
// Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
// Der Kontenrahmen (pages_masterdata.PageSkr): Ein Klick auf das Auge schaltet ein Konto in den Auswahllisten ein oder aus.

function toggleSkrMenu(id, on) {
    fetch('/masterdata/skr/togglemenu?id=' + id + '&on=' + on, {method: 'POST'})
        .then(r => r.text())
        .then(html => {
            const doc = new DOMParser().parseFromString(html, 'text/html');
            const newLeft = doc.querySelector('.gridLeftCol');
            const curLeft = document.querySelector('.gridLeftCol');
            if (newLeft && curLeft) curLeft.innerHTML = newLeft.innerHTML;
        })
        .catch(() => { window.location.href = '/masterdata/skr'; });
}
