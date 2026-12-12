"""Build the public feed as a static site: index, per-record and per-vendor pages, JSON Feed, Atom.

No dependencies, no JavaScript required (a small script adds severity filtering).
Only reviewed records are published (ChangeRecord.published); drafts and `illustrative` records are
left out, and so is any record whose evidence failed the latest source check (see check.py).
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import date, timedelta
from html import escape
from pathlib import Path
from xml.sax.saxutils import escape as xesc

from . import history, legal
from .attribute import record_names
from .feed import ORDER
from .models import ChangeRecord, load_records

SITE_TITLE = "apiwatch"
TAGLINE = "Breaking, silent, and scheduled changes in the APIs, models, and MCP servers your code depends on."
SEV_LABEL = {"breaking": "Breaking", "silent": "Silent", "deprecation": "Deprecation", "additive": "Additive", "info": "Info"}
SEV_NOTE = {
    "breaking": "Calls fail after this date.",
    "silent": "No error. Behavior, results, or cost change quietly.",
    "deprecation": "Still works; removal is announced.",
    "additive": "New capability; nothing existing breaks.",
    "info": "Worth knowing; no action required.",
}
REPO_URL = "https://github.com/ReignVentures/apiwatch"
MARKETPLACE_URL = "https://github.com/marketplace/actions/apiwatch-scan"
PRO_EMAIL = "hello@reignventures.co"
PUBLISHER = {"@type": "Organization", "name": "Reign Ventures", "url": "https://reignventures.co"}
UPCOMING_DAYS = 180     # the /upcoming page and the README's "What it caught" look this far ahead
WAVE_MONTH = date(2027, 1, 1)   # the month the one-off retirement wave page covers (GROWTH.md item 16)
WAVE_PATH = f"{WAVE_MONTH:%B}-{WAVE_MONTH.year}".lower()   # "january-2027"
# the next step on every index, vendor and record page: add the free Action, or ask about Pro. Plain HTML, no script
CTA = f"""<aside class="cta" aria-labelledby="ci">
<h2 id="ci">Catch this in CI</h2>
<p>Add two steps to a GitHub Actions job. Each run checks your code against the changes in this feed, and the
build fails when a breaking or silent change lands on your code.</p>
<pre><code>- uses: actions/checkout@v4
- uses: ReignVentures/apiwatch@v1</code></pre>
<p><a href="{REPO_URL}">Setup and options on GitHub</a> · <a href="{MARKETPLACE_URL}">GitHub Marketplace</a></p>
<p class="meta">apiwatch Pro watches every repository in your GitHub organization each night, with nothing to add
to your workflows, and opens an issue when a new change lands on your code. $19 per month. <a href="/pro/">How Pro works</a>.</p>
</aside>"""
MCP_WORKER = Path(__file__).with_name("mcp_worker.js")   # the public MCP server (docs/MCP-SERVER.md)
MCP_ROUTES = {"version": 1, "include": ["/mcp", "/mcp/*"], "exclude": []}
PRO_SCAN_TIME = "05:00 UTC"   # when the nightly Pro scan starts
CHECKOUT = re.compile(r"^https://buy\.stripe\.com/[A-Za-z0-9_/-]+$")
APP_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,99}$")


def vendor_slug(vendor: str) -> str:
    return "".join(c if c.isalnum() else "-" for c in vendor.lower()).strip("-")


def build(records_dir: Path, out: Path, today: date | None = None, base_url: str = "",
          exclude: set[str] = frozenset(), pro_checkout_url: str = "", pro_app_slug: str = "",
          mcp_watch: Path | None = None, mcp_history: Path | None = None) -> tuple[int, Path]:
    """pro_checkout_url (a buy.stripe.com payment link) and pro_app_slug (the Pro GitHub App) turn the /pro/ pages
    from "email us" into subscribe and install links; both or neither, and anything malformed is ignored.
    mcp_watch (feed/mcp-watch.yml) and mcp_history (feed/mcp-history/) build the MCP server change history pages
    and /mcp-history.json (docs/MCP-HISTORY.md); without them the index says no servers are watched."""
    today = today or date.today()
    base = base_url.rstrip("/") + "/" if base_url else ""
    recs = [r for r in load_records(records_dir) if r.published and r.id not in exclude]
    recs.sort(key=lambda r: (r.effective, -ORDER[r.severity]), reverse=True)
    out.mkdir(parents=True, exist_ok=True)
    (out / "records").mkdir(exist_ok=True)
    (out / "vendors").mkdir(exist_ok=True)
    (out / "ids").mkdir(exist_ok=True)
    (out / "style.css").write_text(CSS)
    (out / "site.js").write_text(JS)
    by_vendor: dict[str, list[ChangeRecord]] = defaultdict(list)
    for r in recs:
        by_vendor[r.vendor].append(r)
    views = history.load_views(mcp_watch, mcp_history)
    (out / "_headers").write_text(_headers(by_vendor, views))   # Cloudflare Pages response headers

    # canonical URLs are the clean paths Cloudflare Pages serves (it 308-redirects "x.html" to "x"), on base_url
    (out / "index.html").write_text(_canonical(_index(recs, by_vendor, today), base, ""))
    (out / "upcoming.html").write_text(_canonical(_upcoming_page(recs, today), base, "upcoming"))
    (out / "retired.html").write_text(_canonical(_retired_page(recs, today), base, "retired"))
    checkout = pro_checkout_url if CHECKOUT.match(pro_checkout_url or "") else ""
    install = f"https://github.com/apps/{pro_app_slug}/installations/new" if APP_SLUG.match(pro_app_slug or "") else ""
    if not (checkout and install):
        checkout = install = ""
    (out / "pro").mkdir(exist_ok=True)
    (out / "pro" / "index.html").write_text(_canonical(_pro_page(sum(r.severity in ("breaking", "silent", "deprecation") for r in recs),
                                                                  checkout, install), base, "pro/"))
    (out / "pro" / "welcome.html").write_text(_pro_welcome(install))
    (out / "pro" / "installed.html").write_text(_pro_installed(checkout))
    (out / "terms.html").write_text(_canonical(_page("Terms of Service", legal.TERMS,
                                                     description="Terms of Service for apiwatch and apiwatch Pro."), base, "terms"))
    (out / "privacy.html").write_text(_canonical(_page("Privacy Policy", legal.PRIVACY,
                                                       description="How apiwatch and apiwatch Pro handle information."), base, "privacy"))
    ids = id_pages(recs)
    id_links = {sig: slug for slug, (sigs, _) in ids.items() for sig in sigs}
    for r in recs:
        (out / "records" / f"{r.id}.html").write_text(_canonical(_record_page(r, today, id_links, base), base, f"records/{r.id}"))
    for vendor, rs in by_vendor.items():
        slug = vendor_slug(vendor)
        # served at /vendors/<slug>, so the relative href lands on /vendors/<slug>.xml
        feed_link = (f'<link rel="alternate" type="application/atom+xml" title="{escape(f"{SITE_TITLE}: {vendor} API changes")}" '
                     f'href="{slug}.xml">\n')
        (out / "vendors" / f"{slug}.html").write_text(_canonical(
            _page(f"{vendor} API deprecations and breaking changes", _vendor_body(vendor, rs, today), depth=1,
                  description=_vendor_description(vendor, rs, today), head=feed_link), base, f"vendors/{slug}"))
        (out / "vendors" / f"{slug}.xml").write_text(_atom(rs, base, today, vendor=vendor))
    for slug, (sigs, rs) in ids.items():
        (out / "ids" / f"{slug}.html").write_text(_canonical(_id_page(sigs, rs, today, base, slug, id_links), base, f"ids/{slug}"))
    (out / f"{WAVE_PATH}.html").write_text(_canonical(_wave_page(recs, today, id_links), base, WAVE_PATH))
    # id_slug never returns "index", so this can't collide with an id page; Cloudflare Pages serves it at /ids/
    (out / "ids" / "index.html").write_text(_canonical(_id_index(ids, today), base, "ids/"))
    # served for any unknown path at any depth, so links are root-absolute. Without it Cloudflare Pages
    # treats the site as a SPA and answers every unknown path with index.html and a 200
    (out / "404.html").write_text(_page("Not found", '<h1>Not found</h1><p>No page here. '
                                        '<a href="/index.html">See all changes</a>.</p>', up="/"))
    (out / "feed.json").write_text(_json_feed(recs, base))
    # Cloudflare Pages advanced mode: the worker answers /mcp only; every other path is a static asset as before
    (out / "_worker.js").write_text(MCP_WORKER.read_text())
    (out / "_routes.json").write_text(json.dumps(MCP_ROUTES) + "\n")
    (out / "mcp-server.html").write_text(_canonical(_mcp_page(base), base, "mcp-server"))
    (out / "how-it-works.html").write_text(_canonical(_how_page(), base, "how-it-works"))
    (out / "llms.txt").write_text(_llms_txt(base))
    (out / "feed.xml").write_text(_atom(recs, base, today))
    _mcp_history_pages(out, views, base, today)
    # /mcp is POST only (a GET gets 405), which Search Console files as "Blocked due to other 4xx issue". "$" keeps
    # the rule off /mcp-server and /mcp-servers/, which a bare "Disallow: /mcp" prefix would also block
    (out / "robots.txt").write_text("User-agent: *\nAllow: /\nDisallow: /mcp$\nDisallow: /mcp/\n"
                                    + (f"Sitemap: {base}sitemap.xml\n" if base else ""))
    if base:
        (out / "sitemap.xml").write_text(_sitemap(recs, by_vendor, ids, base, today, views))
        for page in out.rglob("*.html"):
            page.write_text(_for_production(page.read_text()))
    return len(recs), out / "index.html"


_HREF = re.compile(r'href="(?![a-z][a-z0-9+.-]*:|//)([^"#?]*?)(index)?\.html([#?][^"]*)?"')


def _for_production(html: str) -> str:
    """Deployed build only (base_url set), so the local http.server preview keeps its working .html links.
    Internal links go to the clean URLs Cloudflare Pages serves ("x.html" 308s to "x", "d/index.html" to "d/"), so
    crawlers don't log every link as "Page with redirect". The body is wrapped in Cloudflare's email_off ... /email_off markers
    so email obfuscation doesn't rewrite mailto links to /cdn-cgi/l/email-protection, which 404s for crawlers."""
    def clean(m: re.Match) -> str:
        path, index, rest = m.group(1), m.group(2), m.group(3) or ""
        if index and (not path or path.endswith("/")):
            path = path or "./"
        elif index:
            path += "index"
        return f'href="{path}{rest}"'
    html = _HREF.sub(clean, html)
    return html.replace("<body>", "<body>\n<!--email_off-->", 1).replace("</body>", "<!--/email_off-->\n</body>", 1)


def _canonical(html: str, base: str, path: str) -> str:
    if not base:
        return html
    return html.replace("</head>", f'<link rel="canonical" href="{escape(base + path)}">\n</head>', 1)


def _sitemap(recs, by_vendor, ids, base, today, views=()) -> str:
    urls = [(base, today.isoformat()), (f"{base}upcoming", today.isoformat()), (f"{base}pro/", today.isoformat()),
            (f"{base}mcp-server", MCP_PAGE_UPDATED), (f"{base}how-it-works", HOW_PAGE_UPDATED)]
    # the archive changes when a retirement date passes or a past retirement is added: the latest of those
    urls.append((f"{base}retired", max((_id_lastmod([r], today) for r in retired(recs, today)), default=today.isoformat())))
    # the wave page changes when one of its records is reviewed again or its date passes (the wording turns past tense)
    urls.append((f"{base}{WAVE_PATH}", max((_id_lastmod([r], today) for r in month_records(recs, WAVE_MONTH)),
                                           default=today.isoformat())))
    # the id index changes when an id page is added or its key date passes: the latest id page change
    urls.append((f"{base}ids/", max((_id_lastmod(rs, today) for _, rs in ids.values()), default=today.isoformat())))
    urls += [(f"{base}vendors/{vendor_slug(v)}", max(r.verified_on or r.effective for r in rs)) for v, rs in by_vendor.items()]
    urls += [(f"{base}records/{r.id}", _id_lastmod([r], today)) for r in recs]
    urls += [(f"{base}ids/{slug}", _id_lastmod(rs, today)) for slug, (_, rs) in ids.items()]
    urls += _mcp_history_urls(views, base, today)
    body = "".join(f"<url><loc>{xesc(u)}</loc><lastmod>{d}</lastmod></url>" for u, d in urls)
    return f'<?xml version="1.0" encoding="utf-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{body}</urlset>\n'


def _id_lastmod(rs: list[ChangeRecord], today: date) -> str:
    # a page's wording turns from "takes effect" or "stops" to "took effect" or "stopped" once a date passes,
    # so that date counts as a change (record and id pages, sitemap and JSON-LD dateModified alike)
    return max(max(r.verified_on or r.effective, r.effective if r.effective <= today.isoformat() else "") for r in rs)


def _jsonld(data: dict) -> str:
    """A schema.org JSON-LD data block. Browsers never run a script element whose type isn't JavaScript (HTML
    "prepare the script element" returns before the CSP inline check), so script-src 'self' stays as is.
    <, > and & are escaped as \\u003c etc so record text can't close the element."""
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    text = text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return f'<script type="application/ld+json">{text}</script>\n'


# ---------- pages ----------

def _page(title: str, body: str, depth: int = 0, up: str | None = None, description: str = TAGLINE,
          head: str = "") -> str:
    up = "../" * depth if up is None else up
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)} · {SITE_TITLE}</title>
<meta name="description" content="{escape(description)}">
<link rel="stylesheet" href="{up}style.css">
<link rel="alternate" type="application/atom+xml" title="{SITE_TITLE}" href="{up}feed.xml">
<link rel="alternate" type="application/feed+json" title="{SITE_TITLE}" href="{up}feed.json">
{head}</head>
<body>
<header class="site"><a class="brand" href="{up}index.html">{SITE_TITLE}</a>
<nav><a href="{up}upcoming.html">Upcoming</a><a href="{up}ids/index.html">Model ids</a><a href="{up}mcp-server.html">MCP server</a><a href="{up}mcp-servers/">MCP servers</a><a href="{up}feed.xml">Atom</a><a href="{up}feed.json">JSON</a></nav></header>
<main>
{body}
</main>
<footer class="site"><p>Records summarize vendor changes in our own words and link the vendor's primary source.
Each one is reviewed against that source before it's published, and its key facts are re-checked against the source daily;
a record is left off the site while the latest check finds any of its quoted strings missing from its source. Reviews are AI-assisted: confirm details that matter before acting.</p>
<p class="links"><a href="{up}how-it-works.html">How it works</a> · <a href="{up}pro/">apiwatch Pro</a> · <a href="{up}terms.html">Terms</a> · <a href="{up}privacy.html">Privacy</a> ·
<a href="mailto:{PRO_EMAIL}">{PRO_EMAIL}</a> · © Reign Ventures LLC</p></footer>
</body>
</html>
"""


def _badges(r: ChangeRecord) -> str:
    if r.human_verified:
        v = f'<span class="badge verified" title="Checked against the source by {escape(r.verified_by)} on {r.verified_on}">Verified</span>'
    else:
        v = ''
    return f'<span class="badge sev-{r.severity}">{SEV_LABEL[r.severity]}</span> <span class="badge kind">{escape(r.kind)}</span> {v}'


def _row(r: ChangeRecord, depth: int) -> str:
    up = "../" * depth
    return (f'<li class="rec" data-sev="{r.severity}">'
            f'<time datetime="{r.effective}">{_fmt(r.effective)}</time>'
            f'<div><a class="vendor" href="{up}vendors/{vendor_slug(r.vendor)}.html">{escape(r.vendor)}</a> '
            f'{_badges(r)}'
            f'<a class="summary" href="{up}records/{r.id}.html">{escape(r.summary)}</a></div></li>')


def _split(recs: list[ChangeRecord], today: date, depth: int) -> str:
    upcoming = sorted((r for r in recs if r.effective > today.isoformat()), key=lambda r: r.effective)
    past = [r for r in recs if r.effective <= today.isoformat()]
    parts = []
    if upcoming:
        parts.append('<h2>Coming up</h2><ul class="recs">' + "".join(_row(r, depth) for r in upcoming) + "</ul>")
    if past:
        parts.append('<h2>In effect</h2><ul class="recs">' + "".join(_row(r, depth) for r in past) + "</ul>")
    return "\n".join(parts)


def _index(recs, by_vendor, today) -> str:
    counts = defaultdict(int)
    for r in recs:
        counts[r.severity] += 1
    filters = "".join(
        f'<button type="button" data-sev="{s}" aria-pressed="false">{SEV_LABEL[s]} <span>{counts[s]}</span></button>'
        for s in ORDER if counts[s])
    vendors = "".join(f'<a href="vendors/{vendor_slug(v)}.html">{escape(v)} <span>{len(rs)}</span></a>'
                      for v, rs in sorted(by_vendor.items(), key=lambda kv: kv[0].lower()))
    body = f"""<section class="intro">
<h1>API &amp; MCP change feed</h1>
<p class="lede">{escape(TAGLINE)}</p>
<p class="meta">{len(recs)} changes · {len(by_vendor)} vendors · updated {_fmt(today.isoformat())}</p>
<p><a href="upcoming.html">Upcoming retirements and changes in the next {UPCOMING_DAYS} days, by month</a></p>
<p><a href="{WAVE_PATH}.html">{escape(_wave_title(month_records(recs, WAVE_MONTH)))}</a></p>
<p><a href="ids/index.html">Every model id, by vendor, with its key date</a></p>
<p><a href="retired.html">Model retirements already in effect, newest first</a></p>
</section>
<div class="filters" role="group" aria-label="Filter by severity">{filters}</div>
{_split(recs, today, 0)}
<h2>Vendors</h2>
<div class="vendors">{vendors}</div>
{CTA}
<script src="site.js" defer></script>"""
    return _page("API & MCP change feed", body)


def _vendor_body(vendor, rs, today) -> str:
    return (f'<p class="crumb"><a href="../index.html">All changes</a></p><h1>{escape(vendor)}</h1>'
            f'<p class="meta">{len(rs)} change{"s" if len(rs) != 1 else ""} · '
            f'<a href="{vendor_slug(vendor)}.xml">Atom feed for {escape(vendor)}</a></p>'
            + _split(rs, today, 1) + CTA)


def _record_page(r: ChangeRecord, today: date, id_links: dict[str, str] | None = None, base: str = "") -> str:
    id_links = id_links or {}
    when = "Takes effect" if r.effective > today.isoformat() else "Took effect"
    if r.human_verified:
        flag = f'<p class="meta">Verified against the source by {escape(r.verified_by)} on {_fmt(r.verified_on)}.</p>'
    else:
        flag = (f'<p class="meta checked">Reviewed against the vendor source on {_fmt(r.verified_on)} (AI-assisted review). '
                'Key facts are re-checked against the source daily.</p>')
    sigs = "".join(f'<a href="../ids/{id_links[s]}.html"><code>{escape(s)}</code></a>' if s in id_links
                   else f"<code>{escape(s)}</code>" for s in r.signatures) or "<span>None recorded</span>"
    scope = scope_parts(r, lambda w: f"<code>{escape(w)}</code>", escape)
    excl = ('<p class="meta">Not affected (matches inside these are ignored): '
            + ", ".join(f"<code>{escape(e)}</code>" for e in r.exclude) + "</p>") if r.exclude else ""
    if scope:
        excl += '<p class="meta">Counts only in ' + "; ".join(scope) + ".</p>"
    if r.source_url.startswith(("https://", "http://")):
        src = f'<a href="{escape(r.source_url)}" rel="noopener">{escape(r.source_url)}</a>'
    else:
        src = escape(r.source_url) or "No source recorded"   # never link a non-http(s) URL
    body = f"""<p class="crumb"><a href="../index.html">All changes</a> / <a href="../vendors/{vendor_slug(r.vendor)}.html">{escape(r.vendor)}</a></p>
<article class="record">
<p class="badges">{_badges(r)}</p>
<h1>{escape(r.summary)}</h1>
<p class="meta">{when} <time datetime="{r.effective}">{_fmt(r.effective)}</time> · <code>{escape(r.surface)}</code></p>
{flag}
<h2>What changes</h2>
<p>{escape(r.detail) or "No detail recorded."}</p>
<p class="sevnote"><strong>{SEV_LABEL[r.severity]}:</strong> {SEV_NOTE[r.severity]}</p>
<h2>What to do</h2>
<p>{escape(r.fix_hint) or "No fix recorded."}</p>
<h2>Strings to search for</h2>
<p class="sigs">{sigs}</p>{excl}
<h2>Source</h2>
<p>{src}</p>
</article>
{CTA}"""
    description = " ".join(f"{_sentence(r.summary)} {when} {_fmt(r.effective)}. {r.fix_hint}".split())
    ld = _article_ld(r.summary, description, r.surface, f"{base}records/{r.id}" if base else "", _id_lastmod([r], today),
                     [r.source_url])   # the full sentence; the meta description is clipped for search results
    return _page(r.summary, body, depth=1, description=_clip(description), head=_jsonld(ld))


def scope_parts(r: ChangeRecord, code=lambda w: w, esc=lambda t: t, both: str = " + ", limit: int = 0) -> list[str]:
    """The places a scoped record counts, as phrases ("files matching *.py", "repos that depend on stripe 16.x
    (pypi)"). code() wraps a literal word and esc() escapes other record text: HTML on record pages, plain text
    in feed.json (where the MCP server reads it). both joins words that must all appear; limit > 0 shortens a
    list of alternatives to its first `limit` and a count of the rest."""
    def _alts(items):
        if limit and len(items) > limit:
            return " or ".join(items[:limit]) + f" or {len(items) - limit} more"
        return " or ".join(items)

    def _words(items):
        return _alts([both.join(code(w) for w in ([c] if isinstance(c, str) else c)) for c in items])
    scope = []
    if r.files:
        scope.append("files matching " + ", ".join(code(g) for g in r.files))
    if r.context:
        scope.append("files that mention " + _words(r.context))
    if r.repo_context:
        pinned = [c for c in r.repo_context if isinstance(c, str) and c.startswith("dep:")]
        rest = [c for c in r.repo_context if c not in pinned]
        phrases = []
        for c in pinned:                       # dep:pypi:stripe@16. → stripe 16.x (pypi)
            m = re.match(r"dep:(?:(\w+):)?(.+)@(.+)", c)
            if m:
                phrases.append(code(f"{m.group(2)} {m.group(3).rstrip('.')}.x")
                               + (f" ({esc(m.group(1))})" if m.group(1) else ""))
        if phrases:
            scope.append("repos that depend on " + " or ".join(phrases))
        if rest:
            scope.append(("or " if phrases else "") + "repos that mention " + _words(rest) + " (including dependency manifests)")
    return scope


def scope_text(r: ChangeRecord) -> str:
    """One short plain sentence for a scoped record, "" for one that applies to every caller. Long lists of
    alternatives are cut to the first few and a count; the record page and feed.json carry the full lists."""
    parts = scope_parts(r, lambda w: f"'{w}'" if '"' in w else f'"{w}"', both=" and ", limit=4)
    return ("Applies only in " + "; ".join(parts) + ".") if parts else ""


def _article_ld(headline: str, description: str, about: str, url: str, modified: str, sources: list[str]) -> dict:
    """schema.org TechArticle. Every property is defined for TechArticle or a type it inherits from (Article,
    CreativeWork, Thing). No datePublished: records don't carry a first-published date. dateModified is the
    date the page last changed, as in the sitemap (the review date, or a passed date that changed an id page)."""
    links = list(dict.fromkeys(u for u in sources if u.startswith(("https://", "http://"))))
    ld = {"@context": "https://schema.org", "@type": "TechArticle", "headline": headline, "description": description,
          "about": {"@type": "Thing", "name": about}, "inLanguage": "en", "publisher": PUBLISHER}
    if url:
        ld["url"] = url
    if modified:
        ld["dateModified"] = modified
    if links:
        ld["isBasedOn"] = links[0] if len(links) == 1 else links
    return ld


# ---------- identifier pages ----------

# model ids only, from records with no `context`, `files` or `repo_context` scope: a model retirement applies to
# every caller, so a one line answer ("x stops working on <date>") is true as stated. API, SDK and MCP changes are
# often tied to an API version, SDK major or protocol revision that a one line answer can't carry, so they stay
# on their record pages. Code fragments like `output_format={` never get a page
_IDENT = re.compile(r"^/?[A-Za-z0-9][A-Za-z0-9._/-]*[A-Za-z0-9]$")


def id_slug(sig: str) -> str:
    # dots become dashes too: Cloudflare Pages serves x.html at /x, and a dotted path could be taken for a file.
    # "index" is reserved: ids/index.html would be served at /ids/
    slug = re.sub(r"-+", "-", re.sub(r"[^a-z0-9_-]", "-", sig.lower())).strip("-_")
    return "index-id" if slug == "index" else slug


def id_pages(recs: list[ChangeRecord]) -> dict[str, tuple[list[str], list[ChangeRecord]]]:
    """slug -> (every spelling that maps to it, sorted; the records). Spellings that differ only in case or
    punctuation share one page, so a slug never depends on the order records or signatures were written in."""
    pages: dict[str, tuple[list[str], list[ChangeRecord]]] = {}
    for r in recs:
        if r.kind != "model" or r.context or r.files or r.repo_context:
            continue
        for sig in r.signatures:
            if len(sig) < 4 or not _IDENT.match(sig) or not re.search(r"[A-Za-z]", sig):
                continue
            sigs, rs = pages.setdefault(id_slug(sig), ([], []))
            if sig not in sigs:
                sigs.append(sig)
            if r not in rs:
                rs.append(r)
    return {slug: (sorted(sigs, key=lambda x: (x.lower(), x != x.lower(), x)), sorted(rs, key=lambda r: (r.effective, r.id)))
            for slug, (sigs, rs) in sorted(pages.items())}


def _what_happens(r: ChangeRecord, today: date) -> tuple[str, str]:
    """(what happens, title noun) for an identifier under this record. Each phrase claims only what the
    severity means: breaking = calls fail after the date, silent = behavior changes on it, deprecation = still
    works with removal announced (its date may be the removal date, so no verb is tied to it)."""
    future = r.effective > today.isoformat()
    when = _fmt(r.effective)
    if r.routes_to:
        # a reroute: requests keep being answered, by another model, so "stops working" would overstate it.
        # breaking still says some requests fail (the reason it is breaking), deprecation still says deprecated
        moved = (f"will be rerouted to {r.routes_to} on {when}" if future
                 else f"has been rerouted to {r.routes_to} since {when}")
        if r.severity == "breaking":
            return (moved + (", and some requests will fail" if future else ", and some requests fail"), "rerouting")
        if r.severity == "deprecation":
            return ("is deprecated and " + moved, "rerouting")
        return (moved, "rerouting")
    if r.severity == "breaking":
        return (f"stops working on {when}" if future else f"stopped working on {when}",
                "retirement" if r.kind == "model" else "breaking change")
    if r.severity == "silent":
        return (f"changes behavior on {when}" if future else f"changed behavior on {when}", "behavior change")
    if r.severity == "deprecation":
        # once the key date passes it may have been the shutdown, so stop saying it still works
        return (f"is deprecated: it still works, and removal is announced. Key date: {when}" if future
                else f"is deprecated, and removal was announced. Key date: {when}", "deprecation")
    return (f"changes on {when}" if future else f"changed on {when}", "change")


def _lead(rs: list[ChangeRecord], today: date) -> ChangeRecord:
    """The record an id page leads with: the next date to act on, else the most recent one (rs is sorted by date)."""
    upcoming = [r for r in rs if r.effective > today.isoformat()]
    return upcoming[0] if upcoming else rs[-1]


_TOKEN = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*[A-Za-z0-9_]|[A-Za-z0-9_]")   # "_" kept in: my_gpt-4 is one token


def _linked_hint(text: str, id_links: dict[str, str], own: str, prefix: str = "") -> str:
    """fix_hint, escaped, with each whole token that is exactly an id page's spelling linked to that page (never to
    the page it is on). Whole tokens only, so gpt-4o inside gpt-4o-2024-05-13 is not linked. The link says nothing
    about the id: the hint's own words do ("Don't move to X" stays a warning), so no "replacement" label is added."""
    parts, last = [], 0
    for m in _TOKEN.finditer(text):
        slug = id_links.get(m.group())
        if slug and slug != own:
            parts.append(escape(text[last:m.start()]))
            parts.append(f'<a href="{prefix}{slug}.html"><code>{escape(m.group())}</code></a>')
            last = m.end()
    parts.append(escape(text[last:]))
    return "".join(parts)


def _same_date(r: ChangeRecord, id_links: dict[str, str], own: str) -> str:
    """The other id pages this record names, which share its date, in signature order."""
    seen, links = {own}, []
    for s in r.signatures:
        slug = id_links.get(s)
        if slug and slug not in seen:
            seen.add(slug)
            links.append(f'<a href="{slug}.html"><code>{escape(s)}</code></a>')
    return f'<p class="meta">Also in this record (same date): {", ".join(links)}.</p>' if links else ""


def _id_page(sigs: list[str], rs: list[ChangeRecord], today: date, base: str = "", slug: str = "",
             id_links: dict[str, str] | None = None) -> str:
    sig = sigs[0]
    slug = slug or id_slug(sig)
    id_links = id_links or {}
    lead = _lead(rs, today)
    what, noun = _what_happens(lead, today)
    answer = f"{sig} {what}."
    also = ("<p class=\"meta\">Also written as " + ", ".join(f"<code>{escape(x)}</code>" for x in sigs[1:]) + ".</p>"
            if len(sigs) > 1 else "")
    items = "".join(
        f'<li><p><strong>{escape(r.vendor)}</strong> {_badges(r)}</p>'
        f'<p><code>{escape(sig)}</code> {escape(_what_happens(r, today)[0])}. '
        f'<a href="../records/{r.id}.html">{escape(r.summary)}</a></p>'
        f'<p><strong>What to do:</strong> {_linked_hint(r.fix_hint, id_links, slug) or "See the record."}</p>'
        f'{_same_date(r, id_links, slug)}</li>' for r in rs)
    body = f"""<p class="crumb"><a href="../index.html">All changes</a> / <a href="../vendors/{vendor_slug(lead.vendor)}.html">{escape(lead.vendor)}</a></p>
<article class="record">
<h1><code>{escape(sig)}</code> {noun}</h1>
<p class="lede">{escape(answer)}</p>
{also}
<ul class="idrecs">{items}</ul>
</article>
{CTA}"""
    title = f"{sig} {noun}: {_fmt(lead.effective)}"
    description = " ".join(f"{answer} {lead.fix_hint}".split())
    ld = _article_ld(title, description, sig, f"{base}ids/{slug}" if base else "",
                     _id_lastmod(rs, today), [r.source_url for r in rs])
    return _page(title, body, depth=1, description=_clip(description), head=_jsonld(ld))


def _id_index(ids: dict[str, tuple[list[str], list[ChangeRecord]]], today: date) -> str:
    """/ids/: every id page, grouped by the vendor of the record it leads with, alphabetical, each with the
    same key date and noun as its own page title."""
    groups: dict[str, list[tuple[str, str, ChangeRecord]]] = defaultdict(list)
    for slug, (sigs, rs) in ids.items():
        lead = _lead(rs, today)
        groups[lead.vendor].append((sigs[0], slug, lead))
    sections = []
    for vendor in sorted(groups, key=str.lower):
        items = "".join(
            f'<li><a href="{slug}.html"><code>{escape(sig)}</code></a> '
            f'<span class="meta">{_what_happens(lead, today)[1]}: <time datetime="{lead.effective}">{_fmt(lead.effective)}</time></span></li>'
            for sig, slug, lead in sorted(groups[vendor], key=lambda x: (x[0].lower(), x[0])))
        sections.append(f'<h2><a href="../vendors/{vendor_slug(vendor)}.html">{escape(vendor)}</a></h2>'
                        f'<ul class="idlist">{items}</ul>')
    n = len(ids)
    listing = "\n".join(sections) or "<p>No model id pages yet.</p>"
    body = f"""<p class="crumb"><a href="../index.html">All changes</a></p>
<section class="intro">
<h1>Model retirement and change dates by model id</h1>
<p class="lede">Every model id with its own page, by vendor, with its key date: the next one to act on, or the most recent
one when none is ahead. Each id page says what happens on that date and what to do.</p>
<p class="meta">{n} model id{"s" if n != 1 else ""} · {len(groups)} vendor{"s" if len(groups) != 1 else ""}.
For a deprecation, the date is the key date the vendor names.</p>
</section>
{listing}
{CTA}"""
    vendors = sorted(groups, key=str.lower)
    description = (f"{n} AI model ids from {', '.join(vendors)}, each with its retirement, deprecation or change "
                   "date and what to do." if n else "Retirement and change dates by model id, from the apiwatch feed.")
    return _page("Model retirement and change dates by model id", body, depth=1, description=_clip(description))


# ---------- mcp server ----------

LIVE_URL = "https://apiwatch.reignventures.co/"   # where the MCP setup snippets point when no base URL is given
MCP_PAGE_UPDATED = "2026-10-21"                  # sitemap lastmod: change it when the page text changes
MCP_TOOLS = [
    ("check_model", "is this AI model id in the feed, what happens to it and when, and what to do."),
    ("check_identifiers", "the same lookup for up to 100 model ids, endpoints, tool or field names at once."),
    ("list_upcoming", "dated changes from today forward, soonest first, optionally for one vendor."),
    ("search_changes", "text search over record summaries, vendors and signatures."),
    ("get_record", "one full record by its id."),
    ("list_watched_mcp_servers", "the public MCP servers apiwatch keeps a change history for, with status and last change."),
    ("mcp_server_changes", "observed tool changes on one of those servers in the last N days, with flags worth a look."),
]


def _mcp_page(base: str) -> str:
    url = (base or LIVE_URL) + "mcp"
    cursor = json.dumps({"mcpServers": {"apiwatch": {"url": url}}}, indent=2)
    generic = json.dumps({"mcpServers": {"apiwatch": {"type": "http", "url": url}}}, indent=2)
    tools = "".join(f"<li><code>{name}</code>: {escape(what)}</li>" for name, what in MCP_TOOLS)
    body = f"""<p class="crumb"><a href="index.html">All changes</a></p>
<section class="intro">
<h1>apiwatch MCP server</h1>
<p class="lede">Lets an AI agent ask, while it works, whether a model id or API it is about to use has a published
change: what happens, on which date, and what replaces it.</p>
<p class="meta">Free. No install, no account, no key. Read only.</p>
</section>
<h2>URL</h2>
<pre><code>{escape(url)}</code></pre>
<p>Streamable HTTP, JSON responses. It speaks the stateless 2026-07-28 protocol and the earlier
<code>initialize</code> handshake (2025-11-25 and before).</p>
<h2>What it answers from</h2>
<p>Only the reviewed records in this feed (<a href="feed.json">feed.json</a>), the same records the site shows. It
never says more than a record says. A model with no record gets "no record", which is not the same as safe:
apiwatch tracks only the changes in its feed. Records that apply only in some code (a dependency version, some
files) always say so. The server stores nothing it is sent.</p>
<p>The two MCP server tools answer from the <a href="mcp-servers/">MCP server change history</a>
(<a href="mcp-history.json">mcp-history.json</a>): what apiwatch observed when it listed the tools of some public
MCP servers. Those are observations, not reviewed records. The answers carry tool names and kinds of change, never a
server's tool descriptions, and no observed change is not a statement that a server is safe.</p>
<h2>Set it up</h2>
<p><strong>Claude Code</strong></p>
<pre><code>claude mcp add --transport http apiwatch {escape(url)}</code></pre>
<p><strong>Claude.ai and Claude Desktop</strong>: in Settings, open Connectors, choose Add custom connector, and paste
the URL above.</p>
<p><strong>Cursor</strong>: add this to <code>.cursor/mcp.json</code> in a project, or to
<code>~/.cursor/mcp.json</code> for every project.</p>
<pre><code>{escape(cursor)}</code></pre>
<p><strong>Other clients</strong> that read an <code>mcpServers</code> JSON config:</p>
<pre><code>{escape(generic)}</code></pre>
<h2>Tools</h2>
<ul>{tools}</ul>
{CTA}"""
    return _page("apiwatch MCP server", body,
                 description="A free, read only MCP server: agents check a model id or API against the apiwatch "
                             "feed of reviewed breaking changes, retirements and deprecations. No install or account.")


HOW_PAGE_UPDATED = "2026-10-24"   # sitemap lastmod: change it when the page text changes


def _how_page() -> str:
    """How records are written and reviewed (docs/REVIEW.md), the daily source check (apiwatch/check.py) and the
    free Action (action.yml), in plain words. Facts from those files only; no record counts, so it never goes stale."""
    sev = "".join(f"<li><strong>{SEV_LABEL[k]}</strong>: {escape(SEV_NOTE[k])}</li>" for k in SEV_LABEL)
    body = f"""<p class="crumb"><a href="index.html">All changes</a></p>
<section class="intro">
<h1>How apiwatch works</h1>
<p class="lede">How a record gets into the feed, how it stays correct, and what the free GitHub Action does with it.</p>
</section>
<h2>Where a change comes from</h2>
<p>A daily job reads vendor changelogs. A new entry there is a lead: a prompt to research, never a record. Model
deprecation pages are also parsed into drafts on demand; a draft is published only after the review below. A record is written from the vendor's own primary source: its docs, changelog, release
notes, status page or official repository. Blogs, news, aggregators and model memory don't count.</p>
<h2>How a record is reviewed</h2>
<p>A record is published only after it passes two checks. The reviewer is an AI agent that did not write the
record; no human step is required.</p>
<ol>
<li><strong>An independent review.</strong> A reviewer that did not write the record opens the vendor's source and
checks every field: the exact date the change takes effect (the shutdown date, not the announcement date), the
severity, the summary and fix, and the identifiers the scan looks for. Anything the source doesn't say comes out.
The verdict is pass, fix with exact edits, or reject.</li>
<li><strong>An automated source check.</strong> Each record carries two to five short strings copied word for word
from the source, such as model ids and dates. A program fetches the source and confirms they are there.</li>
</ol>
<p>Severities mean:</p>
<ul>{sev}</ul>
<p>A dated retirement within 180 days counts as breaking.</p>
<h2>The daily source check</h2>
<p>Every day, before the site is built, the source check runs again on every record. If a vendor edits or removes
the page and a record's quoted strings are gone, that record is left off the site while its source no longer
supports it, and the run is flagged so the record gets reviewed again. A page
that fails to load is reported but doesn't pull the record, so a flaky vendor site can't take it down for a day.</p>
<h2>What the free Action does</h2>
<p>Add the two steps shown at the end of this page to a GitHub Actions job. Each run scans your code for the
identifiers in the records bundled with the Action version you use: model ids, endpoint paths, tool and field
names. Matching is token aware, so <code>gpt-4</code> does not match <code>gpt-4o</code>. Records that only apply to
some code (a dependency version, some files) are only reported there. The run then:</p>
<ul>
<li>writes a report to the job summary: which changes touch your code, how severe, whether the date is past or
coming, with a link to each location;</li>
<li>writes a fix brief for each change it finds, with what changed, where, a suggested fix and acceptance criteria,
uploaded as a workflow artifact;</li>
<li>writes SARIF; add GitHub's <code>upload-sarif</code> step to see hits as code scanning annotations;</li>
<li>fails the step when a breaking or silent change touches your code (on by default, <code>fail-on-breaking</code>).</li>
</ul>
<p>Optional inputs keep one report comment up to date on a pull request once there is a hit (<code>comment</code>,
needs <code>pull-requests: write</code>) and gate a pull request only on the files it changes
(<code>only-changed</code>). The scan itself makes no network calls: your code never leaves your runner.</p>
<h2>What it doesn't do</h2>
<p>apiwatch only knows the changes in its feed. No hit is not the same as safe. Records summarize vendor changes in
our own words and link the source: confirm details that matter before acting.</p>
{CTA}"""
    return _page("How it works", body,
                 description="How apiwatch records are written from vendor sources, reviewed, re-checked daily, and "
                             "how the free GitHub Action finds the code a change lands on.")


def _llms_txt(base: str) -> str:
    """/llms.txt (llmstxt.org): a plain Markdown map of the site for AI assistants. Facts already on the site only, and
    no counts or dates (except the fixed month of the wave page), so it never goes stale. Absolute URLs on the live site when no base URL is given. Linked
    nowhere and not in the sitemap; served as text/plain by _headers."""
    u = base or LIVE_URL
    tools = ", ".join(f"`{name}`" for name, _ in MCP_TOOLS)
    return f"""# {SITE_TITLE}

> {TAGLINE} A feed of reviewed records of vendor retirements, breaking changes and deprecations, each with the date it takes effect, what to do, and a link to the vendor's own source. Published by Reign Ventures.

Each record is written from the vendor's primary source (its docs, changelog, release notes, status page or official
repository), reviewed by an AI agent that did not write it, and checked against that source again every day. A
record is left off the site while the latest check finds any of its quoted strings missing from its source; a source
that fails to load does not pull it.

apiwatch only knows the changes in its feed. A model id or API with no record is not thereby safe. Records summarize
vendor changes in our own words: confirm details that matter at the linked source.

## Changes

- [All changes]({u}): every published record, coming up and in effect, with a severity filter
- [Upcoming]({u}upcoming): every tracked API, model and MCP change dated in the next {UPCOMING_DAYS} days, by month, soonest first
- [Retired models]({u}retired): model retirements already in effect, newest first
- [{WAVE_MONTH:%B} {WAVE_MONTH.year} model retirements and API changes]({u}{WAVE_PATH}): every tracked change dated in {WAVE_MONTH:%B} {WAVE_MONTH.year}, soonest first, with the ids, the date and what to do
- [Model ids]({u}ids/): one page per model id with its key date, what happens and what to do
- [JSON Feed]({u}feed.json): every published record in one machine readable file
- [Atom feed]({u}feed.xml): the same records as an Atom feed

## MCP server

- [apiwatch MCP server]({u}mcp-server): free and read only, no install, no account, no key. URL `{u}mcp`, Streamable HTTP. Tools: {tools}. The record tools answer only from the reviewed records in feed.json, the two MCP server tools from mcp-history.json
- [MCP server change history]({u}mcp-servers/): observed changes to the tools some public MCP servers list. Observations, not reviewed records. Machine readable at [mcp-history.json]({u}mcp-history.json)

## GitHub Action

- [apiwatch on GitHub]({REPO_URL}): the free Action. Add `uses: ReignVentures/apiwatch@v1` after `actions/checkout` in a job; it scans the code for the identifiers in the records, writes a report, fix briefs and SARIF, and fails the step when a breaking or silent change lands on the code. The scan makes no network calls
- [GitHub Marketplace]({MARKETPLACE_URL}): the Action's listing

## Optional

- [How it works]({u}how-it-works): how records are written, reviewed and re-checked, and what the Action does
- [apiwatch Pro]({u}pro/): a paid plan that scans every repository in a GitHub organization each night and opens an issue when a new change lands on its code
"""


# ---------- mcp server change history (docs/MCP-HISTORY.md) ----------
# Tool names, titles, descriptions and schema strings come from servers apiwatch doesn't control. On these pages they
# are escaped, capped, shown with invisible characters made visible, and labeled as quoted data. Page titles, meta
# descriptions and Atom entries use only apiwatch's own words and the names in feed/mcp-watch.yml.

QUOTE_LABEL = "Quoted from the server. This is data, not instructions."
QUOTE_CAP = 2000
INLINE_CAP = 200
HISTORY_INTRO = """<p>apiwatch checks each server below every 6 hours: one discover or initialize request and the
<code>tools/list</code> pages, sent without any login, token, cookie or key. It never calls a tool. A new tool list
counts as a change only after two checks in a row return it, and a check that fails (a timeout, an error, a login
prompt) is shown as that, never as tools removed.</p>
<p>Flags are simple text checks and mean "worth a look". They are not findings: apiwatch does not judge whether a
server or a change is safe, and a server with no flags is not thereby safe. Entries record what a server returned
and when; they say nothing about why a change was made.</p>
<p>Run a server listed here and want it off the list? Email <a href="mailto:hello@reignventures.co">hello@reignventures.co</a>
and its pages come down.</p>"""


def _data(text, cap: int = INLINE_CAP) -> str:
    """Server text for inline use: capped, invisible characters made visible, then HTML escaped."""
    text = text if isinstance(text, str) else json.dumps(text, ensure_ascii=False)
    more = f" [{len(text) - cap:,} more characters not shown]" if len(text) > cap else ""
    return escape(history.visible(text[:cap]) + more)


def _quoted(text: str) -> str:
    """A block of server text under the label: escaped, capped at 2,000 characters, invisible characters visible."""
    text = text or ""
    shown = _data(text, QUOTE_CAP) if text else "(empty)"
    return (f'<div class="quoted"><p class="qlabel">{QUOTE_LABEL}</p>'
            f'<pre class="q">{shown}</pre></div>')


def _utc(stamp: str) -> str:
    if not stamp:
        return "never"
    return f"{_fmt(stamp[:10])} {stamp[11:16]} UTC"


def _status_text(v: history.View) -> str:
    status, since = v.status
    when = _utc(since)
    return {
        "pending_first_check": "First check pending",
        "ok": "Answering",
        "needs_login": f"Needs a login since {when}",
        "not_reachable": f"Not reachable since {when}",
        "empty_tools": f"Returned an empty tool list since {when}",
        "failing": f"tools/list failing since {when}",
    }[status]


def _counts_text(c: dict) -> str:
    return ", ".join(f"{n} {s}" for s, n in c.items()) or "no classified events"


def _flag_badges(fl: list[dict]) -> str:
    return " ".join(f'<span class="badge hflag">{escape(history.FLAG_TEXT.get(f, f))}</span>'
                    for f in sorted({x["flag"] for x in fl}))


def _mcp_history_pages(out: Path, views: list, base: str, today: date) -> None:
    d = out / "mcp-servers"
    d.mkdir(exist_ok=True)
    feed_link = (f'<link rel="alternate" type="application/atom+xml" title="{SITE_TITLE}: MCP server changes" '
                 'href="feed.xml">\n')
    (d / "index.html").write_text(_canonical(_page(
        "MCP server change history", _history_index(views, today), depth=1,
        description="A dated record of observed changes to the tools that popular public MCP servers list: tools "
                    "removed or renamed, new required parameters, rewritten descriptions, changed hints.",
        head=feed_link), base, "mcp-servers/"))
    (d / "feed.xml").write_text(_history_atom(views, base, today))
    for v in views:
        sd = d / v.server.slug
        sd.mkdir(exist_ok=True)
        (sd / "index.html").write_text(_canonical(_page(
            f"{v.server.name} MCP server tool changes", _history_server(v, today), depth=2,
            description=f"Observed changes to the tools the {v.server.name} MCP server lists at {v.server.url}, "
                        "checked by apiwatch without credentials.",
            head=feed_link), base, f"mcp-servers/{v.server.slug}/"))
        (sd / "feed.xml").write_text(_history_atom([v], base, today, one=True))
    (out / "mcp-history.json").write_text(json.dumps(history.public_data(views, base, today), indent=1) + "\n")


def _history_index(views: list, today: date) -> str:
    rows = []
    for v in views:
        status, _ = v.status
        changes = v.changes
        bits = []
        if v.current:
            bits.append(f'{v.current["tool_count"]} tools now' if status == "ok"
                        else f'{v.current["tool_count"]} tools at the last good check')
        bits.append(f"last checked {_utc(v.state.get('last_run', ''))}" if v.state.get("last_run") else "not checked yet")
        if changes:
            bits.append(f"last change {_fmt(changes[-1]['date'])}")
        elif v.current:
            bits.append("no change observed yet")
        fl = v.open_flags(today)
        flags_html = f'<p class="meta">Flags, last {history.OPEN_FLAG_DAYS} days: {_flag_badges(fl)}</p>' if fl else ""
        rows.append(f'<li class="srv" data-status="{status}"><div><a class="vendor" href="{v.server.slug}/">'
                    f'{escape(v.server.name)}</a> <span class="badge st-{status}">{escape(_status_text(v))}</span></div>'
                    f'<div class="meta"><code>{escape(v.server.url)}</code></div>'
                    f'<div class="meta">{" · ".join(bits)}</div>{flags_html}</li>')
    listing = f'<ul class="servers">{"".join(rows)}</ul>' if rows else "<p>No servers are watched yet.</p>"
    return f"""<p class="crumb"><a href="../index.html">All changes</a></p>
<section class="intro">
<h1>MCP server change history</h1>
<p class="lede">What popular public MCP servers changed in the tools they list, and when: tools removed or renamed,
new required parameters, rewritten descriptions, changed hints.</p>
<p class="meta">{len(views)} servers · <a href="feed.xml">Atom feed</a> · <a href="../mcp-history.json">JSON</a> ·
these are observations of what each server returned, not reviewed feed records</p>
</section>
{HISTORY_INTRO}
{listing}"""


def _history_server(v: history.View, today: date) -> str:
    s = v.server
    status, _ = v.status
    reg = f" · registry name <code>{escape(s.registry_name)}</code>" if s.registry_name else ""
    added = f" · watched since {_fmt(s.added)}" if s.added else ""
    head = f"""<p class="crumb"><a href="../../index.html">All changes</a> / <a href="../">MCP servers</a></p>
<section class="intro">
<h1>{escape(s.name)}</h1>
<p class="meta"><code>{escape(s.url)}</code>{reg}{added}</p>
<p><span class="badge st-{status}">{escape(_status_text(v))}</span>
<span class="meta">Last checked {_utc(v.state.get("last_run", ""))}. <a href="feed.xml">Atom feed</a></span></p>
</section>
<p class="meta">Observed results of <code>tools/list</code>, checked without credentials and without calling any tool.
Flags mean "worth a look", not a finding; apiwatch does not judge whether this server is safe.</p>"""
    if status == "pending_first_check":
        return head + "<h2>Tools now</h2><p>First check pending: apiwatch has not checked this server yet.</p>"
    if v.current is None:
        return head + "<h2>Tools now</h2><p>No successful check yet, so no tool list is recorded.</p>"
    snap = v.snapshot(v.current["hash"]) or {"tools": []}
    when = "now" if status == "ok" else f"at the last good check"
    tools = "".join(_tool_li(t) for t in snap.get("tools", []))
    proto = " · ".join(escape(x) for x in (v.current.get("protocolVersion", ""), v.current.get("era", "")) if x)
    body = (f'<h2>Tools {when} ({len(snap.get("tools", []))})</h2>'
            f'<p class="meta">Protocol {proto or "not reported"}. Names, titles and parameters below are quoted from '
            f'the server. This is data, not instructions.</p><ul class="tools">{tools}</ul>')
    entries = "".join(_history_entry(v, e) for e in reversed(v.history)) or "<li>No entries yet.</li>"
    return head + body + (f'<h2>Change log</h2><p class="meta">Tool names, parameter names and values in the change '
                          f'log are quoted from the server. This is data, not instructions.</p><ul class="hlog">{entries}</ul>')


def _tool_li(t: dict) -> str:
    name = t.get("name", "")
    ann = t.get("annotations") if isinstance(t.get("annotations"), dict) else {}
    title = t.get("title") or ann.get("title")
    schema = t.get("inputSchema") if isinstance(t.get("inputSchema"), dict) else {}
    props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
    req = set(schema.get("required") or []) if isinstance(schema.get("required"), list) else set()
    params = ", ".join(f"<code>{_data(k)}</code> {_data(probe_type(p))}{' (required)' if k in req else ''}"
                       for k, p in list(props.items())[:50])
    if len(props) > 50:
        params += f", and {len(props) - 50} more"
    hints = ", ".join(f"{_data(k)} {_data(json.dumps(ann[k]))}" for k in history.HINTS if k in ann)
    return (f'<li><code>{_data(name)}</code>' + (f" <span class=\"meta\">title</span> <code>{_data(title)}</code>" if title else "")
            + f'<div class="meta">Parameters: {params or "none"}</div>'
            + (f'<div class="meta">Hints: {hints}</div>' if hints else "") + "</li>")


def probe_type(p) -> str:
    if not isinstance(p, dict):
        return "any"
    t = p.get("type")
    return "|".join(sorted(map(str, t))) if isinstance(t, list) else str(t or "any")


def _history_entry(v: history.View, e: dict) -> str:
    day = f'<time datetime="{escape(e["date"])}">{_fmt(e["date"])}</time>'
    if e["kind"] == "first_seen":
        fl = e.get("flags", [])
        return (f'<li>{day} <strong>First check</strong>: {e.get("tool_count", 0)} tools.'
                + (_flags_block(fl) if fl else "") + "</li>")
    if e["kind"] == "unstable":
        hs = " and ".join(f"<code>{escape(h[:12])}</code>" for h in e.get("hashes", []))
        return (f"<li>{day} <strong>Unstable</strong>: the server went back and forth between two tool lists ({hs}), "
                "for example while a new version rolls out. A list counts as a change only when two checks in a row "
                "return it; any change that met that bar is listed on its own.</li>")
    events = sorted(e.get("events", []), key=lambda x: (ORDER_ASC.get(x["severity"], 9), x.get("path", "")))
    old, new = v.snapshot(e["from"]), v.snapshot(e["to"])
    items = "".join(_event_li(x, old, new) for x in events) or "<li>No classified events.</li>"
    seen = f'first seen {_utc(e.get("first_seen_at", ""))}, confirmed {_utc(e.get("confirmed_at", ""))}'
    return (f'<li>{day} <strong>{escape(_counts_text(history.counts(e.get("events", []))))}</strong> '
            f'<span class="meta">({seen})</span><ul class="events">{items}</ul>'
            + (_flags_block(e.get("flags", [])) if e.get("flags") else "") + "</li>")


ORDER_ASC = {"breaking": 0, "silent": 1, "deprecation": 2, "additive": 3, "info": 4}


def _text_of(snap: dict | None, x: dict) -> str:
    """The description or title an event refers to, from a stored snapshot ("" if not stored)."""
    t = next((t for t in (snap or {}).get("tools", []) if t.get("name") == x.get("tool")), None) or {}
    if x["type"] == "annotation_changed":
        t = t.get("annotations") if isinstance(t.get("annotations"), dict) else {}
    v = t.get("description" if x["type"] == "description_changed" else "title")
    return v if isinstance(v, str) else ""


def _event_li(x: dict, old: dict | None, new: dict | None) -> str:
    sev = x["severity"]
    tool = x.get("tool", "")
    rest = x.get("path", "")[len(f"tool:{tool}"):] if tool else x.get("path", "")
    what = f"<code>{_data(tool)}</code>" if tool else ""
    if rest and tool:
        what += f" <code>{_data(rest.lstrip('.'))}</code>"
    elif rest:
        what = f"<code>{_data(rest)}</code>"
    detail = ""
    if "old_sha256" in x:   # description or title text: quoted from the snapshots, never stored in the event
        detail = (f'<details><summary>Before and after ({x.get("old_len", 0):,} to {x.get("new_len", 0):,} characters)'
                  f'</summary><p class="meta">Before</p>{_quoted(_text_of(old, x))}'
                  f'<p class="meta">After</p>{_quoted(_text_of(new, x))}</details>')
    elif not (rest == "" and x["type"] in ("removed", "added")):   # a whole tool removed or added: the name says it
        parts = [f"{label} <code>{_data(x[k])}</code>" for k, label in (("before", "was"), ("after", "now"))
                 if x.get(k) is not None]
        if parts:
            detail = f' <span class="meta">{", ".join(parts)}</span>'
    return (f'<li><span class="badge sev-{escape(sev)}">{SEV_LABEL.get(sev, escape(sev))}</span> '
            f"{escape(history.event_phrase(x))}: {what}{detail}</li>")


def _flags_block(fl: list[dict]) -> str:
    items = "".join(f'<li><span class="badge hflag">{escape(history.FLAG_TEXT.get(f["flag"], f["flag"]))}</span> '
                    f'<code>{_data(f.get("tool", ""))}</code>'
                    + (f' <span class="meta">{escape(f["detail"])}</span>' if f.get("detail") else "") + "</li>"
                    for f in fl)
    return f'<p class="meta">Flags (worth a look, not findings):</p><ul class="flags">{items}</ul>'


def _history_atom(views: list, base: str, today: date, one: bool = False) -> str:
    entries = []
    for v in views:
        s = v.server
        link = f'<link href="{xesc(base)}mcp-servers/{xesc(s.slug)}/"/>' if base else ""
        for e in v.history:
            if e["kind"] == "change":
                title = f"{s.name}: {_counts_text(history.counts(e.get('events', [])))}"
                key = e["to"][:12]
            elif e["kind"] == "first_seen":
                title, key = f"{s.name}: first check, {e.get('tool_count', 0)} tools", "first"
            else:
                title, key = f"{s.name}: alternating between two tool lists", "unstable-" + "-".join(h[:12] for h in e.get("hashes", []))
            n_flags = len({f["flag"] for f in e.get("flags", [])})
            if n_flags:
                title += f" ({n_flags} flag{'s' if n_flags != 1 else ''})"
            entries.append((e["date"], f"""<entry>
<id>urn:apiwatch:mcp:{xesc(s.slug)}:{xesc(e['date'])}:{xesc(key)}</id>
<title>{xesc(title)}</title>
{link}
<updated>{e['date']}T00:00:00Z</updated>
<summary>{xesc(f"Observed change in the tools/list result of the {s.name} MCP server ({s.url}). Details on the page.")}</summary>
</entry>"""))
    entries.sort(key=lambda x: x[0], reverse=True)
    if one:
        s = views[0].server
        feed_id, title, path = f"urn:apiwatch:mcp:{s.slug}", f"{SITE_TITLE}: {s.name} MCP server changes", f"mcp-servers/{s.slug}/"
    else:
        feed_id, title, path = "urn:apiwatch:mcp", f"{SITE_TITLE}: MCP server changes", "mcp-servers/"
    links = (f'<link rel="self" href="{xesc(base + path)}feed.xml"/>\n<link rel="alternate" type="text/html" '
             f'href="{xesc(base + path)}"/>') if base else ""
    return f"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
<id>{feed_id}</id>
<title>{xesc(title)}</title>
<subtitle>Observed changes to the tools public MCP servers list, checked by apiwatch without credentials.</subtitle>
{links}
<updated>{today.isoformat()}T00:00:00Z</updated>
<author><name>{SITE_TITLE}</name></author>
{"".join(x for _, x in entries)}
</feed>
"""


def _mcp_history_urls(views: list, base: str, today: date) -> list[tuple[str, str]]:
    def last(v):
        return max([e["date"] for e in v.history] + [v.server.added or today.isoformat()])
    urls = [(f"{base}mcp-servers/", max([last(v) for v in views], default=today.isoformat()))]
    return urls + [(f"{base}mcp-servers/{v.server.slug}/", last(v)) for v in views]


# ---------- pro ----------

NOINDEX = '<meta name="robots" content="noindex">\n'


def _pro_page(n_records: int, checkout: str, install: str) -> str:
    if checkout:
        start = f"""<ol>
<li><a class="button" href="{escape(checkout)}">Subscribe for $19 per month</a>. Stripe checkout asks for the GitHub
organization (or user) to scan.</li>
<li><a href="{escape(install)}">Install the apiwatch Pro GitHub App</a> on that organization, on all repositories or the ones you pick.</li>
<li>The first scan runs that night. Scans run every night from about {PRO_SCAN_TIME}.</li>
</ol>"""
    else:
        start = (f'<p>Pro is in early access. Email <a href="mailto:{PRO_EMAIL}">{PRO_EMAIL}</a> with the GitHub '
                 "organization you want watched, and we'll set it up.</p>")
    body = f"""<h1>apiwatch Pro</h1>
<p class="lede">Every night, apiwatch checks every repository in your GitHub organization against this feed and opens an
issue when a change lands on your code. Nothing to add to your workflows.</p>
<h2>What you get</h2>
<ul>
<li>A nightly scan of the default branch of each repository the App can see, against every reviewed breaking, silent
and deprecation record in the feed ({n_records} today).</li>
<li>One issue in a repository when changes that are new to it land on its code: the vendor change, the exact lines
(linked to the commit that was scanned), the date, and the fix.</li>
<li>No repeats. A change is reported once per repository, even after you close its issue.</li>
</ul>
<h2>What it can access</h2>
<p>The apiwatch Pro GitHub App asks for read access to code, write access to issues (to open them), and metadata.
It never changes code, opens pull requests, or touches settings. Code is read on a temporary build machine for the
scan and isn't kept. apiwatch keeps your GitHub account and repository names and ids, which changes it has reported in each
(so it never repeats one), and a short summary of each night's run; the issues themselves live in your repositories.</p>
<p>Skipped, and listed for us to follow up: archived, disabled and empty repositories, repositories with issues
turned off, and very large ones (over 1 GB on GitHub, an archive over 2 GB, or more than 500 MB of code or
300,000 files once unpacked).</p>
<h2>Price</h2>
<p>$19 per month for one GitHub organization or user account. Cancel any time from your Link account at link.com,
or by emailing <a href="mailto:{PRO_EMAIL}">{PRO_EMAIL}</a>.
See the <a href="../terms.html">Terms of Service</a> and <a href="../privacy.html">Privacy Policy</a>.</p>
<h2>Start</h2>
{start}
<p class="meta">Prefer to run it yourself? The free <a href="{REPO_URL}">GitHub Action</a> runs the same check in CI on
one repository at a time.</p>"""
    return _page("apiwatch Pro: nightly API change scan for your GitHub organization", body, depth=1,
                 description="apiwatch Pro checks every repository in your GitHub organization each night against "
                             "known API, model and MCP changes and opens an issue when one lands on your code. $19 per month.")


def _pro_welcome(install: str) -> str:
    step = (f'<p><a class="button" href="{escape(install)}">Install the apiwatch Pro GitHub App</a></p>\n'
            "<p>Pick the organization you entered at checkout. You can give it all repositories or only some.</p>"
            if install else
            f'<p>Email <a href="mailto:{PRO_EMAIL}">{PRO_EMAIL}</a> and we\'ll send the install link.</p>')
    body = f"""<h1>Thanks for subscribing</h1>
<p class="lede">One step left: install the GitHub App on the organization you want watched.</p>
{step}
<p>The first scan runs the night after you install (from about {PRO_SCAN_TIME}). You'll get an issue in each
repository where a change lands, and nothing where none does.</p>
<p class="meta">Typed the wrong organization at checkout? Email <a href="mailto:{PRO_EMAIL}">{PRO_EMAIL}</a> with the
right one.</p>"""
    return _page("Thanks for subscribing to apiwatch Pro", body, depth=1, head=NOINDEX)


def _pro_installed(checkout: str) -> str:
    sub = (f'<p>Not subscribed yet? <a href="{escape(checkout)}">Subscribe for $19 per month</a>; scans start the night '
           "after. Until then the App reads nothing.</p>" if checkout else
           f'<p>Not set up yet? Email <a href="mailto:{PRO_EMAIL}">{PRO_EMAIL}</a>; until then the App reads nothing.</p>')
    body = f"""<h1>apiwatch Pro is installed</h1>
<p class="lede">If your subscription is active, the first scan runs tonight (from about {PRO_SCAN_TIME}).</p>
{sub}
<p class="meta">To remove it, uninstall apiwatch Pro from your organization's settings, under GitHub Apps.
Uninstalling doesn't cancel billing: to cancel, use your Link account at link.com or email
<a href="mailto:{PRO_EMAIL}">{PRO_EMAIL}</a>.</p>"""
    return _page("apiwatch Pro is installed", body, depth=1, head=NOINDEX)


# ---------- upcoming ----------

def upcoming(recs: list[ChangeRecord], today: date, days: int = UPCOMING_DAYS) -> list[ChangeRecord]:
    """Published records dated from today through today + days, soonest first (most severe first on a shared date)."""
    start, end = today.isoformat(), (today + timedelta(days=days)).isoformat()
    return sorted((r for r in recs if r.published and start <= r.effective <= end),
                  key=lambda r: (r.effective, ORDER[r.severity], r.id))


def _upcoming_page(recs: list[ChangeRecord], today: date) -> str:
    rs = upcoming(recs, today)
    start, end = _fmt(today.isoformat()), _fmt((today + timedelta(days=UPCOMING_DAYS)).isoformat())
    months: dict[str, list[ChangeRecord]] = defaultdict(list)
    for r in rs:
        months[f"{date.fromisoformat(r.effective):%B %Y}"].append(r)
    if rs:
        listing = "\n".join(f'<h2>{m}</h2><ul class="recs">' + "".join(_row(r, 0) for r in group) + "</ul>"
                            for m, group in months.items())
    else:
        listing = f"<p>No tracked changes are dated between {start} and {end}.</p>"
    n = len(rs)
    body = f"""<p class="crumb"><a href="index.html">All changes</a></p>
<section class="intro">
<h1>Upcoming API and model retirements and changes</h1>
<p class="lede">Every tracked API, model and MCP change dated from {start} through {end}, by month, soonest first.</p>
<p class="meta">{n} change{"s" if n != 1 else ""} in the next {UPCOMING_DAYS} days · updated {start}.
For a deprecation, the date is the key date the vendor names; the record says what happens on it.</p>
<p><a href="retired.html">Models already retired</a> · <a href="{WAVE_PATH}.html">{escape(_wave_title(month_records(recs, WAVE_MONTH)))}</a></p>
</section>
{listing}
{CTA}"""
    if rs:
        description = (f"{n} tracked change{'s' if n != 1 else ''} dated {start} to {end}{_kind_list(rs, ': ')}. "
                       "By month, with what to do.")
    else:
        description = f"No tracked API, model or MCP changes are dated between {start} and {end}."
    return _page("Upcoming API and model retirements and changes", body, description=_clip(description))


# ---------- retired ----------

def retired(recs: list[ChangeRecord], today: date) -> list[ChangeRecord]:
    """Published model retirements in effect on or before today (model records with breaking severity and no
    routes_to, the ones record and id pages call a retirement; a reroute is not one), newest first (by id,
    ascending, on a shared date)."""
    rs = sorted((r for r in recs if r.published and r.kind == "model" and r.severity == "breaking"
                 and not r.routes_to and r.effective <= today.isoformat()), key=lambda r: r.id)
    return sorted(rs, key=lambda r: r.effective, reverse=True)   # stable: ids stay ascending within a date


def _retired_page(recs: list[ChangeRecord], today: date) -> str:
    rs = retired(recs, today)
    months: dict[str, list[ChangeRecord]] = defaultdict(list)
    for r in rs:
        months[f"{date.fromisoformat(r.effective):%B %Y}"].append(r)
    if rs:
        listing = "\n".join(f'<h2>{m}</h2><ul class="recs">' + "".join(_row(r, 0) for r in group) + "</ul>"
                            for m, group in months.items())
    else:
        listing = "<p>No tracked model retirements are in effect yet.</p>"
    n = len(rs)
    vendors = sorted({r.vendor for r in rs}, key=str.lower)
    body = f"""<p class="crumb"><a href="index.html">All changes</a></p>
<section class="intro">
<h1>Retired AI models and their shutdown dates</h1>
<p class="lede">Model retirements that have already taken effect, by month, newest first. Each links to its record.</p>
<p class="meta">{n} model retirement{"s" if n != 1 else ""} in effect{" from " + escape(", ".join(vendors)) if vendors else ""}.
<a href="upcoming.html">Retirements and changes in the next {UPCOMING_DAYS} days</a></p>
</section>
{listing}
{CTA}"""
    if rs:
        description = (f"{n} AI model retirement{'s' if n != 1 else ''} already in effect from {', '.join(vendors)}, "
                       f"newest first, by month, each with its shutdown date.")
    else:
        description = "No tracked AI model retirements are in effect yet."
    return _page("Retired AI models and their shutdown dates", body, description=_clip(description))


def readme_summary(recs: list[ChangeRecord], today: date, site_url: str, n_next: int = 5,
                   exclude: set[str] = frozenset()) -> str:
    """Markdown for the public README's "What it caught" section, from published records only (reviewed, not
    illustrative, and not excluded by the latest source check, as on the site): counts by vendor and by
    severity, and the next dated changes from today on."""
    recs = [r for r in recs if r.published and r.id not in exclude]
    by_vendor: dict[str, int] = defaultdict(int)
    by_sev: dict[str, int] = defaultdict(int)
    for r in recs:
        by_vendor[r.vendor] += 1
        by_sev[r.severity] += 1
    site_url = site_url.rstrip("/")
    vendors = ", ".join(f"{_md(v)} {c}" for v, c in sorted(by_vendor.items(), key=lambda kv: (-kv[1], kv[0].lower())))
    sevs = ", ".join(f"{SEV_LABEL[s].lower()} {by_sev[s]}" for s in ORDER if by_sev[s])
    nxt = sorted((r for r in recs if r.effective >= today.isoformat()), key=lambda r: (r.effective, ORDER[r.severity], r.id))
    lines = ["## What it caught", "",
             f"The feed holds {len(recs)} reviewed change{'s' if len(recs) != 1 else ''}, each checked against the "
             "vendor's own page.", "",
             f"* **By vendor:** {vendors or 'none yet'}",
             f"* **By severity:** {sevs or 'none yet'}", "",
             f"Next dates ([everything in the next {UPCOMING_DAYS} days]({site_url}/upcoming)):", ""]
    if nxt:
        lines += [f"* **{_fmt(r.effective)}**, {_md(r.vendor)}, {SEV_LABEL[r.severity].lower()}: "
                  f"[{_md(r.summary)}]({site_url}/records/{r.id})" for r in nxt[:n_next]]
    else:
        lines.append("* No dated changes ahead in the feed right now.")
    return "\n".join(lines) + "\n"


# ---------- one month's retirement wave (GROWTH.md item 16) ----------

def month_records(recs: list[ChangeRecord], month: date) -> list[ChangeRecord]:
    """Published records dated in the month of `month`, soonest first (most severe first on a shared date, then by id).
    Built from the records on every build, so the page follows record changes and never needs a hand list."""
    prefix = f"{month:%Y-%m}-"
    return sorted((r for r in recs if r.published and r.effective.startswith(prefix)),
                  key=lambda r: (r.effective, ORDER[r.severity], r.id))


def _is_retirement(r: ChangeRecord) -> bool:
    return r.kind == "model" and r.severity == "breaking" and not r.routes_to


def _wave_title(rs: list[ChangeRecord], month: date = WAVE_MONTH) -> str:
    """"OpenAI and Anthropic model retirements and API changes in January 2027", worded the way people search. Vendors
    by number of records, then by name; "model retirements" only when one is listed, "API changes" for the rest."""
    when = f"{month:%B} {month.year}"
    counts: dict[str, int] = defaultdict(int)
    for r in rs:
        counts[r.vendor] += 1
    vendors = sorted(counts, key=lambda v: (-counts[v], v.lower()))
    who = (vendors[0] if len(vendors) == 1 else ", ".join(vendors[:-1]) + " and " + vendors[-1]) if vendors else ""
    ret, other = any(_is_retirement(r) for r in rs), any(not _is_retirement(r) for r in rs)
    what = ("model retirements and API changes" if ret and other else "model retirements" if ret
            else "API and model changes")
    return f"{who} {what} in {when}".strip()


def _wave_page(recs: list[ChangeRecord], today: date, id_links: dict[str, str], month: date = WAVE_MONTH) -> str:
    rs = month_records(recs, month)
    when = f"{month:%B} {month.year}"
    title = _wave_title(rs, month)
    past = bool(rs) and all(r.effective <= today.isoformat() for r in rs)
    # "breaks" only when every entry is a retirement (calls fail after the date); a breaking API change may not
    # say what happens to a request (the Jan 11, 2027 EU Fast mode record doesn't), so the rest get "can break"
    all_retired = all(_is_retirement(r) for r in rs)
    if not rs:
        lede = f"No tracked API, model or MCP changes are dated in {when}."
    elif past:
        lede = (f"These vendor changes took effect in {when}. "
                + ("Each one broke code that still called it, from the date shown." if all_retired else
                   "Each one could break or change the behavior of code that depended on it, from the date shown."))
    else:
        lede = (f"These vendor changes land in {when}. "
                + ("Each one breaks code that still calls it, from the date shown." if all_retired else
                   "Each one can break or change the behavior of code that depends on it, from the date shown.")
                + " Search your code for the strings listed.")
    entries = []
    for r in rs:
        verb = "Took effect" if r.effective <= today.isoformat() else "Takes effect"
        sigs = "".join(f'<a href="ids/{id_links[s]}.html"><code>{escape(s)}</code></a>' if s in id_links
                       else f"<code>{escape(s)}</code>" for s in r.signatures) or "<span>None recorded</span>"
        scope = scope_parts(r, lambda w: f"<code>{escape(w)}</code>", escape, limit=3)   # the record page lists them all
        scope_line = f'<p class="meta">Counts only in {"; ".join(scope)}.</p>' if scope else ""
        if r.source_url.startswith(("https://", "http://")):
            src = f' · <a href="{escape(r.source_url)}" rel="noopener">Vendor source</a>'
        else:
            src = ""   # never link a non-http(s) URL
        entries.append(f"""<section class="record" id="{escape(r.id)}">
<h2><time datetime="{r.effective}">{_fmt(r.effective)}</time>: {escape(r.vendor)}</h2>
<p class="badges">{_badges(r)}</p>
<p>{escape(r.summary)}</p>
<p class="meta">{verb} {_fmt(r.effective)}.</p>
<p class="sigs"><span class="meta">Search for:</span> {sigs}</p>{scope_line}
<p><strong>What to do:</strong> {_linked_hint(r.fix_hint, id_links, "", "ids/") if r.fix_hint else "No fix recorded."}</p>
<p><a href="records/{escape(r.id)}.html">Full record</a>{src}</p>
</section>""")
    n = len(rs)
    body = f"""<p class="crumb"><a href="index.html">All changes</a> / <a href="upcoming.html">Upcoming</a></p>
<section class="intro">
<h1>{escape(title)}</h1>
<p class="lede">{escape(lede)}</p>
<p class="meta">{n} tracked change{"s" if n != 1 else ""} dated in {when}, soonest first · updated {_fmt(today.isoformat())}.
Built from the reviewed records, so it changes when they do.</p>
</section>
{CTA}
{chr(10).join(entries)}
<p><a href="upcoming.html">Everything in the next {UPCOMING_DAYS} days</a> · <a href="retired.html">Models already retired</a></p>"""
    if rs:
        dates = ", ".join(dict.fromkeys(f"{date.fromisoformat(r.effective):%b} {date.fromisoformat(r.effective).day}"
                                        for r in rs))
        description = (f"{n} tracked change{'s' if n != 1 else ''} in {when}{_kind_list(rs, ': ')}, "
                       f"on {dates}, with the ids and what to do.")
    else:
        description = f"No tracked API, model or MCP changes are dated in {when}."
    return _page(title, body, description=_clip(description))


def _md(text: str) -> str:
    # record text is plain: escape what Markdown would read as markup, links or HTML
    return re.sub(r"([\\`*_\[\]<>|~&])", r"\\\1", " ".join(text.split()))


_KINDS = [("retirement", "model retirement"), ("breaking", "breaking change"), ("silent", "silent change"),
          ("deprecation", "deprecation")]


def _kind_list(rs: list[ChangeRecord], prefix: str = "") -> str:
    """"model retirements, breaking change and deprecations": the kinds present, prefixed; "" when none are"""
    counts: dict[str, int] = defaultdict(int)
    for r in rs:
        # a rerouted model (routes_to) is a breaking change, not a retirement
        counts["retirement" if (r.severity == "breaking" and r.kind == "model" and not r.routes_to) else r.severity] += 1
    names = [label + ("s" if counts[key] > 1 else "") for key, label in _KINDS if counts[key]]
    if not names:
        return ""
    return prefix + (names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1])


def _vendor_description(vendor: str, rs: list[ChangeRecord], today: date) -> str:
    nxt = sorted((r for r in rs if r.effective > today.isoformat()), key=lambda r: r.effective)
    tail = f" Next: {_sentence(nxt[0].summary)}" if nxt else ""
    each = "each with" if len(rs) != 1 else "with"
    listed = _kind_list(rs, ": ") + ","
    return _clip(f"{len(rs)} tracked {vendor} change{'s' if len(rs) != 1 else ''}{listed} {each} the date "
                 f"and what to do.{tail}")


def _sentence(text: str) -> str:
    text = text.strip()
    return text if not text or text[-1] in ".!?" else text + "."


def _clip(text: str, n: int = 158) -> str:
    text = " ".join(text.split())
    if len(text) <= n:
        return text
    cut = text[:n - 3]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(",;:.") + "..."


# ---------- feeds ----------

def _json_feed(recs, base) -> str:
    items = []
    for r in recs:
        items.append({
            "id": f"urn:apiwatch:{r.id}",
            **({"url": f"{base}records/{r.id}"} if base else {}),
            "title": f"{r.vendor}: {r.summary}",
            "content_text": "\n\n".join(x for x in [r.detail, f"What to do: {r.fix_hint}" if r.fix_hint else "",
                                                   f"Source: {r.source_url}" if r.source_url else ""] if x),
            "date_published": f"{r.effective}T00:00:00Z",
            "tags": [r.vendor, r.kind, r.severity],
            **({"external_url": r.source_url} if r.source_url.startswith(("https://", "http://")) else {}),
            "_apiwatch": {"id": r.id, "vendor": r.vendor, "summary": r.summary, "detail": r.detail,
                          "fix_hint": r.fix_hint, "source_url": r.source_url, "scope": scope_text(r),
                          # ids and -suffixes the record's text names, which the scanner counts as the record's
                          "named": sorted(record_names(" ".join([r.summary, r.detail, r.surface]))) if r.kind == "model" else [],
                          "severity": r.severity, "kind": r.kind, "surface": r.surface, "effective": r.effective,
                          "signatures": r.signatures, "exclude": r.exclude, "context": r.context, "routes_to": r.routes_to,
                          "files": r.files, "repo_context": r.repo_context, "verified": r.verified,
                          "verified_by": r.verified_by, "verified_on": r.verified_on,
                          "review": "human" if r.human_verified else "ai"},
        })
    feed = {"version": "https://jsonfeed.org/version/1.1", "title": f"{SITE_TITLE}: API & MCP change feed",
            "description": TAGLINE, **({"home_page_url": base, "feed_url": f"{base}feed.json"} if base else {}),
            "items": items}
    return json.dumps(feed, indent=2)


def _atom(recs, base, today, vendor: str = "") -> str:
    """The site feed, or with vendor set, that vendor's feed at /vendors/<slug>.xml (same entries, own id and links)."""
    entries = []
    for r in recs:
        link = f'<link href="{xesc(base)}records/{xesc(r.id)}"/>' if base else ""
        entries.append(f"""<entry>
<id>urn:apiwatch:{xesc(r.id)}</id>
<title>{xesc(r.vendor + ": " + r.summary)}</title>
{link}
<updated>{r.effective}T00:00:00Z</updated>
<category term="{xesc(r.severity)}"/><category term="{xesc(r.kind)}"/>
<summary>{xesc(r.detail)}</summary>
</entry>""")
    if vendor:
        slug = vendor_slug(vendor)
        feed_id, title, path = f"urn:apiwatch:vendor:{slug}", f"{SITE_TITLE}: {vendor} API changes", f"vendors/{slug}.xml"
        links = (f'<link rel="self" href="{xesc(base + path)}"/>\n<link rel="alternate" type="text/html" '
                 f'href="{xesc(base)}vendors/{xesc(slug)}"/>') if base else ""
    else:
        feed_id, title = "urn:apiwatch:feed", f"{SITE_TITLE}: API & MCP change feed"
        links = f'<link rel="self" href="{xesc(base)}feed.xml"/>' if base else ""
    return f"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
<id>{feed_id}</id>
<title>{xesc(title)}</title>
<subtitle>{xesc(TAGLINE)}</subtitle>
{links}
<updated>{today.isoformat()}T00:00:00Z</updated>
<author><name>{SITE_TITLE}</name></author>
{"".join(entries)}
</feed>
"""


def _fmt(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d:%b} {d.day}, {d.year}"


CSS = """:root {
  --bg: #fbfbf9; --fg: #1d1d1b; --muted: #6b6a66; --line: #e6e4de; --card: #ffffff; --link: #1f4fd1;
  --breaking: #b42318; --silent: #b54708; --deprecation: #8a6d00; --additive: #067647; --info: #555;
  --flag-bg: #fff6e5; --flag-line: #f0c36d;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    --bg: #141413; --fg: #ecebe6; --muted: #a09e97; --line: #2c2b28; --card: #1b1b19; --link: #8fb0ff;
    --breaking: #ff8a80; --silent: #ffb366; --deprecation: #e8cc6a; --additive: #6fd6a0; --info: #bbb;
    --flag-bg: #2a2214; --flag-line: #7a5a1c;
  }
}
:root[data-theme="dark"] {
  --bg: #141413; --fg: #ecebe6; --muted: #a09e97; --line: #2c2b28; --card: #1b1b19; --link: #8fb0ff;
  --breaking: #ff8a80; --silent: #ffb366; --deprecation: #e8cc6a; --additive: #6fd6a0; --info: #bbb;
  --flag-bg: #2a2214; --flag-line: #7a5a1c;
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--fg);
  font: 16px/1.55 ui-sans-serif, system-ui, -apple-system, "Segoe UI", sans-serif; }
a { color: var(--link); text-decoration: none; }
a:hover { text-decoration: underline; }
code { font: 0.9em ui-monospace, SFMono-Regular, Menlo, monospace; background: var(--card);
  border: 1px solid var(--line); border-radius: 4px; padding: 0 4px; overflow-wrap: anywhere; }
header.site, main, footer.site { max-width: 880px; margin: 0 auto; padding: 0 16px; }
main, footer.site { overflow-wrap: anywhere; }
header.site { display: flex; justify-content: space-between; align-items: center; padding-top: 20px; padding-bottom: 12px; }
.brand { font-weight: 700; color: var(--fg); letter-spacing: -0.01em; }
header nav a { margin-left: 16px; color: var(--muted); font-size: 14px; white-space: nowrap; }
h1 { font-size: 30px; line-height: 1.2; letter-spacing: -0.02em; margin: 16px 0 8px; }
h2 { font-size: 15px; text-transform: uppercase; letter-spacing: 0.06em; color: var(--muted); margin: 36px 0 8px; }
.record h2 { text-transform: none; letter-spacing: 0; font-size: 18px; color: var(--fg); margin-top: 28px; }
.lede { font-size: 18px; margin: 0 0 6px; max-width: 60ch; }
.meta, .crumb { color: var(--muted); font-size: 14px; }
.recs { list-style: none; padding: 0; margin: 0; border-top: 1px solid var(--line); }
.rec { display: grid; grid-template-columns: 110px 1fr; gap: 12px; padding: 12px 0; border-bottom: 1px solid var(--line); }
.rec > div { min-width: 0; }
.rec time { color: var(--muted); font-size: 14px; font-variant-numeric: tabular-nums; padding-top: 2px; }
.rec .vendor { font-weight: 600; color: var(--fg); margin-right: 4px; }
.rec .summary { display: block; margin-top: 4px; color: var(--fg); }
.badge { display: inline-block; font-size: 12px; line-height: 18px; padding: 0 7px; border-radius: 999px;
  border: 1px solid var(--line); color: var(--muted); vertical-align: 1px; }
.sev-breaking { color: var(--breaking); border-color: currentColor; }
.sev-silent { color: var(--silent); border-color: currentColor; }
.sev-deprecation { color: var(--deprecation); border-color: currentColor; }
.sev-additive { color: var(--additive); border-color: currentColor; }
.sev-info { color: var(--info); }
.verified { color: var(--additive); }
.filters { display: flex; flex-wrap: wrap; gap: 8px; margin: 20px 0 0; }
.filters button { font: inherit; font-size: 14px; background: var(--card); color: var(--fg);
  border: 1px solid var(--line); border-radius: 999px; padding: 4px 12px; cursor: pointer; }
.filters button span { color: var(--muted); margin-left: 4px; }
.filters button[aria-pressed="true"] { border-color: var(--fg); }
.vendors { display: flex; flex-wrap: wrap; gap: 8px; }
.vendors a { background: var(--card); border: 1px solid var(--line); border-radius: 8px; padding: 6px 12px; color: var(--fg); }
.vendors a span { color: var(--muted); margin-left: 4px; }
.flag { background: var(--flag-bg); border: 1px solid var(--flag-line); border-radius: 8px; padding: 12px 14px; margin: 16px 0; }
.sevnote { color: var(--muted); }
.servers, .hlog { list-style: none; padding: 0; margin: 16px 0 0; border-top: 1px solid var(--line); }
.servers > li, .hlog > li { padding: 12px 0; border-bottom: 1px solid var(--line); min-width: 0; overflow-wrap: anywhere; }
.tools { padding-left: 20px; }
.tools li, .events li, .flags li { margin: 6px 0; overflow-wrap: anywhere; }
.events, .flags { padding-left: 20px; margin: 6px 0; }
.hflag { color: var(--silent); border-color: currentColor; }
.st-ok { color: var(--additive); border-color: currentColor; }
.st-needs_login, .st-not_reachable, .st-empty_tools, .st-failing { color: var(--silent); border-color: currentColor; }
.quoted { border-left: 3px solid var(--flag-line); padding: 4px 0 4px 10px; margin: 8px 0; }
.qlabel { color: var(--muted); font-size: 13px; margin: 0 0 4px; }
pre.q { white-space: pre-wrap; overflow-wrap: anywhere; font: 13px/1.45 ui-monospace, SFMono-Regular, Menlo, monospace; }
details summary { cursor: pointer; color: var(--link); }
.sigs code { display: inline-block; margin: 0 6px 6px 0; }
.idrecs { list-style: none; padding: 0; margin: 16px 0 0; }
.idrecs li { border-top: 1px solid var(--line); padding: 8px 0; }
.idrecs p { margin: 4px 0; }
.idlist { list-style: none; padding: 0; margin: 0; columns: 2 280px; column-gap: 24px; }
.idlist li { padding: 3px 0; break-inside: avoid; }
pre { margin: 12px 0; padding: 10px 12px; overflow-x: auto; background: var(--card); border: 1px solid var(--line); border-radius: 6px; }
pre code { border: 0; padding: 0; background: none; overflow-wrap: normal; }
.cta { margin: 40px 0; padding: 16px; border: 1px solid var(--line); border-radius: 10px; background: var(--card); }
.cta h2 { margin-top: 0; }
.cta pre { margin: 12px 0; padding: 10px 12px; overflow-x: auto; background: var(--bg); border: 1px solid var(--line); border-radius: 6px; }
.button { display: inline-block; background: var(--fg); color: var(--bg); border-radius: 8px; padding: 8px 14px;
  font-weight: 600; }
.button:hover { text-decoration: none; opacity: 0.9; }
.cta pre code { border: 0; padding: 0; background: none; overflow-wrap: normal; }
footer.site { color: var(--muted); font-size: 13px; padding-bottom: 40px; }
footer.site .links a { color: var(--muted); text-decoration: underline; }
.legal { max-width: 70ch; }
.legal h2 { text-transform: none; letter-spacing: 0; font-size: 18px; color: var(--fg); margin-top: 28px; }
.legal li { margin: 6px 0; }
@media (max-width: 560px) {
  .rec { grid-template-columns: 1fr; gap: 2px; }
  header.site { flex-wrap: wrap; gap: 4px 16px; }
  header nav { display: flex; flex-wrap: wrap; row-gap: 2px; }
  header nav a { margin: 0 12px 0 0; }
  h1 { font-size: 24px; }
}
"""


JS = """(function () {
  var active = null;
  document.querySelectorAll('.filters button').forEach(function (b) {
    b.addEventListener('click', function () {
      active = active === b.dataset.sev ? null : b.dataset.sev;
      document.querySelectorAll('.filters button').forEach(function (x) {
        x.setAttribute('aria-pressed', String(x.dataset.sev === active));
      });
      document.querySelectorAll('li.rec').forEach(function (li) {
        li.hidden = active !== null && li.dataset.sev !== active;
      });
    });
  });
})();
"""

HEADERS = """/*
  Content-Security-Policy: default-src 'none'; style-src 'self'; script-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'
  X-Content-Type-Options: nosniff
  Referrer-Policy: strict-origin-when-cross-origin
  Permissions-Policy: interest-cohort=(), camera=(), microphone=(), geolocation=()
  Strict-Transport-Security: max-age=31536000; includeSubDomains

/feed.xml
  Content-Type: application/atom+xml; charset=utf-8

/feed.json
  Content-Type: application/feed+json; charset=utf-8

/llms.txt
  Content-Type: text/plain; charset=utf-8
"""


def _headers(by_vendor, views=()) -> str:
    # one rule per vendor feed and MCP history feed: listing them keeps the match exact rather than relying on splat rules
    paths = [f"/vendors/{vendor_slug(v)}.xml" for v in sorted(by_vendor)]
    paths += ["/mcp-servers/feed.xml"] + [f"/mcp-servers/{v.server.slug}/feed.xml" for v in views]
    return HEADERS + "".join(f"\n{p}\n  Content-Type: application/atom+xml; charset=utf-8\n" for p in paths)
