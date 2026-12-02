"""Country normalisation: ISO2, ISO3 or English name -> ISO2 (BUILD-SPEC 8E)."""
import re

from .paths import PLUGIN_ROOT, load_json_file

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
}
_NAMES = None


def _names():
    global _NAMES
    if _NAMES is None:
        names = {}
        try:
            data = load_json_file(PLUGIN_ROOT / "registry" / "countries.json")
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
    s = str(s).strip().lower()
    s = re.sub(r"[^a-z0-9' ]+", " ", s)
    return " ".join(s.split())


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
