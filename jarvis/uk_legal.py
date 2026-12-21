"""UK legal research client & CLI for legislation.gov.uk, National Archives Find Case Law, and BAILII."""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Any

import httpx

LEGISLATION_BASE = "https://www.legislation.gov.uk"
TNA_CASELAW_BASE = "https://caselaw.nationalarchives.gov.uk"
BAILII_BASE = "https://www.bailii.org"

_NEUTRAL_CITE_RE = re.compile(
    r"^\s*\[?(\d{4})\]?\s+(UKSC|UKPC|UKHL|EWCA|EWHC|EWCOP|EWFC|UKUT|UKFTT)\s+"
    r"(?:(Civ|Crim)\s+)?(\d+)(?:\s*\(([^)]+)\))?\s*$",
    re.IGNORECASE,
)

_BAILII_PREFIX_MAP = {
    "UKSC": "uk/cases/UKSC",
    "UKPC": "uk/cases/UKPC",
    "UKHL": "uk/cases/UKHL",
    "UKUT": "uk/cases/UKUT",
    "UKFTT": "uk/cases/UKFTT",
    "EWCA": "ew/cases/EWCA",
    "EWHC": "ew/cases/EWHC",
    "EWCOP": "ew/cases/EWCOP",
    "EWFC": "ew/cases/EWFC",
}


def _http_get(url: str, timeout: float = 15.0) -> httpx.Response:
    headers = {
        "User-Agent": "JARVIS-UKLegalResearch/1.0 (+https://legislation.gov.uk)",
        "Accept": "application/xml, application/atom+xml, text/xml, text/html",
    }
    with httpx.Client(timeout=timeout, follow_redirects=True, headers=headers) as client:
        resp = client.get(url)
        resp.raise_for_status()
        return resp


def _local_tag(elem: ET.Element) -> str:
    return elem.tag.split("}")[-1]


def _flatten_text(elem: ET.Element) -> str:
    return re.sub(r"\s+", " ", "".join(elem.itertext())).strip()


def resolve_neutral_citation(citation: str) -> dict[str, str] | None:
    """Parse a UK neutral citation like '[2020] UKSC 42' into TNA slug and BAILII URL."""
    m = _NEUTRAL_CITE_RE.match(citation or "")
    if not m:
        return None
    year, court, sub1, num, div = m.groups()
    court_u = court.upper()
    division = (sub1 or div or "").strip()

    slug_parts = [court_u.lower()]
    bailii_sub = ""
    if court_u == "EWCA" and division:
        div_norm = "Civ" if division.lower().startswith("c") and "crim" not in division.lower() else "Crim"
        slug_parts.append(div_norm.lower())
        bailii_sub = f"/{div_norm}"
    elif court_u == "EWHC" and division:
        div_clean = re.sub(r"[^a-zA-Z]", "", division)
        slug_parts.append(div_clean.lower())
        bailii_sub = f"/{div_clean}"
    elif court_u in ("UKUT", "UKFTT") and division:
        div_clean = division.upper()
        slug_parts.append(div_clean.lower())
        bailii_sub = f"/{div_clean}"

    slug = f"{'/'.join(slug_parts)}/{year}/{num}"
    prefix = _BAILII_PREFIX_MAP.get(court_u, "uk/cases")
    bailii_url = (
        f"{BAILII_BASE}/{prefix}{bailii_sub}/{year}/{num}.html"
        if court_u != "EWHC" or bailii_sub
        else f"{BAILII_BASE}/{prefix}/{year}/{num}.html"
    )
    return {
        "citation": f"[{year}] {court_u} {num}" + (f" ({division})" if division else ""),
        "tna_slug": slug,
        "tna_url": f"{TNA_CASELAW_BASE}/{slug}",
        "tna_xml_url": f"{TNA_CASELAW_BASE}/{slug}/data.xml",
        "bailii_url": bailii_url,
    }


def parse_legislation_feed(xml_text: str, max_results: int = 10) -> list[dict[str, str]]:
    """Parse an Atom search feed from legislation.gov.uk."""
    root = ET.fromstring(xml_text)
    entries: list[dict[str, str]] = []
    for entry in root.findall("{http://www.w3.org/2005/Atom}entry"):
        title_el = entry.find("{http://www.w3.org/2005/Atom}title")
        id_el = entry.find("{http://www.w3.org/2005/Atom}id")
        upd_el = entry.find("{http://www.w3.org/2005/Atom}updated")
        sum_el = entry.find("{http://www.w3.org/2005/Atom}summary")
        web_url = ""
        xml_url = ""
        for link in entry.findall("{http://www.w3.org/2005/Atom}link"):
            rel = link.attrib.get("rel", "")
            ltype = link.attrib.get("type", "")
            href = link.attrib.get("href", "")
            if rel == "alternate" and ltype == "application/xml":
                xml_url = href
            elif not rel and href and "legislation.gov.uk" in href:
                web_url = href
        id_uri = _flatten_text(id_el) if id_el is not None else ""
        if not web_url and id_uri:
            web_url = id_uri.replace("/id/", "/", 1)
        if not xml_url and web_url:
            xml_url = f"{web_url.rstrip('/')}/data.xml"
        path = re.sub(r"^https?://www\.legislation\.gov\.uk/(?:id/)?", "", web_url or id_uri).strip("/")
        entries.append(
            {
                "title": _flatten_text(title_el) if title_el is not None else "",
                "path": path,
                "url": web_url.replace("http://", "https://", 1) if web_url else "",
                "xml_url": xml_url.replace("http://", "https://", 1) if xml_url else "",
                "updated": _flatten_text(upd_el) if upd_el is not None else "",
                "summary": _flatten_text(sum_el)[:300] if sum_el is not None else "",
            }
        )
        if len(entries) >= max_results:
            break
    return entries


def search_legislation(
    query: str,
    leg_type: str = "all",
    year: int | None = None,
    max_results: int = 10,
) -> dict[str, Any]:
    """Search UK statutes and statutory instruments on legislation.gov.uk."""
    q = query.strip()
    if not q:
        return {"error": "query cannot be empty"}
    lt = (leg_type or "all").strip().lower()
    params = {"title": q}
    if year:
        params["year"] = str(int(year))
    feed_url = f"{LEGISLATION_BASE}/{urllib.parse.quote(lt)}/data.feed?{urllib.parse.urlencode(params)}"
    resp = _http_get(feed_url)
    results = parse_legislation_feed(resp.text, max_results=max(1, min(20, int(max_results))))
    return {
        "status": "ok",
        "source": "legislation.gov.uk",
        "query": q,
        "feed_url": feed_url,
        "count": len(results),
        "results": results,
    }


def parse_legislation_xml(xml_text: str, max_chars: int = 5000) -> dict[str, Any]:
    """Extract statute title, metadata, and structured section/subsection text from CLML XML."""
    root = ET.fromstring(xml_text)
    title = ""
    description = ""
    valid_date = ""
    identifier = ""
    for elem in root.iter():
        tag = _local_tag(elem)
        if tag == "title" and not title:
            title = _flatten_text(elem)
        elif tag == "description" and not description:
            description = _flatten_text(elem)
        elif tag == "identifier" and not identifier:
            identifier = _flatten_text(elem)
        elif tag == "valid" and not valid_date:
            valid_date = _flatten_text(elem)

    lines: list[str] = []
    for elem in root.iter():
        tag = _local_tag(elem)
        if tag in ("P1", "P1group"):
            title_sub = next((c for c in elem if _local_tag(c) == "Title"), None)
            pnum = next((c for c in elem if _local_tag(c) == "Pnumber"), None)
            if title_sub is not None and _flatten_text(title_sub):
                prefix = f"s.{_flatten_text(pnum)} " if pnum is not None else ""
                heading = f"## {prefix}{_flatten_text(title_sub)}"
                if not lines or lines[-1] != heading:
                    lines.append(heading)
        elif tag in ("P2", "P3"):
            pnum = next((c for c in elem if _local_tag(c) == "Pnumber"), None)
            para = next((c for c in elem if _local_tag(c).endswith("para")), None)
            if para is not None:
                direct_texts = [
                    _flatten_text(c)
                    for c in para
                    if _local_tag(c) == "Text" and _flatten_text(c)
                ]
                if direct_texts:
                    num_str = f"({_flatten_text(pnum)}) " if pnum is not None else ""
                    lines.append(f"{num_str}{' '.join(direct_texts)}")
        elif tag == "Text" and elem.attrib.get("JarvisTop"):
            lines.append(_flatten_text(elem))

    if not lines:
        for elem in root.iter():
            if _local_tag(elem) == "Text":
                txt = _flatten_text(elem)
                if txt:
                    lines.append(txt)

    deduped: list[str] = []
    for ln in lines:
        if ln and (not deduped or deduped[-1] != ln):
            deduped.append(ln)
    body = "\n".join(deduped)
    truncated = len(body) > max_chars
    return {
        "title": title,
        "identifier": identifier.replace("http://", "https://", 1),
        "valid_as_of": valid_date,
        "description": description[:400],
        "text": body[:max_chars],
        "truncated": truncated,
    }


def read_legislation(
    citation_or_path: str,
    section: str = "",
    max_chars: int = 5000,
) -> dict[str, Any]:
    """Read full XML text for a UK Act or specific section from legislation.gov.uk."""
    raw = citation_or_path.strip()
    if not raw:
        return {"error": "citation_or_path cannot be empty"}

    if raw.startswith("http://") or raw.startswith("https://"):
        base_path = re.sub(r"^https?://www\.legislation\.gov\.uk/(?:id/)?", "", raw)
        base_path = re.sub(r"/data\.\w+$", "", base_path).strip("/")
    elif re.match(r"^(ukpga|uksi|asp|asc|anaw|nia|eur|eudr)/", raw, re.IGNORECASE):
        base_path = raw.strip("/").lower()
    else:
        search_res = search_legislation(raw, max_results=3)
        hits = search_res.get("results") or []
        if not hits:
            return {"error": f"No UK legislation matching '{raw}' found on legislation.gov.uk."}
        base_path = hits[0]["path"]

    sec = re.sub(r"^(?:s\.?|section)\s*", "", section.strip(), flags=re.I).strip("/")
    target_path = f"{base_path}/section/{sec}" if sec and "/section/" not in base_path else base_path
    xml_url = f"{LEGISLATION_BASE}/{target_path}/data.xml"
    web_url = f"{LEGISLATION_BASE}/{target_path}"
    resp = _http_get(xml_url)
    parsed = parse_legislation_xml(resp.text, max_chars=max(500, int(max_chars)))
    parsed["status"] = "ok"
    parsed["url"] = web_url
    parsed["xml_url"] = xml_url
    return parsed


def parse_caselaw_feed(xml_text: str, max_results: int = 8) -> list[dict[str, str]]:
    """Parse The National Archives Find Case Law Atom search feed."""
    root = ET.fromstring(xml_text)
    atom_ns = "{http://www.w3.org/2005/Atom}"
    tna_ns = "{https://caselaw.nationalarchives.gov.uk}"
    results: list[dict[str, str]] = []
    for entry in root.findall(f"{atom_ns}entry"):
        title_el = entry.find(f"{atom_ns}title")
        pub_el = entry.find(f"{atom_ns}published")
        author_el = entry.find(f"{atom_ns}author/{atom_ns}name")
        cite = ""
        slug = ""
        for ident in entry.findall(f"{tna_ns}identifier"):
            if ident.attrib.get("type") == "ukncn":
                cite = _flatten_text(ident)
                slug = ident.attrib.get("slug", "")
                break
        web_url = ""
        xml_url = ""
        pdf_url = ""
        for link in entry.findall(f"{atom_ns}link"):
            rel = link.attrib.get("rel", "")
            ltype = link.attrib.get("type", "")
            href = link.attrib.get("href", "")
            if rel == "alternate" and not ltype:
                web_url = href
            elif ltype == "application/akn+xml":
                xml_url = href
            elif ltype == "application/pdf":
                pdf_url = href
        resolved = resolve_neutral_citation(cite) if cite else None
        results.append(
            {
                "title": _flatten_text(title_el) if title_el is not None else "",
                "citation": cite,
                "court": _flatten_text(author_el) if author_el is not None else "",
                "date": (_flatten_text(pub_el)[:10] if pub_el is not None else ""),
                "slug": slug,
                "url": web_url,
                "xml_url": xml_url,
                "pdf_url": pdf_url,
                "bailii_url": resolved["bailii_url"] if resolved else "",
            }
        )
        if len(results) >= max_results:
            break
    return results


def search_caselaw(
    query: str,
    court: str = "",
    max_results: int = 8,
) -> dict[str, Any]:
    """Search UK judgments via National Archives Find Case Law and generate BAILII links."""
    q = query.strip()
    if not q:
        return {"error": "query cannot be empty"}
    params: dict[str, str] = {"query": q, "per_page": str(max(1, min(20, int(max_results))))}
    if court.strip():
        params["court"] = court.strip().lower()
    feed_url = f"{TNA_CASELAW_BASE}/atom.xml?{urllib.parse.urlencode(params)}"
    resp = _http_get(feed_url)
    cases = parse_caselaw_feed(resp.text, max_results=max(1, min(20, int(max_results))))
    bailii_search_url = f"{BAILII_BASE}/form/search_cases.html"
    cite_hit = resolve_neutral_citation(q)
    return {
        "status": "ok",
        "source": "caselaw.nationalarchives.gov.uk",
        "query": q,
        "count": len(cases),
        "results": cases,
        "bailii_direct": cite_hit,
        "bailii_search_url": bailii_search_url,
    }


def parse_caselaw_xml(xml_text: str, paragraph: str = "", max_chars: int = 6000) -> dict[str, Any]:
    """Parse Akoma Ntoso LegalDocML XML from Find Case Law into numbered paragraphs."""
    root = ET.fromstring(xml_text)
    title = ""
    date = ""
    court = ""
    cite = ""
    for elem in root.iter():
        tag = _local_tag(elem)
        if tag == "FRBRname" and not title:
            title = elem.attrib.get("value", "")
        elif tag == "FRBRdate" and elem.attrib.get("name") == "judgment" and not date:
            date = elem.attrib.get("date", "")
        elif tag == "court" and not court:
            court = _flatten_text(elem)
        elif tag == "cite" and not cite:
            cite = _flatten_text(elem)

    paras: list[str] = []
    for elem in root.iter():
        if _local_tag(elem) == "paragraph":
            num_el = next((c for c in elem if _local_tag(c) == "num"), None)
            num_txt = _flatten_text(num_el) if num_el is not None else ""
            content_el = next((c for c in elem if _local_tag(c) == "content"), elem)
            body_txt = " ".join(
                _flatten_text(c) for c in content_el if _local_tag(c) == "p" and _flatten_text(c)
            )
            if not body_txt:
                body_txt = _flatten_text(content_el)
                if num_txt and body_txt.startswith(num_txt):
                    body_txt = body_txt[len(num_txt):].strip()
            if body_txt:
                line = f"[{num_txt}] {body_txt}" if num_txt else body_txt
                paras.append(line)

    if not paras:
        for elem in root.iter():
            if _local_tag(elem) == "p":
                txt = _flatten_text(elem)
                if txt:
                    paras.append(txt)

    if paragraph.strip():
        target = paragraph.strip().strip("[]")
        filtered = [p for p in paras if p.startswith(f"[{target}]") or f"[{target}." in p]
        if filtered:
            paras = filtered

    joined = "\n\n".join(paras)
    return {
        "title": title,
        "citation": cite,
        "court": court,
        "date": date,
        "paragraph_count": len(paras),
        "text": joined[:max_chars],
        "truncated": len(joined) > max_chars,
    }


def read_caselaw(
    citation_or_url: str,
    paragraph: str = "",
    max_chars: int = 6000,
) -> dict[str, Any]:
    """Fetch and parse a UK judgment by neutral citation, slug, URL, or case name."""
    raw = citation_or_url.strip()
    if not raw:
        return {"error": "citation_or_url cannot be empty"}

    resolved = resolve_neutral_citation(raw)
    if resolved:
        xml_url = resolved["tna_xml_url"]
        web_url = resolved["tna_url"]
    elif raw.startswith("https://caselaw.nationalarchives.gov.uk") or raw.startswith("http://caselaw.nationalarchives.gov.uk"):
        clean = re.sub(r"/data\.xml$", "", raw).rstrip("/")
        web_url = clean.replace("http://", "https://", 1)
        xml_url = f"{web_url}/data.xml"
    elif re.match(r"^(uksc|ukpc|ewca|ewhc|ewcop|ewfc|ukut|ukftt)/", raw, re.IGNORECASE):
        slug = raw.strip("/").lower()
        web_url = f"{TNA_CASELAW_BASE}/{slug}"
        xml_url = f"{web_url}/data.xml"
    else:
        hits = search_caselaw(raw, max_results=3).get("results") or []
        if not hits:
            return {
                "error": f"No judgment found on Find Case Law for '{raw}'.",
                "bailii_search_url": f"{BAILII_BASE}/form/search_cases.html",
            }
        xml_url = hits[0]["xml_url"]
        web_url = hits[0]["url"]

    try:
        resp = _http_get(xml_url)
    except httpx.HTTPStatusError as exc:
        if resolved and exc.response.status_code == 404:
            return {
                "error": (
                    f"{resolved['citation']} is not available in Find Case Law XML (pre-2003 or unreported on TNA). "
                    f"Open BAILII directly in the browser: {resolved['bailii_url']}"
                ),
                "bailii_url": resolved["bailii_url"],
            }
        raise

    parsed = parse_caselaw_xml(resp.text, paragraph=paragraph, max_chars=max(500, int(max_chars)))
    parsed["status"] = "ok"
    parsed["url"] = web_url
    parsed["xml_url"] = xml_url
    if resolved:
        parsed["bailii_url"] = resolved["bailii_url"]
    return parsed


def bailii_lookup(citation_or_query: str) -> dict[str, Any]:
    """Resolve BAILII case URLs by neutral citation and cross-check Find Case Law availability."""
    raw = citation_or_query.strip()
    if not raw:
        return {"error": "citation_or_query cannot be empty"}
    resolved = resolve_neutral_citation(raw)
    tna_res = search_caselaw(raw, max_results=5)
    return {
        "status": "ok",
        "query": raw,
        "bailii_direct_url": resolved["bailii_url"] if resolved else "",
        "bailii_search_url": f"{BAILII_BASE}/form/search_cases.html",
        "note": (
            "BAILII blocks automated CLI/bot scraping via robots.txt/403; use open_url or Playwright "
            "browser_navigate on bailii_direct_url for historical/pre-2003 judgments, or read modern "
            "2003+ judgments directly via National Archives XML below."
        ),
        "national_archives_matches": tna_res.get("results", []),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="UK legal research CLI (legislation.gov.uk, TNA Find Case Law, BAILII)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_leg = sub.add_parser("statutes", help="Search UK legislation on legislation.gov.uk")
    p_leg.add_argument("query")
    p_leg.add_argument("--type", default="all")
    p_leg.add_argument("--year", type=int, default=None)

    p_read_leg = sub.add_parser("statute", help="Read Act or section XML from legislation.gov.uk")
    p_read_leg.add_argument("target")
    p_read_leg.add_argument("--section", default="")

    p_cases = sub.add_parser("cases", help="Search UK case law on Find Case Law")
    p_cases.add_argument("query")
    p_cases.add_argument("--court", default="")

    p_case = sub.add_parser("case", help="Read judgment by neutral citation, slug, or name")
    p_case.add_argument("target")
    p_case.add_argument("--para", default="")

    p_bailii = sub.add_parser("bailii", help="Resolve BAILII URLs & check Find Case Law matches")
    p_bailii.add_argument("query")

    args = parser.parse_args(argv)
    if args.cmd == "statutes":
        res = search_legislation(args.query, leg_type=args.type, year=args.year)
    elif args.cmd == "statute":
        res = read_legislation(args.target, section=args.section)
    elif args.cmd == "cases":
        res = search_caselaw(args.query, court=args.court)
    elif args.cmd == "case":
        res = read_caselaw(args.target, paragraph=args.para)
    else:
        res = bailii_lookup(args.query)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
