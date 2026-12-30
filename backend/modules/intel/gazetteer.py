"""Global geopolitical gazetteer, intelligence agency HQ registry, and Origin-to-Theater NER geolocation."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Literal

from backend.core.geo import haversine_km


@dataclass(frozen=True)
class Place:
    """Geolocated sovereign country, territory, or geopolitical theater."""

    code: str  # ISO-3166-1 alpha-2 (or synthetic region code like REG-SCS)
    iso3: str
    name: str
    lat: float
    lon: float
    kind: Literal["country", "territory", "region"] = "country"
    capital: str = ""
    region: str = ""


@dataclass(frozen=True)
class AgencyHQ:
    """Issuing government, defense, intelligence, or intergovernmental headquarters."""

    id: str
    name: str
    country_code: str
    country_name: str
    city: str
    lat: float
    lon: float
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class TargetResolution:
    """Resolved target theater/country relative to an intelligence release's origin."""

    target_name: str
    target_country: str  # ISO-2 code or region code (or "GLOBAL")
    target_lat: float
    target_lon: float
    target_scope: Literal["theater", "country", "domestic", "global"]
    distance_km: float
    has_origin_arc: bool
    matched_entities: tuple[str, ...] = ()


# ---------------------------------------------------------------------------
# Comprehensive Sovereign Countries & Key Territories Gazetteer (~205 entries)
# Format: (iso2, iso3, canonical_name, lat, lon, capital, region, kind)
# Coordinates represent geographic/geopolitical centroids (capitals for microstates).
# ---------------------------------------------------------------------------
_COUNTRY_ROWS: tuple[tuple[str, str, str, float, float, str, str, str], ...] = (
    ("AF", "AFG", "Afghanistan", 34.5553, 69.2075, "Kabul", "South Asia", "country"),
    ("AL", "ALB", "Albania", 41.3275, 19.8187, "Tirana", "Europe", "country"),
    ("DZ", "DZA", "Algeria", 36.7538, 3.0588, "Algiers", "North Africa", "country"),
    ("AD", "AND", "Andorra", 42.5063, 1.5218, "Andorra la Vella", "Europe", "country"),
    ("AO", "AGO", "Angola", -8.8390, 13.2894, "Luanda", "Sub-Saharan Africa", "country"),
    ("AG", "ATG", "Antigua and Barbuda", 17.1274, -61.8468, "Saint John's", "Caribbean", "country"),
    ("AR", "ARG", "Argentina", -34.6037, -58.3816, "Buenos Aires", "South America", "country"),
    ("AM", "ARM", "Armenia", 40.1792, 44.4991, "Yerevan", "Caucasus", "country"),
    ("AU", "AUS", "Australia", -35.2809, 149.1300, "Canberra", "Oceania", "country"),
    ("AT", "AUT", "Austria", 48.2082, 16.3738, "Vienna", "Europe", "country"),
    ("AZ", "AZE", "Azerbaijan", 40.4093, 49.8671, "Baku", "Caucasus", "country"),
    ("BS", "BHS", "Bahamas", 25.0443, -77.3504, "Nassau", "Caribbean", "country"),
    ("BH", "BHR", "Bahrain", 26.2285, 50.5860, "Manama", "Middle East", "country"),
    ("BD", "BGD", "Bangladesh", 23.8103, 90.4125, "Dhaka", "South Asia", "country"),
    ("BB", "BRB", "Barbados", 13.1132, -59.5988, "Bridgetown", "Caribbean", "country"),
    ("BY", "BLR", "Belarus", 53.9006, 27.5590, "Minsk", "Eastern Europe", "country"),
    ("BE", "BEL", "Belgium", 50.8503, 4.3517, "Brussels", "Europe", "country"),
    ("BZ", "BLZ", "Belize", 17.2510, -88.7590, "Belmopan", "Central America", "country"),
    ("BJ", "BEN", "Benin", 6.4969, 2.6289, "Porto-Novo", "West Africa", "country"),
    ("BT", "BTN", "Bhutan", 27.4728, 89.6393, "Thimphu", "South Asia", "country"),
    ("BO", "BOL", "Bolivia", -16.4897, -68.1193, "La Paz", "South America", "country"),
    ("BA", "BIH", "Bosnia and Herzegovina", 43.8563, 18.4131, "Sarajevo", "Balkans", "country"),
    ("BW", "BWA", "Botswana", -24.6282, 25.9231, "Gaborone", "Southern Africa", "country"),
    ("BR", "BRA", "Brazil", -15.7975, -47.8919, "Brasilia", "South America", "country"),
    ("BN", "BRN", "Brunei", 4.9031, 114.9398, "Bandar Seri Begawan", "Southeast Asia", "country"),
    ("BG", "BGR", "Bulgaria", 42.6977, 23.3219, "Sofia", "Eastern Europe", "country"),
    ("BF", "BFA", "Burkina Faso", 12.3714, -1.5197, "Ouagadougou", "Sahel", "country"),
    ("BI", "BDI", "Burundi", -3.4264, 29.9306, "Gitega", "East Africa", "country"),
    ("CV", "CPV", "Cabo Verde", 14.9330, -23.5133, "Praia", "West Africa", "country"),
    ("KH", "KHM", "Cambodia", 11.5564, 104.9282, "Phnom Penh", "Southeast Asia", "country"),
    ("CM", "CMR", "Cameroon", 3.8480, 11.5021, "Yaounde", "Central Africa", "country"),
    ("CA", "CAN", "Canada", 45.4215, -75.6972, "Ottawa", "North America", "country"),
    ("CF", "CAF", "Central African Republic", 4.3947, 18.5582, "Bangui", "Central Africa", "country"),
    ("TD", "TCD", "Chad", 12.1348, 15.0557, "N'Djamena", "Sahel", "country"),
    ("CL", "CHL", "Chile", -33.4489, -70.6693, "Santiago", "South America", "country"),
    ("CN", "CHN", "China", 39.9042, 116.4074, "Beijing", "East Asia", "country"),
    ("CO", "COL", "Colombia", 4.7110, -74.0721, "Bogota", "South America", "country"),
    ("KM", "COM", "Comoros", -11.7172, 43.2473, "Moroni", "East Africa", "country"),
    ("CG", "COG", "Republic of the Congo", -4.2634, 15.2429, "Brazzaville", "Central Africa", "country"),
    ("CD", "COD", "Democratic Republic of the Congo", -4.4419, 15.2663, "Kinshasa", "Central Africa", "country"),
    ("CR", "CRI", "Costa Rica", 9.9281, -84.0907, "San Jose", "Central America", "country"),
    ("CI", "CIV", "Cote d'Ivoire", 6.8276, -5.2893, "Yamoussoukro", "West Africa", "country"),
    ("HR", "HRV", "Croatia", 45.8150, 15.9819, "Zagreb", "Europe", "country"),
    ("CU", "CUB", "Cuba", 23.1136, -82.3666, "Havana", "Caribbean", "country"),
    ("CY", "CYP", "Cyprus", 35.1856, 33.3823, "Nicosia", "Mediterranean", "country"),
    ("CZ", "CZE", "Czech Republic", 50.0755, 14.4378, "Prague", "Europe", "country"),
    ("DK", "DNK", "Denmark", 55.6761, 12.5683, "Copenhagen", "Europe", "country"),
    ("DJ", "DJI", "Djibouti", 11.5721, 43.1456, "Djibouti", "Horn of Africa", "country"),
    ("DM", "DMA", "Dominica", 15.3017, -61.3881, "Roseau", "Caribbean", "country"),
    ("DO", "DOM", "Dominican Republic", 18.4861, -69.9312, "Santo Domingo", "Caribbean", "country"),
    ("EC", "ECU", "Ecuador", -0.1807, -78.4678, "Quito", "South America", "country"),
    ("EG", "EGY", "Egypt", 30.0444, 31.2357, "Cairo", "Middle East", "country"),
    ("SV", "SLV", "El Salvador", 13.6929, -89.2182, "San Salvador", "Central America", "country"),
    ("GQ", "GNQ", "Equatorial Guinea", 3.7504, 8.7371, "Malabo", "Central Africa", "country"),
    ("ER", "ERI", "Eritrea", 15.3229, 38.9251, "Asmara", "Horn of Africa", "country"),
    ("EE", "EST", "Estonia", 59.4370, 24.7536, "Tallinn", "Baltics", "country"),
    ("SZ", "SWZ", "Eswatini", -26.3054, 31.1367, "Mbabane", "Southern Africa", "country"),
    ("ET", "ETH", "Ethiopia", 9.0320, 38.7469, "Addis Ababa", "Horn of Africa", "country"),
    ("FJ", "FJI", "Fiji", -18.1416, 178.4419, "Suva", "Oceania", "country"),
    ("FI", "FIN", "Finland", 60.1699, 24.9384, "Helsinki", "Europe", "country"),
    ("FR", "FRA", "France", 48.8566, 2.3522, "Paris", "Europe", "country"),
    ("GA", "GAB", "Gabon", 0.4162, 9.4673, "Libreville", "Central Africa", "country"),
    ("GM", "GMB", "Gambia", 13.4549, -16.5790, "Banjul", "West Africa", "country"),
    ("GE", "GEO", "Georgia", 41.7151, 44.8271, "Tbilisi", "Caucasus", "country"),
    ("DE", "DEU", "Germany", 52.5200, 13.4050, "Berlin", "Europe", "country"),
    ("GH", "GHA", "Ghana", 5.6037, -0.1870, "Accra", "West Africa", "country"),
    ("GR", "GRC", "Greece", 37.9838, 23.7275, "Athens", "Europe", "country"),
    ("GD", "GRD", "Grenada", 12.0561, -61.7488, "Saint George's", "Caribbean", "country"),
    ("GT", "GTM", "Guatemala", 14.6349, -90.5069, "Guatemala City", "Central America", "country"),
    ("GN", "GIN", "Guinea", 9.6412, -13.5784, "Conakry", "West Africa", "country"),
    ("GW", "GNB", "Guinea-Bissau", 11.8636, -15.5977, "Bissau", "West Africa", "country"),
    ("GY", "GUY", "Guyana", 6.8013, -58.1551, "Georgetown", "South America", "country"),
    ("HT", "HTI", "Haiti", 18.5944, -72.3074, "Port-au-Prince", "Caribbean", "country"),
    ("HN", "HND", "Honduras", 14.0723, -87.1921, "Tegucigalpa", "Central America", "country"),
    ("HU", "HUN", "Hungary", 47.4979, 19.0402, "Budapest", "Europe", "country"),
    ("IS", "ISL", "Iceland", 64.1466, -21.9426, "Reykjavik", "Europe", "country"),
    ("IN", "IND", "India", 28.6139, 77.2090, "New Delhi", "South Asia", "country"),
    ("ID", "IDN", "Indonesia", -6.2088, 106.8456, "Jakarta", "Southeast Asia", "country"),
    ("IR", "IRN", "Iran", 35.6892, 51.3890, "Tehran", "Middle East", "country"),
    ("IQ", "IRQ", "Iraq", 33.3152, 44.3661, "Baghdad", "Middle East", "country"),
    ("IE", "IRL", "Ireland", 53.3498, -6.2603, "Dublin", "Europe", "country"),
    ("IL", "ISR", "Israel", 31.7683, 35.2137, "Jerusalem", "Middle East", "country"),
    ("IT", "ITA", "Italy", 41.9028, 12.4964, "Rome", "Europe", "country"),
    ("JM", "JAM", "Jamaica", 17.9712, -76.7936, "Kingston", "Caribbean", "country"),
    ("JP", "JPN", "Japan", 35.6762, 139.6503, "Tokyo", "East Asia", "country"),
    ("JO", "JOR", "Jordan", 31.9454, 35.9284, "Amman", "Middle East", "country"),
    ("KZ", "KAZ", "Kazakhstan", 51.1694, 71.4491, "Astana", "Central Asia", "country"),
    ("KE", "KEN", "Kenya", -1.2921, 36.8219, "Nairobi", "East Africa", "country"),
    ("KI", "KIR", "Kiribati", 1.3382, 173.0176, "Tarawa", "Oceania", "country"),
    ("KP", "PRK", "North Korea", 39.0392, 125.7625, "Pyongyang", "East Asia", "country"),
    ("KR", "KOR", "South Korea", 37.5665, 126.9780, "Seoul", "East Asia", "country"),
    ("KW", "KWT", "Kuwait", 29.3759, 47.9774, "Kuwait City", "Middle East", "country"),
    ("KG", "KGZ", "Kyrgyzstan", 42.8746, 74.5698, "Bishkek", "Central Asia", "country"),
    ("LA", "LAO", "Laos", 17.9757, 102.6331, "Vientiane", "Southeast Asia", "country"),
    ("LV", "LVA", "Latvia", 56.9496, 24.1052, "Riga", "Baltics", "country"),
    ("LB", "LBN", "Lebanon", 33.8938, 35.5018, "Beirut", "Middle East", "country"),
    ("LS", "LSO", "Lesotho", -29.3167, 27.4833, "Maseru", "Southern Africa", "country"),
    ("LR", "LBR", "Liberia", 6.3156, -10.8074, "Monrovia", "West Africa", "country"),
    ("LY", "LBY", "Libya", 32.8872, 13.1913, "Tripoli", "North Africa", "country"),
    ("LI", "LIE", "Liechtenstein", 47.1410, 9.5209, "Vaduz", "Europe", "country"),
    ("LT", "LTU", "Lithuania", 54.6872, 25.2797, "Vilnius", "Baltics", "country"),
    ("LU", "LUX", "Luxembourg", 49.6116, 6.1319, "Luxembourg", "Europe", "country"),
    ("MG", "MDG", "Madagascar", -18.8792, 47.5079, "Antananarivo", "East Africa", "country"),
    ("MW", "MWI", "Malawi", -13.9626, 33.7741, "Lilongwe", "Southern Africa", "country"),
    ("MY", "MYS", "Malaysia", 3.1390, 101.6869, "Kuala Lumpur", "Southeast Asia", "country"),
    ("MV", "MDV", "Maldives", 4.1755, 73.5093, "Male", "South Asia", "country"),
    ("ML", "MLI", "Mali", 12.6392, -8.0029, "Bamako", "Sahel", "country"),
    ("MT", "MLT", "Malta", 35.8989, 14.5146, "Valletta", "Mediterranean", "country"),
    ("MH", "MHL", "Marshall Islands", 7.0897, 171.3803, "Majuro", "Oceania", "country"),
    ("MR", "MRT", "Mauritania", 18.0735, -15.9582, "Nouakchott", "Sahel", "country"),
    ("MU", "MUS", "Mauritius", -20.1609, 57.5012, "Port Louis", "East Africa", "country"),
    ("MX", "MEX", "Mexico", 19.4326, -99.1332, "Mexico City", "North America", "country"),
    ("FM", "FSM", "Micronesia", 6.9248, 158.1610, "Palikir", "Oceania", "country"),
    ("MD", "MDA", "Moldova", 47.0105, 28.8638, "Chisinau", "Eastern Europe", "country"),
    ("MC", "MCO", "Monaco", 43.7384, 7.4246, "Monaco", "Europe", "country"),
    ("MN", "MNG", "Mongolia", 47.8864, 106.9057, "Ulaanbaatar", "East Asia", "country"),
    ("ME", "MNE", "Montenegro", 42.4304, 19.2594, "Podgorica", "Balkans", "country"),
    ("MA", "MAR", "Morocco", 34.0209, -6.8416, "Rabat", "North Africa", "country"),
    ("MZ", "MOZ", "Mozambique", -25.9692, 32.5732, "Maputo", "Southern Africa", "country"),
    ("MM", "MMR", "Myanmar", 19.7633, 96.0785, "Naypyidaw", "Southeast Asia", "country"),
    ("NA", "NAM", "Namibia", -22.5609, 17.0658, "Windhoek", "Southern Africa", "country"),
    ("NR", "NRU", "Nauru", -0.5477, 166.9209, "Yaren", "Oceania", "country"),
    ("NP", "NPL", "Nepal", 27.7172, 85.3240, "Kathmandu", "South Asia", "country"),
    ("NL", "NLD", "Netherlands", 52.3676, 4.9041, "Amsterdam", "Europe", "country"),
    ("NZ", "NZL", "New Zealand", -41.2865, 174.7762, "Wellington", "Oceania", "country"),
    ("NI", "NIC", "Nicaragua", 12.1150, -86.2362, "Managua", "Central America", "country"),
    ("NE", "NER", "Niger", 13.5116, 2.1254, "Niamey", "Sahel", "country"),
    ("NG", "NGA", "Nigeria", 9.0765, 7.3986, "Abuja", "West Africa", "country"),
    ("MK", "MKD", "North Macedonia", 41.9981, 21.4254, "Skopje", "Balkans", "country"),
    ("NO", "NOR", "Norway", 59.9139, 10.7522, "Oslo", "Europe", "country"),
    ("OM", "OMN", "Oman", 23.5880, 58.3829, "Muscat", "Middle East", "country"),
    ("PK", "PAK", "Pakistan", 33.6844, 73.0479, "Islamabad", "South Asia", "country"),
    ("PW", "PLW", "Palau", 7.5006, 134.6242, "Ngerulmud", "Oceania", "country"),
    ("PA", "PAN", "Panama", 8.9824, -79.5199, "Panama City", "Central America", "country"),
    ("PG", "PNG", "Papua New Guinea", -9.4438, 147.1803, "Port Moresby", "Oceania", "country"),
    ("PY", "PRY", "Paraguay", -25.2637, -57.5759, "Asuncion", "South America", "country"),
    ("PE", "PER", "Peru", -12.0464, -77.0428, "Lima", "South America", "country"),
    ("PH", "PHL", "Philippines", 14.5995, 120.9842, "Manila", "Southeast Asia", "country"),
    ("PL", "POL", "Poland", 52.2297, 21.0122, "Warsaw", "Eastern Europe", "country"),
    ("PT", "PRT", "Portugal", 38.7223, -9.1393, "Lisbon", "Europe", "country"),
    ("QA", "QAT", "Qatar", 25.2854, 51.5310, "Doha", "Middle East", "country"),
    ("RO", "ROU", "Romania", 44.4268, 26.1025, "Bucharest", "Eastern Europe", "country"),
    ("RU", "RUS", "Russia", 55.7558, 37.6173, "Moscow", "Eastern Europe", "country"),
    ("RW", "RWA", "Rwanda", -1.9441, 30.0619, "Kigali", "East Africa", "country"),
    ("KN", "KNA", "Saint Kitts and Nevis", 17.3026, -62.7177, "Basseterre", "Caribbean", "country"),
    ("LC", "LCA", "Saint Lucia", 14.0101, -60.9875, "Castries", "Caribbean", "country"),
    ("VC", "VCT", "Saint Vincent and the Grenadines", 13.1587, -61.2248, "Kingstown", "Caribbean", "country"),
    ("WS", "WSM", "Samoa", -13.8507, -171.7514, "Apia", "Oceania", "country"),
    ("SM", "SMR", "San Marino", 43.9356, 12.4473, "San Marino", "Europe", "country"),
    ("ST", "STP", "Sao Tome and Principe", 0.3365, 6.7273, "Sao Tome", "Central Africa", "country"),
    ("SA", "SAU", "Saudi Arabia", 24.7136, 46.6753, "Riyadh", "Middle East", "country"),
    ("SN", "SEN", "Senegal", 14.7167, -17.4677, "Dakar", "West Africa", "country"),
    ("RS", "SRB", "Serbia", 44.7866, 20.4489, "Belgrade", "Balkans", "country"),
    ("SC", "SYC", "Seychelles", -4.6191, 55.4513, "Victoria", "East Africa", "country"),
    ("SL", "SLE", "Sierra Leone", 8.4657, -13.2317, "Freetown", "West Africa", "country"),
    ("SG", "SGP", "Singapore", 1.3521, 103.8198, "Singapore", "Southeast Asia", "country"),
    ("SK", "SVK", "Slovakia", 48.1486, 17.1077, "Bratislava", "Europe", "country"),
    ("SI", "SVN", "Slovenia", 46.0569, 14.5058, "Ljubljana", "Europe", "country"),
    ("SB", "SLB", "Solomon Islands", -9.4456, 159.9729, "Honiara", "Oceania", "country"),
    ("SO", "SOM", "Somalia", 2.0469, 45.3182, "Mogadishu", "Horn of Africa", "country"),
    ("ZA", "ZAF", "South Africa", -25.7479, 28.2293, "Pretoria", "Southern Africa", "country"),
    ("SS", "SSD", "South Sudan", 4.8594, 31.5713, "Juba", "East Africa", "country"),
    ("ES", "ESP", "Spain", 40.4168, -3.7038, "Madrid", "Europe", "country"),
    ("LK", "LKA", "Sri Lanka", 6.9271, 79.8612, "Colombo", "South Asia", "country"),
    ("SD", "SDN", "Sudan", 15.5007, 32.5599, "Khartoum", "North Africa", "country"),
    ("SR", "SUR", "Suriname", 5.8520, -55.2038, "Paramaribo", "South America", "country"),
    ("SE", "SWE", "Sweden", 59.3293, 18.0686, "Stockholm", "Europe", "country"),
    ("CH", "CHE", "Switzerland", 46.9480, 7.4474, "Bern", "Europe", "country"),
    ("SY", "SYR", "Syria", 33.5138, 36.2765, "Damascus", "Middle East", "country"),
    ("TJ", "TJK", "Tajikistan", 38.5598, 68.7870, "Dushanbe", "Central Asia", "country"),
    ("TZ", "TZA", "Tanzania", -6.1630, 35.7516, "Dodoma", "East Africa", "country"),
    ("TH", "THA", "Thailand", 13.7563, 100.5018, "Bangkok", "Southeast Asia", "country"),
    ("TL", "TLS", "Timor-Leste", -8.5569, 125.5603, "Dili", "Southeast Asia", "country"),
    ("TG", "TGO", "Togo", 6.1375, 1.2123, "Lome", "West Africa", "country"),
    ("TO", "TON", "Tonga", -21.1393, -175.2049, "Nuku'alofa", "Oceania", "country"),
    ("TT", "TTO", "Trinidad and Tobago", 10.6549, -61.5019, "Port of Spain", "Caribbean", "country"),
    ("TN", "TUN", "Tunisia", 36.8065, 10.1815, "Tunis", "North Africa", "country"),
    ("TR", "TUR", "Turkey", 39.9334, 32.8597, "Ankara", "Middle East", "country"),
    ("TM", "TKM", "Turkmenistan", 37.9601, 58.3261, "Ashgabat", "Central Asia", "country"),
    ("TV", "TUV", "Tuvalu", -8.5211, 179.1962, "Funafuti", "Oceania", "country"),
    ("UG", "UGA", "Uganda", 0.3476, 32.5825, "Kampala", "East Africa", "country"),
    ("UA", "UKR", "Ukraine", 50.4501, 30.5234, "Kyiv", "Eastern Europe", "country"),
    ("AE", "ARE", "United Arab Emirates", 24.4539, 54.3773, "Abu Dhabi", "Middle East", "country"),
    ("GB", "GBR", "United Kingdom", 51.5074, -0.1278, "London", "Europe", "country"),
    ("US", "USA", "United States", 38.9072, -77.0369, "Washington, DC", "North America", "country"),
    ("UY", "URY", "Uruguay", -34.9011, -56.1645, "Montevideo", "South America", "country"),
    ("UZ", "UZB", "Uzbekistan", 41.2995, 69.2401, "Tashkent", "Central Asia", "country"),
    ("VU", "VUT", "Vanuatu", -17.7333, 168.3273, "Port Vila", "Oceania", "country"),
    ("VA", "VAT", "Vatican City", 41.9029, 12.4534, "Vatican City", "Europe", "country"),
    ("VE", "VEN", "Venezuela", 10.4806, -66.9036, "Caracas", "South America", "country"),
    ("VN", "VNM", "Vietnam", 21.0285, 105.8542, "Hanoi", "Southeast Asia", "country"),
    ("YE", "YEM", "Yemen", 15.3694, 44.1910, "Sanaa", "Middle East", "country"),
    ("ZM", "ZMB", "Zambia", -15.3875, 28.3228, "Lusaka", "Southern Africa", "country"),
    ("ZW", "ZWE", "Zimbabwe", -17.8252, 31.0335, "Harare", "Southern Africa", "country"),
    # Geopolitically significant territories & observer entities
    ("TW", "TWN", "Taiwan", 25.0330, 121.5654, "Taipei", "East Asia", "territory"),
    ("PS", "PSE", "Palestine", 31.5017, 34.4668, "Gaza / Ramallah", "Middle East", "territory"),
    ("XK", "XKX", "Kosovo", 42.6629, 21.1655, "Pristina", "Balkans", "territory"),
    ("HK", "HKG", "Hong Kong", 22.3193, 114.1694, "Hong Kong", "East Asia", "territory"),
    ("MO", "MAC", "Macau", 22.1987, 113.5439, "Macau", "East Asia", "territory"),
    ("EH", "ESH", "Western Sahara", 27.1536, -13.2033, "Laayoune", "North Africa", "territory"),
    ("GL", "GRL", "Greenland", 64.1814, -51.6941, "Nuuk", "Arctic", "territory"),
    ("PR", "PRI", "Puerto Rico", 18.4655, -66.1057, "San Juan", "Caribbean", "territory"),
    ("BM", "BMU", "Bermuda", 32.2949, -64.7814, "Hamilton", "North America", "territory"),
    ("KY", "CYM", "Cayman Islands", 19.3133, -81.2546, "George Town", "Caribbean", "territory"),
    ("AW", "ABW", "Aruba", 12.5211, -69.9683, "Oranjestad", "Caribbean", "territory"),
    ("CW", "CUW", "Curacao", 12.1696, -68.9900, "Willemstad", "Caribbean", "territory"),
    ("GI", "GIB", "Gibraltar", 36.1408, -5.3536, "Gibraltar", "Europe", "territory"),
    ("FK", "FLK", "Falkland Islands", -51.6977, -57.8517, "Stanley", "South America", "territory"),
    ("NC", "NCL", "New Caledonia", -22.2758, 166.4580, "Noumea", "Oceania", "territory"),
    ("PF", "PYF", "French Polynesia", -17.5516, -149.5585, "Papeete", "Oceania", "territory"),
    ("GU", "GUM", "Guam", 13.4443, 144.7937, "Hagatna", "Oceania", "territory"),
    ("TC", "TCA", "Turks and Caicos Islands", 21.6940, -71.7979, "Cockburn Town", "Caribbean", "territory"),
    ("VG", "VGB", "British Virgin Islands", 18.4207, -64.6400, "Road Town", "Caribbean", "territory"),
    ("SX", "SXM", "Sint Maarten", 18.0425, -63.0548, "Philipsburg", "Caribbean", "territory"),
    ("MS", "MSR", "Montserrat", 16.7425, -62.1874, "Brades", "Caribbean", "territory"),
    ("AI", "AIA", "Anguilla", 18.2206, -63.0686, "The Valley", "Caribbean", "territory"),
    ("FO", "FRO", "Faroe Islands", 62.0079, -6.7910, "Torshavn", "Europe", "territory"),
    ("GP", "GLP", "Guadeloupe", 16.2650, -61.5510, "Basse-Terre", "Caribbean", "territory"),
    ("MQ", "MTQ", "Martinique", 14.6415, -61.0242, "Fort-de-France", "Caribbean", "territory"),
    ("GF", "GUF", "French Guiana", 4.9224, -52.3135, "Cayenne", "South America", "territory"),
    ("RE", "REU", "Reunion", -21.1151, 55.5364, "Saint-Denis", "East Africa", "territory"),
    ("YT", "MYT", "Mayotte", -12.8275, 45.1662, "Mamoudzou", "East Africa", "territory"),
    ("CK", "COK", "Cook Islands", -21.2367, -159.7777, "Avarua", "Oceania", "territory"),
    ("NU", "NIU", "Niue", -19.0544, -169.8672, "Alofi", "Oceania", "territory"),
    ("BL", "BLM", "Saint Barthelemy", 17.9000, -62.8333, "Gustavia", "Caribbean", "territory"),
    ("BQ", "BES", "Bonaire, Sint Eustatius and Saba", 17.5600, -63.1000, "Kralendijk", "Caribbean", "territory"),
    ("MF", "MAF", "Saint Martin", 18.0708, -63.0501, "Marigot", "Caribbean", "territory"),
    ("AQ", "ATA", "Antarctica", -77.8419, 166.6863, "McMurdo", "Antarctica", "territory"),
)

COUNTRIES: dict[str, Place] = {
    row[0]: Place(
        code=row[0],
        iso3=row[1],
        name=row[2],
        lat=row[3],
        lon=row[4],
        kind=row[7],  # type: ignore[arg-type]
        capital=row[5],
        region=row[6],
    )
    for row in _COUNTRY_ROWS
}

# ---------------------------------------------------------------------------
# Major Strategic Geopolitical Regions & Maritime Theaters
# ---------------------------------------------------------------------------
_REGION_ROWS: tuple[tuple[str, str, float, float, tuple[str, ...]], ...] = (
    ("REG-ME", "Middle East", 29.5, 43.0, ("Middle East", "Near East", "CENTCOM")),
    ("REG-LEV", "Levant", 33.5, 36.0, ("Levant",)),
    ("REG-GAZA", "Gaza Strip", 31.42, 34.38, ("Gaza", "Gaza Strip", "Rafah", "Khan Younis")),
    ("REG-WB", "West Bank", 31.95, 35.25, ("West Bank", "Ramallah")),
    ("REG-PG", "Persian Gulf", 26.8, 51.5, ("Persian Gulf", "Arabian Gulf", "Strait of Hormuz", "Hormuz")),
    ("REG-RS", "Red Sea", 19.5, 39.5, ("Red Sea", "Bab el-Mandeb", "Bab al-Mandab", "Gulf of Aden")),
    ("REG-IP", "Indo-Pacific", 14.0, 128.0, ("Indo-Pacific", "INDOPACOM", "Asia-Pacific", "Western Pacific")),
    ("REG-SCS", "South China Sea", 12.5, 114.5, ("South China Sea", "Spratly Islands", "Scarborough Shoal", "Paracel Islands")),
    ("REG-ECS", "East China Sea", 28.5, 125.5, ("East China Sea", "Senkaku")),
    ("REG-TWS", "Taiwan Strait", 24.5, 119.8, ("Taiwan Strait",)),
    ("REG-KP", "Korean Peninsula", 38.0, 127.2, ("Korean Peninsula", "DMZ")),
    ("REG-BS", "Black Sea", 43.4, 34.2, ("Black Sea", "Crimea", "Crimean", "Sevastopol", "Kerch Strait")),
    ("REG-DON", "Eastern Ukraine / Donbas", 48.2, 37.8, ("Donbas", "Donetsk", "Luhansk", "Zaporizhzhia", "Kherson")),
    ("REG-BALT", "Baltic Sea", 57.5, 19.8, ("Baltic Sea", "Baltic States", "Baltics", "Kaliningrad")),
    ("REG-EEU", "Eastern Europe", 50.5, 25.0, ("Eastern Europe", "NATO Eastern Flank")),
    ("REG-EU", "European Union", 50.85, 4.35, ("European Union", "Europe", "EUCOM")),
    ("REG-BALK", "Western Balkans", 43.2, 20.0, ("Western Balkans", "Balkans")),
    ("REG-CAUC", "South Caucasus", 41.2, 45.2, ("South Caucasus", "Nagorno-Karabakh", "Caucasus")),
    ("REG-SAH", "Sahel", 15.0, 1.5, ("Sahel", "Lake Chad")),
    ("REG-HOA", "Horn of Africa", 8.5, 44.5, ("Horn of Africa", "Somaliland", "Gulf of Aden")),
    ("REG-AFR", "Africa", 2.0, 20.0, ("Sub-Saharan Africa", "West Africa", "East Africa", "Central Africa", "AFRICOM", "Africa")),
    ("REG-ARC", "Arctic", 75.0, 15.0, ("Arctic", "High North", "Svalbard", "Barents Sea")),
    ("REG-CAR", "Caribbean", 18.0, -74.0, ("Caribbean", "SOUTHCOM")),
    ("REG-LATAM", "Latin America", -10.0, -65.0, ("Latin America", "South America", "Central America")),
    ("REG-SAS", "South Asia", 25.0, 77.0, ("South Asia", "Kashmir", "Indian Ocean")),
    ("REG-SEA", "Southeast Asia", 10.0, 106.0, ("Southeast Asia", "ASEAN", "Strait of Malacca")),
    ("REG-CAS", "Central Asia", 44.0, 66.0, ("Central Asia",)),
    ("REG-MED", "Eastern Mediterranean", 35.0, 28.0, ("Eastern Mediterranean", "Mediterranean Sea", "Mediterranean")),
)

REGIONS: dict[str, Place] = {
    row[0]: Place(
        code=row[0],
        iso3=row[0],
        name=row[1],
        lat=row[2],
        lon=row[3],
        kind="region",
        region=row[1],
    )
    for row in _REGION_ROWS
}

# ---------------------------------------------------------------------------
# Major Defense, Intelligence, Diplomatic & Intergovernmental Agency HQs
# ---------------------------------------------------------------------------
AGENCY_HQS: dict[str, AgencyHQ] = {
    "us_dod": AgencyHQ(
        id="us_dod",
        name="U.S. Department of Defense (Pentagon)",
        country_code="US",
        country_name="United States",
        city="Arlington, VA",
        lat=38.8719,
        lon=-77.0563,
        aliases=(
            "defense-department",
            "department of defense",
            "department of war",
            "u.s. dept. of war",
            "pentagon",
            "defense logistics agency",
            "defense intelligence agency",
            "department of the army",
            "department of the navy",
            "department of the air force",
            "army department",
            "navy department",
            "air force department",
            "defense acquisition regulations system",
            "defense security cooperation agency",
        ),
    ),
    "us_state": AgencyHQ(
        id="us_state",
        name="U.S. Department of State",
        country_code="US",
        country_name="United States",
        city="Washington, DC",
        lat=38.8949,
        lon=-77.0478,
        aliases=(
            "state-department",
            "department of state",
            "u.s. state department",
            "bureau of consular affairs",
        ),
    ),
    "us_ofac": AgencyHQ(
        id="us_ofac",
        name="U.S. Treasury OFAC",
        country_code="US",
        country_name="United States",
        city="Washington, DC",
        lat=38.8979,
        lon=-77.0337,
        aliases=(
            "foreign-assets-control-office",
            "office of foreign assets control",
            "ofac",
            "treasury-department",
            "department of the treasury",
            "financial crimes enforcement network",
            "fincen",
        ),
    ),
    "us_bis": AgencyHQ(
        id="us_bis",
        name="U.S. Commerce BIS (Export Controls)",
        country_code="US",
        country_name="United States",
        city="Washington, DC",
        lat=38.8936,
        lon=-77.0329,
        aliases=(
            "industry-and-security-bureau",
            "bureau of industry and security",
            "international trade administration",
        ),
    ),
    "us_cisa": AgencyHQ(
        id="us_cisa",
        name="U.S. CISA (Cybersecurity & Infrastructure Security Agency)",
        country_code="US",
        country_name="United States",
        city="Arlington, VA",
        lat=38.8816,
        lon=-77.1095,
        aliases=(
            "cybersecurity-and-infrastructure-security-agency",
            "cisa",
            "cybersecurity and infrastructure security agency",
        ),
    ),
    "us_dhs": AgencyHQ(
        id="us_dhs",
        name="U.S. Department of Homeland Security",
        country_code="US",
        country_name="United States",
        city="Washington, DC",
        lat=38.8557,
        lon=-76.9953,
        aliases=(
            "homeland-security-department",
            "department of homeland security",
            "u.s. customs and border protection",
            "coast guard",
        ),
    ),
    "us_odni": AgencyHQ(
        id="us_odni",
        name="Office of the Director of National Intelligence (ODNI)",
        country_code="US",
        country_name="United States",
        city="McLean, VA",
        lat=38.9288,
        lon=-77.2131,
        aliases=(
            "national-intelligence-office-of-the-director",
            "office of the director of national intelligence",
            "odni",
            "national intelligence",
        ),
    ),
    "us_cia": AgencyHQ(
        id="us_cia",
        name="Central Intelligence Agency (CIA)",
        country_code="US",
        country_name="United States",
        city="Langley, VA",
        lat=38.9517,
        lon=-77.1467,
        aliases=("central-intelligence-agency", "central intelligence agency", "cia"),
    ),
    "us_nsa": AgencyHQ(
        id="us_nsa",
        name="National Security Agency (NSA)",
        country_code="US",
        country_name="United States",
        city="Fort Meade, MD",
        lat=39.1089,
        lon=-76.7713,
        aliases=("national-security-agency", "national security agency", "nsa"),
    ),
    "us_fbi": AgencyHQ(
        id="us_fbi",
        name="Federal Bureau of Investigation (FBI)",
        country_code="US",
        country_name="United States",
        city="Washington, DC",
        lat=38.8951,
        lon=-77.0249,
        aliases=("federal-bureau-of-investigation", "federal bureau of investigation", "fbi"),
    ),
    "us_nara": AgencyHQ(
        id="us_nara",
        name="U.S. National Archives / ISOO (Declassification)",
        country_code="US",
        country_name="United States",
        city="Washington, DC",
        lat=38.8929,
        lon=-77.0229,
        aliases=(
            "information-security-oversight-office",
            "national-archives-and-records-administration",
            "federal register",
            "nara",
            "isoo",
        ),
    ),
    "us_eop": AgencyHQ(
        id="us_eop",
        name="Executive Office of the President (White House)",
        country_code="US",
        country_name="United States",
        city="Washington, DC",
        lat=38.8977,
        lon=-77.0365,
        aliases=("executive-office-of-the-president", "presidential documents", "white house"),
    ),
    "un_ny": AgencyHQ(
        id="un_ny",
        name="United Nations HQ (New York)",
        country_code="US",
        country_name="United States",
        city="New York, NY",
        lat=40.7489,
        lon=-73.9680,
        aliases=("united nations", "un news", "un security council", "un hq"),
    ),
    "un_geneva": AgencyHQ(
        id="un_geneva",
        name="UN OCHA / ReliefWeb (Geneva)",
        country_code="CH",
        country_name="Switzerland",
        city="Geneva",
        lat=46.2266,
        lon=6.1404,
        aliases=("reliefweb", "un ocha", "ocha", "unhcr", "un geneva", "who"),
    ),
    "iaea_vienna": AgencyHQ(
        id="iaea_vienna",
        name="International Atomic Energy Agency (IAEA)",
        country_code="AT",
        country_name="Austria",
        city="Vienna",
        lat=48.2345,
        lon=16.4167,
        aliases=("iaea", "international atomic energy agency"),
    ),
    "nato_brussels": AgencyHQ(
        id="nato_brussels",
        name="NATO Headquarters",
        country_code="BE",
        country_name="Belgium",
        city="Brussels",
        lat=50.8796,
        lon=4.4258,
        aliases=("nato", "north atlantic treaty organization"),
    ),
    "eu_brussels": AgencyHQ(
        id="eu_brussels",
        name="European Union Council / EEAS (Brussels)",
        country_code="BE",
        country_name="Belgium",
        city="Brussels",
        lat=50.8427,
        lon=4.3822,
        aliases=(
            "eu sanctions",
            "european union",
            "council of the european union",
            "eeas",
            "eu sanctions map",
        ),
    ),
    "uk_mod": AgencyHQ(
        id="uk_mod",
        name="UK Ministry of Defence",
        country_code="GB",
        country_name="United Kingdom",
        city="London",
        lat=51.5037,
        lon=-0.1238,
        aliases=("uk ministry of defence", "ministry of defence", "uk mod", "mod uk"),
    ),
    "uk_fcdo": AgencyHQ(
        id="uk_fcdo",
        name="UK Foreign, Commonwealth & Development Office (FCDO)",
        country_code="GB",
        country_name="United Kingdom",
        city="London",
        lat=51.5023,
        lon=-0.1286,
        aliases=(
            "uk fcdo",
            "foreign, commonwealth & development office",
            "foreign commonwealth and development office",
            "fcdo",
        ),
    ),
    "uk_gchq": AgencyHQ(
        id="uk_gchq",
        name="UK GCHQ / NCSC",
        country_code="GB",
        country_name="United Kingdom",
        city="Cheltenham",
        lat=51.8994,
        lon=-2.1243,
        aliases=("gchq", "ncsc", "uk ncsc"),
    ),
    "gdelt_global": AgencyHQ(
        id="gdelt_global",
        name="GDELT 2.0 Global Intelligence Monitor",
        country_code="US",
        country_name="United States",
        city="Washington, DC",
        lat=38.9072,
        lon=-77.0369,
        aliases=("gdelt", "gdelt 2.0"),
    ),
}

# ---------------------------------------------------------------------------
# Aliases, official variants, demonyms & strategic cities mapped to ISO-2 codes
# ---------------------------------------------------------------------------
_COUNTRY_ALIASES: dict[str, str] = {
    # ISO/UN/State Dept/EU naming variations
    "united states of america": "US",
    "u.s.a.": "US",
    "u.s.": "US",
    "usa": "US",
    "united kingdom of great britain and northern ireland": "GB",
    "great britain": "GB",
    "britain": "GB",
    "england": "GB",
    "scotland": "GB",
    "wales": "GB",
    "u.k.": "GB",
    "russian federation": "RU",
    "people's republic of china": "CN",
    "prc": "CN",
    "mainland china": "CN",
    "hong kong sar": "HK",
    "macao": "MO",
    "republic of korea": "KR",
    "korea, south": "KR",
    "korea, republic of": "KR",
    "democratic people's republic of korea": "KP",
    "dprk": "KP",
    "korea, north": "KP",
    "korea, democratic people's republic of": "KP",
    "islamic republic of iran": "IR",
    "iran, islamic republic of": "IR",
    "syrian arab republic": "SY",
    "bolivarian republic of venezuela": "VE",
    "venezuela, bolivarian republic of": "VE",
    "burma": "MM",
    "myanmar (burma)": "MM",
    "burma (myanmar)": "MM",
    "turkiye": "TR",
    "türkiye": "TR",
    "czechia": "CZ",
    "ivory coast": "CI",
    "côte d'ivoire": "CI",
    "cape verde": "CV",
    "east timor": "TL",
    "swaziland": "SZ",
    "macedonia": "MK",
    "the former yugoslav republic of macedonia": "MK",
    "viet nam": "VN",
    "lao people's democratic republic": "LA",
    "lao pdr": "LA",
    "brunei darussalam": "BN",
    "republic of moldova": "MD",
    "congo, democratic republic of the": "CD",
    "democratic republic of congo": "CD",
    "dr congo": "CD",
    "drc": "CD",
    "congo-kinshasa": "CD",
    "congo, republic of the": "CG",
    "republic of congo": "CG",
    "congo-brazzaville": "CG",
    "palestinian territory": "PS",
    "occupied palestinian territory": "PS",
    "palestinian territories": "PS",
    "state of palestine": "PS",
    "holy see": "VA",
    "the bahamas": "BS",
    "the gambia": "GM",
    "the netherlands": "NL",
    "holland": "NL",
    "uae": "AE",
    "u.a.e.": "AE",
    "são tomé and príncipe": "ST",
    "curaçao": "CW",
    "st. kitts and nevis": "KN",
    "st. lucia": "LC",
    "st. vincent and the grenadines": "VC",
    "saint vincent": "VC",
    "trinidad": "TT",
    "bosnia": "BA",
    "federated states of micronesia": "FM",
    "taiwan, province of china": "TW",
    "republic of china": "TW",
    "tanzania, united republic of": "TZ",
    "bolivia, plurinational state of": "BO",
    "french west indies": "GP",
    "antigua": "AG",
    "st. maarten": "SX",
    "french saint martin": "MF",
    "saint-martin": "MF",
    "saint barthélemy": "BL",
    "st. barthelemy": "BL",
    "saba and sint eustatius": "BQ",
    "sint eustatius": "BQ",
    "saba": "BQ",
    "kyrgyz republic": "KG",
    "the kyrgyz republic": "KG",
    "naoero": "NR",
    "bonaire": "BQ",
    "caribbean netherlands": "BQ",
    # Non-state / EU Sanctions specific regime keywords -> primary theater
    "taliban": "AF",
    "al-shabaab": "SO",
    "houthi": "YE",
    "houthis": "YE",
    "ansarallah": "YE",
    "hezbollah": "LB",
    "hamas": "PS",
    "wagner group": "RU",
    "transnistria": "MD",
    "abkhazia": "GE",
    "south ossetia": "GE",
    "darfur": "SD",
    "tigray": "ET",
    "xinjiang": "CN",
    "tibet": "CN",
    "kurdistan": "IQ",
    # Major capitals & geopolitically salient cities
    "moscow": "RU",
    "kremlin": "RU",
    "kyiv": "UA",
    "kiev": "UA",
    "kharkiv": "UA",
    "odesa": "UA",
    "odessa": "UA",
    "beijing": "CN",
    "shanghai": "CN",
    "taipei": "TW",
    "pyongyang": "KP",
    "seoul": "KR",
    "tokyo": "JP",
    "okinawa": "JP",
    "tehran": "IR",
    "isfahan": "IR",
    "natanz": "IR",
    "baghdad": "IQ",
    "erbil": "IQ",
    "damascus": "SY",
    "aleppo": "SY",
    "beirut": "LB",
    "jerusalem": "IL",
    "tel aviv": "IL",
    "riyadh": "SA",
    "jeddah": "SA",
    "sanaa": "YE",
    "aden": "YE",
    "hodeidah": "YE",
    "kabul": "AF",
    "kandahar": "AF",
    "islamabad": "PK",
    "karachi": "PK",
    "new delhi": "IN",
    "mumbai": "IN",
    "caracas": "VE",
    "havana": "CU",
    "minsk": "BY",
    "khartoum": "SD",
    "port sudan": "SD",
    "mogadishu": "SO",
    "tripoli": "LY",
    "benghazi": "LY",
    "cairo": "EG",
    "port-au-prince": "HT",
    "managua": "NI",
    "naypyidaw": "MM",
    "yangon": "MM",
    "manila": "PH",
    "ankara": "TR",
    "istanbul": "TR",
    "tbilisi": "GE",
    "yerevan": "AM",
    "baku": "AZ",
    "chisinau": "MD",
    "belgrade": "RS",
    "pristina": "XK",
    "sarajevo": "BA",
    "warsaw": "PL",
    "vilnius": "LT",
    "tallinn": "EE",
    "riga": "LV",
    "helsinki": "FI",
    "stockholm": "SE",
    "oslo": "NO",
    "copenhagen": "DK",
    "berlin": "DE",
    "paris": "FR",
    "london": "GB",
    "madrid": "ES",
    "rome": "IT",
    "athens": "GR",
    "nairobi": "KE",
    "addis ababa": "ET",
    "kinshasa": "CD",
    "goma": "CD",
    "bamako": "ML",
    "niamey": "NE",
    "ouagadougou": "BF",
    "juba": "SS",
    "bangui": "CF",
    "bogota": "CO",
    "mexico city": "MX",
    "sinaloa": "MX",
    "canberra": "AU",
    "sydney": "AU",
    "ottawa": "CA",
    "brasilia": "BR",
    "buenos aires": "AR",
    "doha": "QA",
    "abu dhabi": "AE",
    "dubai": "AE",
    "amman": "JO",
    "muscat": "OM",
    "manama": "BH",
    "hanoi": "VN",
    "jakarta": "ID",
    "bangkok": "TH",
    "kuala lumpur": "MY",
    "phnom penh": "KH",
    "dhaka": "BD",
    "kathmandu": "NP",
    "colombo": "LK",
    "almaty": "KZ",
    "astana": "KZ",
    "tashkent": "UZ",
    # Demonyms / Nationalities (used for NER extraction)
    "russian": "RU",
    "russians": "RU",
    "ukrainian": "UA",
    "ukrainians": "UA",
    "chinese": "CN",
    "iranian": "IR",
    "iranians": "IR",
    "north korean": "KP",
    "north koreans": "KP",
    "south korean": "KR",
    "israeli": "IL",
    "israelis": "IL",
    "palestinian": "PS",
    "palestinians": "PS",
    "syrian": "SY",
    "syrians": "SY",
    "iraqi": "IQ",
    "lebanese": "LB",
    "yemeni": "YE",
    "afghan": "AF",
    "belarusian": "BY",
    "venezuelan": "VE",
    "cuban": "CU",
    "burmese": "MM",
    "sudanese": "SD",
    "somali": "SO",
    "libyan": "LY",
    "haitian": "HT",
    "nicaraguan": "NI",
    "taiwanese": "TW",
    "japanese": "JP",
    "pakistani": "PK",
    "indian": "IN",
    "turkish": "TR",
    "saudi": "SA",
    "emirati": "AE",
    "egyptian": "EG",
    "ethiopian": "ET",
    "eritrean": "ER",
    "malian": "ML",
    "nigerian": "NG",
    "congolese": "CD",
    "mexican": "MX",
    "colombian": "CO",
    "polish": "PL",
    "german": "DE",
    "french": "FR",
    "british": "GB",
    "australian": "AU",
    "canadian": "CA",
    "armenian": "AM",
    "azerbaijani": "AZ",
    "moldovan": "MD",
    "serbian": "RS",
    "bosnian": "BA",
    "albanian": "AL",
    "georgian": "GE",
    "filipino": "PH",
    "vietnamese": "VN",
    "indonesian": "ID",
    "zimbabwean": "ZW",
    "south african": "ZA",
    "kenyan": "KE",
    "rwandan": "RW",
    "tunisian": "TN",
    "algerian": "DZ",
    "moroccan": "MA",
    "qatari": "QA",
    "kuwaiti": "KW",
    "bahraini": "BH",
    "omani": "OM",
    "jordanian": "JO",
}

# Build fast lookup maps
_ISO3_TO_ISO2: dict[str, str] = {p.iso3.upper(): p.code for p in COUNTRIES.values()}
_NAME_LOWER_TO_ISO2: dict[str, str] = {p.name.lower(): p.code for p in COUNTRIES.values()}
for _alias, _code in _COUNTRY_ALIASES.items():
    _NAME_LOWER_TO_ISO2.setdefault(_alias.lower(), _code)

# Also add region name aliases
_REGION_LOWER_TO_CODE: dict[str, str] = {}
for _rc, _rname, _rlat, _rlon, _raliases in _REGION_ROWS:
    _REGION_LOWER_TO_CODE[_rname.lower()] = _rc
    for _ra in _raliases:
        _REGION_LOWER_TO_CODE[_ra.lower()] = _rc

# ---------------------------------------------------------------------------
# Pre-compiled NER Patterns (longest-first to prevent substring collisions)
# ---------------------------------------------------------------------------
# Terms that must be matched case-sensitively (to avoid false hits like "turkey",
# "chad", "oman", "mali", "us", "in", etc.)
_CASE_SENSITIVE_TERMS: set[str] = {
    "Turkey",
    "Jordan",
    "Georgia",
    "Chad",
    "Niger",
    "Mali",
    "Oman",
    "Guinea",
    "Jersey",
    "PRC",
    "DPRK",
    "DRC",
    "UAE",
    "U.S.",
    "U.S.A.",
    "USA",
    "U.K.",
    "DMZ",
    "ASEAN",
    "CENTCOM",
    "INDOPACOM",
    "EUCOM",
    "AFRICOM",
    "SOUTHCOM",
}

# Terms to exclude from generic free-text NER (too ambiguous when appearing inside prose)
_NER_SKIP_TERMS: set[str] = {
    "georgian",  # can be historical era / architecture
    "indian",    # "Indian tribes" in U.S. Federal Register!
    "niger",
    "jersey",
    "guinea",
    "trinidad",
    "antigua",
    "bonaire",
    "europe",
    "africa",
    "mediterranean",
    "american",
    "british",
    "french",
    "german",
    "canadian",
    "australian",
}

# Context guard for "Georgia" (U.S. state vs country of Georgia)
_US_GEORGIA_CONTEXT_RE = re.compile(
    r"\b(?:Atlanta|Savannah|Augusta|Fort\s+(?:Moore|Benning|Stewart|Gordon|Eisenhower)|"
    r"Robins\s+AFB|Moody\s+AFB|Kings\s+Bay|Georgia,\s*U\.?S\.?|State\s+of\s+Georgia|GA\b)",
    re.IGNORECASE,
)

# Context guard for "Jordan" (avoid person names like "Jim Jordan", "Michael Jordan")
_PERSON_JORDAN_RE = re.compile(
    r"\b(?:Rep\.|Sen\.|Mr\.|Ms\.|Dr\.|Gen\.|Jim|Michael|David|Robert|John)\s+Jordan\b"
)


def _build_ner_index() -> tuple[re.Pattern[str], re.Pattern[str], dict[str, str]]:
    """Build compiled regexes (case-insensitive + case-sensitive) and term->code lookup."""
    ci_terms: list[str] = []
    cs_terms: list[str] = []
    term_to_code: dict[str, str] = {}

    def _add(term: str, code: str) -> None:
        clean = term.strip()
        if len(clean) < 3:
            return
        low = clean.lower()
        if low in _NER_SKIP_TERMS:
            return
        if clean in _CASE_SENSITIVE_TERMS or low in {t.lower() for t in _CASE_SENSITIVE_TERMS}:
            canonical_cs = next(
                (t for t in _CASE_SENSITIVE_TERMS if t.lower() == low),
                clean,
            )
            if canonical_cs not in term_to_code:
                cs_terms.append(canonical_cs)
                term_to_code[canonical_cs] = code
        else:
            if low not in term_to_code:
                ci_terms.append(low)
                term_to_code[low] = code

    # 1. Sovereign countries & territories
    for code, place in COUNTRIES.items():
        _add(place.name, code)

    # 2. Aliases, capitals, major cities, demonyms
    for alias, code in _COUNTRY_ALIASES.items():
        # Preserve proper capitalization if in case-sensitive list
        _add(alias, code)

    # 3. Geopolitical regions & theaters
    for rcode, rname, _lat, _lon, raliases in _REGION_ROWS:
        _add(rname, rcode)
        for ra in raliases:
            _add(ra, rcode)

    # Sort longest first so "South Korea" beats "Korea", "North Macedonia" beats "Macedonia", etc.
    ci_terms.sort(key=len, reverse=True)
    cs_terms.sort(key=len, reverse=True)

    ci_pattern = re.compile(
        r"(?<!\w)(?:" + "|".join(re.escape(t) for t in ci_terms) + r")(?!\w)",
        re.IGNORECASE,
    )
    cs_pattern = re.compile(
        r"(?<!\w)(?:" + "|".join(re.escape(t) for t in cs_terms) + r")(?!\w)"
    )
    return ci_pattern, cs_pattern, term_to_code


_NER_CI_RE, _NER_CS_RE, _NER_TERM_TO_CODE = _build_ner_index()

# ---------------------------------------------------------------------------
# Country-code TLD -> ISO-2 map for resolving news/dispatch domain origins
# ---------------------------------------------------------------------------
_CCTLD_TO_ISO2: dict[str, str] = {
    "uk": "GB",
    "de": "DE",
    "fr": "FR",
    "jp": "JP",
    "kr": "KR",
    "cn": "CN",
    "tw": "TW",
    "ru": "RU",
    "ua": "UA",
    "il": "IL",
    "ir": "IR",
    "in": "IN",
    "pk": "PK",
    "au": "AU",
    "nz": "NZ",
    "ca": "CA",
    "br": "BR",
    "mx": "MX",
    "ar": "AR",
    "za": "ZA",
    "ng": "NG",
    "ke": "KE",
    "eg": "EG",
    "sa": "SA",
    "ae": "AE",
    "qa": "QA",
    "tr": "TR",
    "pl": "PL",
    "nl": "NL",
    "be": "BE",
    "se": "SE",
    "no": "NO",
    "fi": "FI",
    "dk": "DK",
    "ch": "CH",
    "at": "AT",
    "it": "IT",
    "es": "ES",
    "pt": "PT",
    "gr": "GR",
    "cz": "CZ",
    "hu": "HU",
    "ro": "RO",
    "bg": "BG",
    "ie": "IE",
    "sg": "SG",
    "my": "MY",
    "id": "ID",
    "ph": "PH",
    "th": "TH",
    "vn": "VN",
    "hk": "HK",
    "co": "CO",
    "cl": "CL",
    "pe": "PE",
    "ve": "VE",
    "cu": "CU",
    "ge": "GE",
    "am": "AM",
    "az": "AZ",
    "kz": "KZ",
    "by": "BY",
    "lt": "LT",
    "lv": "LV",
    "ee": "EE",
    "rs": "RS",
    "hr": "HR",
    "sk": "SK",
    "si": "SI",
    "md": "MD",
    "is": "IS",
    "jo": "JO",
    "lb": "LB",
    "iq": "IQ",
    "sy": "SY",
    "ye": "YE",
    "kw": "KW",
    "bh": "BH",
    "om": "OM",
    "ma": "MA",
    "tn": "TN",
    "dz": "DZ",
    "ly": "LY",
    "sd": "SD",
    "et": "ET",
    "gh": "GH",
    "tz": "TZ",
    "ug": "UG",
    "bd": "BD",
    "lk": "LK",
    "np": "NP",
    "mm": "MM",
    "kh": "KH",
    "mn": "MN",
    "us": "US",
    "gov": "US",
    "mil": "US",
}

_KNOWN_MEDIA_DOMAIN_ORIGINS: dict[str, tuple[str, str, float, float]] = {
    "reuters.com": ("Reuters (London)", "GB", 51.5136, -0.0984),
    "bbc.com": ("BBC News (London)", "GB", 51.5186, -0.1438),
    "bbc.co.uk": ("BBC News (London)", "GB", 51.5186, -0.1438),
    "theguardian.com": ("The Guardian (London)", "GB", 51.5349, -0.1220),
    "ft.com": ("Financial Times (London)", "GB", 51.5132, -0.0972),
    "aljazeera.com": ("Al Jazeera (Doha)", "QA", 25.3176, 51.5050),
    "france24.com": ("France 24 (Paris)", "FR", 48.8235, 2.2738),
    "dw.com": ("Deutsche Welle (Bonn)", "DE", 50.7167, 7.1277),
    "kyivindependent.com": ("Kyiv Independent (Kyiv)", "UA", 50.4501, 30.5234),
    "pravda.com.ua": ("Ukrainska Pravda (Kyiv)", "UA", 50.4501, 30.5234),
    "ukrinform.net": ("Ukrinform (Kyiv)", "UA", 50.4480, 30.5177),
    "tass.com": ("TASS (Moscow)", "RU", 55.7580, 37.6008),
    "rt.com": ("RT (Moscow)", "RU", 55.7558, 37.6173),
    "scmp.com": ("South China Morning Post (Hong Kong)", "HK", 22.2793, 114.1628),
    "globaltimes.cn": ("Global Times (Beijing)", "CN", 39.9042, 116.4074),
    "xinhuanet.com": ("Xinhua (Beijing)", "CN", 39.8994, 116.3647),
    "jpost.com": ("Jerusalem Post (Jerusalem)", "IL", 31.7857, 35.2007),
    "timesofisrael.com": ("Times of Israel (Jerusalem)", "IL", 31.7683, 35.2137),
    "haaretz.com": ("Haaretz (Tel Aviv)", "IL", 32.0543, 34.7703),
    "apnews.com": ("Associated Press (New York)", "US", 40.7128, -74.0060),
    "nytimes.com": ("New York Times (New York)", "US", 40.7561, -73.9903),
    "washingtonpost.com": ("Washington Post (Washington, DC)", "US", 38.9029, -77.0315),
    "defensenews.com": ("Defense News (Tysons, VA)", "US", 38.9187, -77.2311),
    "politico.com": ("Politico (Arlington, VA)", "US", 38.8955, -77.0715),
    "politico.eu": ("Politico Europe (Brussels)", "BE", 50.8445, 4.3712),
    "euractiv.com": ("Euractiv (Brussels)", "BE", 50.8456, 4.3755),
    "nhk.or.jp": ("NHK World (Tokyo)", "JP", 35.6644, 139.6960),
    "japantimes.co.jp": ("Japan Times (Tokyo)", "JP", 35.6762, 139.6503),
    "yonhapnews.co.kr": ("Yonhap News (Seoul)", "KR", 37.5746, 126.9806),
    "koreaherald.com": ("Korea Herald (Seoul)", "KR", 37.5563, 126.9723),
    "taipeitimes.com": ("Taipei Times (Taipei)", "TW", 25.0330, 121.5654),
    "thehindu.com": ("The Hindu (Chennai)", "IN", 13.0604, 80.2640),
    "timesofindia.indiatimes.com": ("Times of India (Mumbai)", "IN", 18.9402, 72.8328),
    "dawn.com": ("Dawn (Karachi)", "PK", 24.8607, 67.0011),
    "abc.net.au": ("ABC Australia (Sydney)", "AU", -33.8819, 151.1997),
    "cbc.ca": ("CBC News (Ottawa)", "CA", 45.4215, -75.6972),
    "arabnews.com": ("Arab News (Riyadh)", "SA", 24.7136, 46.6753),
    "thenationalnews.com": ("The National (Abu Dhabi)", "AE", 24.4539, 54.3773),
    "aa.com.tr": ("Anadolu Agency (Ankara)", "TR", 39.9334, 32.8597),
    "dailysabah.com": ("Daily Sabah (Istanbul)", "TR", 41.0082, 28.9784),
    "middleeasteye.net": ("Middle East Eye (London)", "GB", 51.5074, -0.1278),
    "cyberscoop.com": ("CyberScoop (Washington, DC)", "US", 38.9072, -77.0369),
    "therecord.media": ("The Record (Boston)", "US", 42.3601, -71.0589),
    "bleepingcomputer.com": ("BleepingComputer (New York)", "US", 40.7128, -74.0060),
    "securityweek.com": ("SecurityWeek (Austin)", "US", 30.2672, -97.7431),
}


def resolve_country(name_or_code: str | None) -> Place | None:
    """Resolve an ISO-2 code, ISO-3 code, country name, alias, or region name to a Place."""
    if not name_or_code:
        return None
    raw = str(name_or_code).strip()
    if not raw:
        return None

    upper = raw.upper()
    if upper in COUNTRIES:
        return COUNTRIES[upper]
    if upper in _ISO3_TO_ISO2:
        return COUNTRIES[_ISO3_TO_ISO2[upper]]
    if upper in REGIONS:
        return REGIONS[upper]

    # Normalize curly apostrophes, advisory suffixes, and ampersands
    normalized = raw.replace("\u2019", "'").replace("\u2018", "'").replace("\u2013", "-").replace("\u2014", "-")
    cleaned = re.split(r"\s*[-:]\s*Level\s+\d", normalized, maxsplit=1)[0].strip()
    cleaned = re.sub(r"\s+travel\s+advisory$", "", cleaned, flags=re.IGNORECASE).strip()
    low = cleaned.lower()

    if low in _NAME_LOWER_TO_ISO2:
        return COUNTRIES[_NAME_LOWER_TO_ISO2[low]]
    if low in _REGION_LOWER_TO_CODE:
        return REGIONS[_REGION_LOWER_TO_CODE[low]]

    # Remove leading "The ", normalize "&" -> "and", strip parenthetical notes
    stripped = re.sub(r"^the\s+", "", low)
    stripped = re.sub(r"\s*&\s*", " and ", stripped)
    stripped = re.sub(r"\s*\([^)]*\)\s*", " ", stripped).strip()
    if stripped in _NAME_LOWER_TO_ISO2:
        return COUNTRIES[_NAME_LOWER_TO_ISO2[stripped]]
    if stripped in _REGION_LOWER_TO_CODE:
        return REGIONS[_REGION_LOWER_TO_CODE[stripped]]

    return None


def resolve_agency_hq(agency_name: str | None, default_id: str = "us_nara") -> AgencyHQ:
    """Match an agency slug or display name to its official headquarters coordinates."""
    if agency_name:
        low = agency_name.strip().lower()
        if low in AGENCY_HQS:
            return AGENCY_HQS[low]
        for hq in AGENCY_HQS.values():
            if low == hq.name.lower():
                return hq
            for alias in hq.aliases:
                if alias == low or alias in low:
                    return hq
    return AGENCY_HQS.get(default_id, AGENCY_HQS["us_nara"])


def resolve_domain_origin(domain: str | None) -> tuple[str, str, float, float]:
    """Resolve a news/intelligence publisher domain to (origin_name, iso2, lat, lon)."""
    if not domain:
        hq = AGENCY_HQS["gdelt_global"]
        return (hq.name, hq.country_code, hq.lat, hq.lon)

    host = domain.strip().lower().removeprefix("www.")
    # Exact or parent domain match in curated media HQ table
    parts = host.split(".")
    for i in range(len(parts) - 1):
        candidate = ".".join(parts[i:])
        if candidate in _KNOWN_MEDIA_DOMAIN_ORIGINS:
            return _KNOWN_MEDIA_DOMAIN_ORIGINS[candidate]

    # Fallback: ccTLD country resolution
    tld = parts[-1] if parts else ""
    if tld in _CCTLD_TO_ISO2:
        place = COUNTRIES.get(_CCTLD_TO_ISO2[tld])
        if place:
            return (f"{host} ({place.name})", place.code, place.lat, place.lon)

    hq = AGENCY_HQS["gdelt_global"]
    return (f"{host} (via GDELT)", hq.country_code, hq.lat, hq.lon)


def _scan_text_for_places(text: str, weight: float, scores: dict[str, float]) -> None:
    """Extract weighted place mentions from text using precompiled regex gazetteer."""
    if not text:
        return
    us_ga = bool(_US_GEORGIA_CONTEXT_RE.search(text))
    person_jordan = bool(_PERSON_JORDAN_RE.search(text))

    for match in _NER_CI_RE.finditer(text):
        key = match.group(0).lower()
        code = _NER_TERM_TO_CODE.get(key)
        if code:
            scores[code] = scores.get(code, 0.0) + weight

    for match in _NER_CS_RE.finditer(text):
        key = match.group(0)
        code = _NER_TERM_TO_CODE.get(key)
        if not code:
            continue
        if code == "GE" and us_ga:
            continue
        if code == "JO" and person_jordan:
            continue
        scores[code] = scores.get(code, 0.0) + weight


def extract_target_location(
    *,
    title: str,
    summary: str = "",
    origin_lat: float,
    origin_lon: float,
    origin_country: str,
    structured_country: str | None = None,
    structured_iso2: str | None = None,
    structured_lat: float | None = None,
    structured_lon: float | None = None,
    default_scope: Literal["domestic", "global"] = "global",
    force_scope: Literal["domestic", "global"] | None = None,
) -> TargetResolution:
    """
    Determine the geographic target country/theater of an intelligence release and
    whether it forms a distinct Origin -> Theater geolocation arc (> 100 km).
    """
    # Priority 0: Explicitly scoped global/domestic feed (e.g., global CISA KEV catalog)
    if force_scope == "global":
        return TargetResolution(
            target_name="Global / Worldwide",
            target_country="GLOBAL",
            target_lat=origin_lat,
            target_lon=origin_lon,
            target_scope="global",
            distance_km=0.0,
            has_origin_arc=False,
            matched_entities=(),
        )
    if force_scope == "domestic":
        origin_place = COUNTRIES.get(origin_country)
        return TargetResolution(
            target_name=f"{origin_place.name} (Domestic)" if origin_place else origin_country,
            target_country=origin_country,
            target_lat=origin_lat,
            target_lon=origin_lon,
            target_scope="domestic",
            distance_km=0.0,
            has_origin_arc=False,
            matched_entities=(),
        )

    # Priority 1: Explicit target coordinates (e.g., GDELT geolocated dispatches)
    if structured_lat is not None and structured_lon is not None:
        place = resolve_country(structured_iso2) or resolve_country(structured_country)
        target_name = structured_country or (place.name if place else "Geolocated Theater")
        target_code = place.code if place else (structured_iso2 or "GEO")
        dist = haversine_km(origin_lat, origin_lon, structured_lat, structured_lon)
        scope: Literal["theater", "country", "domestic", "global"] = (
            "domestic" if target_code == origin_country and dist <= 100.0 else "theater"
        )
        return TargetResolution(
            target_name=target_name,
            target_country=target_code,
            target_lat=round(structured_lat, 5),
            target_lon=round(structured_lon, 5),
            target_scope=scope,
            distance_km=round(dist, 1),
            has_origin_arc=dist > 100.0,
            matched_entities=(target_name,),
        )

    # Priority 2: Structured country field (e.g., State Dept Travel Advisory ISO-2, EU Sanctions country)
    structured_place = resolve_country(structured_iso2) or resolve_country(structured_country)
    if structured_place is not None:
        dist = haversine_km(origin_lat, origin_lon, structured_place.lat, structured_place.lon)
        is_domestic = structured_place.code == origin_country and dist <= 100.0
        scope = (
            "domestic"
            if is_domestic
            else ("theater" if structured_place.kind == "region" else "country")
        )
        return TargetResolution(
            target_name=structured_place.name,
            target_country=structured_place.code,
            target_lat=structured_place.lat,
            target_lon=structured_place.lon,
            target_scope=scope,
            distance_km=round(dist, 1),
            has_origin_arc=dist > 100.0,
            matched_entities=(structured_place.name,),
        )

    # Priority 3: Title (3x weight) + Summary (1x weight) NER scan
    scores: dict[str, float] = {}
    _scan_text_for_places(title, 3.0, scores)
    _scan_text_for_places(summary[:1500], 1.0, scores)

    if scores:
        # Prefer foreign countries/theaters over the issuing origin country when both appear
        foreign_scores = {
            code: sc
            for code, sc in scores.items()
            if code != origin_country
        }
        # Prefer specific countries/territories slightly over broad continental regions on ties
        def _rank_key(item: tuple[str, float]) -> tuple[float, int, str]:
            code, sc = item
            is_specific = 1 if code in COUNTRIES else 0
            return (sc, is_specific, code)

        candidates = foreign_scores if foreign_scores else scores
        ranked = sorted(candidates.items(), key=_rank_key, reverse=True)
        best_code = ranked[0][0]
        best_place = COUNTRIES.get(best_code) or REGIONS.get(best_code)
        matched_names = tuple(
            (COUNTRIES.get(c) or REGIONS.get(c)).name  # type: ignore[union-attr]
            for c, _ in ranked[:5]
            if (c in COUNTRIES or c in REGIONS)
        )
        if best_place is not None:
            dist = haversine_km(origin_lat, origin_lon, best_place.lat, best_place.lon)
            if best_place.code == origin_country and dist <= 100.0:
                return TargetResolution(
                    target_name=best_place.name,
                    target_country=best_place.code,
                    target_lat=origin_lat,
                    target_lon=origin_lon,
                    target_scope="domestic",
                    distance_km=0.0,
                    has_origin_arc=False,
                    matched_entities=matched_names,
                )
            return TargetResolution(
                target_name=best_place.name,
                target_country=best_place.code,
                target_lat=best_place.lat,
                target_lon=best_place.lon,
                target_scope="theater" if best_place.kind == "region" else "country",
                distance_km=round(dist, 1),
                has_origin_arc=dist > 100.0,
                matched_entities=matched_names,
            )

    # Priority 4: No distinct external theater found -> global or domestic at origin coords
    origin_place = COUNTRIES.get(origin_country)
    if default_scope == "domestic" and origin_place is not None:
        return TargetResolution(
            target_name=f"{origin_place.name} (Domestic)",
            target_country=origin_country,
            target_lat=origin_lat,
            target_lon=origin_lon,
            target_scope="domestic",
            distance_km=0.0,
            has_origin_arc=False,
            matched_entities=(),
        )

    return TargetResolution(
        target_name="Global / Worldwide",
        target_country="GLOBAL",
        target_lat=origin_lat,
        target_lon=origin_lon,
        target_scope="global",
        distance_km=0.0,
        has_origin_arc=False,
        matched_entities=(),
    )


def build_great_circle_arc(
    origin_lon: float,
    origin_lat: float,
    target_lon: float,
    target_lat: float,
    num_segments: int = 24,
) -> list[list[float]]:
    """
    Interpolate a smooth spherical great-circle LineString from origin to target.
    Returns RFC 7946 [lon, lat] coordinate pairs with continuous longitude unwrapping
    across the antimeridian for artifact-free MapLibre GL rendering.
    """
    phi1 = math.radians(origin_lat)
    lam1 = math.radians(origin_lon)
    phi2 = math.radians(target_lat)
    lam2 = math.radians(target_lon)

    x1 = math.cos(phi1) * math.cos(lam1)
    y1 = math.cos(phi1) * math.sin(lam1)
    z1 = math.sin(phi1)

    x2 = math.cos(phi2) * math.cos(lam2)
    y2 = math.cos(phi2) * math.sin(lam2)
    z2 = math.sin(phi2)

    dot = max(-1.0, min(1.0, x1 * x2 + y1 * y2 + z1 * z2))
    omega = math.acos(dot)

    if omega < 1e-6:
        return [
            [round(origin_lon, 5), round(origin_lat, 5)],
            [round(target_lon, 5), round(target_lat, 5)],
        ]

    sin_omega = math.sin(omega)
    coords: list[list[float]] = []
    prev_lon: float | None = None

    for i in range(num_segments + 1):
        t = i / num_segments
        a = math.sin((1.0 - t) * omega) / sin_omega
        b = math.sin(t * omega) / sin_omega
        x = a * x1 + b * x2
        y = a * y1 + b * y2
        z = a * z1 + b * z2

        lat = math.degrees(math.atan2(z, math.hypot(x, y)))
        lon = math.degrees(math.atan2(y, x))
        lat = max(-85.0, min(85.0, lat))

        if prev_lon is not None:
            while lon - prev_lon > 180.0:
                lon -= 360.0
            while lon - prev_lon < -180.0:
                lon += 360.0
        prev_lon = lon
        coords.append([round(lon, 5), round(lat, 5)])

    return coords
