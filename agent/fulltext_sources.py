"""Read-only, explicitly licensed full-text routes for the evaluation pilot."""

import ipaddress
import json
import re
import socket
import uuid
import xml.etree.ElementTree as ET
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

USER_AGENT = "LivingFoodSafetyReviewPilot/1.0"
BYTE_LIMIT = 25 * 1024 * 1024
EUROPE_PMC = "https://www.ebi.ac.uk/europepmc/webservices/rest"
MIN_SECTION_CHARS = 100
LICENSES = {"cc-by", "cc-by-sa", "cc0", "public-domain"}


class _Unavailable(Exception):
    pass


class _Disallowed(Exception):
    pass


class _Invalid(Exception):
    pass


def _doi(value):
    return re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "",
                  str(value or "").strip(), flags=re.I).casefold()


def _license(value):
    text = str(value or "").strip().casefold().rstrip("/")
    url = re.fullmatch(
        r"https?://(?:www\.)?creativecommons\.org/"
        r"(licenses/[a-z-]+|publicdomain/(?:zero|mark))/[0-9.]+(?:/[^/]+)*",
        text,
    )
    if url:
        kind = url.group(1).split("/")[-1]
        if kind in {"zero", "mark"}:
            return {"zero": "cc0", "mark": "public-domain"}[kind]
        return "cc-" + kind
    slug = re.fullmatch(r"(cc-[a-z-]+|cc0|public-domain)(?:[- ]\d(?:\.\d)?)?", text)
    return slug.group(1) if slug else None


def _url_without_query(url):
    u = urlsplit(url)
    return urlunsplit((u.scheme, u.netloc, u.path, "", ""))


def _public_https(url):
    u = urlsplit(url)
    if (u.scheme != "https" or not u.hostname or u.username or u.password
            or u.port not in (443, None)):
        raise _Disallowed("download_url_not_public_https")
    for addr in socket.getaddrinfo(u.hostname, 443, type=socket.SOCK_STREAM):
        if not ipaddress.ip_address(addr[4][0]).is_global:
            raise _Disallowed("download_url_not_public_https")


class _Redirects(HTTPRedirectHandler):
    def __init__(self, public):
        self.public = public

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if self.public:
            _public_https(newurl)
        elif urlsplit(req.full_url).hostname in {"api.openalex.org", "content.openalex.org"}:
            target = urlsplit(newurl)
            if target.scheme != "https" or target.hostname != urlsplit(req.full_url).hostname:
                # The content API can return an HTTPS signed download on a separate host.
                # Never permit an API key to be carried to that host.
                if re.search(r"(?:^|&)api_key=", target.query, re.I):
                    raise _Disallowed("openalex_key_redirect")
                _public_https(newurl)
        elif urlsplit(newurl).scheme != "https" or (
            urlsplit(req.full_url).hostname in {"127.0.0.1", "localhost", "::1"}
        ):
            raise _Disallowed("unexpected_redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _read(url, *, data=None, headers=None, public=False, timeout=18):
    if public:
        _public_https(url)
    req = Request(url, data=data, headers={"User-Agent": USER_AGENT, **(headers or {})})
    with build_opener(_Redirects(public)).open(req, timeout=timeout) as response:
        payload = response.read(BYTE_LIMIT + 1)
    if len(payload) > BYTE_LIMIT:
        raise _Invalid("response_too_large")
    return payload


def _json(url):
    return json.loads(_read(url))


def _local(el):
    return el.tag.rsplit("}", 1)[-1]


def _children(el, name):
    return [child for child in el if _local(child) == name]


def _walk(el, name):
    return (child for child in el.iter() if _local(child) == name)


def _text(el):
    return " ".join("".join(el.itertext()).split())


def _xml(payload):
    if re.search(br"<!\s*ENTITY\b", payload.replace(b"\x00", b""), re.I):
        raise _Invalid("xml_entity_declarations")
    return ET.fromstring(payload)


def _sections(root, kind, expected_doi):
    if kind == "jats":
        if _local(root) == "pmc-articleset":
            articles = _children(root, "article")
            if len(articles) != 1:
                raise _Invalid("unexpected_jats_article_count")
            root = articles[0]
        front = next(iter(_children(root, "front")), None)
        if _local(root) != "article" or front is None:
            raise _Invalid("not_jats")
        doi_nodes = [n for n in _walk(front, "article-id")
                     if n.get("pub-id-type", "").casefold() == "doi"]
        licenses = []
        for n in _walk(front, "license"):
            for node in n.iter():
                licenses.extend(value for key, value in node.attrib.items()
                                if key.rsplit("}", 1)[-1] in {"href", "license-type"})
            licenses.extend(re.findall(r"https?://creativecommons\.org/[^\s,;()]+",
                                       _text(n), re.I))
        license_names = {_license(value.rstrip(".")) for value in licenses} - {None}
        if len(license_names) != 1 or not license_names.issubset(LICENSES):
            raise _Disallowed("jats_license_not_verifiably_permitted")
        license_name = next(iter(license_names))
        body = next(iter(_children(root, "body")), None)
        division, heading = "sec", "title"
    else:
        if _local(root) != "TEI":
            raise _Invalid("not_tei")
        header = next(iter(_children(root, "teiHeader")), None)
        if header is None:
            raise _Invalid("tei_header_missing")
        doi_nodes = [n for n in _walk(header, "idno")
                     if n.get("type", "").casefold() == "doi"]
        txt = next(iter(_children(root, "text")), None)
        body = next(iter(_children(txt, "body")), None) if txt is not None else None
        license_name = None
        division, heading = "div", "head"
    if {_doi(_text(n)) for n in doi_nodes if _text(n)} != {expected_doi}:
        raise _Invalid("article_doi_missing_or_mismatched")
    if body is None:
        raise _Invalid("article_body_missing")

    out = {}

    def visit(el, parent):
        direct = []
        heads = _children(el, heading)
        name = _text(heads[0]) if heads else ""
        if name:
            parent = " / ".join(part for part in (parent, name) if part)
        for child in el:
            tag = _local(child)
            if tag not in {division, heading, "ref-list", "listBibl"}:
                if tag in {"table-wrap", "table", "figure", "fig"}:
                    text = " | ".join(_text(cell) for cell in child if _text(cell))
                    if not text:
                        text = " ".join(" ".join(child.itertext()).split())
                else:
                    text = _text(child)
                if text:
                    direct.append(text)
        if direct:
            key = parent or "Body"
            out[key] = "\n\n".join(filter(None, (out.get(key), "\n\n".join(direct))))
        for child in _children(el, division):
            visit(child, parent)

    visit(body, "")
    if not out:
        raise _Invalid("empty_article_body")
    return out, license_name


def usable_sections(sections):
    """Conservative automated proxy, not a human judgment of section quality."""
    patterns = {
        "methods": r"\b(?:methods?|methodology|experimental(?: section| procedures?)?|"
                   r"materials and methods|patients and methods)\b",
        "results": r"\b(?:results?|findings)\b",
    }
    return {
        label: sum(len(text) for head, text in sections.items()
                   if re.search(pattern, head, re.I)) >= MIN_SECTION_CHARS
        for label, pattern in patterns.items()
    }


def _grobid_url(config):
    base = config.get("grobid_url", "").rstrip("/")
    if not base:
        return None
    u = urlsplit(base)
    if (u.scheme not in {"http", "https"} or u.hostname not in {"localhost", "127.0.0.1", "::1"}
            or u.username or u.password or u.query or u.fragment):
        raise _Disallowed("grobid_must_be_loopback")
    return base if base.endswith("/api/processFulltextDocument") else base + "/api/processFulltextDocument"


def _grobid(pdf, url):
    if not pdf[:1024].lstrip().startswith(b"%PDF-"):
        raise _Invalid("download_is_not_pdf")
    boundary = "fulltext-" + uuid.uuid4().hex
    start = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="input"; filename="article.pdf"\r\n'
        "Content-Type: application/pdf\r\n\r\n"
    ).encode()
    data = start + pdf + f"\r\n--{boundary}--\r\n".encode()
    return _xml(_read(url, data=data, timeout=90,
                      headers={"Content-Type": f"multipart/form-data; boundary={boundary}"}))


def _result(source, doi):
    return {"status": "unavailable", "source": source, "doi": doi,
            "format": None, "url": None, "sections": {}}


def _run(source, record, config, fetch):
    doi = _doi(record.get("doi"))
    result = _result(source, doi)
    if not re.fullmatch(r"10\.\d{4,9}/[^\s]+", doi):
        return {**result, "detail": "missing_or_invalid_doi"}
    try:
        fetch(record, config, result)
    except _Unavailable as exc:
        result.update(status="unavailable", detail=str(exc))
    except _Disallowed as exc:
        result.update(status="disallowed", detail=str(exc))
    except _Invalid as exc:
        result.update(status="invalid_content", detail=str(exc))
    except HTTPError as exc:
        result.update(status="unavailable" if exc.code in (404, 410) else "error",
                      detail=f"http_{exc.code}")
    except (ET.ParseError, UnicodeError, json.JSONDecodeError):
        result.update(status="invalid_content", detail="malformed_response")
    except (TimeoutError, URLError, OSError):
        result.update(status="error", detail="network_or_service_error")
    return result


def _openalex(record, config, result):
    key = config.get("api_key", "")
    if not key:
        result.update(status="needs_config", detail="openalex_api_key")
        return
    doi = result["doi"]
    candidate = str(record.get("openalex_id") or "").rsplit("/", 1)[-1]
    work = candidate if re.fullmatch(r"W[0-9]+", candidate) else "doi:" + quote(doi, safe="")
    query = "?" + urlencode({"api_key": key})
    info = _json(f"https://api.openalex.org/works/{work}{query}")
    if _doi(info.get("doi")) != doi:
        raise _Invalid("openalex_doi_mismatch")
    oa = info.get("best_oa_location") or {}
    license_name = _license(oa.get("license"))
    if not oa.get("is_oa") or license_name not in LICENSES:
        raise _Disallowed("openalex_license_not_verifiably_permitted")
    metadata_licenses = {
        _license(loc.get("license")) for loc in info.get("locations", []) if loc.get("is_oa")
    } - {None}
    if metadata_licenses - LICENSES:
        raise _Disallowed("openalex_oa_versions_have_conflicting_licenses")
    urls = info.get("content_urls") or {}
    invalid_tei = False
    for field in ("grobid_xml", "pdf"):
        url = urls.get(field)
        if not url:
            continue
        u = urlsplit(url)
        if (u.scheme != "https" or u.netloc != "content.openalex.org" or u.query or u.fragment
                or not re.fullmatch(r"/works/W[0-9]+\.(?:grobid-xml|pdf)", u.path)):
            raise _Invalid("unexpected_openalex_content_url")
        identity = str(info.get("id") or "").rsplit("/", 1)[-1]
        if identity and u.path.rsplit("/", 1)[-1].split(".")[0] != identity:
            raise _Invalid("openalex_content_work_mismatch")
        result.update(format="tei" if field == "grobid_xml" else "pdf_to_tei",
                      url=url, license=license_name, license_basis="openalex_oa_location_metadata")
        if field == "grobid_xml":
            try:
                sections, _ = _sections(_xml(_read(url + query)), "tei", doi)
            except (_Invalid, ET.ParseError):
                invalid_tei = True
                continue
            except HTTPError as exc:
                if exc.code not in (404, 410):
                    raise
                continue
        else:
            local = _grobid_url(config)
            if not local:
                result.update(status="needs_config", detail="grobid_required_for_pdf")
                return
            sections, _ = _sections(_grobid(_read(url + query), local), "tei", doi)
        result.update(status="ok", sections=sections)
        return
    if invalid_tei:
        raise _Invalid("invalid_openalex_tei")
    raise _Unavailable("no_cached_openalex_content")


def _europe_pmc(_record, _config, result):
    doi = result["doi"]
    r = _json(EUROPE_PMC + "/search?" + urlencode({
        "query": f'DOI:"{doi}"', "format": "json", "resultType": "core", "pageSize": 10
    }))
    matches = [
        item for item in r.get("resultList", {}).get("result", [])
        if _doi(item.get("doi")) == doi and item.get("isOpenAccess") == "Y"
        and re.fullmatch(r"PMC[0-9]+", item.get("pmcid") or "")
    ]
    if not matches:
        raise _Unavailable("no_exact_open_pmc_match")
    url = f"{EUROPE_PMC}/{matches[0]['pmcid']}/fullTextXML"
    result.update(format="jats", url=url)
    sections, license_name = _sections(_xml(_read(url)), "jats", doi)
    result.update(status="ok", sections=sections, license=license_name,
                  license_basis="article_jats_permissions")


def _unpaywall(_record, config, result):
    email = config.get("email", "")
    if not email:
        result.update(status="needs_config", detail="unpaywall_email")
        return
    doi = result["doi"]
    data = _json(f"https://api.unpaywall.org/v2/{quote(doi, safe='/')}?"
                 + urlencode({"email": email}))
    if _doi(data.get("doi")) != doi:
        raise _Invalid("unpaywall_doi_mismatch")
    if not data.get("is_oa"):
        raise _Unavailable("no_unpaywall_oa_location")
    locations = [data.get("best_oa_location") or {}, *(data.get("oa_locations") or [])]
    seen = set()
    eligible = False
    saw_unlicensed = False
    last_error = None
    for loc in locations:
        url = loc.get("url_for_pdf")
        if not url or url in seen:
            continue
        seen.add(url)
        license_name = _license(loc.get("license"))
        if license_name not in LICENSES:
            saw_unlicensed = True
            continue
        eligible = True
        result.update(format="pdf_to_tei", url=_url_without_query(url), license=license_name,
                      license_basis="unpaywall_exact_pdf_location")
        local = _grobid_url(config)
        if not local:
            result.update(status="needs_config", detail="grobid_required_for_pdf")
            return
        try:
            sections, _ = _sections(_grobid(_read(url, public=True), local), "tei", doi)
        except (HTTPError, URLError, OSError, _Invalid, _Disallowed, ET.ParseError) as exc:
            last_error = exc
            continue
        result.update(status="ok", sections=sections)
        return
    if last_error:
        raise last_error
    if saw_unlicensed and not eligible:
        raise _Disallowed("unpaywall_pdf_license_not_verifiably_permitted")
    raise _Unavailable("no_direct_unpaywall_pdf")


def fetch_openalex(record, config):
    return _run("openalex", record, config, _openalex)


def fetch_europe_pmc(record, config):
    return _run("europe_pmc", record, config, _europe_pmc)


def fetch_unpaywall(record, config):
    return _run("unpaywall", record, config, _unpaywall)

