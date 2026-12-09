# Full-text retrieval pilot

This opt-in experiment does not run the daily search, update the dashboard, change article labels, or invoke an LLM. It uses a reproducible random sample of 20 distinct DOIs from automated candidates. For a fixed sample, run against a fixed repository commit and seed.

```sh
python -m unittest discover -s tests -p 'test_fulltext*.py' -v
python -m agent.fulltext_pilot --limit 20 --seed 20261209
```

Configuration: provide an existing `OPENALEX_API_KEY` for cached OpenAlex content, `UNPAYWALL_EMAIL` for Unpaywall, and `GROBID_URL` for a trusted local GROBID service when a permitted PDF is the only available format. There is no paywall bypass or publisher sign-in. Do not send files to a shared public PDF parser. Keep raw full text and credentials out of Git and public artifacts. The pilot report stores statuses and format/license flags, not paper text. Use `--route` (repeatable) to test individual routes.

The JSON report distinguishes retrievable full text from a conservative Methods-and-Results heading check, and calculates marginal yield in the order OpenAlex, Europe PMC, Unpaywall. The heading check is not a validation of extraction quality: manually inspect sections and important tables before relying on them. Missing configuration, network errors, unavailable content and rights restrictions are distinct outcomes; do not interpret those as irrelevant papers.

The branch workflow runs mocked route tests and a live probe on push. The live
probe always tries Europe PMC, uses the existing OpenAlex secret only if it can
verify free budget with enough headroom and no prepaid balance, and starts a
loopback GROBID service when the Unpaywall email secret is configured. A missing
secret or unverified free allowance is recorded as unavailable configuration,
not as missing article content. A manual workflow run can also request GROBID
for OpenAlex PDFs. Do not enable automatic paid usage.
