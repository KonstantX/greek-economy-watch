# Greek Economy Watch

A news board for the Greek economy that keeps itself current. It reads 24 feeds
every half hour, keeps what's about the Greek economy, sorts it into topics, and
serves a page that updates on its own — no clicking.

## Start it

```
pip install requests      (once)
install-task.cmd          (once — registers the half-hourly rescan)
watch.cmd                 (opens the board)
```

Leave the `watch.cmd` window open and leave the browser tab open. The scheduled
task rewrites the data; the page notices within two minutes and redraws itself.

`refresh.cmd` runs a single scan by hand. `uninstall-task.cmd` stops the
automatic rescanning and changes nothing else.

**It only updates while this machine is awake.** That's the one real limit of
running it here rather than on a server — see "Moving it to a server" below.

## Why it has to be served over http

The page re-reads `out/data.json` to update itself. Browsers block a page opened
straight off disk (`file://`) from reading its own data file, so `watch.cmd`
runs a small local web server. Opened off disk the page still works — it just
shows a frozen snapshot and says "snapshot" instead of "live" in the corner.

## Editing what it watches

Everything lives in `sources.json`.

**Terms are stems, matched against accent-folded text.** This matters more in
Greek than you'd expect. All-caps Greek headlines drop their accents, final
sigma lowercases inconsistently, and the language inflects heavily — so a plain
search for `οικονομία` misses `ΟΙΚΟΝΟΜΙΑ`, `οικονομίας` and `οικονομικός`. The
stem `οικονομ` catches all four.

```
οικονομ      stem — matches οικονομία, οικονομίας, οικονομικός, ΟΙΚΟΝΟΜΙΑ
=ΕΚΤ         whole word only — without this it would match εκτός and έκταση
re:...       raw regular expression
```

Short all-caps acronyms almost always need the `=` form.

**Each source has a gate** deciding what survives from it:

| gate | meaning |
|---|---|
| `trusted` | keep everything (a dedicated finance desk) |
| `econ` | must hit an economy term |
| `greece` | must mention Greece |
| `greece+econ` | both |

Most Greek outlets are on `econ`, not `trusted` — their main feeds carry general
news alongside business, and `trusted` let through Alzheimer's research and
parliamentary brawls.

**Foreign stories are filtered separately.** Greek outlets prefix them with the
country (`ΗΠΑ:`, `Τουρκία:`), so a headline carrying one of `foreign_terms` is
dropped *unless* the item also mentions Greece — which means a tariff or ECB
story that genuinely touches Greece still comes through. Cyprus is deliberately
treated as in-scope.

To check how any headline would be handled:

```
python gscan.py --explain "ΕΛΣΤΑΤ: Ανάπτυξη 2% για την ελληνική οικονομία"
```

To check the feeds themselves:

```
python gscan.py --check
```

## What to be sceptical about

**Dates marked `~` are approximate.** Kathimerini, Capital.gr and moneyreview.gr
block direct RSS, so they arrive via Google News — which reports when it indexed
an article, not when the publisher ran it. Roughly a third of items are in this
state. Every other timestamp comes straight from the publisher and is reliable.

**ELSTAT and the Bank of Greece are not primary here.** Neither publishes a
usable feed, so what you get is press *coverage* of their releases, not the
releases themselves. If this becomes important, the right fix is a mailing list
or a small scraper of their release pages — not more feed hunting.

**Google News rate-limits.** Those queries are fetched one at a time with a
pause and retried on 429. Don't raise the frequency much past every 30 minutes.

**The topic tags read the headline only.** Summaries are full of boilerplate —
an energy site's standing blurb was tagging unrelated stories "Energy". About a
third of items land in "Other"; they passed the economy gate but matched no
topic, so that bucket is worth skimming rather than ignoring.

## Running it on GitHub instead

`.github/workflows/scan.yml` runs the scan every 30 minutes on GitHub's
machines and publishes the board to GitHub Pages, so nothing depends on this
computer being awake. The code is identical — the page is static either way.

**Set your git identity first, with a GitHub noreply address.** Commit metadata
is public and permanent in a public repo, and is not covered by `noindex`.
Don't put a work address in it:

```
git config user.name  "your-github-username"
git config user.email "ID+username@users.noreply.github.com"
```

The exact noreply address is on GitHub under Settings → Emails. Then commit,
create an empty public repo, and push:

```
git commit -m "Greek economy news board"
git remote add origin https://github.com/USERNAME/REPO.git
git push -u origin main
```

Finally, in the repo: **Settings → Pages → Source: GitHub Actions**. Without
that the workflow runs but publishes nowhere. Then Actions → scan → Run
workflow to trigger the first build rather than waiting for the half hour.

### What to look at on the first run

The workflow runs `gscan.py --check` *before* scanning and writes the result to
the run summary. Read it. The scan will be coming from a datacenter IP rather
than a Greek office connection, and that is the one thing about this move that
genuinely might not work: Google News rate-limits cloud ranges much harder, and
it is the only route to Kathimerini, Capital.gr and moneyreview.gr. If those
sources show 429 in the summary, the fix is to lower the frequency (`*/30` to
hourly) or to drop those sources and accept the loss.

### Things worth knowing

- GitHub's cron is best-effort — runs are often 5–15 minutes late and sometimes
  skipped. "Live" here means within about 45 minutes.
- Scheduled workflows are disabled after 60 days without a commit. The
  workflow makes one tiny commit a day to prevent that.
- Pages is **public** on a personal account; private Pages needs Enterprise.
  The page carries `noindex` and ships a `robots.txt`, so it won't turn up in
  search, but anyone with the URL can read it. Add `--no-summaries` to the
  scan step to publish headlines and links only.
- "New since last run" is carried between runs in the Actions cache. On a cache
  miss nothing is marked new — harmless, and it corrects itself next run.

## Serving it on the office network instead

To let colleagues reach the copy on this machine, change `--bind 127.0.0.1` to
`--bind 0.0.0.0` in `watch.cmd` and give them `http://chountask:8421`. That
opens a port to anyone on the network and needs a firewall rule, so check with
IT first — and it still only works while this machine is awake.

## Files

```
gscan.py                   the scanner
sources.json               feeds, gates, stem lists, topics — the only file to edit
template.html              the page, with a __DATA_JSON__ placeholder
.github/workflows/scan.yml the half-hourly scan and publish on GitHub
.gitattributes             forces LF — the workflow breaks on CRLF, see the file
watch.cmd                  scan + serve + open (the live board, locally)
refresh.cmd                one scan, no browser
install-task.cmd           register a half-hourly rescan on this machine
uninstall-task.cmd         remove it
out/                       generated: index.html, data.json, robots.txt
state.json                 generated: when each story was first seen, for NEW
.last-run                  the workflow's daily keepalive marker
```

`out/` and `state.json` are generated and git-ignored. The local `.cmd` scripts
and the GitHub workflow are alternatives — using one doesn't stop the other,
though running both means scanning twice for no benefit.

`out/` and `state.json` are rebuilt from scratch; deleting them loses only the
"new since last run" marks.
