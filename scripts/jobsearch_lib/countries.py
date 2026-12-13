"""Country normalisation: ISO2, ISO3 or English name -> ISO2 (BUILD-SPEC 8E)."""
import re
import unicodedata

from .paths import REPO_ROOT, load_json_file

ISO3 = {
    "AFG": "AF", "ALB": "AL", "DZA": "DZ", "AND": "AD", "AGO": "AO", "ATG": "AG", "ARG": "AR", "ARM": "AM", "AUS": "AU", "AUT": "AT", "AZE": "AZ",
    "BHS": "BS", "BHR": "BH", "BGD": "BD", "BRB": "BB", "BLR": "BY", "BEL": "BE", "BLZ": "BZ", "BEN": "BJ", "BTN": "BT", "BOL": "BO", "BIH": "BA",
    "BWA": "BW", "BRA": "BR", "BRN": "BN", "BGR": "BG", "BFA": "BF", "BDI": "BI", "CPV": "CV", "KHM": "KH", "CMR": "CM", "CAN": "CA", "CAF": "CF",
    "TCD": "TD", "CHL": "CL", "CHN": "CN", "COL": "CO", "COM": "KM", "COG": "CG", "COD": "CD", "CRI": "CR", "CIV": "CI", "HRV": "HR", "CUB": "CU",
    "CYP": "CY", "CZE": "CZ", "DNK": "DK", "DJI": "DJ", "DMA": "DM", "DOM": "DO", "ECU": "EC", "EGY": "EG", "SLV": "SV", "GNQ": "GQ", "ERI": "ER",
    "EST": "EE", "SWZ": "SZ", "ETH": "ET", "FJI": "FJ", "FIN": "FI", "FRA": "FR", "GAB": "GA", "GMB": "GM", "GEO": "GE", "DEU": "DE", "GHA": "GH",
    "GRC": "GR", "GRD": "GD", "GTM": "GT", "GIN": "GN", "GNB": "GW", "GUY": "GY", "HTI": "HT", "HND": "HN", "HKG": "HK", "HUN": "HU", "ISL": "IS",
    "IND": "IN", "IDN": "ID", "IRN": "IR", "IRQ": "IQ", "IRL": "IE", "ISR": "IL", "ITA": "IT", "JAM": "JM", "JPN": "JP", "JOR": "JO", "KAZ": "KZ",
    "KEN": "KE", "KIR": "KI", "PRK": "KP", "KOR": "KR", "KWT": "KW", "KGZ": "KG", "LAO": "LA", "LVA": "LV", "LBN": "LB", "LSO": "LS", "LBR": "LR",
    "LBY": "LY", "LIE": "LI", "LTU": "LT", "LUX": "LU", "MDG": "MG", "MWI": "MW", "MYS": "MY", "MDV": "MV", "MLI": "ML", "MLT": "MT", "MHL": "MH",
    "MRT": "MR", "MUS": "MU", "MEX": "MX", "FSM": "FM", "MDA": "MD", "MCO": "MC", "MNG": "MN", "MNE": "ME", "MAR": "MA", "MOZ": "MZ", "MMR": "MM",
    "NAM": "NA", "NRU": "NR", "NPL": "NP", "NLD": "NL", "NZL": "NZ", "NIC": "NI", "NER": "NE", "NGA": "NG", "MKD": "MK", "NOR": "NO", "OMN": "OM",
    "PAK": "PK", "PLW": "PW", "PSE": "PS", "PAN": "PA", "PNG": "PG", "PRY": "PY", "PER": "PE", "PHL": "PH", "POL": "PL", "PRT": "PT", "QAT": "QA",
    "ROU": "RO", "RUS": "RU", "RWA": "RW", "KNA": "KN", "LCA": "LC", "VCT": "VC", "WSM": "WS", "SMR": "SM", "STP": "ST", "SAU": "SA", "SEN": "SN",
    "SRB": "RS", "SYC": "SC", "SLE": "SL", "SGP": "SG", "SVK": "SK", "SVN": "SI", "SLB": "SB", "SOM": "SO", "ZAF": "ZA", "SSD": "SS", "ESP": "ES",
    "LKA": "LK", "SDN": "SD", "SUR": "SR", "SWE": "SE", "CHE": "CH", "SYR": "SY", "TWN": "TW", "TJK": "TJ", "TZA": "TZ", "THA": "TH", "TLS": "TL",
    "TGO": "TG", "TON": "TO", "TTO": "TT", "TUN": "TN", "TUR": "TR", "TKM": "TM", "TUV": "TV", "UGA": "UG", "UKR": "UA", "ARE": "AE", "GBR": "GB",
    "USA": "US", "URY": "UY", "UZB": "UZ", "VUT": "VU", "VAT": "VA", "VEN": "VE", "VNM": "VN", "YEM": "YE", "ZMB": "ZM", "ZWE": "ZW", "PRI": "PR",
}
ALIASES = {
    "uk": "GB", "u.k.": "GB", "great britain": "GB", "britain": "GB", "england": "GB", "scotland": "GB", "wales": "GB", "northern ireland": "GB",
    "us": "US", "u.s.": "US", "u.s.a.": "US", "united states of america": "US", "america": "US", "the united states": "US",
    "uae": "AE", "emirates": "AE", "the netherlands": "NL", "holland": "NL", "south korea": "KR", "korea": "KR", "north korea": "KP",
    "russia": "RU", "czechia": "CZ", "ivory coast": "CI", "cote d'ivoire": "CI", "drc": "CD", "dr congo": "CD", "viet nam": "VN",
    "federal republic of nigeria": "NG", "naija": "NG", "turkiye": "TR", "eswatini": "SZ", "swaziland": "SZ", "burma": "MM",
    "czech republic": "CZ", "cape verde": "CV", "russian federation": "RU", "bosnia": "BA", "trinidad": "TT", "holy see": "VA", "burkina": "BF",
    "united arab emirates": "AE", "republic of korea": "KR", "rok": "KR", "republic of ireland": "IE", "eire": "IE", "hong kong sar": "HK",
    "peoples republic of china": "CN", "prc": "CN", "mainland china": "CN", "taiwan roc": "TW", "republic of china": "TW", "vietnam": "VN",
    "congo kinshasa": "CD", "democratic republic of the congo": "CD", "congo brazzaville": "CG", "republic of the congo": "CG", "cabo verde": "CV",
    "east timor": "TL", "macedonia": "MK", "north macedonia": "MK", "palestine": "PS", "state of palestine": "PS", "the gambia": "GM", "bahamas": "BS",
    "the bahamas": "BS", "micronesia": "FM", "brunei darussalam": "BN", "laos": "LA", "lao pdr": "LA", "syria": "SY", "iran": "IR", "moldova": "MD",
    "tanzania": "TZ", "bolivia": "BO", "venezuela": "VE", "kyrgyz republic": "KG", "slovak republic": "SK", "usa": "US", "gb": "GB",
    # native-language names of common countries
    "deutschland": "DE", "allemagne": "DE", "alemania": "DE", "alemanha": "DE", "germania": "DE", "osterreich": "AT", "autriche": "AT", "schweiz": "CH",
    "suisse": "CH", "svizzera": "CH", "suiza": "CH", "brasil": "BR", "bresil": "BR", "brasilien": "BR", "espana": "ES", "spanien": "ES", "espagne": "ES",
    "france": "FR", "frankreich": "FR", "francia": "FR", "italia": "IT", "italien": "IT", "italie": "IT", "nederland": "NL", "pays bas": "NL",
    "paises bajos": "NL", "paises baixos": "NL", "belgie": "BE", "belgique": "BE", "belgien": "BE", "belgica": "BE", "polska": "PL", "polen": "PL",
    "pologne": "PL", "polonia": "PL", "portugal": "PT", "sverige": "SE", "suede": "SE", "schweden": "SE", "suecia": "SE", "norge": "NO", "danmark": "DK",
    "suomi": "FI", "finlande": "FI", "irlande": "IE", "irlanda": "IE", "irland": "IE", "royaume uni": "GB", "reino unido": "GB", "vereinigtes konigreich": "GB",
    "regno unito": "GB", "estados unidos": "US", "etats unis": "US", "vereinigte staaten": "US", "stati uniti": "US", "eeuu": "US", "ee uu": "US",
    "mexique": "MX", "mexiko": "MX", "japon": "JP", "japan": "JP", "nippon": "JP", "giappone": "JP", "china": "CN", "chine": "CN", "cina": "CN",
    "india": "IN", "inde": "IN", "indien": "IN", "bharat": "IN", "turquie": "TR", "turkei": "TR", "turquia": "TR", "grece": "GR", "griechenland": "GR",
    "grecia": "GR", "tschechien": "CZ", "republique tcheque": "CZ", "republica checa": "CZ", "afrique du sud": "ZA", "sudafrica": "ZA",
    "sudafrika": "ZA", "africa do sul": "ZA", "kenia": "KE", "agypten": "EG", "egypte": "EG", "egipto": "EG", "emirats arabes unis": "AE",
    "emiratos arabes unidos": "AE", "vereinigte arabische emirate": "AE", "arabie saoudite": "SA", "arabia saudita": "SA", "saudi arabia": "SA",
    "singapour": "SG", "singapur": "SG", "coree du sud": "KR", "corea del sur": "KR", "sudkorea": "KR", "hanguk": "KR", "nouvelle zelande": "NZ",
    "neuseeland": "NZ", "nueva zelanda": "NZ", "nova zelandia": "NZ", "australie": "AU", "australien": "AU", "kanada": "CA", "russie": "RU",
    "russland": "RU", "rusia": "RU", "ukraine": "UA", "ucrania": "UA", "ucrania ": "UA", "rumanien": "RO", "roumanie": "RO", "rumania": "RO",
    "ungarn": "HU", "hongrie": "HU", "hungria": "HU", "cote divoire": "CI", "elfenbeinkuste": "CI", "costa do marfim": "CI", "costa de marfil": "CI",
    "nigeria": "NG", "nigerie": "NG", "ghana": "GH", "maroc": "MA", "marokko": "MA", "marruecos": "MA", "tunisie": "TN", "tunesien": "TN",
    "argelia": "DZ", "algerie": "DZ", "algerien": "DZ", "cameroun": "CM", "kamerun": "CM", "senegal": "SN", "ethiopie": "ET", "athiopien": "ET",
}
_NAMES = None


def _names():
    global _NAMES
    if _NAMES is None:
        names = {}
        try:
            data = load_json_file(REPO_ROOT / "registry" / "countries.json")
            for c in data.get("countries", []):
                if c.get("iso2") and c.get("name"):
                    names[_key(c["name"])] = str(c["iso2"]).upper()
        except (OSError, ValueError):
            pass
        names.setdefault("nigeria", "NG")
        for k, v in ALIASES.items():
            names[_key(k)] = v
        _NAMES = names
    return _NAMES


def _key(s):
    s = str(s).strip().lower().replace("\u2019", "'").replace("\u00df", "ss").replace("\u00f8", "o").replace("\u0142", "l").replace("\u0131", "i")
    s = "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))  # "Côte d'Ivoire", "Türkiye", "España"
    s = re.sub(r"[^a-z0-9' ]+", " ", s)
    s = " ".join(s.split())
    return s.replace("'", "") if s.startswith("cote d") else s


def country_iso2(value):
    """ISO2 for an ISO2/ISO3 code or English country name; '' when unrecognised."""
    if value is None or isinstance(value, bool):
        return ""
    raw = str(value).strip()
    if not raw:
        return ""
    up = raw.upper().replace(".", "")
    if re.fullmatch(r"[A-Z]{2}", up):
        return "GB" if up == "UK" else up
    if re.fullmatch(r"[A-Z]{3}", up) and up in ISO3:
        return ISO3[up]
    return country_by_name(raw)


def known_country_code(code):
    """Whether two letters are the code of a country in the registry. ``country_iso2`` passes any two letters through ("TX")."""
    return str(code).strip().upper() in _names().values()


def country_by_name(raw):
    """ISO2 for an English country name or alias only (no codes); '' when unrecognised."""
    n = _names()
    k = _key(raw)
    if k in n:
        return n[k]
    if k.startswith("the ") and k[4:] in n:
        return n[k[4:]]
    return ""


def norm_country(value):
    """Normalised ISO2 when recognised, else the upper-cased raw value (never equal to a real ISO2 by accident)."""
    iso = country_iso2(value)
    if iso:
        return iso
    return "?" + str(value).strip().upper()


def is_country_word(token):
    return _key(token) in _names() and " " not in _key(token)


def as_list(value):
    """A bare string (or scalar) becomes a one-item list; None -> []."""
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return [v for v in value if v is not None and str(v).strip() != ""]
    if isinstance(value, str):
        return [value] if value.strip() else []
    return [value]
