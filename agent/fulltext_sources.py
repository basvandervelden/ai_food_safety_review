"""Read-only, explicitly licensed full-text routes for the evaluation pilot."""

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
import ipaddress
import json
import random
import re
import socket
import shutil
import subprocess
import tempfile
import time
from threading import Lock
import uuid
import xml.etree.ElementTree as ET
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urljoin, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

USER_AGENT = "LivingFoodSafetyReviewPilot/1.0"
BYTE_LIMIT = 25 * 1024 * 1024
EUROPE_PMC = "https://www.ebi.ac.uk/europepmc/webservices/rest"
MIN_SECTION_CHARS = 100
EUROPE_PMC_TRANSIENT = {429, 500, 502, 503, 504}
LICENSES = {"cc-by", "cc-by-sa", "cc0", "public-domain"}


class _Unavailable(Exception):
    pass


class _Disallowed(Exception):
    pass


class _Invalid(Exception):
    pass


class _Transient(Exception):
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


def _trusted_https(url, hosts):
    u = urlsplit(url)
    if (u.scheme != "https" or u.hostname not in hosts or u.username or u.password
            or u.port not in (443, None)):
        raise _Disallowed("outside_trusted_landing_hosts")


class _Redirects(HTTPRedirectHandler):
    def __init__(self, public, trusted_hosts=None):
        self.public = public
        self.trusted_hosts = trusted_hosts

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if self.trusted_hosts is not None:
            _trusted_https(newurl, self.trusted_hosts)
        elif self.public:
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


def _read(url, *, data=None, headers=None, public=False, timeout=18, trusted_hosts=None):
    if trusted_hosts is not None:
        _trusted_https(url, trusted_hosts)
    elif public:
        _public_https(url)
    req = Request(url, data=data, headers={"User-Agent": USER_AGENT, **(headers or {})})
    with build_opener(_Redirects(public, trusted_hosts)).open(req, timeout=timeout) as response:
        payload = response.read(BYTE_LIMIT + 1)
    if len(payload) > BYTE_LIMIT:
        raise _Invalid("response_too_large")
    return payload


def _json(url, *, reader=None):
    data = json.loads((reader or _read)(url))
    if not isinstance(data, dict):
        raise _Invalid("unexpected_json_response")
    return data


def _europe_read(url):
    """Retry one transient response, keeping rate limits distinct from no match."""
    for attempt in range(2):
        retry_after = None
        try:
            return _read(url, timeout=7)
        except HTTPError as exc:
            if exc.code not in EUROPE_PMC_TRANSIENT:
                raise
            retry_after = exc.headers.get("Retry-After") if exc.headers else None
            reason = f"europe_pmc_transient_http_{exc.code}"
        except (URLError, OSError, TimeoutError):
            reason = "europe_pmc_transient_network"
        if attempt:
            raise _Transient(reason)
        delay = 0.3 + random.uniform(0, 0.3)
        if retry_after:
            try:
                delay = float(retry_after)
            except ValueError:
                try:
                    wait_until = parsedate_to_datetime(retry_after)
                    if wait_until.tzinfo is None:
                        wait_until = wait_until.replace(tzinfo=timezone.utc)
                    delay = (wait_until - datetime.now(timezone.utc)).total_seconds()
                except (TypeError, ValueError, OverflowError):
                    pass
            # Respect a longer server request by deferring the DOI, not retrying early.
            if delay > 3:
                raise _Transient(reason + "_retry_deferred")
        time.sleep(max(0, delay))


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


def _sections(root, kind, expected_doi, *, result=None, allow_missing_tei_doi=False):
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
    extracted = {_doi(_text(n)) for n in doi_nodes if _text(n)}
    if extracted != {expected_doi} and not (kind == "tei" and allow_missing_tei_doi and not extracted):
        raise _Invalid("article_doi_missing_or_mismatched")
    if result is not None:
        result["identity_basis"] = "article_doi" if extracted else "doi_matched_source_location"
        if license_name:
            result.update(license=license_name, processing_allowed=True)
    if body is None:
        raise _Invalid("article_body_missing")

    out = {}

    def visit(el, parent):
        direct = []
        heads = _children(el, heading)
        name = _text(heads[0]) if heads else ""
        declared = set()
        for attr in ("sec-type", "type", "subtype"):
            declared |= _section_classes(el.get(attr) or "")
        if len(declared) == 1 and not (declared & _section_classes(name)):
            name = f"{next(iter(declared)).capitalize()}: {name}" if name else next(iter(declared)).capitalize()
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


_METHOD_HEAD = re.compile(
    r"\b(?:methods?|methodology|materials?|experimental(?: section| procedures?| design| setup)?|"
    r"(?:sample|specimen|data) (?:preparations?|collection|preprocessing)|"
    r"study design|validation protocol|statistical analysis)\b", re.I
)
_RESULT_HEAD = re.compile(r"\b(?:results?|findings|observations and discussion)\b", re.I)


def _section_classes(title):
    title = re.sub(r"[-_]", " ", title)
    methods, results = bool(_METHOD_HEAD.search(title)), bool(_RESULT_HEAD.search(title))
    # A single combined Methods/Results heading is not two independently readable sections.
    if methods and results:
        return set()
    return {"methods"} if methods else {"results"} if results else set()


def usable_sections(sections):
    """Conservative structural proxy; a human still needs to check scientific usability."""
    counts = {"methods": 0, "results": 0}
    for path, text in sections.items():
        labels = set()
        for head in reversed(path.split(" / ")):
            if labels := _section_classes(head):
                break
        for label in labels:
            counts[label] += len(text)
    return {label: n >= MIN_SECTION_CHARS for label, n in counts.items()}


def _parsed(result, sections):
    return result.update(
        status="ok", sections=sections,
        section_state="ready" if all(usable_sections(sections).values()) else "manual_review",
    )


def _grobid_url(config):
    base = (config.get("grobid_url") or "").rstrip("/")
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
            "format": None, "url": None, "sections": {}, "discovered": False,
            "processing_allowed": None, "section_state": None}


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
        if str(exc).startswith(("jats_license", "openalex_license", "openalex_oa_versions",
                                "openalex_location_pdf_license", "unpaywall_pdf_license")):
            result["processing_allowed"] = False
    except _Invalid as exc:
        result.update(status="invalid_content", detail=str(exc))
    except _Transient as exc:
        result.update(status="error", detail=str(exc))
    except HTTPError as exc:
        result.update(status="unavailable" if exc.code in (404, 410) else "error",
                      detail=f"http_{exc.code}")
    except (ET.ParseError, UnicodeError, json.JSONDecodeError):
        result.update(status="invalid_content", detail="malformed_response")
    except (TimeoutError, URLError, OSError):
        result.update(status="error", detail="network_or_service_error")
    return result


def _openalex_metadata(record, config, result):
    doi = result["doi"]
    candidate = str(record.get("openalex_id") or "").rsplit("/", 1)[-1]
    work = candidate if re.fullmatch(r"W[0-9]+", candidate) else "doi:" + quote(doi, safe="")
    key = config.get("api_key")
    query = "?" + urlencode({"api_key": key}) if key else ""
    info = _json(f"https://api.openalex.org/works/{work}{query}")
    if _doi(info.get("doi")) != doi:
        raise _Invalid("openalex_doi_mismatch")
    return info, query


def _openalex(record, config, result):
    key = config.get("api_key")
    if not key:
        result.update(status="needs_config", detail="openalex_api_key")
        return
    doi = result["doi"]
    info, query = _openalex_metadata(record, config, result)
    urls = info.get("content_urls") or {}
    result["discovered"] = bool(urls.get("grobid_xml") or urls.get("pdf"))
    if not result["discovered"]:
        raise _Unavailable("no_cached_openalex_content")
    oa = info.get("best_oa_location") or {}
    license_name = _license(oa.get("license"))
    if not oa.get("is_oa") or license_name not in LICENSES:
        raise _Disallowed("openalex_license_not_verifiably_permitted")
    metadata_licenses = {
        _license(loc.get("license")) for loc in (info.get("locations") or []) if loc.get("is_oa")
    } - {None}
    if metadata_licenses - LICENSES:
        raise _Disallowed("openalex_oa_versions_have_conflicting_licenses")
    result["processing_allowed"] = True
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
                sections, _ = _sections(_xml(_read(url + query)), "tei", doi, result=result)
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
            sections, _ = _sections(_grobid(_read(url + query), local), "tei", doi, result=result,
                                    allow_missing_tei_doi=True)
        _parsed(result, sections)
        return
    if invalid_tei:
        raise _Invalid("invalid_openalex_tei")
    raise _Unavailable("no_cached_openalex_content")


def _europe_pmc(_record, _config, result):
    doi = result["doi"]
    r = _json(EUROPE_PMC + "/search?" + urlencode({
        "query": f'DOI:"{doi}"', "format": "json", "resultType": "core", "pageSize": 10
    }), reader=_europe_read)
    exact = [
        item for item in ((r.get("resultList") or {}).get("result") or [])
        if _doi(item.get("doi")) == doi and re.fullmatch(r"PMC[0-9]+", item.get("pmcid") or "")
    ]
    result["discovered"] = bool(exact)
    matches = [item for item in exact if item.get("isOpenAccess") == "Y"]
    if not matches:
        if exact:
            result["processing_allowed"] = False
        raise _Unavailable("no_exact_open_pmc_match")
    url = f"{EUROPE_PMC}/{matches[0]['pmcid']}/fullTextXML"
    result.update(format="jats", url=url)
    sections, license_name = _sections(_xml(_europe_read(url)), "jats", doi, result=result)
    result.update(license=license_name, license_basis="article_jats_permissions")
    _parsed(result, sections)


def _from_pdf_locations(locations, result, config, *, url_key, namespace):
    """Try exact-source, explicitly licensed public PDF links and local GROBID."""
    doi = result["doi"]
    seen = set()
    saw_unlicensed = False
    last_error = None
    deferred = False
    for loc in locations:
        url = loc.get(url_key)
        if not url:
            continue
        result["discovered"] = True
        license_name = _license(loc.get("license"))
        if license_name not in LICENSES:
            saw_unlicensed = True
            continue
        # A duplicate unlicensed listing must not hide an independently licensed location.
        if url in seen:
            continue
        seen.add(url)
        result.update(format="pdf_to_tei", url=_url_without_query(url), license=license_name,
                      processing_allowed=True, license_basis=f"{namespace}_exact_pdf_location")
        local = _grobid_url(config)
        if not local:
            # Continue only to produce a truthful discovery/license result.
            deferred = True
            break
        try:
            sections, _ = _sections(_grobid(_read(url, public=True), local), "tei", doi, result=result,
                                    allow_missing_tei_doi=True)
        except (HTTPError, URLError, OSError, _Invalid, _Disallowed, ET.ParseError) as exc:
            last_error = exc
            continue
        _parsed(result, sections)
        return
    if deferred:
        result.update(status="needs_config", detail="grobid_required_for_pdf")
        return
    if last_error:
        raise last_error
    if saw_unlicensed:
        raise _Disallowed(f"{namespace}_pdf_license_not_verifiably_permitted")
    raise _Unavailable(f"no_direct_{namespace}_pdf")


def _openalex_location(record, config, result):
    info, _ = _openalex_metadata(record, config, result)
    locations = [info.get("best_oa_location") or {}, *(info.get("locations") or [])]
    candidates = [loc for loc in locations if loc.get("is_oa")]
    _from_pdf_locations(candidates, result, config, url_key="pdf_url", namespace="openalex_location")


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
    _from_pdf_locations(locations, result, config, url_key="url_for_pdf", namespace="unpaywall")


def fetch_openalex(record, config):
    return _run("openalex", record, config, _openalex)


def fetch_openalex_location(record, config):
    return _run("openalex_location", record, config, _openalex_location)


def fetch_europe_pmc(record, config):
    return _run("europe_pmc", record, config, _europe_pmc)


def fetch_unpaywall(record, config):
    return _run("unpaywall", record, config, _unpaywall)



def _plos_xml(_record, _config, result):
    doi = result["doi"]
    if not re.fullmatch(r"10\.1371/journal\.[a-z]+\.\d+", doi):
        raise _Unavailable("not_a_plos_doi")
    journal = doi.split(".")[2]
    journals = {"pone": "plosone", "pbio": "plosbiology", "pmed": "plosmedicine",
                "pgen": "plosgenetics", "pcbi": "ploscompbiol", "ppat": "plospathogens",
                "pntd": "plosntds"}
    if journal not in journals:
        raise _Unavailable("unsupported_plos_journal")
    url = f"https://journals.plos.org/{journals[journal]}/article/file?" + urlencode({
        "id": doi, "type": "manuscript",
    })
    sections, license_name = _sections(_xml(_read(url)), "jats", doi, result=result)
    result.update(discovered=True, processing_allowed=True, format="jats",
                  url=_url_without_query(url), license=license_name,
                  license_basis="publisher_jats_permissions")
    _parsed(result, sections)


_PMC_OAI_LOCK = Lock()


def _pmc_native(_record, _config, result):
    doi = result["doi"]
    response = _json("https://pmc.ncbi.nlm.nih.gov/tools/idconv/api/v1/articles/?" + urlencode({
        "ids": doi, "format": "json", "tool": "living-food-safety-review",
    }))
    matches = [
        item["pmcid"][3:] for item in response.get("records", [])
        if _doi(item.get("doi")) == doi and re.fullmatch(r"PMC[0-9]+", item.get("pmcid") or "")
    ]
    if not matches:
        raise _Unavailable("no_exact_native_pmc_match")
    url = "https://pmc.ncbi.nlm.nih.gov/api/oai/v1/mh/?" + urlencode({
        "verb": "GetRecord", "identifier": "oai:pubmedcentral.nih.gov:" + matches[0],
        "metadataPrefix": "pmc",
    })
    with _PMC_OAI_LOCK:
        root = _xml(_read(url))
        time.sleep(0.35)  # Keep OAI requests serial and below three requests/second.
    articles = list(_walk(root, "article"))
    if not articles and any(n.get("code") in ("cannotDisseminateFormat", "idDoesNotExist")
                            for n in _walk(root, "error")):
        raise _Unavailable("no_reusable_native_pmc_xml")
    if len(articles) != 1:
        raise _Invalid("unexpected_pmc_oai_article_count")
    result.update(discovered=True, format="jats", url=url)
    sections, license_name = _sections(articles[0], "jats", doi, result=result)
    result.update(processing_allowed=True, license=license_name, license_basis="article_jats_permissions")
    _parsed(result, sections)


def fetch_pmc_native(record, config):
    return _run("pmc_native", record, config, _pmc_native)


def fetch_plos_xml(record, config):
    return _run("plos_xml", record, config, _plos_xml)


class _LandingHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.dois, self.links, self.licenses = set(), [], []
        self._block, self._level = None, 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "meta":
            key = (attrs.get("name") or attrs.get("property") or "").lower()
            value = attrs.get("content") or ""
            if key in {"citation_doi", "dc.identifier", "dc.identifier.doi"} and _doi(value).startswith("10."):
                self.dois.add(_doi(value))
            elif key in {"citation_pdf_url", "eprints.document_url"}:
                self.links.append(value)
        if tag == "div":
            if self._block:
                self._level += 1
            elif attrs.get("id") == "copyright":
                self._block, self._level = "copyright", 1
        if tag == "a":
            href = attrs.get("href") or ""
            if href.startswith(("https://doi.org/", "http://dx.doi.org/")):
                self.dois.add(_doi(href))
            if self._block == "copyright" or "license" in (attrs.get("rel") or "").split():
                self.licenses.append(href)
            if "document-link" in (attrs.get("class") or "").split() or (
                    ".pdf" in href.lower() or "/best-journal/" in href.lower()):
                self.links.append(href)

    def handle_endtag(self, tag):
        if tag == "div" and self._block:
            self._level -= 1
            if not self._level:
                self._block = None


def _layout_sections(pdf, doi):
    if not shutil.which("pdftotext") or not pdf[:1024].lstrip().startswith(b"%PDF-"):
        return {}
    with tempfile.TemporaryDirectory() as work:
        result = subprocess.run(["pdftotext", "-layout", "-", "-"], input=pdf, cwd=work,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=20)
    if result.returncode or len(result.stdout) > BYTE_LIMIT:
        return {}
    text = result.stdout.decode("utf-8", "replace")
    early_dois = set(re.findall(r"10\.\d{4,9}/[a-z0-9._;()/:-]+", text[:2400].casefold()))
    if doi not in {x.rstrip(".;)") for x in early_dois}:
        return {}
    heading = re.compile(
        r"^(?:[IVX]+[. ]+|\d+(?:\.\d+)*[. ]+)?(materials? and methods?|methods?|methodology|"
        r"experimental(?: section| design)?|results(?: and discussion)?|findings|conclusions?|"
        r"introduction|references|discussion)\s*[:.]?\s*$", re.I
    )
    sections, name = {}, None
    for line in text.splitlines():
        if match := heading.match(line.strip()):
            name = match.group(1).capitalize()
        elif name and name != "References":
            sections.setdefault(name, []).append(line.strip())
    return {key: "\n".join(lines) for key, lines in sections.items() if any(lines)}


def _structured_landing_pdf(blob, doi, config, result):
    if not blob[:1024].lstrip().startswith(b"%PDF-"):
        raise _Invalid("landing_link_not_pdf")
    local = _grobid_url(config)
    sections = {}
    if local:
        try:
            sections, _ = _sections(_grobid(blob, local), "tei", doi, result=result,
                                    allow_missing_tei_doi=True)
        except _Invalid as exc:
            if str(exc) == "article_doi_missing_or_mismatched":
                raise
        except (ET.ParseError, OSError):
            pass
    if not sections or not all(usable_sections(sections).values()):
        try:
            layout = _layout_sections(blob, doi)
        except (OSError, subprocess.TimeoutExpired):
            layout = {}
        if layout and (not sections or all(usable_sections(layout).values())):
            sections = layout
            result.update(format="pdf_layout", identity_basis="exact_doi_in_pdf")
    if not sections:
        # Count a verified publisher file separately from extractable sections.
        result.update(status="retrieved_needs_parsing", section_state="manual_review")
        return
    _parsed(result, sections)


def _as_list(value):
    return value if isinstance(value, list) else [value] if isinstance(value, dict) else []


def _qub_openaire_pdf(doi, pages):
    """Match the same exact-DOI, explicitly licensed repository instance."""
    licensed = {page.rstrip("/"): license_name for page, license_name in pages
                if license_name in LICENSES}
    if not licensed:
        return None
    data = _json("https://api.openaire.eu/search/publications?" + urlencode({
        "doi": doi, "format": "json", "size": 5,
    }))
    items = ((data.get("response") or {}).get("results") or {}).get("result")
    urls = set()
    for item in _as_list(items):
        entity = ((item.get("metadata") or {}).get("oaf:entity") or {}).get("oaf:result") or {}
        ids = {_doi(x.get("$")) for x in _as_list(entity.get("pid")) if x.get("@classid") == "doi"}
        if ids != {doi}:
            continue
        for inst in _as_list((entity.get("children") or {}).get("instance")):
            if (inst.get("accessright") or {}).get("@classid") != "OPEN":
                continue
            links = {x.get("$", "") for x in _as_list(inst.get("url"))}
            match = {licensed[url.rstrip("/")] for url in links if url.rstrip("/") in licensed}
            if len(match) != 1:
                continue
            for link in links:
                u = urlsplit(link)
                if (u.scheme == "https" and u.hostname == "pureadmin.qub.ac.uk"
                        and re.fullmatch(r"/ws/(?:files|portalfiles/portal)/[0-9]+/[^/]+\.pdf", u.path, re.I)):
                    urls.add((link, next(iter(match))))
    return next(iter(urls)) if len(urls) == 1 else None


def _publisher_landing(record, config, result):
    doi = result["doi"]
    if doi.startswith("10.22214/ijraset."):
        title = record.get("title") or ""
        slug = re.sub(r"[^a-z0-9]+", "-", title.casefold()).strip("-")
        if not slug or len(slug) > 180:
            raise _Unavailable("missing_publisher_slug")
        pages = [("https://www.ijraset.com/research-paper/" + slug, None)]
        trusted = {"ijraset.com", "www.ijraset.com"}
    else:
        info, _ = _openalex_metadata(record, config, result)
        pages = []
        for location in info.get("locations") or []:
            link = location.get("landing_page_url") or ""
            u = urlsplit(link)
            if location.get("is_oa") and u.hostname == "pure.qub.ac.uk" and u.path.startswith("/en/publications/"):
                pages.append((link, _license(location.get("license"))))
        trusted = {"pure.qub.ac.uk", "pureadmin.qub.ac.uk"}
    if not pages:
        raise _Unavailable("no_supported_publisher_or_repository_landing")
    deferred = None
    for page, source_license in dict.fromkeys(pages):
        try:
            parser = _LandingHTML()
            parser.feed(_read(page, trusted_hosts=trusted).decode("utf-8", "replace"))
            if doi not in parser.dois:
                raise _Invalid("landing_identity_not_verified")
            links = []
            for value in parser.links:
                link = urljoin(page, value)
                u = urlsplit(link)
                if u.scheme != "https" or u.hostname not in trusted or u.username or u.password:
                    continue
                if doi.startswith("10.22214/") and not u.path.startswith("/best-journal/"):
                    continue
                if not doi.startswith("10.22214/") and not (
                        "/portalfiles/portal/" in u.path and u.path.lower().endswith(".pdf")):
                    continue
                links.append(link)
            links = list(dict.fromkeys(links))
            if not links:
                raise _Unavailable("landing_has_no_verified_pdf_link")
            if len(links) != 1:
                raise _Invalid("landing_pdf_identity_ambiguous")
            result["discovered"] = True
            options = {_license(v) for v in parser.licenses} - {None}
            if source_license:
                options.add(source_license)
            if len(options) != 1 or not options.issubset(LICENSES):
                raise _Disallowed("landing_license_not_verifiably_permitted")
            name = next(iter(options))
            for link in links:
                try:
                    blob = _read(link, trusted_hosts=trusted)
                    result.update(format="pdf_to_tei", url=_url_without_query(link),
                                  processing_allowed=True, license=name,
                                  license_basis="verified_open_landing")
                    _structured_landing_pdf(blob, doi, config, result)
                    return
                except (HTTPError, URLError, OSError, _Invalid, _Disallowed) as exc:
                    deferred = exc
        except (HTTPError, URLError, OSError, _Invalid, _Disallowed, _Unavailable) as exc:
            deferred = exc
    if trusted == {"pure.qub.ac.uk", "pureadmin.qub.ac.uk"}:
        match = _qub_openaire_pdf(doi, pages)
        if match:
            link, name = match
            blob = _read(link, trusted_hosts=trusted)
            result.update(discovered=True, processing_allowed=True, license=name,
                          format="pdf_to_tei", url=_url_without_query(link),
                          license_basis="cross_matched_qub_repository_metadata")
            _structured_landing_pdf(blob, doi, config, result)
            return
    raise deferred or _Unavailable("no_verified_landing_pdf")


def fetch_publisher_landing(record, config):
    return _run("publisher_landing", record, config, _publisher_landing)
