#!/usr/bin/env python3
"""Render the actual Discord payloads as a self-contained design specimen.

Run from anywhere: python scripts/build_preview.py
All example data is fictional, and preview links deliberately stay on the page.
"""
from __future__ import annotations

import html
import json
import re
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ipo_monitor.models import Assessment, Evidence, Filing  # noqa: E402
from ipo_monitor.presentation import render_alert  # noqa: E402
from ipo_monitor.quiet_card import digest  # noqa: E402


def examples() -> list[Assessment]:
    records = []
    stages = [
        ("PIPELINE", "Registration filed. Proposed terms remain undisclosed.", "F-1", "DEMO", "Northline Example Holdings Ltd", 0),
        ("TERMS FILED", "The issuer disclosed the proposed range and share count. Launch date unconfirmed.", "F-1/A", "DEMO", "Northline Example Holdings Ltd", 3),
        ("EFFECTIVE", "The SEC issued a notice of effectiveness for this registration. Trading date unconfirmed.", "S-1/A", "DEMU", "Harbor Example Acquisition Corp", 2),
        ("FINAL PROSPECTUS", "Recent initial-offering final prospectus filed with a fixed offer price.", "F-1/A", "DEMO", "Northline Example Holdings Ltd", 4),
    ]
    for i, (stage, detail, form, ticker, company, amendments) in enumerate(stages):
        if stage == "FINAL PROSPECTUS":
            form = "424B4"
        filing = Filing("0000000001", f"0000000001-26-00000{i + 1}", form, "2026-11-30", "fictional-prospectus.htm", "333-DEMO")
        url = filing.url
        facts = {
            "ipo": Evidence("Initial public offering", "This is an initial public offering of our ordinary shares. No public market currently exists for our shares.", url),
            "transfer_agent": Evidence("Transhare Corporation", "The transfer agent and registrar for our ordinary shares is Transhare Corporation.", url),
            "domicile": Evidence("Cayman Islands", "We are incorporated in the Cayman Islands.", url),
            "operations": Evidence("Singapore", "Our principal operating subsidiaries conduct their business in Singapore.", url),
        }
        if i:
            facts.update({
                "offered_shares": Evidence("2,000,000 ordinary shares", "We are offering 2,000,000 ordinary shares.", url),
                "underwriter": Evidence("Example Securities LLC", "Example Securities LLC is the representative of the underwriters.", url),
                "auditor": Evidence("Example Audit LLP", "Our independent registered public accounting firm is Example Audit LLP.", url),
            })
            if stage == "FINAL PROSPECTUS":
                facts["offer_price"] = Evidence("$4.50 per ordinary share", "The initial public offering price is $4.50 per ordinary share.", url)
            else:
                facts["price_range"] = Evidence("$4.00–$5.00 per ordinary share", "We expect the initial public offering price to be between $4.00 and $5.00 per ordinary share.", url)
        if stage == "EFFECTIVE":
            facts["ipo"] = Evidence("Initial public offering", "This is an initial public offering of our units. No public market currently exists for our securities.", url)
            facts["transfer_agent"] = Evidence("VStock Transfer", "The transfer agent and registrar for our securities is VStock Transfer.", url)
            facts["effectiveness"] = Evidence("Registration effective", "The matching registration has a notice of effectiveness dated November 30, 2026.", url)
            facts["domicile"] = Evidence("Delaware, United States", "We are incorporated in Delaware.", url)
            facts.pop("operations")
            facts["offered_shares"] = Evidence("10,000,000 units", "We are offering 10,000,000 units in this initial public offering.", url)
            facts.pop("price_range")
            facts["offer_price"] = Evidence("$10.00 per unit", "Each unit has an offering price of $10.00.", url)
        records.append(Assessment(filing=filing, company=company, disposition="eligible", ticker=ticker, exchange="NASDAQ", transfer_agent="VStock Transfer" if i == 2 else "Transhare Corporation", stage=stage, stage_detail=detail, amendment_count=amendments, is_spac=i == 2, facts=facts, flags=["Firm-commitment offering"] if i else []))
    return records


def formatted(value: str) -> str:
    # Protect escaped source formatting before rendering the controlled Markdown
    # produced by presentation.py. No source HTML is ever interpreted.
    protected: list[str] = []
    def keep(match):
        protected.append(match.group(1))
        return f"\x01{len(protected) - 1}\x02"
    text = re.sub(r"\\([\\`*_{}\[\]()<>|~])", keep, value)
    text = html.escape(text)
    text = re.sub(r"\[([^\]]+)\]\((https://[^)]+)\)", r'<a href="#demo-note" title="Illustrative link; fictional data">\1 <span aria-hidden="true">↗</span></a>', text)
    text = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"\*([^*]+)\*", r"<em>\1</em>", text)
    for i, original in enumerate(protected):
        text = text.replace(f"\x01{i}\x02", html.escape(original))
    return text.replace("\n", "<br>")


def card(payload: dict, index: int) -> str:
    embed = payload["embeds"][0]
    fields = "".join(f'<div class="field {"inline" if f.get("inline") else "wide"}"><h3>{html.escape(f["name"])}</h3><div>{formatted(f["value"])}</div></div>' for f in embed["fields"])
    return f'''<section class="specimen" data-index="{index}" {'hidden' if index != 1 else ''} aria-label="{html.escape(embed['description'].split(chr(10))[0].strip('*'))} example">
      <div class="message"><div class="avatar" aria-hidden="true">T<span>·</span></div><div class="message-body">
        <div class="sender">Transhare <span class="app-label">APP</span><span class="timestamp">Fictional example · 08:17</span></div>
        <div class="embed" style="--accent:#{embed['color']:06x}">
          <div class="specimen-label">ILLUSTRATIVE DATA</div>
          <h2>{formatted(embed['title'])}</h2><p class="description">{formatted(embed['description'])}</p>
          <div class="fields">{fields}</div><div class="embed-footer">{html.escape(embed['footer']['text'])}</div>
        </div></div></div>
      <details class="payload"><summary>Inspect the exact webhook payload <span>JSON</span></summary><pre>{html.escape(json.dumps(payload, indent=2, ensure_ascii=False))}</pre></details>
    </section>'''


CSS = r'''
:root{color-scheme:dark;--bg:#0c1119;--surface:#131b27;--text:#e5ebf3;--muted:#8d9bae;--line:#273141;--mint:#79d5c5;--font:Inter,ui-sans-serif,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
*{box-sizing:border-box}html{scroll-behavior:smooth}body{margin:0;background:var(--bg);color:var(--text);font:14px/1.5 var(--font);letter-spacing:-.01em}button,a,summary{-webkit-tap-highlight-color:transparent}a{color:#7fc9f5;text-decoration:none}a:hover{text-decoration:underline}button:focus-visible,a:focus-visible,summary:focus-visible{outline:2px solid var(--mint);outline-offset:5px}button{font:inherit}button,summary{cursor:pointer}[hidden]{display:none!important}
.page{max-width:1390px;margin:0 auto;padding:34px 46px 60px}.topbar{display:flex;justify-content:space-between;align-items:center;padding-bottom:24px;border-bottom:1px solid var(--line)}.brand{font-size:11px;letter-spacing:.2em;font-weight:750;display:flex;align-items:center;gap:14px}.brand-icon{display:grid;place-items:center;width:29px;height:29px;border:1px solid #41586a;border-radius:8px;font-size:17px;letter-spacing:-.12em;color:var(--mint);background:#16232a}.version{border:1px solid #2c394b;border-radius:30px;padding:5px 10px;color:#aab7c7;font:11px ui-monospace,monospace;letter-spacing:0}.topnote{color:var(--muted);font-size:12px}.hero{padding:48px 0 35px;display:flex;align-items:end;justify-content:space-between;gap:30px}.eyebrow{color:var(--mint);text-transform:uppercase;font-size:10px;letter-spacing:.19em;font-weight:700;margin:0 0 14px}.hero h1{font-size:46px;line-height:1.1;font-weight:600;letter-spacing:-.055em;margin:0 0 15px}.hero p{color:#9caabb;font-size:15px;max-width:610px;margin:0;line-height:1.7}.demo-badge{display:flex;align-items:center;gap:9px;background:#1a211f;color:#b5c8b5;border:1px solid #35413a;border-radius:8px;white-space:nowrap;font-size:11px;padding:9px 12px;margin-bottom:4px}.demo-dot{width:6px;height:6px;background:#a7bea1;border-radius:2px}
.workspace{display:grid;grid-template-columns:185px minmax(0,1fr) 245px;border:1px solid var(--line);border-radius:16px;overflow:hidden;background:#151c27;box-shadow:0 20px 70px #0002}.sidebar{background:#111824;border-right:1px solid #222c3a;padding:24px 13px}.server{font-weight:650;font-size:13px;margin:0 6px 31px}.server small{display:block;color:#7e8da1;font-weight:400;font-size:10px;letter-spacing:.12em;margin-top:7px}.channels-title{font-size:9px;letter-spacing:.14em;color:#6d7d93;font-weight:700;margin:0 7px 11px}.channel{color:#7f8da1;padding:9px 10px;border-radius:6px;margin-bottom:4px;font-size:12px;display:flex;gap:9px}.channel b{font-size:16px;line-height:1.2;font-weight:500;color:#6d7e93}.channel.selected{background:#25323d;color:#d9eee9}.channel.selected b{color:#79bdaf}.side-note{border-top:1px solid #242e3d;margin:29px 6px 0;padding-top:19px;color:#76879c;font-size:11px;line-height:1.7}.side-note strong{color:#a0b1c3;font-weight:500;display:block;margin-bottom:7px}.channel-view{min-width:0;background:#1c2330}.channel-header{height:57px;padding:0 23px;display:flex;align-items:center;border-bottom:1px solid #2a3242;gap:11px;font-size:13px;font-weight:550}.hash{font-size:22px;color:#718298;font-weight:350}.channel-header small{font-size:10px;color:#7f8da1;font-weight:400;letter-spacing:.02em;margin-left:auto}.stage-picker{display:flex;gap:5px;padding:18px 20px 0;flex-wrap:wrap}.stage-tab{background:transparent;color:#8a99ad;border:1px solid transparent;border-radius:6px;padding:6px 9px;font-size:9px;font-weight:650;letter-spacing:.04em;transition:.15s}.stage-tab:hover{background:#283344;color:#c8d4e2}.stage-tab[aria-selected=true]{border-color:#3a5661;background:#253d43;color:#a0e3de}.specimen{padding:24px 20px 25px}.message{display:flex;align-items:start;gap:12px}.avatar{flex-shrink:0;width:35px;height:35px;border-radius:12px;background:linear-gradient(150deg,#213f48,#23303d);border:1px solid #3c6670;color:#9de4da;font-size:21px;line-height:33px;text-align:center;font-weight:600}.avatar span{color:#d1ede7}.message-body{min-width:0;flex:1}.sender{font-size:12px;font-weight:650;margin:0 0 10px;display:flex;align-items:center;flex-wrap:wrap;gap:7px}.app-label{font-size:8px;letter-spacing:.03em;font-weight:650;line-height:15px;padding:0 5px;background:#5272d0;color:white;border-radius:3px}.timestamp{font-size:9px;color:#8592a6;font-weight:400;margin-left:3px}.embed{border-left:3px solid var(--accent);background:#121b26;border-radius:4px 8px 8px 4px;padding:21px 23px 17px;box-shadow:0 4px 15px #0001}.specimen-label{color:#71849b;font-size:8px;letter-spacing:.16em;font-weight:650;margin-bottom:12px}.embed h2{color:#d8e8f7;font-size:16px;line-height:1.45;letter-spacing:-.025em;margin:0 0 12px;font-weight:650}.description{margin:0 0 19px;color:#98a9be;font-size:11px;line-height:1.6}.description strong{color:var(--accent);letter-spacing:.1em;font-size:9px;display:inline-block;margin-bottom:4px}.fields{display:grid;grid-template-columns:1fr 1fr;gap:17px 23px}.field{min-width:0;font-size:11px;color:#bdc8d6;line-height:1.6;overflow-wrap:anywhere}.field.wide{grid-column:1/-1}.field h3{font-size:10px;letter-spacing:.015em;color:#e2e8ef;margin:0 0 5px;font-weight:650}.field strong{color:#a1b2c7;font-weight:500;font-size:10px}.field em{font-size:10px;line-height:1.7;color:#74879f}.field a{font-size:10px;color:#78bacc;white-space:normal}.field a span{font-size:8px;color:#728da8}.field:has(h3) {}.embed-footer{font-size:7px;letter-spacing:.035em;line-height:1.7;color:#5f738e;border-top:1px solid #233041;padding-top:13px;margin-top:19px}.payload{margin:18px 0 0 47px;border:1px solid #303a4c;border-radius:7px;color:#8fa1b7}.payload summary{padding:10px 12px;font-size:10px;list-style:none;display:flex;justify-content:space-between}.payload summary::-webkit-details-marker{display:none}.payload summary:before{content:'›';padding-right:8px}.payload[open] summary:before{transform:rotate(90deg)}.payload summary span{margin-left:auto;font:8px ui-monospace,monospace;color:#71839a}.payload pre{overflow:auto;max-height:360px;margin:0;padding:12px;background:#111923;border-top:1px solid #2d3849;font:10px/1.6 ui-monospace,monospace;white-space:pre-wrap;overflow-wrap:anywhere;color:#a6bfd0}.annotations{background:#141c28;padding:25px 21px;border-left:1px solid #283243}.annotations .eyebrow{font-size:8px;color:#71849b;margin-bottom:24px}.annotation{margin-bottom:28px}.annotation-num{color:#55776e;font:10px ui-monospace,monospace;letter-spacing:.04em;margin-bottom:7px}.annotation h3{font-size:12px;font-weight:550;color:#bdcbd9;margin:0 0 8px}.annotation p{font-size:11px;color:#7e91a8;line-height:1.75;margin:0}.annotation strong{font-weight:500;color:#a8bdca}.annotation-divider{height:1px;background:#263445;margin:30px 0 24px}.workflow-label{font-size:9px;color:#6a7f97;letter-spacing:.1em;margin-bottom:13px}.small-check{font-size:10px;color:#97aaaf;line-height:2.3}.small-check span{color:#6e9c8e;margin-right:6px}.bottom{display:grid;grid-template-columns:1fr 1fr 1fr;gap:29px;margin:30px 0}.principle{border-top:1px solid #293447;padding-top:17px}.principle .index{color:#587365;font:10px ui-monospace,monospace;margin-bottom:9px}.principle h2{font-size:13px;font-weight:550;margin:0 0 7px;color:#c2cdd8}.principle p{font-size:12px;color:#8293a9;line-height:1.8;margin:0}.demo-note{font-size:10px;line-height:1.8;color:#687b94;border-top:1px solid #243041;padding-top:20px;max-width:100%}.demo-note strong{font-weight:600;color:#8c9fb4}.footer{font-size:9px;letter-spacing:.08em;color:#4e637d;margin-top:22px;display:flex;justify-content:space-between}
@media(min-width:1500px){.page{padding-top:45px}.hero{padding:52px 0 42px}.hero h1{font-size:51px}}
@media(max-width:1150px){.workspace{grid-template-columns:155px minmax(0,1fr)}.annotations{display:none}.page{padding-left:30px;padding-right:30px}.sidebar{padding-left:8px;padding-right:8px}.hero h1{font-size:40px}}
@media(max-width:740px){.page{padding:20px 15px 30px}.topbar{padding-bottom:18px}.brand{font-size:9px;gap:9px;letter-spacing:.13em}.topnote{display:none}.hero{padding:32px 0 25px;display:block}.hero h1{font-size:35px}.hero p{font-size:13px;max-width:410px}.demo-badge{display:inline-flex;margin-top:20px}.workspace{display:block;border-radius:11px}.sidebar{display:none}.channel-header{padding:0 15px;font-size:12px}.channel-header small{font-size:9px}.stage-picker{padding:15px 11px 0;gap:1px}.stage-tab{font-size:8px;padding:6px 7px}.specimen{padding:19px 11px 18px}.message{gap:8px}.avatar{width:27px;height:27px;font-size:17px;line-height:25px;border-radius:9px}.sender{font-size:11px;gap:5px}.timestamp{font-size:8px;display:block}.embed{padding:16px 14px}.embed h2{font-size:14px}.fields{gap:15px 12px}.field{font-size:10px}.field h3{font-size:9px}.description{font-size:10px}.payload{margin-left:35px}.payload summary{font-size:9px}.bottom{grid-template-columns:1fr;gap:20px}.principle{padding-top:13px}.principle .index{float:left;margin-right:12px;margin-top:3px}.principle p{margin-left:26px}.principle h2{font-size:12px}.footer{display:block;line-height:2}}
@media(max-width:740px){.footer{display:grid;gap:8px}.stage-tab{font-size:10px}.stage-picker{gap:4px}}
@media(prefers-reduced-motion:reduce){html{scroll-behavior:auto}*{transition:none!important}}
'''


def main() -> None:
    records = examples()
    payloads = [render_alert(a, as_of=date(2026, 11, 30)) for a in records]
    tabs = "".join(f'<button class="stage-tab" role="tab" aria-selected="{str(i == 1).lower()}" data-target="{i}" type="button">{html.escape(a.stage)}</button>' for i, a in enumerate(records))
    tabs += '<button class="stage-tab" role="tab" aria-selected="false" data-target="4" type="button">QUIET VOLUME</button>'
    # The fictional purchase was public a day after the volume event.
    ipo = records[-1].filing
    filing = Filing(ipo.cik, "0000000001-27-000005", "4", "2027-01-13",
                    accepted_at="2027-01-13T21:12:00+00:00")
    evidence = dict(transaction_date="2027-01-12", filed=filing.filed,
                    shares=2500, price=2.68, url=filing.index_url,
                    accepted_at=filing.accepted_at, accession=filing.accession,
                    row=1, ticker="DEMO")
    quiet = dict(route="matched", session=evidence["transaction_date"],
                 stats=dict(rv=42800, volume_k=112, dollars=300160,
                            gap_bp=121, change_bp=200, range_bp=630),
                 filing=dict(status="matched", evidence=evidence))
    payloads.append(digest([
        dict(ticker="TEST", screenable=False,
             halts=[dict(date="2027-01-13", code="T12", reason="information requested")]),
        dict(ticker="DEMO", screenable=True, exchange="NASDAQ", quiet=quiet,
             agent="Transhare Corporation", url=ipo.url, cik=ipo.cik),
    ], "2027-01-13", "2027-01-14T13:17:00+00:00"))
    specimen = "".join(card(payload, i) for i, payload in enumerate(payloads))
    output = f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="color-scheme" content="dark"><title>Transhare / VStock — Discord experience preview</title><style>{CSS}</style></head>
<body><main class="page">
<header class="topbar"><div class="brand"><span class="brand-icon" aria-hidden="true">T·</span>TRANSHARE / VSTOCK</div><div class="topnote">Discord experience · design specimen</div></header>
<section class="hero"><div><p class="eyebrow">IPO filing intelligence</p><h1>IPO filings and volume alerts</h1><p>Follow the prospectus through listing. The quiet volume tab pairs a past session with a later Form 4 filing. Halt notices appear separately in the same digest.</p></div><div class="demo-badge"><span class="demo-dot" aria-hidden="true"></span>Fictional examples · no live data</div></section>
<div class="workspace">
<aside class="sidebar" aria-label="Illustrative Discord channel"><div class="server">Research desk<small>DISCORD PREVIEW</small></div><div class="channels-title">IPO INTELLIGENCE</div><div class="channel selected"><b>#</b>transhare-vstock</div><div class="channel"><b>#</b>research-notes</div><div class="side-note"><strong>New names. Useful context.</strong>One introduction per issuer. Filing evidence stays attached to the research record.</div></aside>
<div class="channel-view"><div class="channel-header"><span class="hash" aria-hidden="true">#</span>transhare-vstock<small>Evidence-led IPO alerts</small></div><div class="stage-picker" role="tablist" aria-label="Preview an alert">{tabs}</div>{specimen}</div>
<aside class="annotations"><p class="eyebrow">The card, explained</p><div class="annotation"><div class="annotation-num">01 / CONTEXT</div><h3>A factual stage</h3><p>Registration, disclosed terms, effectiveness, or final prospectus. <strong>No prediction from amendment count.</strong></p></div><div class="annotation"><div class="annotation-num">02 / RESEARCH</div><h3>The details worth opening</h3><p>Price and offered shares when disclosed. Named providers, legal domicile and operations stay distinct.</p></div><div class="annotation"><div class="annotation-num">03 / EVIDENCE</div><h3>Go straight to the filing</h3><p>A short source excerpt supports the alert. Full evidence and exclusion reasons remain in the scan report.</p></div><div class="annotation-divider"></div><div class="workflow-label">DELIVERY PRINCIPLES</div><div class="small-check"><span>✓</span> No repeated ticker introductions</div><div class="small-check"><span>✓</span> No invented float or launch date</div><div class="small-check"><span>✓</span> No role or everyone mentions</div><div class="small-check"><span>✓</span> Source links on every card</div></aside>
</div>
<section class="bottom" aria-label="Design principles"><div class="principle"><div class="index">01</div><h2>Upcoming offering first</h2><p>Qualified new IPO filings get a concise card. Resales, secondary offerings and established public issuers stay out.</p></div><div class="principle"><div class="index">02</div><h2>Read both dates</h2><p>The trade date marks the quiet session. The filing date shows when the purchase was reported. Unconfirmed sessions stay in the report by default.</p></div><div class="principle"><div class="index">03</div><h2>Traceable at every step</h2><p>Every card comes from the same structured facts used in the audit report and TradingView watchlist export.</p></div></section>
<p class="demo-note" id="demo-note"><strong>Illustration only.</strong> All companies, ticker symbols, filing identifiers, dates, prices, share counts and participants shown here are fictional examples. The cards are rendered from the production filing and volume renderers. Source links in this preview deliberately stay on this page. This file does not connect to Discord or report a live scan.</p>
<footer class="footer"><span>TRANSHARE / VSTOCK · IPO INTELLIGENCE</span><span>Self-contained preview · no external assets</span></footer>
</main><script>
const tabs=Array.from(document.querySelectorAll('.stage-tab'));
function selectTab(tab){{tabs.forEach(t=>t.setAttribute('aria-selected',String(t===tab)));document.querySelectorAll('.specimen').forEach(s=>s.hidden=s.dataset.index!==tab.dataset.target);}}
tabs.forEach((tab,i)=>{{tab.addEventListener('click',()=>selectTab(tab));tab.addEventListener('keydown',e=>{{if(e.key==='ArrowRight'||e.key==='ArrowLeft'){{e.preventDefault();const next=tabs[(i+(e.key==='ArrowRight'?1:tabs.length-1))%tabs.length];selectTab(next);next.focus();}}}});}});
</script></body></html>'''
    (ROOT / "docs").mkdir(exist_ok=True)
    (ROOT / "examples").mkdir(exist_ok=True)
    (ROOT / "docs/preview.html").write_text(output, encoding="utf-8")
    (ROOT / "examples/demo_assessments.json").write_text(json.dumps({"demo": True, "notice": "Fictional examples, not live filings. All dates, prices, names, symbols and SEC identifiers are illustrative.", "assessments": [a.to_dict() for a in records], "payloads": payloads}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("Generated docs/preview.html and examples/demo_assessments.json")


if __name__ == "__main__":
    main()
