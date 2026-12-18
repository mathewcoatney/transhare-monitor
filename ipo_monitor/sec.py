"""Read-only SEC access with complete discovery and primary-document isolation.

EFTS is the endpoint used by SEC's full-text-search page, not a versioned API.
Unexpected schemas and incomplete searches are errors, never empty successes.
"""
from __future__ import annotations

import json
import re
import time
from datetime import date, timedelta
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .models import Filing, IssuerHistory

FORMS = frozenset({"S-1", "F-1", "S-1/A", "F-1/A", "424B4"})
AGENTS = ("Transhare", "VStock", "V Stock")
ACCESSION = re.compile(r"^\d{10}-\d{2}-\d{6}$")
MAX_BYTES = 35 * 1024 * 1024
SEC_HOSTS = {"www.sec.gov", "data.sec.gov", "efts.sec.gov"}


class SecError(RuntimeError):
    """The SEC result could not be verified completely."""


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


class SecClient:
    def __init__(self, user_agent: str, *, fetch: Callable = _fetch,
                 sleep: Callable = time.sleep, clock: Callable = time.monotonic,
                 delay: float = 0.7, retries: int = 4):
        if not user_agent or ("@" not in user_agent and "https://" not in user_agent) or any(c in user_agent for c in "\r\n"):
            raise ValueError("SEC_USER_AGENT must identify the monitor and provide a contact address.")
        self.user_agent = user_agent
        self.fetch, self.sleep, self.clock = fetch, sleep, clock
        self.delay, self.retries = max(0.11, delay), retries
        self.last_request = -100.0
        self.requests = 0
        self._histories: dict[str, IssuerHistory] = {}

    def _get(self, url: str) -> bytes:
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.hostname not in SEC_HOSTS:
            raise SecError("Refusing a document outside official SEC hosts.")
        for attempt in range(self.retries):
            self.sleep(max(0.0, self.delay - (self.clock() - self.last_request)))
            self.last_request = self.clock()
            self.requests += 1
            try:
                status, headers, body = self.fetch(url, {
                    "User-Agent": self.user_agent,
                    "Accept": "application/json,text/html,application/xml,text/plain;q=0.9,*/*;q=0.5",
                }, 35)
            except (URLError, TimeoutError, OSError):
                status, headers, body = 0, {}, b""
            if status == 200:
                if not body:
                    raise SecError(f"Empty SEC response from {parsed.hostname}.")
                return body
            if status not in {0, 429, 500, 502, 503, 504}:
                if status == 403:
                    message = body.lower()
                    issue = "access denied"
                    if b"undeclared automated tool" in message:
                        issue = "automated request declaration or network policy"
                    elif b"request rate threshold" in message:
                        issue = "network rate threshold"
                    raise SecError(f"SEC HTTP 403 from {parsed.hostname} ({issue}). Check SEC contact and host eligibility.")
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
                    raise SecError("SEC requested a longer cooldown; retry on the next run.")
                self.sleep(wait)
        raise SecError(f"SEC requests exhausted for {parsed.hostname}; scan is incomplete.")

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
        filings: dict[str, Filing] = {}
        for agent in AGENTS:
            for hit in self._search_window(agent, start, end, forms):
                filing = self._from_hit(hit)
                if filing.form not in forms:
                    raise SecError("SEC returned a filing outside the requested forms.")
                if not (start.isoformat() <= filing.filed <= end.isoformat()):
                    raise SecError("SEC search returned a filing outside its requested date window.")
                filings[filing.key] = filing
        return sorted(filings.values(), key=lambda f: (f.filed, f.accepted_at, f.accession), reverse=True)

    def _search_window(self, agent: str, start: date, end: date, forms=FORMS) -> list[dict]:
        offset, total, result, fingerprints = 0, None, [], set()
        while total is None or offset < total:
            params = {"q": f'"{agent}"', "dateRange": "custom", "startdt": start.isoformat(),
                      "enddt": end.isoformat(), "forms": ",".join(sorted(forms)), "from": offset, "size": 100}
            data = self.json("https://efts.sec.gov/LATEST/search-index?" + urlencode(params))
            if data.get("timed_out") or data.get("_shards", {}).get("failed", 0):
                raise SecError("SEC full-text search timed out or reported failed shards.")
            envelope = data.get("hits")
            if not isinstance(envelope, dict) or not isinstance(envelope.get("hits"), list):
                raise SecError("SEC search result schema changed; no coverage was recorded.")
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
                return self._search_window(agent, start, mid, forms) + self._search_window(agent, mid + timedelta(days=1), end, forms)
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

    def history(self, cik: str) -> IssuerHistory:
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
            older = self.json("https://data.sec.gov/submissions/" + name)
            rows.extend(self._rows(cik, data["name"], older))
        unique = {f.key: f for f in rows}
        history = IssuerHistory(cik, data["name"], sorted(unique.values(), key=lambda f: (f.filed, f.accepted_at, f.accession), reverse=True),
                                [str(x) for x in data.get("tickers", []) if x],
                                [str(x) for x in data.get("exchanges", []) if x], True)
        self._histories[cik] = history
        return history

    def resolve(self, filing: Filing, history: IssuerHistory) -> Filing:
        for canonical in history.filings:
            if canonical.accession == filing.accession:
                if canonical.form not in FORMS:
                    raise SecError("Search hit is not a supported primary registration filing.")
                return canonical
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
