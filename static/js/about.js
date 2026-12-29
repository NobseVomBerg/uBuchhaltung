// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 unsix IT Engineering
// Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
// Spam-Schutz wie auf unsix.de: Die Adresse steht Base64-kodiert im Skript, erst der Browser schreibt den mailto-Link in die Seite (Kodierung:
// btoa(unescape(encodeURIComponent(adresse)))).

(function () {
  var m = decodeURIComponent(escape(atob("b2ZmaWNlQHVuc2l4LmNvbQ==")));
  var a = document.createElement("a");
  a.href = "mailto:" + m;
  a.textContent = m;
  var el = document.getElementById("licenseContact");
  el.textContent = "";
  el.appendChild(a);
}());
