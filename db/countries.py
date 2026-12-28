# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Länder einer Anschrift: Kürzel nach ISO 3166-1 (zwei Buchstaben) und deutscher Name, nach dem Namen geordnet. Dazu ``XK`` für das Kosovo, das ISO
nicht führt; so kürzt es auch die EU ab.

Gespeichert ist überall das Kürzel (``ContactAddresses.Country``, ``Invoices.BuyerCountry``/``SellerCountry``); E-Rechnung und DATEV-Stapel verlangen es.
Ein gespeicherter Wert, der hier fehlt (Import, SQL-Konsole), wird nie umgedeutet: Das Kontaktformular bietet ihn als eigene Auswahl an.
"""

COUNTRIES = {
    'AF': 'Afghanistan', 'EG': 'Ägypten', 'AX': 'Åland', 'AL': 'Albanien', 'DZ': 'Algerien', 'AS': 'Amerikanisch-Samoa', 'VI': 'Amerikanische Jungferninseln',
    'UM': 'Amerikanische Überseeinseln', 'AD': 'Andorra', 'AO': 'Angola', 'AI': 'Anguilla', 'AQ': 'Antarktis', 'AG': 'Antigua und Barbuda',
    'GQ': 'Äquatorialguinea', 'AR': 'Argentinien', 'AM': 'Armenien', 'AW': 'Aruba', 'AZ': 'Aserbaidschan', 'ET': 'Äthiopien', 'AU': 'Australien',
    'BS': 'Bahamas', 'BH': 'Bahrain', 'BD': 'Bangladesch', 'BB': 'Barbados', 'BY': 'Belarus', 'BE': 'Belgien', 'BZ': 'Belize', 'BJ': 'Benin', 'BM': 'Bermuda',
    'BT': 'Bhutan', 'BO': 'Bolivien', 'BQ': 'Bonaire, Sint Eustatius und Saba', 'BA': 'Bosnien und Herzegowina', 'BW': 'Botsuana', 'BV': 'Bouvetinsel',
    'BR': 'Brasilien', 'VG': 'Britische Jungferninseln', 'IO': 'Britisches Territorium im Indischen Ozean', 'BN': 'Brunei', 'BG': 'Bulgarien',
    'BF': 'Burkina Faso', 'BI': 'Burundi', 'CL': 'Chile', 'CN': 'China', 'CK': 'Cookinseln', 'CR': 'Costa Rica', 'CW': 'Curaçao', 'DK': 'Dänemark',
    'DE': 'Deutschland', 'DM': 'Dominica', 'DO': 'Dominikanische Republik', 'DJ': 'Dschibuti', 'EC': 'Ecuador', 'SV': 'El Salvador', 'CI': 'Elfenbeinküste',
    'ER': 'Eritrea', 'EE': 'Estland', 'SZ': 'Eswatini', 'FK': 'Falklandinseln', 'FO': 'Färöer', 'FJ': 'Fidschi', 'FI': 'Finnland', 'FR': 'Frankreich',
    'GF': 'Französisch-Guayana', 'PF': 'Französisch-Polynesien', 'TF': 'Französische Süd- und Antarktisgebiete', 'GA': 'Gabun', 'GM': 'Gambia',
    'GE': 'Georgien', 'GH': 'Ghana', 'GI': 'Gibraltar', 'GD': 'Grenada', 'GR': 'Griechenland', 'GL': 'Grönland', 'GB': 'Großbritannien', 'GP': 'Guadeloupe',
    'GU': 'Guam', 'GT': 'Guatemala', 'GG': 'Guernsey', 'GN': 'Guinea', 'GW': 'Guinea-Bissau', 'GY': 'Guyana', 'HT': 'Haiti', 'HM': 'Heard und McDonaldinseln',
    'HN': 'Honduras', 'HK': 'Hongkong', 'IN': 'Indien', 'ID': 'Indonesien', 'IM': 'Insel Man', 'IQ': 'Irak', 'IR': 'Iran', 'IE': 'Irland', 'IS': 'Island',
    'IL': 'Israel', 'IT': 'Italien', 'JM': 'Jamaika', 'JP': 'Japan', 'YE': 'Jemen', 'JE': 'Jersey', 'JO': 'Jordanien', 'KY': 'Kaimaninseln',
    'KH': 'Kambodscha', 'CM': 'Kamerun', 'CA': 'Kanada', 'CV': 'Kap Verde', 'KZ': 'Kasachstan', 'QA': 'Katar', 'KE': 'Kenia', 'KG': 'Kirgisistan',
    'KI': 'Kiribati', 'CC': 'Kokosinseln', 'CO': 'Kolumbien', 'KM': 'Komoren', 'CD': 'Kongo (Demokratische Republik)', 'CG': 'Kongo (Republik)',
    'XK': 'Kosovo', 'HR': 'Kroatien', 'CU': 'Kuba', 'KW': 'Kuwait', 'LA': 'Laos', 'LS': 'Lesotho', 'LV': 'Lettland', 'LB': 'Libanon', 'LR': 'Liberia',
    'LY': 'Libyen', 'LI': 'Liechtenstein', 'LT': 'Litauen', 'LU': 'Luxemburg', 'MO': 'Macau', 'MG': 'Madagaskar', 'MW': 'Malawi', 'MY': 'Malaysia',
    'MV': 'Malediven', 'ML': 'Mali', 'MT': 'Malta', 'MA': 'Marokko', 'MH': 'Marshallinseln', 'MQ': 'Martinique', 'MR': 'Mauretanien', 'MU': 'Mauritius',
    'YT': 'Mayotte', 'MX': 'Mexiko', 'FM': 'Mikronesien', 'MD': 'Moldau', 'MC': 'Monaco', 'MN': 'Mongolei', 'ME': 'Montenegro', 'MS': 'Montserrat',
    'MZ': 'Mosambik', 'MM': 'Myanmar', 'NA': 'Namibia', 'NR': 'Nauru', 'NP': 'Nepal', 'NC': 'Neukaledonien', 'NZ': 'Neuseeland', 'NI': 'Nicaragua',
    'NL': 'Niederlande', 'NE': 'Niger', 'NG': 'Nigeria', 'NU': 'Niue', 'KP': 'Nordkorea', 'MP': 'Nördliche Marianen', 'MK': 'Nordmazedonien',
    'NF': 'Norfolkinsel', 'NO': 'Norwegen', 'OM': 'Oman', 'AT': 'Österreich', 'TL': 'Osttimor', 'PK': 'Pakistan', 'PS': 'Palästina', 'PW': 'Palau',
    'PA': 'Panama', 'PG': 'Papua-Neuguinea', 'PY': 'Paraguay', 'PE': 'Peru', 'PH': 'Philippinen', 'PN': 'Pitcairninseln', 'PL': 'Polen', 'PT': 'Portugal',
    'PR': 'Puerto Rico', 'RE': 'Réunion', 'RW': 'Ruanda', 'RO': 'Rumänien', 'RU': 'Russland', 'BL': 'Saint-Barthélemy', 'MF': 'Saint-Martin',
    'PM': 'Saint-Pierre und Miquelon', 'SB': 'Salomonen', 'ZM': 'Sambia', 'WS': 'Samoa', 'SM': 'San Marino', 'ST': 'São Tomé und Príncipe',
    'SA': 'Saudi-Arabien', 'SE': 'Schweden', 'CH': 'Schweiz', 'SN': 'Senegal', 'RS': 'Serbien', 'SC': 'Seychellen', 'SL': 'Sierra Leone', 'ZW': 'Simbabwe',
    'SG': 'Singapur', 'SX': 'Sint Maarten', 'SK': 'Slowakei', 'SI': 'Slowenien', 'SO': 'Somalia', 'ES': 'Spanien', 'SJ': 'Spitzbergen und Jan Mayen',
    'LK': 'Sri Lanka', 'SH': 'St. Helena, Ascension und Tristan da Cunha', 'KN': 'St. Kitts und Nevis', 'LC': 'St. Lucia',
    'VC': 'St. Vincent und die Grenadinen', 'ZA': 'Südafrika', 'SD': 'Sudan', 'GS': 'Südgeorgien und die Südlichen Sandwichinseln', 'KR': 'Südkorea',
    'SS': 'Südsudan', 'SR': 'Suriname', 'SY': 'Syrien', 'TJ': 'Tadschikistan', 'TW': 'Taiwan', 'TZ': 'Tansania', 'TH': 'Thailand', 'TG': 'Togo',
    'TK': 'Tokelau', 'TO': 'Tonga', 'TT': 'Trinidad und Tobago', 'TD': 'Tschad', 'CZ': 'Tschechien', 'TN': 'Tunesien', 'TR': 'Türkei', 'TM': 'Turkmenistan',
    'TC': 'Turks- und Caicosinseln', 'TV': 'Tuvalu', 'UG': 'Uganda', 'UA': 'Ukraine', 'HU': 'Ungarn', 'UY': 'Uruguay', 'US': 'USA', 'UZ': 'Usbekistan',
    'VU': 'Vanuatu', 'VA': 'Vatikanstadt', 'VE': 'Venezuela', 'AE': 'Vereinigte Arabische Emirate', 'VN': 'Vietnam', 'WF': 'Wallis und Futuna',
    'CX': 'Weihnachtsinsel', 'EH': 'Westsahara', 'CF': 'Zentralafrikanische Republik', 'CY': 'Zypern',
}
