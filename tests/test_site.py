import json
import re
import xml.etree.ElementTree as ET
from datetime import date
from pathlib import Path

import yaml

from apiwatch import site
from apiwatch.cli import main

ROOT = Path(__file__).parent.parent
RECORDS = ROOT / "feed" / "records"


REVIEWED = {"verified": True, "verified_by": "claude", "verified_on": "2026-09-24",
            "source_url": "https://v.example/changelog", "evidence": ["2026-10-01"]}


def rec(rid, vendor="Acme", summary="x", effective="2026-10-01", **kw):
    return {"id": rid, "vendor": vendor, "surface": "s", "kind": "rest", "severity": "breaking",
            "effective": effective, "summary": summary, **kw}


def fixture(tmp_path) -> Path:
    """A reviewed record due soon, a reviewed one in effect, a person-verified one, a draft, and an illustrative one."""
    d = tmp_path / "recs"
    d.mkdir()
    rows = [
        rec("acme-2026-10-01-soon", summary="Acme retires widget-1", signatures=["widget-1"], exclude=["widget-1.5"],
            context=[["acme", "billing"], "acme_sdk"], files=["*.py"], **REVIEWED),
        rec("acme-2026-08-01-past", summary="Acme dropped v1 paging", effective="2026-08-01", **REVIEWED),
        rec("beta-2026-07-01-human", vendor="Beta MCP", summary="Beta renamed a tool", effective="2026-07-01",
            **{**REVIEWED, "verified_by": "Alex Morgan"}),
        rec("acme-2026-11-01-draft", summary="Acme draft change", effective="2026-11-01"),
        rec("example-2026-09-01-demo", summary="Made-up demo", illustrative=True, **REVIEWED),
    ]
    for r in rows:
        (d / f"{r['id']}.yml").write_text(yaml.safe_dump(r))
    return d


def build(tmp_path, records=None, **kw):
    records = records or fixture(tmp_path)
    return site.build(records, tmp_path / "site", today=date(2026, 9, 23), **kw)


def test_only_reviewed_records_are_published(tmp_path):
    n, index = build(tmp_path)
    out = tmp_path / "site"
    assert n == 3
    assert {p.stem for p in (out / "records").glob("*.html")} == {
        "acme-2026-10-01-soon", "acme-2026-08-01-past", "beta-2026-07-01-human"}
    html = index.read_text()
    assert "Acme draft change" not in html and "Made-up demo" not in html
    assert (out / "vendors" / "beta-mcp.html").exists() and (out / "style.css").exists()


def test_review_labels(tmp_path):
    build(tmp_path)
    ai = (tmp_path / "site" / "records" / "acme-2026-10-01-soon.html").read_text()
    assert "Reviewed against the vendor source on Sep 24, 2026 (AI-assisted review)" in ai
    assert ">Verified<" not in ai and "Unverified" not in ai and "awaiting" not in ai
    assert "Not affected (matches inside these are ignored): <code>widget-1.5</code>" in ai
    assert ("Counts only in files matching <code>*.py</code>; files that mention <code>acme</code> + "
            "<code>billing</code> or <code>acme_sdk</code>.") in ai
    human = (tmp_path / "site" / "records" / "beta-2026-07-01-human.html").read_text()
    assert ">Verified<" in human and "by Alex Morgan on Sep 24, 2026" in human


def test_records_failing_the_source_check_are_left_out(tmp_path):
    n, _ = build(tmp_path, exclude={"acme-2026-08-01-past"})
    assert n == 2 and not (tmp_path / "site" / "records" / "acme-2026-08-01-past.html").exists()


def test_upcoming_and_in_effect_are_split_by_build_date(tmp_path):
    _, index = build(tmp_path)
    upcoming, past = index.read_text().split("<h2>In effect</h2>")
    assert "Acme retires widget-1" in upcoming.split("<h2>Coming up</h2>")[1]
    assert "Acme dropped v1 paging" in past


def test_feeds_are_valid(tmp_path):
    build(tmp_path, base_url="https://feed.example.com")
    out = tmp_path / "site"
    atom = ET.parse(out / "feed.xml").getroot()
    ns = {"a": "http://www.w3.org/2005/Atom"}
    titles = [e.find("a:title", ns).text for e in atom.findall("a:entry", ns)]
    assert "Acme: Acme retires widget-1" in titles and not any(t.startswith("[") for t in titles)
    jf = json.loads((out / "feed.json").read_text())
    assert jf["version"] == "https://jsonfeed.org/version/1.1" and len(jf["items"]) == 3
    item = next(i for i in jf["items"] if i["id"] == "urn:apiwatch:acme-2026-10-01-soon")
    assert item["url"] == "https://feed.example.com/records/acme-2026-10-01-soon"
    assert item["_apiwatch"]["signatures"] == ["widget-1"] and item["_apiwatch"]["review"] == "ai"


def test_record_text_is_html_escaped(tmp_path):
    recs = tmp_path / "recs"
    recs.mkdir()
    (recs / "x.yml").write_text(yaml.safe_dump(rec(
        "x-2026-01-01-evil", vendor="Evil <Co>", surface="<script>", summary="<img src=x onerror=alert(1)>",
        detail="a & b", signatures=["</code>"], **{**REVIEWED, "source_url": "javascript:alert(1)\" x=\""})))
    build(tmp_path, records=recs)
    page = (tmp_path / "site" / "records" / "x-2026-01-01-evil.html").read_text()
    assert "<img src=x" not in page and "<script>" not in page and "&lt;img" in page
    assert 'href="javascript' not in page
    ET.parse(tmp_path / "site" / "feed.xml")


def test_cli_site_with_check_results(tmp_path):
    recs = fixture(tmp_path)
    results = tmp_path / "check.json"
    results.write_text(json.dumps([{"id": "acme-2026-08-01-past", "status": "missing"},
                                   {"id": "acme-2026-10-01-soon", "status": "error"}]))
    assert main(["site", "--records", str(recs), "--out", str(tmp_path / "o"), "--check-results", str(results)]) == 0
    got = {p.stem for p in (tmp_path / "o" / "records").glob("*.html")}
    assert got == {"acme-2026-10-01-soon", "beta-2026-07-01-human"}   # fetch errors don't pull a record


def test_real_records_build(tmp_path):
    n, _ = site.build(RECORDS, tmp_path, today=date(2026, 9, 24))
    from apiwatch.models import load_records
    assert n == sum(r.published for r in load_records(RECORDS))


def test_pages_work_under_a_strict_csp(tmp_path):
    import re
    build(tmp_path)
    out = tmp_path / "site"
    headers = (out / "_headers").read_text()
    assert "script-src 'self'" in headers and "default-src 'none'" in headers
    assert (out / "site.js").exists()
    for page in out.rglob("*.html"):
        html = page.read_text()
        # no inline scripts. JSON-LD data blocks are allowed: browsers never execute them, so the CSP doesn't apply
        assert not re.search(r'<script(?![^>]*\bsrc=)(?! type="application/ld\+json">)[^>]*>', html), page
        assert " style=" not in html and " on" + "click=" not in html, page    # no inline styles/handlers


def test_404_page_uses_root_absolute_links(tmp_path):
    build(tmp_path)
    html = (tmp_path / "site" / "404.html").read_text()
    assert 'href="/style.css"' in html and 'href="/index.html"' in html and "../" not in html
    assert 'href="/upcoming.html"' in html and 'href="/ids/index.html"' in html


def test_canonical_urls_sitemap_and_robots(tmp_path):
    build(tmp_path, base_url="https://feed.example.com")
    out = tmp_path / "site"
    page = (out / "records" / "acme-2026-10-01-soon.html").read_text()
    assert '<link rel="canonical" href="https://feed.example.com/records/acme-2026-10-01-soon">' in page
    assert '<link rel="canonical" href="https://feed.example.com/">' in (out / "index.html").read_text()
    ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    locs = [e.text for e in ET.parse(out / "sitemap.xml").getroot().findall("s:url/s:loc", ns)]
    assert "https://feed.example.com/records/acme-2026-10-01-soon" in locs and "https://feed.example.com/vendors/beta-mcp" in locs
    assert not any("draft" in u or "demo" in u for u in locs) and len(locs) == 1 + 1 + 1 + 1 + 1 + 1 + 1 + 1 + 1 + 2 + 3   # index, upcoming, pro, mcp-server, how-it-works, retired, january-2027, ids, mcp-servers
    assert "https://feed.example.com/upcoming" in locs and "https://feed.example.com/ids/" in locs
    assert "https://feed.example.com/retired" in locs
    assert "https://feed.example.com/january-2027" in locs
    assert "Sitemap: https://feed.example.com/sitemap.xml" in (out / "robots.txt").read_text()


def test_no_canonical_or_sitemap_without_a_base_url(tmp_path):
    build(tmp_path)
    out = tmp_path / "site"
    assert "canonical" not in (out / "index.html").read_text() and not (out / "sitemap.xml").exists()
    assert (out / "robots.txt").read_text() == "User-agent: *\nAllow: /\nDisallow: /mcp$\nDisallow: /mcp/\n"
    # the local preview (no base_url) keeps .html links, which python -m http.server needs
    assert 'href="upcoming.html"' in (out / "index.html").read_text()


def test_production_build_links_clean_urls_and_skips_email_obfuscation(tmp_path):
    build(tmp_path, base_url="https://feed.example.com")
    out = tmp_path / "site"
    for page in out.rglob("*.html"):
        html = page.read_text()
        hrefs = re.findall(r'href="([^"]*)"', html)
        internal = [h for h in hrefs if not re.match(r"[a-z][a-z0-9+.-]*:|//", h)]
        assert not [h for h in internal if re.search(r"\.html([#?]|$)", h)], page
        assert html.count("<!--email_off-->") == html.count("<!--/email_off-->") == 1, page
    index = (out / "index.html").read_text()
    assert 'href="upcoming"' in index and 'href="ids/"' in index and 'class="brand" href="./"' in index
    record = (out / "records" / "acme-2026-10-01-soon.html").read_text()
    assert 'href="../"' in record and 'href="../vendors/acme"' in record
    assert 'href="/"' in (out / "404.html").read_text()


def test_robots_blocks_only_the_mcp_endpoint(tmp_path):
    build(tmp_path, base_url="https://feed.example.com")
    lines = (tmp_path / "site" / "robots.txt").read_text().splitlines()
    # /mcp answers GET with 405; "$" and "/mcp/" keep the /mcp-server page and /mcp-servers/ history crawlable
    assert "Disallow: /mcp$" in lines and "Disallow: /mcp/" in lines and "Disallow: /mcp" not in lines


def test_every_page_has_the_ci_next_step(tmp_path):
    build(tmp_path)
    out = tmp_path / "site"
    pages = [out / "index.html", out / "vendors" / "acme.html", out / "records" / "acme-2026-10-01-soon.html"]
    for page in out.rglob("*.html"):
        # legal, Pro, and the MCP server history (observations, not feed records): no CTA
        if page.name not in ("404.html", "terms.html", "privacy.html") and page.parent.name != "pro" \
                and "mcp-servers" not in page.parts:
            assert page.read_text().count('<aside class="cta"') == 1, page
    for page in pages:
        html = page.read_text()
        html = html[html.index('<aside class="cta"'):html.index("</aside>") + len("</aside>")]
        assert "<script" not in html and " style=" not in html, page
        assert "Catch this in CI" in html and "- uses: ReignVentures/apiwatch@v1</code></pre>" in html, page
        assert 'href="https://github.com/ReignVentures/apiwatch"' in html, page
        assert 'href="https://github.com/marketplace/actions/apiwatch-scan"' in html, page
        assert "opens an issue when a new change lands on your code. $19 per month" in html and '<a href="/pro/">How Pro works</a>' in html, page
        assert "—" not in html and "–" not in html, page
    assert "Catch this in CI" not in (out / "404.html").read_text()


def id_fixture(tmp_path) -> Path:
    """Model ids, a code fragment, scoped records (context, sdk with repo_context, files), a non-model change,
    spellings that slug the same, a deprecation, an id with a past and an upcoming record, and "index"."""
    d = tmp_path / "idrecs"
    d.mkdir()
    rows = [
        rec("acme-2026-12-01-model", summary="Acme retires acme-pro-2.0", effective="2026-12-01", kind="model",
            signatures=["acme-pro-2.0", "output_format={", "acme-shared"], fix_hint="Move to acme-pro-3.", **REVIEWED),
        rec("acme-2026-06-01-old", summary="Acme retired acme-lite", effective="2026-06-01", kind="model",
            signatures=["acme-lite", "acme.lite", "ACME-LITE", "acme-shared"], fix_hint="Use acme-pro-3.", **REVIEWED),
        rec("acme-2026-11-01-scoped", summary="Acme renames limit", effective="2026-11-01",
            signatures=["limit_rows"], context=["acme"], **REVIEWED),
        rec("acme-2026-09-30-sdk", summary="Acme SDK 16 renames Reversal", effective="2026-09-30", kind="sdk",
            signatures=["acme.Reversal"], repo_context=["dep:pypi:acme@16."], **REVIEWED),
        rec("acme-2026-08-30-files", summary="Acme Go client drops Foo", effective="2026-08-30",
            signatures=["FooClient"], files=["*.go"], **REVIEWED),
        rec("beta-2026-10-15-silent", vendor="Beta", summary="Beta serves beta-fast-1 from a new model", effective="2026-10-15",
            kind="model", severity="silent", signatures=["beta-fast-1", "Index"], fix_hint="Re-check output.", **REVIEWED),
        rec("beta-2026-10-20-rest", vendor="Beta", summary="Beta preview API drops /v2/search", effective="2026-10-20",
            signatures=["/v2/search"], **REVIEWED),
        rec("gamma-2026-09-10-dep", vendor="Gamma", summary="Gamma deprecated gamma-old-1", effective="2026-09-10",
            kind="model", severity="deprecation", signatures=["gamma-old-1"],
            **{**REVIEWED, "verified_on": "2026-09-01"}),
        rec("delta-2026-09-15-info", vendor="Delta", summary="Delta notes a change", effective="2026-09-15",
            severity="info", **REVIEWED),
        rec("beta-2027-04-01-dep", vendor="Beta", summary="Beta will remove beta-model-5 on Apr 1, 2027",
            effective="2027-04-01", kind="model", severity="deprecation", signatures=["beta-model-5"],
            fix_hint="Plan a move to beta-model-6.", **REVIEWED),
    ]
    for r in rows:
        (d / f"{r['id']}.yml").write_text(yaml.safe_dump(r))
    return d


def test_identifier_pages(tmp_path):
    build(tmp_path, records=id_fixture(tmp_path), base_url="https://feed.example.com")
    out = tmp_path / "site"
    slugs = {p.stem for p in (out / "ids").glob("*.html")} - {"index"}    # ids/index.html is the id index
    # no pages for code fragments or scoped records; spellings that slug the same share one page; "index" is reserved
    # (model ids only: the non-model /v2/search change keeps to its record page)
    assert slugs == {"acme-pro-2-0", "acme-lite", "acme-shared", "beta-fast-1", "index-id", "beta-model-5", "gamma-old-1"}
    page = (out / "ids" / "acme-pro-2-0.html").read_text()
    assert "<title>acme-pro-2.0 retirement: Dec 1, 2026 · apiwatch</title>" in page
    assert '<p class="lede">acme-pro-2.0 stops working on Dec 1, 2026.</p>' in page
    assert 'content="acme-pro-2.0 stops working on Dec 1, 2026. Move to acme-pro-3."' in page
    assert 'href="../records/acme-2026-12-01-model"' in page and page.count('<aside class="cta"') == 1
    assert '<link rel="canonical" href="https://feed.example.com/ids/acme-pro-2-0">' in page
    lite = (out / "ids" / "acme-lite.html").read_text()
    assert "<code>acme-lite</code> retirement" in lite and "stopped working on Jun 1, 2026" in lite
    assert "Also written as <code>ACME-LITE</code>, <code>acme.lite</code>." in lite
    # an id with a past and an upcoming record leads with the upcoming date and lists both
    shared = (out / "ids" / "acme-shared.html").read_text()
    assert '<p class="lede">acme-shared stops working on Dec 1, 2026.</p>' in shared
    assert "acme-2026-06-01-old" in shared and "acme-2026-12-01-model" in shared
    silent = (out / "ids" / "beta-fast-1.html").read_text()
    assert "<title>beta-fast-1 behavior change: Oct 15, 2026 · apiwatch</title>" in silent
    assert "changes behavior on Oct 15, 2026" in silent
    # a deprecation never claims the date is when it stops working or became deprecated
    dep = (out / "ids" / "beta-model-5.html").read_text()
    assert ("beta-model-5 is deprecated: it still works, and removal is announced. Key date: Apr 1, 2027.") in dep
    assert "stops working" not in dep and "deprecated from" not in dep
    gone = (out / "ids" / "gamma-old-1.html").read_text()     # past key date: no claim that it still works
    assert "gamma-old-1 is deprecated, and removal was announced. Key date: Sep 10, 2026." in gone and "still works" not in gone
    # record pages link their signatures to id pages, but not the ones without a page
    record = (out / "records" / "acme-2026-12-01-model.html").read_text()
    assert '<a href="../ids/acme-pro-2-0"><code>acme-pro-2.0</code></a>' in record
    assert "<code>output_format={</code>" in record and "ids/output" not in record
    assert "ids/" not in (out / "records" / "acme-2026-09-30-sdk.html").read_text().split("<main>")[1].split('<aside class="cta"')[0]
    ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    urls = {e.findtext("s:loc", namespaces=ns): e.findtext("s:lastmod", namespaces=ns)
            for e in ET.parse(out / "sitemap.xml").getroot().findall("s:url", ns)}
    assert "https://feed.example.com/ids/acme-pro-2-0" in urls and "https://feed.example.com/ids/beta-fast-1" in urls
    # a page whose date has passed counts that date as a change (its wording flipped to the past tense)
    assert urls["https://feed.example.com/ids/acme-lite"] == "2026-09-24"
    assert urls["https://feed.example.com/ids/gamma-old-1"] == "2026-09-10"   # passed date is later than the review


def test_id_pages_link_ids_named_in_the_fix_and_same_date_ids(tmp_path):
    d = tmp_path / "x"
    d.mkdir()
    rows = [
        rec("acme-2026-12-01-a", summary="a", effective="2026-12-01", kind="model",
            signatures=["old-1", "Old-1", "old-1-mini", "old-1<b>", "output_format={"],
            fix_hint="Switch old-1 to new-2 and old-1-mini to new-2-mini. Don't move to new-2-mini-2025 or "
                     "my_new-2 or new-2x; not <new-2>. Later: new-2.", **REVIEWED),
        rec("acme-2027-01-01-b", summary="b", effective="2027-01-01", kind="model", signatures=["new-2", "new-2-mini"],
            fix_hint="Move new-2 & new-2-mini to new-3.", **REVIEWED),
        rec("acme-2026-11-01-scoped", summary="c", effective="2026-11-01", kind="model", signatures=["new-2x"],
            context=["acme"], **REVIEWED),
    ]
    for r in rows:
        (d / f"{r['id']}.yml").write_text(yaml.safe_dump(r))
    build(tmp_path, records=d, base_url="https://feed.example.com")
    out = tmp_path / "site"
    page = (out / "ids" / "old-1.html").read_text()
    item = page.split('<ul class="idrecs">')[1].split("</ul>")[0]
    # whole tokens that are exactly an id page's spelling are linked; never the page itself, never a longer id,
    # a scoped record's id (no page), or a token glued to other id characters
    assert ('<strong>What to do:</strong> Switch old-1 to <a href="new-2"><code>new-2</code></a> and '
            '<a href="old-1-mini"><code>old-1-mini</code></a> to <a href="new-2-mini"><code>new-2-mini</code></a>. '
            "Don&#x27;t move to new-2-mini-2025 or my_new-2 or new-2x; not &lt;"
            '<a href="new-2"><code>new-2</code></a>&gt;. Later: <a href="new-2"><code>new-2</code></a>.') in item
    # other id pages from the same record share its date; the page's own spellings and non-id signatures are left out
    assert '<p class="meta">Also in this record (same date): <a href="old-1-mini"><code>old-1-mini</code></a>.</p>' in item
    assert 'href="old-1"' not in item and "output_format" not in item and "old-1&lt;b" not in item
    # escaping holds and the meta description stays plain text
    assert 'content="old-1 stops working on Dec 1, 2026. Switch old-1 to new-2 and' in page
    mini = (out / "ids" / "old-1-mini.html").read_text().split('<ul class="idrecs">')[1].split("</ul>")[0]
    assert "and old-1-mini to" in mini and 'href="old-1-mini"' not in mini
    assert 'Also in this record (same date): <a href="old-1"><code>old-1</code></a>' in mini
    # a record with one id page has no same date line; the "&" in a hint is escaped next to links
    new = (out / "ids" / "new-3.html")
    assert not new.exists()
    two = (out / "ids" / "new-2.html").read_text().split('<ul class="idrecs">')[1].split("</ul>")[0]
    assert 'Move new-2 &amp; <a href="new-2-mini"><code>new-2-mini</code></a> to new-3.' in two
    assert 'Also in this record (same date): <a href="new-2-mini"><code>new-2-mini</code></a>.' in two
    # an id followed by ":" or "/" is still that id (ft:old-1-mini:x names the base model)
    rows[1]["fix_hint"] = "Fine-tunes (ft:old-1-mini:org) and models/old-1 go too."
    (d / "acme-2027-01-01-b.yml").write_text(yaml.safe_dump(rows[1]))
    build(tmp_path, records=d)   # no base URL: local preview hrefs keep .html
    two = (out / "ids" / "new-2.html").read_text()
    assert ('(ft:<a href="old-1-mini.html"><code>old-1-mini</code></a>:org) and '
            'models/<a href="old-1.html"><code>old-1</code></a> go too.') in two
    # the new links land on pages that exist
    for p in (out / "ids").glob("*.html"):
        for href in re.findall(r'<a href="([a-z0-9_-]+)"><code>', p.read_text()):
            assert (out / "ids" / f"{href}.html").exists(), (p.name, href)


def test_id_index(tmp_path):
    build(tmp_path, records=id_fixture(tmp_path), base_url="https://feed.example.com")
    out = tmp_path / "site"
    page = (out / "ids" / "index.html").read_text()
    assert '<link rel="canonical" href="https://feed.example.com/ids/">' in page
    assert "<title>Model retirement and change dates by model id · apiwatch</title>" in page
    assert page.count('<aside class="cta"') == 1 and "application/ld+json" not in page
    # every id page is listed once, under the vendor of the record it leads with, with that page's noun and date
    links = re.findall(r'<li><a href="([a-z0-9_-]+)">', page)
    assert sorted(links) == sorted(p.stem for p in (out / "ids").glob("*.html") if p.stem != "index")
    assert len(links) == len(set(links)) == 7
    assert ('<li><a href="acme-lite"><code>acme-lite</code></a> <span class="meta">retirement: '
            '<time datetime="2026-06-01">Jun 1, 2026</time></span></li>') in page
    assert '<code>acme-shared</code></a> <span class="meta">retirement: <time datetime="2026-12-01">' in page   # the upcoming date
    assert '<code>beta-fast-1</code></a> <span class="meta">behavior change: <time datetime="2026-10-15">' in page
    assert '<code>beta-model-5</code></a> <span class="meta">deprecation: <time datetime="2027-04-01">' in page
    # vendors alphabetical, ids alphabetical inside each (Index, slugged index-id, is a Beta id)
    acme, beta, gamma = (page.index(f'<h2><a href="../vendors/{v}">') for v in ("acme", "beta", "gamma"))
    assert acme < beta < gamma
    acme_ids = re.findall(r'<code>([^<]+)</code></a>', page[acme:beta])
    assert acme_ids == ["acme-lite", "acme-pro-2.0", "acme-shared"]
    assert re.findall(r'<code>([^<]+)</code></a>', page[beta:gamma]) == ["beta-fast-1", "beta-model-5", "Index"]
    assert 'href="index-id"' in page
    assert '<p class="meta">7 model ids · 3 vendors.' in page
    assert 'content="7 AI model ids from Acme, Beta, Gamma, each with' in page
    assert "—" not in page and "–" not in page
    # linked from the index body and the nav on every page; in the sitemap with the latest id page change
    index = (out / "index.html").read_text()
    assert 'href="ids/"' in index.split("<main>")[1] and '<a href="ids/">Model ids</a>' in index
    assert 'href="../ids/">Model ids</a>' in (out / "records" / "acme-2026-12-01-model.html").read_text()
    ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    urls = {e.findtext("s:loc", namespaces=ns): e.findtext("s:lastmod", namespaces=ns)
            for e in ET.parse(out / "sitemap.xml").getroot().findall("s:url", ns)}
    assert urls["https://feed.example.com/ids/"] == "2026-09-24"


def test_id_index_groups_by_the_record_an_id_page_leads_with(tmp_path):
    d = tmp_path / "x"
    d.mkdir()
    rows = [rec("acme-2026-01-01-a", summary="a", effective="2026-01-01", kind="model", signatures=["shared-1", "old-1"], **REVIEWED),
            rec("beta-2026-12-01-b", vendor="Beta", summary="b", effective="2026-12-01", kind="model", signatures=["shared-1"], **REVIEWED),
            rec("beta-2026-03-01-c", vendor="Beta", summary="c", effective="2026-03-01", kind="model", signatures=["old-1"], **REVIEWED)]
    for r in rows:
        (d / f"{r['id']}.yml").write_text(yaml.safe_dump(r))
    build(tmp_path, records=d)
    page = (tmp_path / "site" / "ids" / "index.html").read_text()
    beta = page.split('<h2><a href="../vendors/beta.html">')[1]
    # shared-1: the upcoming Beta record leads, not the earlier Acme one; old-1: both passed, the most recent leads
    assert '<code>shared-1</code></a> <span class="meta">retirement: <time datetime="2026-12-01">' in beta
    assert '<code>old-1</code></a> <span class="meta">retirement: <time datetime="2026-03-01">' in beta
    assert "vendors/acme.html" not in page


def test_id_index_without_model_ids(tmp_path):
    build(tmp_path, base_url="https://feed.example.com")    # the base fixture has no model records
    page = (tmp_path / "site" / "ids" / "index.html").read_text()
    assert "<p>No model id pages yet.</p>" in page and "0 model ids" in page
    assert 'content="Retirement and change dates by model id, from the apiwatch feed."' in page
    ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    urls = {e.findtext("s:loc", namespaces=ns): e.findtext("s:lastmod", namespaces=ns)
            for e in ET.parse(tmp_path / "site" / "sitemap.xml").getroot().findall("s:url", ns)}
    assert urls["https://feed.example.com/ids/"] == "2026-09-23"


def test_page_descriptions(tmp_path):
    build(tmp_path, records=id_fixture(tmp_path))
    out = tmp_path / "site"
    record = (out / "records" / "acme-2026-12-01-model.html").read_text()
    assert '<meta name="description" content="Acme retires acme-pro-2.0. Takes effect Dec 1, 2026. Move to acme-pro-3.">' in record
    vendor = (out / "vendors" / "acme.html").read_text()
    assert "<title>Acme API deprecations and breaking changes · apiwatch</title>" in vendor
    assert "5 tracked Acme changes: model retirements and breaking changes, each with" in vendor
    beta = (out / "vendors" / "beta.html").read_text()
    assert "3 tracked Beta changes: breaking change, silent change and deprecation, each with" in beta
    assert "retirement" not in beta.split("<main>")[0]
    assert 'content="1 tracked Delta change, with the date and what to do."' in (out / "vendors" / "delta.html").read_text()
    assert f'content="{site.TAGLINE}"' in (out / "index.html").read_text()
    long = site._clip("word " * 60)
    assert len(long) <= 158 and long.endswith("...") and not long.endswith("....")
    assert site._clip("x" * 200).endswith("...") and len(site._clip("x" * 200)) <= 158


def upcoming_fixture(tmp_path) -> Path:
    """Build date 2026-09-23, so the 180 day window runs through 2027-03-22."""
    d = tmp_path / "uprecs"
    d.mkdir()
    rows = [
        rec("acme-2026-09-22-past", summary="Acme dropped old paging", effective="2026-09-22", **REVIEWED),
        rec("acme-2026-09-23-today", summary="Acme retires today-1", effective="2026-09-23", kind="model", **REVIEWED),
        rec("beta-2026-10-15-dep", vendor="Beta", summary="Beta deprecates beta-2", effective="2026-10-15",
            severity="deprecation", fix_hint="Plan a move.", **REVIEWED),
        rec("acme-2026-10-15-silent", summary="Acme changes rounding", effective="2026-10-15", severity="silent", **REVIEWED),
        rec("acme-2027-03-22-edge", summary="Acme retires edge-1", effective="2027-03-22", **REVIEWED),
        rec("acme-2027-03-23-out", summary="Acme retires late-1", effective="2027-03-23", **REVIEWED),
        rec("acme-2026-11-01-draft", summary="Acme draft change", effective="2026-11-01"),
        rec("example-2026-12-01-demo", summary="Made-up demo", effective="2026-12-01", illustrative=True, **REVIEWED),
    ]
    for r in rows:
        (d / f"{r['id']}.yml").write_text(yaml.safe_dump(r))
    return d


def test_upcoming_page(tmp_path):
    build(tmp_path, records=upcoming_fixture(tmp_path), base_url="https://feed.example.com")
    out = tmp_path / "site"
    page = (out / "upcoming.html").read_text()
    assert "<title>Upcoming API and model retirements and changes · apiwatch</title>" in page
    assert '<link rel="canonical" href="https://feed.example.com/upcoming">' in page
    assert "from Sep 23, 2026 through Mar 22, 2027" in page and "4 changes in the next 180 days" in page
    # today and the last day of the window are in; yesterday, day 181, drafts and illustrative records are out
    ids = re.findall(r'href="records/([^"]+)"', page)
    assert ids == ["acme-2026-09-23-today", "acme-2026-10-15-silent", "beta-2026-10-15-dep", "acme-2027-03-22-edge"]
    assert [m for m in re.findall(r"<h2[^>]*>([^<]+)</h2>", page) if m != "Catch this in CI"] == [
        "September 2026", "October 2026", "March 2027"]
    row = page[page.index('href="records/beta-2026-10-15-dep"') - 400:]
    assert '<time datetime="2026-10-15">Oct 15, 2026</time>' in row and ">Beta</a>" in row and ">Deprecation<" in row
    assert ">Beta deprecates beta-2</a>" in row
    assert page.count('<aside class="cta"') == 1 and page.rindex("</ul>") < page.index('<aside class="cta"')
    assert ('content="4 tracked changes dated Sep 23, 2026 to Mar 22, 2027: model retirement, breaking '
            'change, silent change and deprecation. By month, with what to do."') in page
    assert "—" not in page and "–" not in page
    index = (out / "index.html").read_text()
    assert 'href="upcoming"' in index.split("<main>")[1]          # linked from the index body, not only the nav


def test_upcoming_page_says_so_when_nothing_is_due(tmp_path):
    site.build(fixture(tmp_path), tmp_path / "later", today=date(2030, 1, 1))
    page = (tmp_path / "later" / "upcoming.html").read_text()
    assert "<p>No tracked changes are dated between Jan 1, 2030 and Jun 30, 2030.</p>" in page
    assert '<ul class="recs">' not in page and page.count('<aside class="cta"') == 1
    assert 'content="No tracked API, model or MCP changes are dated between Jan 1, 2030 and Jun 30, 2030."' in page


def retired_fixture(tmp_path) -> Path:
    """Build date 2026-09-23: past and today's model retirements, plus records that aren't retirements."""
    d = tmp_path / "retrecs"
    d.mkdir()
    rows = [
        rec("acme-2026-09-23-today", summary="Acme retires today-1", effective="2026-09-23", kind="model",
            **{**REVIEWED, "verified_on": "2026-09-01"}),
        rec("beta-2026-08-10-old", vendor="Beta", summary="Beta retired beta-old", effective="2026-08-10", kind="model",
            **{**REVIEWED, "verified_on": "2026-08-01"}),
        rec("acme-2026-08-10-same", summary="Acme retired acme-same", effective="2026-08-10", kind="model",
            **{**REVIEWED, "verified_on": "2026-08-01"}),
        rec("acme-2026-08-02-old", summary="Acme retired acme-old", effective="2026-08-02", kind="model",
            **{**REVIEWED, "verified_on": "2026-07-01"}),
        rec("acme-2025-12-01-older", summary="Acme retired acme-older", effective="2025-12-01", kind="model",
            **{**REVIEWED, "verified_on": "2026-09-20"}),
        rec("acme-2026-09-24-future", summary="Acme retires future-1", effective="2026-09-24", kind="model", **REVIEWED),
        rec("acme-2026-09-01-dep", summary="Acme deprecated dep-1", effective="2026-09-01", kind="model",
            severity="deprecation", **REVIEWED),
        rec("acme-2026-09-02-silent", summary="Acme changed silent-1", effective="2026-09-02", kind="model",
            severity="silent", **REVIEWED),
        rec("acme-2026-09-03-rest", summary="Acme dropped rest-1", effective="2026-09-03", **REVIEWED),
        rec("acme-2026-09-04-draft", summary="Acme draft retirement", effective="2026-09-04", kind="model"),
        rec("example-2026-09-05-demo", summary="Made-up demo", effective="2026-09-05", kind="model",
            illustrative=True, **REVIEWED),
    ]
    for r in rows:
        (d / f"{r['id']}.yml").write_text(yaml.safe_dump(r))
    return d


def test_retired_page(tmp_path):
    build(tmp_path, records=retired_fixture(tmp_path), base_url="https://feed.example.com")
    out = tmp_path / "site"
    page = (out / "retired.html").read_text()
    assert "<title>Retired AI models and their shutdown dates · apiwatch</title>" in page
    assert '<link rel="canonical" href="https://feed.example.com/retired">' in page
    # only published breaking model records dated today or earlier, newest first, by id on a shared month
    ids = re.findall(r'href="records/([^"]+)"', page)
    assert ids == ["acme-2026-09-23-today", "acme-2026-08-10-same", "beta-2026-08-10-old", "acme-2026-08-02-old",
                   "acme-2025-12-01-older"]
    assert [m for m in re.findall(r"<h2[^>]*>([^<]+)</h2>", page) if m != "Catch this in CI"] == [
        "September 2026", "August 2026", "December 2025"]
    assert "5 model retirements in effect from Acme, Beta." in page
    assert ('content="5 AI model retirements already in effect from Acme, Beta, newest first, by month, each '
            'with its shutdown date."') in page
    assert 'href="upcoming"' in page.split("<main>")[1]
    assert page.count('<aside class="cta"') == 1 and page.rindex("</ul>") < page.index('<aside class="cta"')
    assert "—" not in page and "–" not in page and "application/ld+json" not in page
    # linked from the index body and from /upcoming
    assert 'href="retired"' in (out / "index.html").read_text().split("<main>")[1]
    assert 'href="retired"' in (out / "upcoming.html").read_text().split("<main>")[1]
    # sitemap lastmod: the latest retirement date or review date among the retired records
    ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    urls = {e.find("s:loc", ns).text: e.find("s:lastmod", ns).text
            for e in ET.parse(out / "sitemap.xml").getroot().findall("s:url", ns)}
    assert urls["https://feed.example.com/retired"] == "2026-09-23"


def test_retired_page_leaves_out_records_that_failed_the_source_check(tmp_path):
    build(tmp_path, records=retired_fixture(tmp_path), exclude={"beta-2026-08-10-old"})
    page = (tmp_path / "site" / "retired.html").read_text()
    assert "beta-2026-08-10-old" not in page and "4 model retirements in effect from Acme." in page


def test_retired_page_with_no_retirements(tmp_path):
    build(tmp_path, base_url="https://feed.example.com")   # the main fixture has no model records
    out = tmp_path / "site"
    page = (out / "retired.html").read_text()
    assert "<p>No tracked model retirements are in effect yet.</p>" in page and '<ul class="recs">' not in page
    assert "0 model retirements in effect." in page
    assert 'content="No tracked AI model retirements are in effect yet."' in page
    ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    urls = {e.find("s:loc", ns).text: e.find("s:lastmod", ns).text
            for e in ET.parse(out / "sitemap.xml").getroot().findall("s:url", ns)}
    assert urls["https://feed.example.com/retired"] == "2026-09-23"


def _ld(html: str) -> dict:
    blocks = re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)
    assert len(blocks) == 1
    return json.loads(blocks[0])


def test_structured_data_on_record_and_id_pages(tmp_path):
    build(tmp_path, records=id_fixture(tmp_path), base_url="https://feed.example.com")
    out = tmp_path / "site"
    ld = _ld((out / "records" / "acme-2026-12-01-model.html").read_text())
    assert ld == {"@context": "https://schema.org", "@type": "TechArticle", "headline": "Acme retires acme-pro-2.0",
                  "description": "Acme retires acme-pro-2.0. Takes effect Dec 1, 2026. Move to acme-pro-3.",
                  "about": {"@type": "Thing", "name": "s"}, "inLanguage": "en",
                  "publisher": {"@type": "Organization", "name": "Reign Ventures", "url": "https://reignventures.co"},
                  "url": "https://feed.example.com/records/acme-2026-12-01-model", "dateModified": "2026-09-24",
                  "isBasedOn": "https://v.example/changelog"}
    idl = _ld((out / "ids" / "acme-lite.html").read_text())
    assert idl["headline"] == "acme-lite retirement: Jun 1, 2026" and idl["about"] == {"@type": "Thing", "name": "acme-lite"}
    assert idl["url"] == "https://feed.example.com/ids/acme-lite" and idl["dateModified"] == "2026-09-24"
    assert _ld((out / "ids" / "gamma-old-1.html").read_text())["dateModified"] == "2026-09-10"   # as in the sitemap
    assert "datePublished" not in idl and "datePublished" not in ld
    # a passed date changes a record page's wording ("Took effect"), so it counts as a change there too
    past = (out / "records" / "gamma-2026-09-10-dep.html").read_text()
    assert _ld(past)["dateModified"] == "2026-09-10"
    ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    urls = {e.findtext("s:loc", namespaces=ns): e.findtext("s:lastmod", namespaces=ns)
            for e in ET.parse(out / "sitemap.xml").getroot().findall("s:url", ns)}
    assert urls["https://feed.example.com/records/gamma-2026-09-10-dep"] == "2026-09-10"
    assert urls["https://feed.example.com/records/acme-2026-12-01-model"] == "2026-09-24"
    # the data block sits in <head>
    record = (out / "records" / "acme-2026-12-01-model.html").read_text()
    assert record.index("application/ld+json") < record.index("</head>")
    # only record and id pages carry it
    for page in [out / "index.html", out / "upcoming.html", out / "vendors" / "acme.html", out / "404.html"]:
        assert "application/ld+json" not in page.read_text(), page


def test_structured_data_cannot_break_out_of_its_script_element(tmp_path):
    recs = tmp_path / "recs"
    recs.mkdir()
    evil = "</script><script>alert(1)</script> <!-- & -->"
    (recs / "x.yml").write_text(yaml.safe_dump(rec(
        "x-2026-01-01-evil", summary=evil, surface="</SCRIPT>", kind="model", signatures=["evil-model-1"],
        **{**REVIEWED, "source_url": "javascript:alert(1)"})))
    build(tmp_path, records=recs)
    for page in [tmp_path / "site" / "records" / "x-2026-01-01-evil.html", tmp_path / "site" / "ids" / "evil-model-1.html"]:
        html = page.read_text()
        start = html.index('<script type="application/ld+json">') + len('<script type="application/ld+json">')
        block = html[start:html.index("</script>", start)]
        assert not set("<>&") & set(block), page
        assert html.lower().count("</script>") == 1 and "<script>" not in html, page
        assert "isBasedOn" not in _ld(html)                     # never a non-http(s) source
    assert _ld((tmp_path / "site" / "records" / "x-2026-01-01-evil.html").read_text())["headline"] == evil


def test_readme_summary_counts_published_records_only(tmp_path):
    from apiwatch.models import load_records
    md = site.readme_summary(load_records(fixture(tmp_path)), date(2026, 9, 23), "https://feed.example.com/")
    assert md.startswith("## What it caught\n")
    assert "The feed holds 3 reviewed changes" in md
    assert "* **By vendor:** Acme 2, Beta MCP 1\n" in md and "* **By severity:** breaking 3\n" in md
    assert "[everything in the next 180 days](https://feed.example.com/upcoming)" in md
    assert ("* **Oct 1, 2026**, Acme, breaking: [Acme retires widget-1]"
            "(https://feed.example.com/records/acme-2026-10-01-soon)") in md
    assert "draft" not in md and "Made-up" not in md and "demo" not in md
    assert "—" not in md and "–" not in md


def test_readme_summary_lists_the_next_five_dates(tmp_path):
    from apiwatch.models import load_records
    recs = load_records(id_fixture(tmp_path))
    md = site.readme_summary(recs, date(2026, 9, 23), "https://feed.example.com")
    nxt = [line for line in md.splitlines() if line.startswith("* **") and not line.startswith("* **By")]
    assert [line.split("**")[1] for line in nxt] == ["Sep 30, 2026", "Oct 15, 2026", "Oct 20, 2026", "Nov 1, 2026",
                                                     "Dec 1, 2026"]
    assert "Apr 1, 2027" not in md
    assert "* No dated changes ahead in the feed right now." in site.readme_summary(recs, date(2030, 1, 1), "https://x.example")
    # a record dated today still counts as ahead; records that failed the source check are left out, as on the site
    md = site.readme_summary(recs, date(2026, 9, 30), "https://x.example", exclude={"beta-2026-10-15-silent"})
    assert "* **Sep 30, 2026**, Acme" in md and "beta-2026-10-15-silent" not in md and "Beta 2," in md


def test_readme_summary_escapes_markdown():
    from apiwatch.models import ChangeRecord
    r = ChangeRecord(**rec("x-2026-10-01-md", vendor="X_Co", summary="Use [this](http://evil) <b>*now*</b> a ~~b~~ & c", **REVIEWED))
    md = site.readme_summary([r], date(2026, 9, 1), "https://feed.example.com")
    assert "X\\_Co" in md and "a \\~\\~b\\~\\~ \\& c" in md
    assert "\\[this\\](http://evil) \\<b\\>\\*now\\*\\</b\\>" in md


CHECKOUT = "https://buy.stripe.com/test_abc123"


def test_pro_pages_say_email_until_checkout_and_app_are_both_set(tmp_path):
    records = fixture(tmp_path)
    for kw in ({}, {"pro_checkout_url": CHECKOUT}, {"pro_app_slug": "apiwatch-pro"},
               {"pro_checkout_url": "https://evil.example/pay", "pro_app_slug": "apiwatch-pro"}):
        build(tmp_path, records, **kw)
        pro = (tmp_path / "site" / "pro" / "index.html").read_text()
        assert "early access" in pro and "mailto:hello@reignventures.co" in pro, kw
        assert "buy.stripe.com" not in pro and "evil.example" not in pro and "installations/new" not in pro, kw


def test_pro_pages_link_checkout_and_install_when_set(tmp_path):
    build(tmp_path, pro_checkout_url=CHECKOUT, pro_app_slug="apiwatch-pro")
    out = tmp_path / "site" / "pro"
    pro = (out / "index.html").read_text()
    install = "https://github.com/apps/apiwatch-pro/installations/new"
    assert f'href="{CHECKOUT}"' in pro and f'href="{install}"' in pro and "early access" not in pro
    assert "$19 per month" in pro and "<script" not in pro and " style=" not in pro
    assert "(3 today)" in pro                       # the fixture's published breaking records
    welcome, installed = (out / "welcome.html").read_text(), (out / "installed.html").read_text()
    assert f'href="{install}"' in welcome and f'href="{CHECKOUT}"' in installed
    for page in (welcome, installed):
        assert '<meta name="robots" content="noindex">' in page
    assert '<meta name="robots"' not in pro
    assert "—" not in pro + welcome + installed and "–" not in pro + welcome + installed


def test_ci_block_links_the_pro_page(tmp_path):
    build(tmp_path)
    assert '<a href="/pro/">How Pro works</a>' in (tmp_path / "site" / "index.html").read_text()


def test_cli_passes_pro_settings(tmp_path):
    out = tmp_path / "s"
    assert main(["site", "--records", str(fixture(tmp_path)), "--out", str(out),
                 "--pro-checkout-url", CHECKOUT, "--pro-app-slug", "apiwatch-pro"]) == 0
    assert CHECKOUT in (out / "pro" / "index.html").read_text()


def test_terms_and_privacy_pages_are_linked_everywhere(tmp_path):
    build(tmp_path, pro_checkout_url=CHECKOUT, pro_app_slug="apiwatch-pro")
    out = tmp_path / "site"
    for name, heading in (("terms.html", "Terms of Service"), ("privacy.html", "Privacy Policy")):
        html = (out / name).read_text()
        assert f"<h1>{heading}</h1>" in html and "Reign Ventures LLC" in html and "<script" not in html
        assert "—" not in html and "–" not in html
    for page in out.rglob("*.html"):
        html = page.read_text()
        assert 'terms.html">Terms</a>' in html and 'privacy.html">Privacy</a>' in html, page
    pro = (out / "pro" / "index.html").read_text()
    assert 'href="../terms.html"' in pro and 'href="../privacy.html"' in pro


def test_per_vendor_atom_feeds(tmp_path):
    build(tmp_path, base_url="https://feed.example.com")
    out = tmp_path / "site"
    ns = {"a": "http://www.w3.org/2005/Atom"}
    acme = ET.parse(out / "vendors" / "acme.xml").getroot()
    assert acme.find("a:id", ns).text == "urn:apiwatch:vendor:acme"
    assert acme.find("a:title", ns).text == "apiwatch: Acme API changes"
    links = {e.get("rel"): e.get("href") for e in acme.findall("a:link", ns)}
    assert links == {"self": "https://feed.example.com/vendors/acme.xml", "alternate": "https://feed.example.com/vendors/acme"}
    ids = [e.find("a:id", ns).text for e in acme.findall("a:entry", ns)]
    assert ids == ["urn:apiwatch:acme-2026-10-01-soon", "urn:apiwatch:acme-2026-08-01-past"]   # no draft, no other vendor
    # same entry format as the site feed
    site_feed = ET.parse(out / "feed.xml").getroot()
    def entry(root, rid):
        e = next(x for x in root.findall("a:entry", ns) if x.find("a:id", ns).text == f"urn:apiwatch:{rid}")
        return ET.tostring(e)
    assert entry(acme, "acme-2026-10-01-soon") == entry(site_feed, "acme-2026-10-01-soon")
    beta = ET.parse(out / "vendors" / "beta-mcp.xml").getroot()
    assert [e.find("a:id", ns).text for e in beta.findall("a:entry", ns)] == ["urn:apiwatch:beta-2026-07-01-human"]
    assert site_feed.find("a:id", ns).text == "urn:apiwatch:feed"
    assert site_feed.find("a:title", ns).text == "apiwatch: API & MCP change feed"
    # linked from the vendor page head and body, relative to /vendors/<slug>
    page = (out / "vendors" / "acme.html").read_text()
    assert '<link rel="alternate" type="application/atom+xml" title="apiwatch: Acme API changes" href="acme.xml">' in page
    assert '<a href="acme.xml">Atom feed for Acme</a>' in page
    assert "beta-mcp.xml" not in page
    headers = (out / "_headers").read_text()
    for slug in ("acme", "beta-mcp"):
        assert f"/vendors/{slug}.xml\n  Content-Type: application/atom+xml; charset=utf-8\n" in headers
    assert headers.startswith(site.HEADERS)
    # feeds aren't pages: not in the sitemap
    assert ".xml" not in (out / "sitemap.xml").read_text().replace("sitemap.xml", "")


def test_vendor_feed_escapes_vendor_names(tmp_path):
    recs = tmp_path / "recs"
    recs.mkdir()
    (recs / "x.yml").write_text(yaml.safe_dump(rec("x-2026-01-01-amp", vendor='A&B "Co" <x>', **REVIEWED)))
    build(tmp_path, records=recs, base_url="https://feed.example.com")
    out = tmp_path / "site"
    root = ET.parse(out / "vendors" / "a-b--co---x.xml").getroot()
    assert root.find("{http://www.w3.org/2005/Atom}title").text == 'apiwatch: A&B "Co" <x> API changes'
    page = (out / "vendors" / "a-b--co---x.html").read_text()
    assert 'title="apiwatch: A&amp;B &quot;Co&quot; &lt;x&gt; API changes"' in page and "Atom feed for A&amp;B" in page


def test_vendor_feed_without_a_base_url_has_no_links(tmp_path):
    build(tmp_path)
    root = ET.parse(tmp_path / "site" / "vendors" / "acme.xml").getroot()
    assert root.findall("{http://www.w3.org/2005/Atom}link") == []
    assert len(root.findall("{http://www.w3.org/2005/Atom}entry")) == 2


def test_how_it_works_page(tmp_path):
    build(tmp_path, base_url="https://feed.example.com")
    out = tmp_path / "site"
    html = (out / "how-it-works.html").read_text()
    assert "<title>How it works · apiwatch</title>" in html and "<h1>How apiwatch works</h1>" in html
    assert '<link rel="canonical" href="https://feed.example.com/how-it-works">' in html
    assert "uses: ReignVentures/apiwatch@v1" in html and html.count('<aside class="cta"') == 1
    for k in site.SEV_LABEL:
        assert f"<strong>{site.SEV_LABEL[k]}</strong>" in html
    assert "<script" not in html and "—" not in html and "–" not in html
    ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    urls = {e.findtext("s:loc", namespaces=ns): e.findtext("s:lastmod", namespaces=ns)
            for e in ET.parse(out / "sitemap.xml").getroot().findall("s:url", ns)}
    assert urls["https://feed.example.com/how-it-works"] == site.HOW_PAGE_UPDATED
    # linked from the footer of every page, relative at depth and root-absolute on the 404 page
    for page in out.rglob("*.html"):
        up = "/" if page.name == "404.html" else "../" * (len(page.relative_to(out).parts) - 1)
        assert f'href="{up}how-it-works">How it works</a>' in page.read_text(), page


def test_rerouted_models_say_rerouted_not_stops_working(tmp_path):
    d = tmp_path / "routed"
    d.mkdir()
    rows = [rec("g-2026-12-01-flash", effective="2026-12-01", kind="model", signatures=["g-flash-2"],
                routes_to="g-flash-lite-3", **REVIEWED),
            rec("g-2026-09-01-pro", effective="2026-09-01", kind="model", severity="silent", signatures=["g-pro-2"],
                routes_to="g-pro-3", **REVIEWED),
            rec("g-2026-11-01-embed", effective="2026-11-01", kind="model", severity="deprecation",
                signatures=["g-embed-pre"], routes_to="g-embed", **REVIEWED),
            rec("g-2026-12-01-gone", effective="2026-12-01", kind="model", signatures=["g-gone-1"], **REVIEWED)]
    for r in rows:
        (d / f"{r['id']}.yml").write_text(yaml.safe_dump(r))
    build(tmp_path, records=d, base_url="https://feed.example.com")
    ids = tmp_path / "site" / "ids"
    flash = (ids / "g-flash-2.html").read_text()
    assert '<p class="lede">g-flash-2 will be rerouted to g-flash-lite-3 on Dec 1, 2026, and some requests will fail.</p>' in flash
    assert "<title>g-flash-2 rerouting: Dec 1, 2026 · apiwatch</title>" in flash and "stops working" not in flash
    assert "g-pro-2 has been rerouted to g-pro-3 since Sep 1, 2026." in (ids / "g-pro-2.html").read_text()
    assert "g-embed-pre is deprecated and will be rerouted to g-embed on Nov 1, 2026." in (ids / "g-embed-pre.html").read_text()
    assert "g-gone-1 stops working on Dec 1, 2026." in (ids / "g-gone-1.html").read_text()   # no routes_to: unchanged
    items = {i["_apiwatch"]["id"]: i["_apiwatch"] for i in json.loads((tmp_path / "site" / "feed.json").read_text())["items"]}
    assert items["g-2026-12-01-flash"]["routes_to"] == "g-flash-lite-3" and items["g-2026-12-01-gone"]["routes_to"] == ""


def test_routes_to_must_be_a_string():
    import pytest
    from apiwatch.models import ChangeRecord
    with pytest.raises(ValueError, match="routes_to"):
        ChangeRecord(id="x", vendor="v", surface="s", kind="model", severity="silent", effective="2026-01-01",
                     summary="s", routes_to=["a"])


def test_a_rerouted_model_is_not_a_retirement():
    from apiwatch.models import ChangeRecord
    common = dict(vendor="G", surface="s", kind="model", severity="breaking", effective="2026-09-01", summary="s", **REVIEWED)
    gone, moved = ChangeRecord(id="g-gone", **common), ChangeRecord(id="g-moved", routes_to="g-new", **common)
    assert site.retired([gone, moved], date(2026, 10, 1)) == [gone]
    assert site._kind_list([gone, moved]) == "model retirement and breaking change"


def test_css_lets_long_tokens_wrap_at_phone_width():
    """Long unbroken text (source URLs, dotted field paths in summaries) must wrap, not push
    the page wider than a 320px phone. Rules live outside any @media block so they always apply."""
    from apiwatch.site import CSS

    top = CSS.split("@media (max-width: 560px)")[0]
    rules = {sel.strip(): body for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", top)}
    # The grid's text column must be allowed to shrink below its longest word.
    assert "min-width: 0" in rules[".rec > div"]
    # Body text and footer break an unbroken token only when it would overflow.
    assert "overflow-wrap: anywhere" in rules["main, footer.site"]
    # Code blocks keep their own horizontal scroll instead of wrapping.
    assert "overflow-wrap: normal" in rules["pre code"]
    assert "overflow-x: auto" in rules["pre"]


def test_footer_says_how_a_record_drops_off_and_comes_back(tmp_path):
    # The build leaves out a record only while that day's check finds its quoted strings missing; it is
    # back when they reappear. No page says it "comes off" or waits on another review (GAPS 2026-10-24).
    build(tmp_path)
    out = tmp_path / "site"
    pages = list(out.rglob("*.html"))
    assert pages
    for page in pages:
        html = page.read_text()
        assert ("a record is left off the site while the latest check finds any of its quoted strings missing "
                "from its source.") in html, page
        assert "comes off the site" not in html, page


def test_llms_txt(tmp_path):
    build(tmp_path, base_url="https://feed.example.com")
    out = tmp_path / "site"
    text = (out / "llms.txt").read_text()
    lines = text.splitlines()
    # llmstxt.org shape: one H1, a blockquote summary, then H2 sections of link lists
    assert lines[0] == "# apiwatch" and lines[2].startswith("> " + site.TAGLINE)
    assert [l for l in lines if l.startswith("## ")] == ["## Changes", "## MCP server", "## GitHub Action", "## Optional"]
    links = dict(re.findall(r"\[([^\]]+)\]\(([^)]+)\)", text))
    assert links["Upcoming"] == "https://feed.example.com/upcoming"
    assert links["Model ids"] == "https://feed.example.com/ids/"
    assert links["JSON Feed"] == "https://feed.example.com/feed.json"
    assert links["apiwatch MCP server"] == "https://feed.example.com/mcp-server"
    assert links["apiwatch on GitHub"] == site.REPO_URL and links["GitHub Marketplace"] == site.MARKETPLACE_URL
    assert "`https://feed.example.com/mcp`" in text and "uses: ReignVentures/apiwatch@v1" in text
    for name, _ in site.MCP_TOOLS:
        assert f"`{name}`" in text
    # every site link points at a file the build wrote (clean URL -> .html or dir/index.html)
    for url in links.values():
        if url.startswith("https://feed.example.com/"):
            path = url.removeprefix("https://feed.example.com/")
            assert any((out / c).is_file() for c in (path or "index.html", path + ".html", path + "index.html")), url
    # no counts or dates that go stale (the wave page's fixed month aside), no dashes, no HTML
    assert links["January 2027 model retirements and API changes"] == "https://feed.example.com/january-2027"
    rest = "\n".join(l for l in lines if "january-2027" not in l)
    assert not re.search(r"\b20\d\d\b", rest) and "<" not in text and "—" not in text and "–" not in text
    assert not re.search(r"\b\d+ (records|models|ids|vendors|changes)\b", text)
    # served as plain text, linked from no page, not in the sitemap, CSP untouched
    headers = (out / "_headers").read_text()
    assert "/llms.txt\n  Content-Type: text/plain; charset=utf-8\n" in headers
    assert headers.startswith("/*\n  Content-Security-Policy: default-src 'none'; style-src 'self'; script-src 'self'; "
                              "img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'\n")
    assert "any of its quoted strings missing" in text and "next 180 days" in text
    assert "llms.txt" not in (out / "sitemap.xml").read_text()
    assert not [p for p in out.rglob("*.html") if "llms.txt" in p.read_text()]


def test_llms_txt_without_a_base_url_points_at_the_live_site(tmp_path):
    build(tmp_path)
    text = (tmp_path / "site" / "llms.txt").read_text()
    assert f"]({site.LIVE_URL}upcoming)" in text and f"`{site.LIVE_URL}mcp`" in text


def wave_fixture(tmp_path) -> Path:
    """Records around January 2027: three in it (one scoped, two on one date), plus ones just outside and a draft."""
    d = tmp_path / "waverecs"
    d.mkdir()
    rows = [
        rec("acme-2027-01-20-model", summary="Acme retires acme-1", effective="2027-01-20", kind="model",
            signatures=["acme-1", "acme-1-2025"], fix_hint="Switch acme-1 to acme-3 before January 20, 2027.",
            **{**REVIEWED, "verified_on": "2026-12-01"}),
        rec("beta-2027-01-06-model", vendor="Beta", summary="Beta retires beta-tts", effective="2027-01-06",
            kind="model", signatures=["beta-tts"], fix_hint="Move to beta-voice.", **REVIEWED),
        rec("acme-2027-01-06-rest", summary="Acme ends fast mode in the EU", effective="2027-01-06",
            signatures=["acme-2"], context=[["tier", "fast"]], **REVIEWED),
        rec("acme-2027-01-31-last", summary="Acme deprecates acme-old on the last day", effective="2027-01-31",
            kind="model", severity="deprecation", signatures=["acme-old"],
            **{**REVIEWED, "source_url": "javascript:alert(1)"}),
        rec("acme-2026-12-31-before", summary="Acme changes in December", effective="2026-12-31", **REVIEWED),
        rec("acme-2027-02-01-after", summary="Acme changes in February", effective="2027-02-01", **REVIEWED),
        rec("acme-2027-01-10-draft", summary="Acme draft in January", effective="2027-01-10", kind="model"),
    ]
    for r in rows:
        (d / f"{r['id']}.yml").write_text(yaml.safe_dump(r))
    return d


def test_january_page(tmp_path):
    recs = wave_fixture(tmp_path)
    site.build(recs, tmp_path / "site", today=date(2026, 12, 12), base_url="https://feed.example.com")
    out = tmp_path / "site"
    page = (out / "january-2027.html").read_text()
    title = "Acme and Beta model retirements and API changes in January 2027"
    assert f"<title>{title} · apiwatch</title>" in page and f"<h1>{title}</h1>" in page
    assert '<link rel="canonical" href="https://feed.example.com/january-2027">' in page
    # only published records dated in January, soonest first, most severe first on a shared date, then by id
    ids = re.findall(r'<section class="record" id="([^"]+)"', page)
    assert ids == ["acme-2027-01-06-rest", "beta-2027-01-06-model", "acme-2027-01-20-model", "acme-2027-01-31-last"]
    entries = "".join(re.findall(r'<section class="record".*?</section>', page, re.S))
    assert "December" not in entries and "February" not in entries and "draft" not in entries
    assert "4 tracked changes dated in January 2027" in page
    assert ("These vendor changes land in January 2027. Each one can break or change the behavior of code that "
            "depends on it, from the date shown.") in page
    # the action snippet comes before the first entry
    assert page.count('<aside class="cta"') == 1 and page.index('<aside class="cta"') < page.index('<section class="record"')
    one = page[page.index('id="acme-2027-01-20-model"'):]
    one = one[:one.index("</section>")]
    assert '<time datetime="2027-01-20">Jan 20, 2027</time>: Acme' in one and "Takes effect Jan 20, 2027." in one
    assert '<a href="ids/acme-1"><code>acme-1</code></a>' in one and '<a href="ids/acme-1-2025">' in one
    assert ('<strong>What to do:</strong> Switch <a href="ids/acme-1"><code>acme-1</code></a> to acme-3 before '
            "January 20, 2027.") in one
    assert '<a href="records/acme-2027-01-20-model">Full record</a>' in one
    assert '<a href="https://v.example/changelog" rel="noopener">Vendor source</a>' in one
    # an id in a hint with no id page stays plain text
    beta = page[page.index('id="beta-2027-01-06-model"'):]
    assert "<strong>What to do:</strong> Move to beta-voice.</p>" in beta[:beta.index("</section>")]
    # scoped records list their strings but get no id pages, and say where they count
    rest = page[page.index('id="acme-2027-01-06-rest"'):]
    rest = rest[:rest.index("</section>")]
    assert "<code>acme-2</code>" in rest and 'href="ids/acme-2"' not in rest
    assert "Counts only in files that mention <code>tier</code> + <code>fast</code>." in rest and "No fix recorded." in rest
    # never link a non-http(s) source
    last = page[page.index('id="acme-2027-01-31-last"'):]
    assert "javascript:" not in last and "Vendor source" not in last[:last.index("</section>")]
    assert ('content="4 tracked changes in January 2027: model retirements, breaking change and deprecation, '
            'on Jan 6, Jan 20, Jan 31, with the ids and what to do."') in page
    assert "—" not in page and "–" not in page and "<script" not in page
    # linked from the index body and /upcoming; in the sitemap with the latest review or passed date as lastmod
    for name in ("index.html", "upcoming.html"):
        assert f'<a href="january-2027">{title}</a>' in (out / name).read_text().split("<main>")[1], name
    ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    urls = {e.find("s:loc", ns).text: e.find("s:lastmod", ns).text
            for e in ET.parse(out / "sitemap.xml").getroot().findall("s:url", ns)}
    assert urls["https://feed.example.com/january-2027"] == "2026-12-01"
    assert "https://feed.example.com/january-2027)" in (out / "llms.txt").read_text()
    # the CSP is unchanged
    assert (out / "_headers").read_text().startswith(
        "/*\n  Content-Security-Policy: default-src 'none'; style-src 'self'; script-src 'self'; "
        "img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'\n")


def test_january_page_links_hint_ids_in_the_local_preview(tmp_path):
    site.build(wave_fixture(tmp_path), tmp_path / "site", today=date(2026, 12, 12))
    page = (tmp_path / "site" / "january-2027.html").read_text()
    # the page is not an id page, so every id in a hint that has a page is linked, relative to the site root
    assert 'Switch <a href="ids/acme-1.html"><code>acme-1</code></a> to acme-3' in page


def test_january_page_turns_past_tense_after_the_month(tmp_path):
    site.build(wave_fixture(tmp_path), tmp_path / "site", today=date(2027, 2, 1), base_url="https://feed.example.com")
    out = tmp_path / "site"
    page = (out / "january-2027.html").read_text()
    assert ("These vendor changes took effect in January 2027. Each one could break or change the behavior of "
            "code that depended on it, from the date shown.") in page
    assert "Takes effect" not in page and "Took effect Jan 6, 2027." in page and "Took effect Jan 31, 2027." in page
    ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    urls = {e.find("s:loc", ns).text: e.find("s:lastmod", ns).text
            for e in ET.parse(out / "sitemap.xml").getroot().findall("s:url", ns)}
    assert urls["https://feed.example.com/january-2027"] == "2027-01-31"


def test_january_page_mid_month_mixes_tenses(tmp_path):
    site.build(wave_fixture(tmp_path), tmp_path / "site", today=date(2027, 1, 10))
    page = (tmp_path / "site" / "january-2027.html").read_text()
    assert "Took effect Jan 6, 2027." in page and "Takes effect Jan 20, 2027." in page
    assert "These vendor changes land in January 2027." in page


def test_january_page_with_no_records(tmp_path):
    build(tmp_path, base_url="https://feed.example.com")   # the main fixture has nothing in January 2027
    out = tmp_path / "site"
    page = (out / "january-2027.html").read_text()
    assert "<title>API and model changes in January 2027 · apiwatch</title>" in page
    assert "No tracked API, model or MCP changes are dated in January 2027." in page
    assert '<section class="record"' not in page and "0 tracked changes dated in January 2027" in page
    assert 'content="No tracked API, model or MCP changes are dated in January 2027."' in page


def test_january_page_from_the_real_records(tmp_path):
    """The published feed: every January 2027 record is on the page, soonest first."""
    site.build(RECORDS, tmp_path / "site", today=date(2026, 12, 12))
    page = (tmp_path / "site" / "january-2027.html").read_text()
    from apiwatch.models import load_records
    from apiwatch.feed import ORDER
    want = [r for r in load_records(RECORDS) if r.published and r.effective.startswith("2027-01")]
    assert want
    got = re.findall(r'<section class="record" id="([^"]+)"', page)
    assert got == [r.id for r in sorted(want, key=lambda r: (r.effective, ORDER[r.severity], r.id))]


def test_january_page_says_breaks_only_when_every_entry_is_a_retirement(tmp_path):
    d = tmp_path / "onlyret"
    d.mkdir()
    for r in [rec("acme-2027-01-05-a", summary="<b>Acme</b> retires a & b", effective="2027-01-05", kind="model",
                  signatures=["acme-a"], fix_hint='Use "acme-c" <now>', **REVIEWED),
              rec("acme-2027-01-09-b", vendor="Acme & Co", summary="Acme retires b", effective="2027-01-09",
                  kind="model", **REVIEWED)]:
        (d / f"{r['id']}.yml").write_text(yaml.safe_dump(r))
    site.build(d, tmp_path / "site", today=date(2026, 12, 12))
    page = (tmp_path / "site" / "january-2027.html").read_text()
    assert "<h1>Acme and Acme &amp; Co model retirements in January 2027</h1>" in page
    assert "Each one breaks code that still calls it, from the date shown." in page
    # record text is escaped
    assert "<p>&lt;b&gt;Acme&lt;/b&gt; retires a &amp; b</p>" in page and "<b>Acme</b>" not in page
    assert "Use &quot;acme-c&quot; &lt;now&gt;" in page and ": Acme &amp; Co</h2>" in page
    site.build(d, tmp_path / "later", today=date(2027, 2, 1))
    later = (tmp_path / "later" / "january-2027.html").read_text()
    assert "These vendor changes took effect in January 2027. Each one broke code that still called it" in later
