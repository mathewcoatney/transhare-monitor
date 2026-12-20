"""Exchange changes separate from first IPO announcements.

Follow exchange registrations and certifications in both directions. A recent
exchange filing can have an older transfer-agent disclosure. A newly published
agent appointment can belong to a company that listed months ago.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
import re

from .analysis import _agent, _compact, _listing, _snippet, filing_text
from .models import Assessment, Filing
from .presentation import clean_symbol, exchange_prefix, md, plain
from .sec import ACCESSION, AGENTS, FORMS, SecError, correct_primary, valid_document

SEED = Path("research/listing-history.json")
SIGNALS = ("8-A12B", "10-12B", "CERT")
EXCHANGE_FORMS = set(SIGNALS) | {"8-A12B/A", "10-12B/A"}
DOCUMENTS = FORMS | EXCHANGE_FORMS | {
    "POS AM", "POS AMI", "S-3", "S-3/A", "F-3", "F-3/A", "S-4", "S-4/A",
    "F-4", "F-4/A", "424B2", "424B5", "424B7", "424B8", "1-A", "1-A/A",
    "10-K", "10-K/A", "10-Q", "20-F", "20-F/A", "40-F", "8-K", "8-K/A",
    "6-K", "6-K/A", "10-12G", "10-12G/A", "DEF 14A", "DEFM14A", "425",
    "253G2", "253G1", "S-11", "S-11/A", "F-10", "F-10/A",
}
AGENT_NAMES = {"VStock Transfer", "Transhare Corporation"}
ROUTES = {"Direct listing", "Uplisting", "Business combination", "Exchange filing"}
VENUES = {"NASDAQ", "NYSE", "AMEX"}
AGENT_NAME = re.compile(r"\b(?:v[\s-]*stock\s+transfer|transhare)\b", re.I)
MARKET = re.compile(r"\b(?:Nasdaq|NYSE(?:\s+American)?|New York Stock Exchange(?: American)?)\b", re.I)
OTC = re.compile(r"\b(?:OTC(?:QB|QX|ID|BB|MKTS|Markets)?|over.the.counter|pink sheets?)\b", re.I)
DIRECT = re.compile(r"\bdirect[ -]listing\b|\blist(?:ing)? (?:our |the )?[^.;]{0,48}directly on (?:the )?Nasdaq", re.I)
UPLIST = re.compile(r"\bup[ -]?list(?:ing|ed)?\b", re.I)
MERGER = re.compile(r"\b(?:business combination|merger agreement|merger and share exchange)\b", re.I)
NON_EQUITY = re.compile(r"\b(?:warrants?|units?|rights?|preferred|debentures?|notes? due|bonds? due)\b", re.I)
TRANSACTION = re.compile(r"\b(?:list(?:ing|ed)?|trad(?:e|ing))\b.{0,120}?\b(?:Nasdaq|NYSE|New York Stock Exchange)\b", re.I)
DEAD = re.compile(r"\b(?:terminated|replaced|dismissed|former|prior)\b[^.;]{0,60}\b(?:V[ -]?Stock Transfer|Transhare)\b"
                  r"|\b(?:V[ -]?Stock Transfer|Transhare)\b[^.;]{0,65}\b(?:no longer|ceased|replaced by)\b", re.I)


def source(f):
    return {k:getattr(f, k) for k in ("cik", "filed", "accession", "form", "primary_document", "file_number")}


def read_document(f, raw):
    """Identify the actual share role separately from potential listing language."""
    text = filing_text(raw)
    if not text:
        raise SecError("Empty exchange disclosure.")
    t = _compact(text)
    cover = t[:24000]
    a = Assessment(f, f.company)
    _agent(a, text)
    _listing(a, cover)
    name = AGENT_NAME.search(t)
    agent = a.transfer_agent
    if not agent and name:
        agent = "Transhare Corporation" if name[0].lower().startswith("transhare") else "VStock Transfer"
    route = ""
    direct, up, otc = DIRECT.search(cover), UPLIST.search(cover), OTC.search(cover)
    # Issuer-specific quotation language matters. Many foreign-company
    # risk factors mention OTC and Nasdaq together without an exchange move.
    quoted = any(re.search(
        r"\b(?:(?:quoted(?: for trading)?|traded|trades|trading|reported) (?:on|in)|"
        r"(?:transitioned|transferred|moved) from|price (?:of|for) our "
        r"(?:class [a-z] )?(?:common stock|ordinary shares|shares|stock) on) (?:the )?$",
        cover[max(0, m.start()-125):m.start()], re.I)
        and not re.search(r"\b(?:prohibited|prohibit|restrictions? on|unable to|may not|not be)\b[^.;]{0,75}$",
                          cover[max(0, m.start()-110):m.start()], re.I)
        for m in OTC.finditer(cover))
    venue = MARKET.search(cover)
    if venue:
        if MERGER.search(cover) and f.form in {"S-4", "S-4/A", "F-4", "F-4/A", "424B3", "425"}:
            route = "Business combination"
        elif direct:
            route = "Direct listing"
        elif up or (quoted and (a.exchange or TRANSACTION.search(cover))):
            route = "Uplisting"
    alternatives = bool(otc and re.search(
        r"\b(?:intend|plan|seek|apply|expect)\b.{0,140}\b(?:quotation|quoted)\b.{0,100}\bOTC"
        r".{0,140}\bor (?:the )?listing\b", cover, re.I))
    if alternatives:
        route = "Exchange filing"
    # A prior OTC symbol can differ from the requested exchange symbol.
    exchange = exchange_prefix(a.exchange)
    if alternatives:
        exchange = ""
    elif not exchange and venue and (route or f.form in EXCHANGE_FORMS):
        exchange = "NASDAQ" if "nasdaq" in venue[0].lower() else (
            "AMEX" if "american" in venue[0].lower() else "NYSE")
    evidence = a.facts.get("transfer_agent")
    excerpt = evidence.excerpt if evidence else (_snippet(t, name.start(), name.end()) if name else "")
    terminated = bool(not a.transfer_agent and DEAD.search(t))
    return dict(agent=agent, verified=bool(a.transfer_agent), excerpt=plain(excerpt)[:270],
                route=route, exchange=exchange, ticker=clean_symbol(a.ticker),
                proposal=bool(a.exchange or re.search(
                    r"\b(?:applied|applying|intend|plan|propos(?:e|ed)|seeking|expect|approval|approved|will apply)\b"
                    r".{0,200}\b(?:list|listing|uplist|trading)\b", cover, re.I)),
                terminated=terminated, filing=source(f))


def _target_ciks(sec, start, day):
    """Scan the exchange forms without keywords, then look up historical roles by CIK."""
    window = min(start, day - timedelta(days=20))
    signals = defaultdict(set)
    hits = defaultdict(set)
    counts = {}
    for kind in SIGNALS:
        rows = sec.listing_hits(window, day, form=kind)
        counts[kind] = len({x.accession for x in rows})
        for f in rows:
            signals[f.cik].add(f.accession)
    if not counts["CERT"] and not counts["8-A12B"]:
        raise SecError("Exchange index unexpectedly empty over the entire overlap.")
    ids = sorted(signals)
    for name in AGENTS:
        fresh = sec.listing_hits(start, day, name=name)
        counts[name] = len({x.accession for x in fresh})
        for f in fresh:
            if f.form in DOCUMENTS:
                hits[f.cik].add(f.accession)
        for offset in range(0, len(ids), 30):
            group = ids[offset:offset+30]
            for f in sec.listing_hits(day - timedelta(days=729), day, name=name, ciks=group):
                if f.form in DOCUMENTS:
                    hits[f.cik].add(f.accession)
    return signals, hits, counts


def _review(sec, h, accessions, start, day, previous, recent_ipos):
    """Use issuer history to align filings and read more than the newest amendment."""
    rows = sorted((f for f in h.filings if f.filed <= day.isoformat()),
                  key=lambda f:(f.filed, f.accepted_at, f.accession), reverse=True)
    if accessions - {f.accession for f in rows}:
        raise SecError("EDGAR agent hits missing from issuer submissions.")
    signals = [f for f in rows if f.form in EXCHANGE_FORMS
               and f.filed >= (day - timedelta(days=365)).isoformat()]
    signal = signals[0] if signals else None
    if signal and any(abs((date.fromisoformat(signal.filed) - d).days) <= 45 for d in recent_ipos):
        return previous
    def withdrawn(event):
        # Withdrawing a separate offering does not cancel a later transfer
        # appointment or an independent exchange registration (e.g. GOAI).
        return any(f.form in {"RW", "AW"} and f.filed >= event["filed"]
                   and (not f.file_number or not event.get("file_number")
                        or f.file_number == event["file_number"]) for f in rows)

    # A withdrawal can supersede an earlier application despite no new agent hit.
    if previous and not previous.get("listed") and withdrawn(previous["event"]):
        return None
    if previous and previous.get("listed") and (
            not signal or signal.filed <= previous["event"]["filed"]):
        return previous
    docs = [f for f in rows if f.form in DOCUMENTS and f.form != "CERT" and f.accession in accessions]
    if not docs:
        return previous
    # Inspect the latest registration even if the latest primary changed agent.
    most_recent = next((f for f in rows if f.form in FORMS | {"POS AM", "S-3", "S-3/A", "F-3", "F-3/A"}
                        and f.filed >= docs[0].filed), None)
    if most_recent and most_recent not in docs:
        docs.insert(0, most_recent)
    registration = next((f for f in signals if f.form != "CERT"), None)
    if registration and registration not in docs:
        docs.insert(0, registration)
    if signal:
        # Some issuers explain the move in a current report which makes no
        # reference to the agent. Read it independently of the role evidence.
        event_reports = [f for f in rows if f.form in {"8-K","6-K"}
                         and abs((date.fromisoformat(f.filed)-date.fromisoformat(signal.filed)).days)<=5
                         and f not in docs]
        docs[1:1] = event_reports
    proof = route = mention = registered = None
    # The registration itself identifies the security. Read an older issuer
    # disclosure separately even if the registration does not name the agent.
    latest_named = next((f for f in docs if f.accession in accessions), None)
    for f in docs:
        if not signal and f.form not in FORMS | {"POS AM", "8-K", "6-K", "S-3", "S-3/A", "F-3", "F-3/A", "1-A", "1-A/A"}:
            continue
        primary = correct_primary(sec, f)
        raw = sec.document(primary)
        if not signal and not re.search(
                r"direct[\s-]+list|up[ -]?list|over.the.counter|\botc|pink sheets", raw, re.I):
            continue
        d = read_document(primary, raw)
        if f == registration:
            registered = d
        if f == most_recent and not d["verified"] and latest_named and f.filed >= latest_named.filed:
            other = re.search(r"\b(?:our |the )?transfer agent(?: and registrar)?(?: for (?:our |the )?[^.;]{1,75})? is "
                              r"(?!(?:v[ -]?stock transfer|transhare)\b)[a-z]", _compact(filing_text(raw)), re.I)
            if other:
                return None
        if not proof and d["terminated"]:
            return None
        if d["agent"] and not mention:
            mention = d
        if d["verified"] and not proof:
            proof = d
        if d["route"] and not route:
            route = d
        # A confirmed role and a recent signal suffice for a general card.
        # Do not chase old, unrelated prospectuses to guess a transaction type.
        if proof and (route or (signal and f.filed < (date.fromisoformat(signal.filed)-timedelta(days=180)).isoformat())):
            break
    if signal and proof and not route:
        # A later role disclosure can postdate the actual move by months.
        # Check a listing-era prospectus too, independent of the role keyword.
        prior = next((f for f in rows if f.filed <= signal.filed and f.form in FORMS | {"POS AM"}
                      and f not in docs and (date.fromisoformat(signal.filed)-date.fromisoformat(f.filed)).days <= 180), None)
        if prior:
            prior = correct_primary(sec, prior)
            detail = read_document(prior, sec.document(prior))
            if detail["route"]:
                route = detail
    proof = proof or mention
    if not proof:
        return previous
    early = bool(route and route["proposal"] and route["route"] in {"Direct listing", "Uplisting", "Exchange filing"}
                 and route["filing"]["filed"] >= start.isoformat())
    if not signal and not early:
        return previous
    event = source(signal) if signal else route["filing"]
    recent = max(event["filed"], proof["filing"]["filed"])
    if not previous and recent < min(start, day - timedelta(days=20)).isoformat():
        return None
    if withdrawn(event):
        return None
    if any(abs((date.fromisoformat(event["filed"]) - d).days) <= 45 for d in recent_ipos):
        return previous
    # When a new 8-A or CERT appears, keep one event through all amendments.
    # A later independent registration for this issuer can still be alerted.
    old = previous and (not previous.get("listed") or
                        (date.fromisoformat(event["filed"]) - date.fromisoformat(previous["event"]["filed"])).days <= 45)
    if old and previous.get("listed"):
        return previous
    evidence = route or proof
    return dict(cik=h.cik, issuer=plain(h.name)[:195], agent=proof["agent"],
                verified=proof["verified"], excerpt=proof["excerpt"], proof=proof["filing"],
                route=evidence["route"] or "Exchange filing", event=event, basis=evidence["filing"],
                ticker=evidence["ticker"] or proof["ticker"], exchange=(registered or {}).get("exchange") or evidence["exchange"] or proof["exchange"],
                cycle=previous["cycle"] if old else event["accession"], listed=False, historical=False)


def collect(sec, start, day, state, seed, ipos):
    signals, hits, counts = _target_ciks(sec, start, day)
    book = {c:dict(v) for c,v in {**seed, **state.get("listing_book", {})}.items()
            if (day - date.fromisoformat(v["event"]["filed"])).days < 730}
    by_cik = defaultdict(list)
    for cik, filed in ipos:
        by_cik[cik].append(date.fromisoformat(filed))
    for cik in sorted(set(hits) | {c for c,v in book.items() if not v["listed"]}):
        previous = book.get(cik)
        if previous and previous.get("listed") and not signals.get(cik):
            continue
        history = sec.history(cik, since=min(start, day - timedelta(days=729)))
        if signals.get(cik, set()) - {f.accession for f in history.filings}:
            raise SecError("Exchange event not yet in SEC issuer submissions.")
        row = _review(sec, history, hits.get(cik,set()), start, day, previous, by_cik[cik])
        if row:
            book[cik] = row
        else:
            book.pop(cik, None)
    return dict(book=book, counts=counts, exchange_issuers=len(signals), name_issuers=len(hits))


def validate(data, day):
    """Reject invented links, off-issuer evidence and malformed handoffs."""
    if (not data["counts"].get("CERT") and not data["counts"].get("8-A12B")):
        raise ValueError("No exchange activity in overlap.")
    if set(data["counts"]) != set(SIGNALS) | set(AGENTS) or not all(
            type(n) is int and n >= 0 for n in data["counts"].values()):
        raise ValueError("Missing exchange search counts.")
    for cik, r in data["book"].items():
        if (not re.fullmatch(r"\d{10}", cik) or not int(cik) or cik != r["cik"]
                or not ACCESSION.fullmatch(r["cycle"]) or r["agent"] not in AGENT_NAMES
                or r["route"] not in ROUTES or r["exchange"] not in VENUES | {""}
                or r["ticker"] != clean_symbol(r["ticker"])
                or any(type(r[k]) is not bool for k in ("verified","historical","listed"))
                or not 0 < len(r["issuer"]) <= 195 or not 0 < len(r["excerpt"]) <= 270
                or ("vstock" if r["agent"].startswith("V") else "transhare")
                   not in re.sub(r"[\s-]", "", r["excerpt"].lower())):
            raise ValueError("Invalid listing record.")
        for key in ("proof", "basis", "event"):
            f = Filing.from_dict(r[key])
            if (f.cik != cik or not ACCESSION.fullmatch(f.accession) or f.form not in DOCUMENTS
                    or date.fromisoformat(f.filed) > day or not valid_document(f.primary_document)):
                raise ValueError("Invalid listing evidence.")
        if r["listed"] and (not r["verified"] or not r["exchange"] or not r["ticker"]):
            raise ValueError("Missing listed-company identity.")


def match(data, pairs, directory):
    """An exchange filing alone never promotes a symbol to the chart list."""
    rows, cards = [], []
    for cik, row in sorted(data["book"].items()):
        choices = []
        for identifier, symbol, venue in pairs:
            if identifier != cik or symbol not in directory or clean_symbol(symbol) != symbol:
                continue
            dest, flag, instrument = directory[symbol]
            if (dest != venue and (dest, venue) != ("AMEX","NYSE")) or NON_EQUITY.search(instrument):
                continue
            if row["exchange"] and row["exchange"] != dest:
                continue
            if row["ticker"] and row["ticker"] != symbol:
                continue
            choices.append((symbol, dest, instrument))
        ready = len(choices) == 1 and row["verified"] and row["event"]["form"] in EXCHANGE_FORMS
        if ready:
            symbol, dest, instrument = choices[0]
            row.update(listed=True, ticker=symbol, exchange=dest)
            rows.append(dict(row, key=cik+":"+row["cycle"], instrument=instrument, status="LISTED",
                             spac=False, url=Filing.from_dict(row["proof"]).url, filed=row["event"]["filed"]))
        if not row["historical"] and (ready or not row["listed"]):
            phase = "listed" if ready else ("watch" if row["verified"] else "review")
            cards.append((cik+":"+row["cycle"]+":"+phase, row))
    return rows, cards


def card(row, *, halt_unknown=False):
    f = Filing.from_dict(row["event"])
    proof, basis = (Filing.from_dict(row[k]) for k in ("proof", "basis"))
    symbol = row["ticker"] or "Symbol pending"
    venue = {"AMEX":"NYSE American"}.get(row["exchange"],row["exchange"]) or "Venue pending"
    if row["listed"]:
        stage = "Listing matched"
        detail = "SEC and exchange directories agree. Verify the first trade and current halt status."
    elif row["verified"]:
        stage = "On watch"
        detail = "Exchange trading is unconfirmed. The proposed ticker or venue may change."
    else:
        stage = "Role to verify"
        detail = "Agent name found. The common-share transfer role remains unconfirmed. Check the linked filing."
    if f.form in {"8-A12B/A", "10-12B/A"}:
        detail += " This amendment can update an existing listing. It does not establish a new debut."
    if halt_unknown:
        detail = "**Halt feed unavailable. Check Nasdaq directly.**\n" + detail
    if proof.filed > f.filed:
        detail += " The agent disclosure is later than the exchange filing."
    links = [f"[{f.form} · {f.filed}]({f.index_url})",
             f"[Agent evidence · {proof.filed}]({proof.url})"]
    if basis.accession not in {f.accession,proof.accession}:
        links.append(f"[Listing evidence]({basis.url})")
    if row["listed"]:
        links.append(f"[Daily chart](https://www.tradingview.com/chart/?symbol={row['exchange']}%3A{symbol}&interval=1D)")
    return {"username":"Transhare • Listings", "allowed_mentions":{"parse":[]}, "embeds":[{
        "title":f"{symbol}  ·  {row['route']}  ·  {stage}", "url":f.index_url,
        "description":f"**{md(row['issuer'],195)}**\n{detail}",
        "color":0x37B993 if row["listed"] else 0xDFA747,
        "fields":[{"name":"Venue","value":venue,"inline":True},
                  {"name":"Transfer agent" if row["verified"] else "Name in filing",
                   "value":row["agent"],"inline":True},
                  {"name":"Filing excerpt","value":md(row["excerpt"],300)},
                  {"name":"Verify","value":"  ·  ".join(links)}],
        "footer":{"text":f"SEC CIK {row['cik']}  •  Exchange review"}}]}
