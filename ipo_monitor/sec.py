"""Read-only SEC access with complete discovery and primary-document isolation.

EFTS is the endpoint used by SEC's full-text-search page, not a versioned API.
Unexpected schemas and incomplete searches are errors, never empty successes.
"""
from __future__ import annotations

import json
import re
import time
from collections import Counter
from dataclasses import replace
from datetime import date, timedelta
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from http.client import IncompleteRead
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .models import Filing, IssuerHistory

REGISTRATIONS = frozenset({"S-1", "F-1"})
AMENDMENTS = frozenset({"S-1/A", "F-1/A"})
FINALS = frozenset({"424B1", "424B3", "424B4"})
FORMS = REGISTRATIONS | AMENDMENTS | FINALS
AGENTS = ("Transhare", "VStock", "V Stock")
ACCESSION = re.compile(r"^\d{10}-\d{2}-\d{6}$")
MAX_BYTES = 35 * 1024 * 1024
SEC_HOSTS = {"www.sec.gov", "data.sec.gov", "efts.sec.gov"}


class SecError(RuntimeError):
    """The SEC result could not be verified completely."""


class SecAccessLimit(SecError):
    """Do not issue more searches on this connection."""


class SecUnavailable(SecError):
    """Network or HTTP 5xx failure after the transport retry budget."""


class SearchPageError(SecError):
    """A transient search response failed validation after same-page retries."""


def valid_document(name: str) -> bool:
    return bool(name and re.fullmatch(r"[A-Za-z0-9_./-]+", name)
                and not name.startswith("/") and ".." not in name.split("/"))


class _SecRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlparse(newurl)
        if target.scheme != "https" or target.hostname not in SEC_HOSTS:
            raise SecError("SEC redirected outside official hosts; no document was accepted.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _fetch(url: str, headers: dict, timeout: int) -> tuple[int, dict, bytes]:
    request = Request(url, headers=headers)
    try:
        with build_opener(_SecRedirect()).open(request, timeout=timeout) as response:
            body = response.read(MAX_BYTES + 1)
            if len(body) > MAX_BYTES:
                raise SecError("SEC document exceeds the safe download limit; review required.")
            return response.status, dict(response.headers), body
    except HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read(4096)


class _IndexParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows = []
        self.cells = []
        self.cell = None
        self.hrefs = []

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.cells, self.hrefs = [], []
        elif tag == "td":
            self.cell = []
        elif tag == "a" and self.cell is not None:
            href = dict(attrs).get("href", "")
            self.hrefs.append(href)

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag == "td" and self.cell is not None:
            self.cells.append(" ".join("".join(self.cell).split()))
            self.cell = None
        elif tag == "tr" and self.cells:
            self.rows.append((self.cells, self.hrefs))


def correct_primary(sec, filing: Filing) -> Filing:
    """Some SEC submissions point to a fee exhibit instead of the prospectus.

    Resolve only the exact form in the same accession. A keyword match in
    an exhibit is never authorization to treat the exhibit as the filing.
    """
    if filing.primary_document and not re.search(
            r"(?:ex(?:hibit)?[-_.]?(?:filing[-_.]?)?fees?|filing[-_.]?fees?|ex[-_.]?107)(?:[_.-]|$)",
            filing.primary_document, re.I):
        return filing
    index = _IndexParser()
    index.feed(sec.text(filing.index_url))
    names = set()
    for cells, hrefs in index.rows:
        if len(cells) < 4 or cells[3].upper() != filing.form or not hrefs:
            continue
        href = re.sub(r"^/ix(?:viewer/doc/action)?[?]doc=", "", hrefs[0])
        if href.startswith("/Archives/"):
            href = "https://www.sec.gov" + href
        prefix = filing.directory_url + "/"
        if href.startswith(prefix) and valid_document(href[len(prefix):]):
            names.add(href[len(prefix):])
    if len(names) != 1 or filing.primary_document in names:
        raise SecError("Missing or ambiguous primary form in the SEC filing index.")
    return replace(filing, primary_document=names.pop())


class SecClient:
    def __init__(self, user_agent: str, *, fetch: Callable = _fetch,
                 sleep: Callable = time.sleep, clock: Callable = time.monotonic,
                 delay: float = 0.7, retries: int = 4, check_finals: bool = False):
        if not user_agent or ("@" not in user_agent and "https://" not in user_agent) or any(c in user_agent for c in "\r\n"):
            raise ValueError("SEC_USER_AGENT must identify the monitor and provide a contact address.")
        self.user_agent = user_agent
        self.fetch, self.sleep, self.clock = fetch, sleep, clock
        self.delay, self.retries = max(0.11, delay), retries
        self.last_request = -100.0
        self.requests = 0
        self._histories: dict[str, IssuerHistory] = {}
        self.check_finals = check_finals
        self.coverage: list[dict] = []
        self.coverage_errors: list[str] = []
        self._recent: dict[str, Filing] = {}
        self._recent_end: date | None = None

    def _get(self, url: str) -> bytes:
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.hostname not in SEC_HOSTS:
            raise SecError("Refusing a document outside official SEC hosts.")
        limited, status = False, 0
        for attempt in range(self.retries):
            self.sleep(max(0.0, self.delay - (self.clock() - self.last_request)))
            self.last_request = self.clock()
            self.requests += 1
            try:
                status, headers, body = self.fetch(url, {
                    "User-Agent": self.user_agent,
                    "Accept": "application/json,text/html,application/xml,text/plain;q=0.9,*/*;q=0.5",
                }, 35)
            except (URLError, TimeoutError, OSError, IncompleteRead):
                status, headers, body = 0, {}, b""
            limited |= status == 429
            if status == 200:
                length = next((v for k, v in headers.items() if k.lower() == "content-length"), None)
                if body and (length is None or str(length) == str(len(body))):
                    head = body[:4096].lower()
                    if any(token in head for token in (b"your request originates from an undeclared",
                                                       b"request rate threshold exceeded",
                                                       b"<title>access denied")):
                        raise SecAccessLimit("SEC returned an access notice in place of a document.")
                    return body
                status = 0  # empty or cut short, even with HTTP 200
            if status not in {0, 429, 500, 502, 503, 504}:
                if status == 403:
                    message = body.lower()
                    issue = "access denied"
                    if b"undeclared automated tool" in message:
                        issue = "automated request declaration or network policy"
                    elif b"request rate threshold" in message:
                        issue = "network rate threshold"
                    raise SecAccessLimit(f"SEC HTTP 403 from {parsed.hostname} ({issue}). Check SEC contact and host eligibility.")
                raise SecError(f"SEC HTTP {status} from {parsed.hostname}; scan is incomplete.")
            if attempt + 1 < self.retries:
                wait = float(2 ** (attempt + 1))
                retry = next((v for k, v in headers.items() if k.lower() == "retry-after"), None)
                if retry is not None:
                    try:
                        wait = max(wait, float(retry))
                    except (ValueError, TypeError):
                        try:
                            from datetime import datetime, timezone
                            wait = max(wait, (parsedate_to_datetime(str(retry)) - datetime.now(timezone.utc)).total_seconds())
                        except (ValueError, TypeError):
                            pass
                if wait > 60:
                    raise SecAccessLimit("SEC requested a longer cooldown; retry on the next run.")
                self.sleep(wait)
        if limited:
            raise SecAccessLimit("SEC requested a cooldown. Stop this search.")
        reason = f"HTTP {status}" if status else "network or incomplete body"
        raise SecUnavailable(f"SEC requests exhausted for {parsed.hostname} ({reason}).")

    def public_bytes(self, url: str) -> bytes:
        """Reuse SEC identification, pacing, host checks and safe retries for XML."""
        return self._get(url)

    def json(self, url: str) -> dict:
        try:
            value = json.loads(self._get(url))
        except (ValueError, UnicodeError) as exc:
            raise SecError("SEC returned invalid JSON; scan is incomplete.") from exc
        if not isinstance(value, dict):
            raise SecError("Unexpected SEC JSON structure; scan is incomplete.")
        return value

    def text(self, url: str) -> str:
        return self._get(url).decode("utf-8", errors="replace")

    def search(self, start: date, end: date, *, forms=FORMS) -> list[Filing]:
        if not forms or not set(forms).issubset(FORMS):
            raise ValueError("Unsupported SEC search form.")
        if start > end:
            raise ValueError("Search start must not follow end.")
        forms = frozenset(forms)
        filings: dict[str, Filing] = {}
        # EFTS can return ONLY amendments with an exact total and no errors
        # when /A is mixed with original registrations or final prospectuses.
        # Query the families independently. Root searches can ALSO return /A.
        for family in (REGISTRATIONS, AMENDMENTS, FINALS):
            requested = forms & family
            if not requested:
                continue
            for agent in AGENTS:
                batch = self._checked_hits(agent, start, end, requested)
                for filing in batch:
                    if filing.form not in forms:
                        continue
                    previous = filings.setdefault(filing.key, filing)
                    if (previous.form, previous.filed) != (filing.form, filing.filed):
                        raise SecError("SEC searches disagree about the same filing.")
        if self.check_finals and {"424B1", "424B4"} <= forms:
            if self._recent_end != end:
                self._recent_end = end
                self._recent = self._check_recent(end, filings)
            for key, filing in self._recent.items():
                if start.isoformat() <= filing.filed <= end.isoformat():
                    filings.setdefault(key, filing)
        return sorted(filings.values(), key=lambda f: (f.filed, f.accepted_at, f.accession), reverse=True)

    def _checked_hits(self, agent, start, end, forms):
        batch = {}
        for hit in self._search_window(agent, start, end, forms):
            filing = self._from_hit(hit)
            if filing.form not in forms and not (filing.form in AMENDMENTS and filing.form[:-2] in forms):
                raise SecError("SEC returned a filing outside the requested form family.")
            if not (start.isoformat() <= filing.filed <= end.isoformat()):
                raise SecError("SEC search returned a filing outside its requested date window.")
            old = batch.setdefault(filing.key, filing)
            if (old.form, old.filed) != (filing.form, filing.filed):
                raise SecError("SEC documents disagree about their filing identity.")
        self.coverage.append(dict(agent=agent or "all issuers", start=start.isoformat(), end=end.isoformat(),
                                  requested=sorted(forms), counts=dict(Counter(f.form for f in batch.values()))))
        return batch.values()

    def _check_recent(self, end, known):
        """Cross-check recent B1/B4 by form without requiring a keyword hit.

        Only use the canonical primary document for the fallback. It must still
        pass the same role and IPO review. Make gaps visible without blocking
        delivery of independently verified cards.
        """
        found = {}
        try:
            rows = self._checked_hits("", end - timedelta(days=13), end, {"424B1", "424B4"})
        except (SecError, ValueError) as exc:
            self.coverage_errors.append(f"Recent final search incomplete: {exc}")
            return found
        indexed = {f.accession for f in rows}
        expected = {f.accession for f in known.values() if f.form in {"424B1", "424B4"}
                    and (end - timedelta(days=13)).isoformat() <= f.filed <= end.isoformat()}
        if not expected.issubset(indexed):
            self.coverage_errors.append("Form-only SEC query omitted a known recent prospectus.")
        for filing in rows:
            if filing.key in known:
                continue
            try:
                primary = self.resolve(filing, self.history(filing.cik))
                content = re.sub(r"<[^<>]{1,8192}>", " ", self.document(primary))
                if re.search(r"\b(?:transhare|v[\s-]*stock\s+transfer)\b", content, re.I):
                    found[filing.key] = primary
            except (SecError, ValueError) as exc:
                self.coverage_errors.append(f"{filing.key} · {exc}")
        self.coverage[-1]["additional_matches"] = sorted(found)
        return found

    def _search_page(self, params):
        """Retry only malformed or incomplete search envelopes on the same page.

        EDGAR sometimes returns a JSON error with HTTP 200 in the middle of
        pagination. Never advance an offset or treat that as an empty result.
        The transport handles HTTP status codes, access notices and cooldowns.
        """
        url = "https://efts.sec.gov/LATEST/search-index?" + urlencode(params)
        for attempt in range(3):
            try:
                data = self.json(url)
            except SecError as exc:
                if not str(exc).startswith(("SEC returned invalid JSON", "Unexpected SEC JSON structure")):
                    raise
                data = {}
            notice = str(data.get("message") or data.get("error") or "")[:500].lower()
            if any(k in notice for k in ("forbidden", "access denied", "too many requests", "rate limit",
                                          "unauthorized", "throttl")):
                raise SecAccessLimit("SEC reported an access limit. Wait for the next scheduled attempt.")
            shards = data.get("_shards", {})
            envelope = data.get("hits")
            if data.get("timed_out") or not isinstance(shards, dict) or shards.get("failed", 0):
                problem = "timed out or reported failed shards"
            elif data.get("error") or not isinstance(envelope, dict) or not isinstance(envelope.get("hits"), list):
                problem = "returned an invalid search response"
            else:
                return envelope
            if attempt < 2:
                self.sleep(2 ** (attempt + 1))
        scope = params["forms"] or "all forms"
        raise SearchPageError(f"SEC search {problem} for {scope} at offset {params['from']} "
                       "after three attempts. No coverage recorded.")

    def _search_window(self, agent: str, start: date, end: date, forms=FORMS, *, ciks=()) -> list[dict]:
        try:
            return self._exact_window(agent, start, end, forms, ciks=ciks)
        except (SearchPageError, SecUnavailable) as exc:
            # Retry a failed batch once as two independently complete queries.
            # Do not retain partial pages or split on access/cooldown errors.
            if len(ciks) > 1:
                pivot = len(ciks) // 2
                parts = [(start, end, ciks[:pivot]), (start, end, ciks[pivot:])]
            elif start < end:
                pivot = start + (end - start) // 2
                parts = [(start, pivot, ciks), (pivot + timedelta(days=1), end, ciks)]
            elif isinstance(exc, SecUnavailable):
                # A single-day search has no smaller date partition. Retry
                # that same bounded search once after a longer quiet period.
                self.sleep(16)
                return self._exact_window(agent, start, end, forms, ciks=ciks)
            else:
                raise
            self.sleep(10)
            result = []
            for first, last, group in parts:
                subset = self._exact_window(agent, first, last, forms, ciks=group)
                for hit in subset:
                    source = hit.get("_source", {})
                    subjects = {str(c).zfill(10) for c in source.get("ciks", [])}
                    if (not first.isoformat() <= str(source.get("file_date","")) <= last.isoformat()
                            or (group and not subjects.intersection(group))):
                        raise SecError("SEC returned a result outside a recovery query.")
                result.extend(subset)
            return result

    def _exact_window(self, agent, start, end, forms, *, ciks):
        offset, total, result, fingerprints = 0, None, [], set()
        while total is None or offset < total:
            params = {"q": f'"{agent}"', "dateRange": "custom", "startdt": start.isoformat(),
                      "enddt": end.isoformat(), "forms": ",".join(sorted(forms)), "from": offset, "size": 100}
            if ciks:
                params["ciks"] = ",".join(ciks)
            envelope = self._search_page(params)
            count = envelope.get("total")
            relation = count.get("relation", "eq") if isinstance(count, dict) else "eq"
            prior_total = total
            total = count.get("value") if isinstance(count, dict) else count
            if prior_total is not None and prior_total != total:
                raise SecError("SEC results changed during pagination. Retry the scan.")
            if type(total) is not int or total < 0 or relation not in {"eq", "gte"}:
                raise SecError("SEC search omitted its result count.")
            if total >= 10000 or relation == "gte":
                if start == end:
                    raise SecError("SEC search exceeded the result window for one day; manual review needed.")
                mid = start + timedelta(days=(end - start).days // 2)
                return (self._search_window(agent, start, mid, forms, ciks=ciks)
                        + self._search_window(agent, mid + timedelta(days=1), end, forms, ciks=ciks))
            hits = envelope["hits"]
            if any(not isinstance(hit, dict) for hit in hits):
                raise SecError("SEC returned a malformed search hit.")
            if not hits:
                if offset < total:
                    raise SecError("SEC pagination ended before all results were received.")
                break
            fingerprint = tuple(str(h.get("_id", "")) for h in hits)
            if (len(set(fingerprint)) != len(hits) or "" in fingerprint
                    or offset + len(hits) > total or fingerprints.intersection(fingerprint)):
                raise SecError("SEC repeated a search page; coverage is incomplete.")
            fingerprints.update(fingerprint)
            result.extend(hits)
            # SEC may ignore size. Advance by returned documents, not our request.
            offset += len(hits)
            if offset > 10000:
                raise SecError("SEC pagination exceeded its documented search window.")
        return result

    def listing_hits(self, start, end, *, name="", form="", ciks=(), details=None):
        """Exact issuer and date checks for exchange filings and separate agent searches.

        An empty forms parameter searches every indexed form, including POS AM,
        10-12B, annual reports, current reports and prospectus supplements.
        """
        if (start > end or form not in {"", "8-A12B", "10-12B", "CERT"}
                or name not in (*AGENTS, "") or bool(name) == bool(form)
                or any(not re.fullmatch(r"\d{10}", c) for c in ciks)):
            raise ValueError("Invalid exchange discovery request.")
        try:
            query = "V Stock Transfer" if name == "V Stock" else name
            hits = self._search_window(query, start, end, (form,) if form else (), ciks=ciks)
        except SecError as exc:
            # Equal relevance scores can move a boundary document to both
            # pages. Re-read two smaller complete ranges, never drop a page.
            if start == end or "repeated a search page" not in str(exc):
                raise
            mid = start + (end - start) // 2
            args = dict(name=name, form=form, ciks=ciks, details=details)
            return (self.listing_hits(start, mid, **args)
                    + self.listing_hits(mid + timedelta(days=1), end, **args))
        rows = []
        for hit in hits:
            d = hit.get("_source", {})
            ids = d.get("ciks")
            kind, acc, day = d.get("form"), d.get("adsh"), d.get("file_date")
            if (not isinstance(ids, list) or not ids or not all(
                    re.fullmatch(r"\d{1,10}", str(c)) and int(c) for c in ids)
                    or not isinstance(kind, str) or not kind or not ACCESSION.fullmatch(acc or "")
                    or not start <= date.fromisoformat(day) <= end
                    or (form and kind not in {form, form + "/A"})):
                raise SecError("Invalid exchange discovery identity.")
            subjects = {str(c).zfill(10) for c in ids}
            if ciks and not subjects.intersection(ciks):
                raise SecError("SEC ignored an issuer scope in exchange discovery.")
            # Secondary issuers in an exhibit are not proof of the agent role.
            # Only a matching primary issuer can provide that evidence below.
            if name:
                subjects = {str(ids[0]).zfill(10)}
            for cik in subjects:
                if not ciks or cik in ciks:
                    filing = Filing(cik, acc, kind, day)
                    rows.append(filing)
                    if details is not None:
                        names = d.get("display_names") or []
                        idx = next(i for i, value in enumerate(ids) if str(value).zfill(10) == cik)
                        label = names[idx] if isinstance(names, list) and idx < len(names) else ""
                        label = re.sub(r"\s*\(CIK.*$", "", str(label)).strip()
                        prefix = acc + ":"
                        identifier = str(hit.get("_id", ""))
                        doc = identifier[len(prefix):] if identifier.startswith(prefix) else ""
                        # Preserve the actual matching attachment separately.
                        # An exhibit must never replace a primary prospectus.
                        if not valid_document(doc) or len(doc) > 165:
                            doc = ""
                        details.setdefault(filing.key, (label, doc))
        self.coverage.append(dict(agent=name or "all issuers", start=start.isoformat(),
                                  end=end.isoformat(), requested=[form or "all forms"],
                                  issuer_count=len(ciks), listing_hits=len(rows)))
        return rows

    @staticmethod
    def _from_hit(hit: dict) -> Filing:
        if not isinstance(hit, dict) or not isinstance(hit.get("_source"), dict):
            raise SecError("SEC returned a malformed search hit.")
        source = hit.get("_source", {})
        ciks = source.get("ciks", [])
        if not isinstance(ciks, list):
            raise SecError("SEC returned malformed issuer identifiers.")
        cik = str(ciks[0]) if ciks else str(source.get("cik", ""))
        accession = source.get("adsh") or str(hit.get("_id", "")).split(":")[0]
        filed = source.get("file_date", "")
        form = source.get("form", "")
        if form not in FORMS:
            roots = [v for v in source.get("root_forms", []) if v in FORMS]
            if len(roots) != 1:
                raise SecError("SEC hit has no supported underlying registration form.")
            form = roots[0]
        if not re.fullmatch(r"\d{1,10}", cik) or not int(cik) or not ACCESSION.fullmatch(str(accession)):
            raise SecError("SEC search returned an invalid accession or CIK.")
        try:
            date.fromisoformat(filed)
        except (ValueError, TypeError) as exc:
            raise SecError("SEC search returned an invalid filing date.") from exc
        company = str((source.get("display_names") or [""])[0])
        company = re.sub(r"\s*\(CIK.*$", "", company).strip()
        nums = source.get("file_num") or []
        return Filing(cik.zfill(10), accession, form, filed,
                      file_number=str(nums[0]) if nums else "", company=company)

    @staticmethod
    def _rows(cik: str, name: str, data: dict) -> list[Filing]:
        if not isinstance(data, dict):
            raise SecError("Malformed issuer submission history.")
        accessions = data.get("accessionNumber")
        if not isinstance(accessions, list):
            raise SecError("Issuer submission history omitted accession numbers.")
        n = len(accessions)
        for key in ("form", "filingDate", "primaryDocument"):
            if not isinstance(data.get(key), list) or len(data[key]) != n:
                raise SecError("Issuer history has inconsistent column lengths.")
        result = []
        def optional(key, i):
            values = data.get(key) or []
            return str(values[i] or "") if i < len(values) else ""
        for i, accession in enumerate(accessions):
            if not ACCESSION.fullmatch(str(accession)):
                raise SecError("Invalid accession in issuer history.")
            filed = str(data["filingDate"][i])
            try:
                date.fromisoformat(filed)
            except ValueError as exc:
                raise SecError("Invalid filing date in issuer history.") from exc
            primary = str(data["primaryDocument"][i] or "")
            if primary and not valid_document(primary):
                raise SecError("Invalid primary document path in issuer history.")
            result.append(Filing(cik, accession, str(data["form"][i]).upper(), filed, primary,
                                 optional("fileNumber", i), optional("acceptanceDateTime", i), name))
        return result

    def history(self, cik: str, *, since: date | None = None) -> IssuerHistory:
        cik = str(cik).zfill(10)
        if cik in self._histories:
            return self._histories[cik]
        if not re.fullmatch(r"\d{10}", cik) or not int(cik):
            raise SecError("Invalid issuer CIK.")
        data = self.json(f"https://data.sec.gov/submissions/CIK{cik}.json")
        if str(data.get("cik", "")).zfill(10) != cik or not data.get("name"):
            raise SecError("Issuer metadata does not match the requested CIK.")
        filings = data.get("filings", {})
        rows = self._rows(cik, data["name"], filings.get("recent"))
        archives = filings.get("files", [])
        if not isinstance(archives, list) or len(archives) > 100:
            raise SecError("Issuer history archive list is malformed or unusually large.")
        for archive in archives:
            if not isinstance(archive, dict):
                raise SecError("Malformed SEC history archive entry.")
            name = archive.get("name", "")
            if not isinstance(name, str) or not re.fullmatch(rf"CIK{cik}-submissions-\d+\.json", name):
                raise SecError("Unexpected SEC history archive name.")
            if since and archive.get("filingTo") and date.fromisoformat(archive["filingTo"]) < since:
                continue
            older = self.json("https://data.sec.gov/submissions/" + name)
            rows.extend(self._rows(cik, data["name"], older))
        unique = {f.key: f for f in rows}
        history = IssuerHistory(cik, data["name"], sorted(unique.values(), key=lambda f: (f.filed, f.accepted_at, f.accession), reverse=True),
                                [str(x) for x in data.get("tickers", []) if x],
                                [str(x) for x in data.get("exchanges", []) if x], True)
        if since is None:
            self._histories[cik] = history
        else:
            history.complete = False  # only for exchange lookups, never IPO eligibility
        return history

    def resolve(self, filing: Filing, history: IssuerHistory) -> Filing:
        for canonical in history.filings:
            if canonical.accession == filing.accession:
                if (canonical.form not in FORMS or canonical.form != filing.form
                        or canonical.filed != filing.filed or canonical.cik != filing.cik):
                    raise SecError("SEC search and issuer history disagree on form, date or issuer.")
                return correct_primary(self, canonical)
        raise SecError("Search hit is not yet in issuer submissions; it will be retried.")

    def document(self, filing: Filing) -> str:
        if filing.primary_document:
            if not valid_document(filing.primary_document):
                raise SecError("Unsafe primary document path.")
            return self.text(filing.url)
        index = _IndexParser()
        index.feed(self.text(filing.index_url))
        for cells, hrefs in index.rows:
            # EDGAR document table: Seq, Description, Document, Type, Size.
            if len(cells) < 4 or cells[3].strip().upper() != filing.form or not hrefs:
                continue
            href = hrefs[0]
            if href.startswith("/Archives/"):
                href = "https://www.sec.gov" + href
            if href.startswith(filing.directory_url + "/") and valid_document(href[len(filing.directory_url) + 1:]):
                return self.text(href)
        # Isolate the exact form in an SGML submission; never concatenate exhibits.
        submission = self.text(f"{filing.directory_url}/{filing.accession}.txt")
        for match in re.finditer(r"<DOCUMENT>(.*?)</DOCUMENT>", submission, re.I | re.S):
            section = match.group(1)
            kind = re.search(r"<TYPE>\s*([^\r\n<]+)", section, re.I)
            text = re.search(r"<TEXT>(.*?)</TEXT>", section, re.I | re.S)
            if kind and kind.group(1).strip().upper() == filing.form and text:
                return text.group(1)
        raise SecError("No exact primary prospectus could be isolated; review required.")
