# apiwatch

**Know when an API, model, or MCP server you depend on changes, and exactly which lines of your code it breaks.**

Vendors retire models, rename MCP tools, and change API behavior on a schedule you don't control. Most of these changes are announced in a changelog nobody on your team reads. apiwatch reads them for you, and its GitHub Action points at the exact lines they land on, before the shutoff date.

* **The feed:** reviewed records of breaking, silent, and deprecation changes from OpenAI, Anthropic, Google, Stripe, Twilio, Notion, Atlassian, GitHub, xAI, and more. Every record cites the vendor's own page and is rechecked daily. Browse it at **[apiwatch.reignventures.co](https://apiwatch.reignventures.co)** (Atom and JSON Feed included).
* **The scan:** finds the call sites each change lands on in your repo. It is token aware (`gpt-4` does not match `gpt-4o`), follows constants, reads notebooks, and separates real uses from entries in model lists.
* **The brief:** for each hit, what changed, where, a suggested fix, and acceptance criteria you can hand to a coding agent.
* **The probe:** baseline a live JSON endpoint or an MCP server's `tools/list` and get told when it drifts, no spec required.

## What it caught

The feed holds 176 reviewed changes, each checked against the vendor's own page.

* **By vendor:** Google 39, OpenAI 37, Stripe 35, Anthropic 25, Notion MCP 11, Notion 10, xAI 5, Atlassian Rovo MCP 4, GitHub MCP Server 4, Twilio 4, Greenhouse 1, MCP specification 1
* **By severity:** breaking 130, silent 34, deprecation 12

Next dates ([everything in the next 180 days](https://apiwatch.reignventures.co/upcoming)):

* **Jan 6, 2027**, OpenAI, breaking: [OpenAI will remove the text-to-speech models tts-1, tts-1-hd and gpt-4o-mini-tts (with both its snapshots) from the API on January 6, 2027; the replacement is gpt-realtime-2.1-mini.](https://apiwatch.reignventures.co/records/openai-2027-01-06-tts-1)
* **Jan 11, 2027**, OpenAI, breaking: [OpenAI ends Fast mode (service\_tier fast or priority) for GPT-5.2, GPT-5.4 and GPT-5.4 mini with EU data residency on January 11, 2027; the same models stay available in the EU with Standard processing](https://apiwatch.reignventures.co/records/openai-2027-01-11-gpt-5-2-gpt-5-4-eu-residency-fast-mode)
* **Jan 12, 2027**, Google, silent: [From January 12, 2027, cache writes on Gemini 4 models (gemini-4-neon, gemini-4-carbon, gemini-4-hydrogen) cost 1.25x the service tier's base input rate; caching stays on by default, so unique-prompt workloads pay more unless they opt out with cache\_control.](https://apiwatch.reignventures.co/records/google-2027-01-12-gemini-4-cache-write-pricing)
* **Jan 14, 2027**, OpenAI, breaking: [OpenAI will remove gpt-4o, gpt-4o-mini, gpt-4.1 and gpt-4.1-mini, with their dated snapshots, from the API on January 14, 2027; the replacement is gpt-6-luna.](https://apiwatch.reignventures.co/records/openai-2027-01-14-gpt-4o-gpt-4-1-snapshots)
* **Jan 20, 2027**, OpenAI, breaking: [OpenAI will remove the legacy audio and realtime model families (gpt-realtime, gpt-audio, gpt-4o-audio, gpt-4o-realtime and their mini variants) and gpt-4o-mini-transcribe-2025-03-20 from the API on January 20, 2027.](https://apiwatch.reignventures.co/records/openai-2027-01-20-legacy-audio-realtime-and-transcription-models)

## GitHub Action

```yaml
name: apiwatch
on: [push, pull_request]
jobs:
  scan:
    runs-on: ubuntu-latest
    permissions: { contents: read, pull-requests: write }
    steps:
      - uses: actions/checkout@v4
      - uses: ReignVentures/apiwatch@v1
        with:
          fail-on-breaking: "true"   # fail CI when a breaking or silent change touches your code
          comment: "true"            # keep one up to date report comment on pull requests
          only-changed: "true"       # on PRs, gate only on the files the PR changes
```

Every run writes a short report to the job summary: which changes touch your code, how severe, whether the date is past or coming, and links to each location. Add SARIF upload to see hits as code scanning annotations:

```yaml
      - uses: github/codeql-action/upload-sarif@v3
        if: always()
        with: { sarif_file: apiwatch.sarif }
```

Tip: add a `schedule:` trigger (for example daily) so you hear about new changes even when nobody is pushing.

## CLI

```bash
pip install git+https://github.com/ReignVentures/apiwatch
apiwatch scan . --fail-on-breaking --markdown report.md
apiwatch probe docs "mcp:stdio:npx -y @modelcontextprotocol/server-everything"
apiwatch probe docs mcp:https://example.com/mcp --header 'Authorization: Bearer $TOKEN' --fail-on-drift
```

Scans run locally with no network calls. Your code never leaves your machine or your CI runner.

To leave generated or copied files out of a scan, add a `.apiwatchignore` file at the repository root: one glob per line (`agents/*.json`), a trailing `/` for a directory (`generated/`), `#` for comments. Translation folders (`locales/`, `i18n/`) are skipped by default.

## MCP server

AI agents can ask the feed directly while they work: does this model id or API have a published change, when, and what replaces it?
One public URL, no install, no account: `https://apiwatch.reignventures.co/mcp` (Streamable HTTP, both the
2026-07-28 and the earlier `initialize` protocol eras).

```bash
claude mcp add --transport http apiwatch https://apiwatch.reignventures.co/mcp
```

Tools: `check_model`, `check_identifiers`, `list_upcoming`, `search_changes`, `get_record`. It answers only from the
reviewed records the site publishes, stores nothing it is sent, and says "no record" (never "safe") for an id it
doesn't know. Setup for other clients: https://apiwatch.reignventures.co/mcp-server

Two more tools, `list_watched_mcp_servers` and `mcp_server_changes`, answer from apiwatch's history of observed tool
changes on some public MCP servers (https://apiwatch.reignventures.co/mcp-servers/): tools removed or renamed, new
required parameters, rewritten descriptions, changed hints. They never return a server's own tool descriptions.

## How records are verified

A record is published only after a reviewer that did not write it checks every field against the vendor's primary source, and an automated check confirms the quoted evidence is still on that page. The full rules are in [docs/REVIEW.md](docs/REVIEW.md). If a vendor edits or removes the page and the latest check finds any of the quoted strings gone, the record is left off the site until they are back.

Found a change we missed, or a record that's wrong? Open an issue with a link to the vendor's page.

## apiwatch Pro

Pro watches every repository in your GitHub organization each night, with nothing to add to your workflows, and opens an issue when a new change lands on your code. $19 per month. See [how Pro works](https://apiwatch.reignventures.co/pro/).

## License

MIT. Built by [Reign Ventures LLC](https://reignventures.co).
