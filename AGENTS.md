# AGENTS.md

Guide for AI agents working in this repository. Human documentation is [README.md](README.md)
(Turkish).

## What this repository is

A scheduled job that reads the scanned PDF items of the Turkish Official Gazette (Resmî Gazete)
with Tesseract and publishes the text as JSON files in GitHub Releases, one release per day
(`rg-YYYYMMDD`). The consumer is the `resmi_gazete_getir` tool of Legaluga, which runs on
Cloudflare Workers and cannot do OCR itself.

The text is **not official** and may contain errors. When you answer a user from it, say that it
was read automatically and point to the official PDF (`kaynak_url`), above all for numbers.

## Consuming the data

1. Build the URL from the validated item id only (`^[0-9]{8}(M[0-9]{1,2})?-[0-9]{1,4}$`):
   `https://github.com/hasanimer/legaluga-resmi-gazete-okuma/releases/download/rg-<first 8 digits>/<id>.json`.
2. HTTP 404 means "not read" (HTML item, too large, or not processed yet). It is not an error.
3. Check `surum === 1` and that `pdf_sha256` equals the SHA-256 of the PDF you have. If it does
   not, the PDF was replaced after it was read: do not use the text.
4. `farklar` holds `[start, end, other]` offsets into `metin` (identical in Python and JavaScript,
   because characters above U+FFFF are removed). `start === end` means the first reading saw no
   number there. An empty list does not prove that the numbers are right.
5. Treat a page with `uyum` below 0.8 as poorly read.
6. Ignore unknown properties. Fields may be added while `surum` stays `1`.

## Layout

| Path | Purpose |
|---|---|
| `scripts/oku.py` | The whole job: `gunler`, `planla`, `oku`, `ozet`. Python 3 standard library only; calls `pdftoppm`, `pdfinfo`, `tesseract`. |
| `scripts/modeller.sha256` | SHA-256 of the four pinned language model files. |
| `tests/test_oku.py` | `unittest` suite. No network, no Tesseract. Also checks the workflow files. |
| `.github/workflows/oku.yml` | The schedule. `oku` reads and publishes, `canli-tut` keeps the schedule enabled. |
| `.github/workflows/test.yml`, `gitleaks.yml` | CI. |

Run `python3 -m unittest discover -s tests -v` before every push. If you touch a workflow, run
`actionlint` too.

## Rules

- **Do not commit data.** Read text lives only in Releases; `.gitignore` lists the run outputs.
- **No new dependencies.** Keep the script on the standard library.
- **Only `www.resmigazete.gov.tr/eskiler/` is fetched**, without following redirects, with a
  generic client name and a pause between requests. Do not put a project name, an e-mail address
  or other personal data in requests.
- **`GH_TOKEN` is given only to steps that call `gh`.** Steps that parse downloaded files never see
  it. Actions are pinned to commit SHAs, top-level `permissions` stays `{}`.
- **`dizin.json` is uploaded last**, so a half-finished upload is read again instead of being
  counted as done.
- **Never hide uncertainty.** The first reading is published as it is. Do not merge the two
  readings, "correct" numbers, or drop `farklar`.
- One failing item must not stop the others. Items that fail for more than 24 hours go to
  `gecikme.txt`; the last workflow step turns the run red after publishing.
- Changing the resolution, the models or the languages needs a measurement. Update
  "Okuma ayarı" in the README with the new figures.
- Changing the JSON format incompatibly needs a new `surum` and a change in the consumer
  (`legaluga-mcp`, `resmi_gazete_getir`) first.
- Code, comments, commit messages and user-facing text are Turkish, calm and plain. Match digits
  with `[0-9]`, not `\d`.
